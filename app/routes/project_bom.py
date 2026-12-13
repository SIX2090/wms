"""Contract project BOM entry points."""
from io import BytesIO
from pathlib import Path
from typing import Literal
from zipfile import BadZipFile

from flask import jsonify, render_template, request, send_file
from flask_login import current_user, login_required
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, Field, PositiveInt

from db import db
from models.master_data import Contract
from models.documents import ProjectBOMRevision, ProjectBOMSheet
from services.document_stock_audit import stage_order_audit
from services.project_bom import (
    _project_bom_row, latest_project_bom, prepare_project_bom_rows,
    project_bom_difference, project_sales_quantities, save_project_bom_revision,
)
from services.web_document_idempotency import stage_document_response, web_document_command_idempotent
from utils import require_role, validate_excel_extension, validate_excel_size


class ProjectMaterialInput(BaseModel):
    code: str = Field(max_length=50)
    unit: str = Field(default='', max_length=50)
    quantity: str | int | float | None = None
    remove: bool = False
    excel_row: PositiveInt | None = Field(default=None, exclude=True)


class ProjectBOMInput(BaseModel):
    revision_id: PositiveInt | None = None
    mode: Literal['patch', 'replace', 'restore']
    restore_id: PositiveInt | None = None
    source_name: str = Field(default='', max_length=250)
    note: str = Field(default='', max_length=500)
    items: list[ProjectMaterialInput] = Field(default_factory=list)


def _error(message, status=400, **details):
    return jsonify(status='error', msg=message, **details), status


def _candidate(contract_id, current, payload):
    if payload.mode == 'restore':
        old = ProjectBOMRevision.query.filter_by(id=payload.restore_id, contract_id=contract_id).first()
        if not old:
            raise ValueError('所选工程 BOM 版本不存在')
        items = [ProjectMaterialInput(code=row.code, quantity=row.quantity, unit=row.unit_name)
                 for row in old.items]
    else:
        items = payload.items
    return prepare_project_bom_rows(current, items, replace=payload.mode != 'patch')


def _xlsx_rows(file):
    has_extension, message = validate_excel_extension(file.filename)
    if not has_extension:
        raise ValueError(message)
    valid_size, message = validate_excel_size(file)
    if not valid_size:
        raise ValueError(message)
    workbook = load_workbook(file, read_only=True, data_only=True)
    try:
        data = workbook.active.values
        header = [str(value or '').strip() for value in next(data, ())]
        code_index = header.index('物料编码')
        amount_index = header.index('数量') if '数量' in header else header.index('工程用量')
        unit_index = header.index('单位') if '单位' in header else None

        def _cell(row, index):
            return row[index] if index is not None and index < len(row) else None

        result = []
        for line, row in enumerate(data, 2):
            if any(value is not None and str(value).strip() for value in row):
                code, unit = _cell(row, code_index), _cell(row, unit_index)
                result.append(ProjectMaterialInput(
                    excel_row=line, code=str(code if code is not None else ''),
                    quantity=_cell(row, amount_index), unit=str(unit or ''),
                ))
        if not result:
            raise ValueError('Excel 没有工程用料明细')
        return result
    finally:
        workbook.close()


# no-test:reason=覆盖由合同工程 BOM 页面和版本保存的隔离 HTTP 测试提供
def register_project_bom_routes(app):
    from routes.project_bom_operations import register_project_bom_operations

    from routes.project_bom_sheet import register_project_sheet_routes

    register_project_bom_operations(app)
    register_project_sheet_routes(app)

    @app.route('/contract/<int:id>/project-bom')
    @login_required
    def project_bom_page(id):
        from app import get_active_warehouses, location_management_enabled
        from models.documents import WorkOrder
        from services.project_bom_supply import project_work_order_contract

        contract = Contract.query.get_or_404(id)
        issue_work_order_id = request.args.get('work_order', type=int)
        work_order = db.session.get(WorkOrder, issue_work_order_id) if issue_work_order_id else None
        if work_order and project_work_order_contract(work_order) != contract.id:
            return _error('工单不属于此合同工程', 409)
        current = latest_project_bom(id)
        revision_id = request.args.get('version', type=int)
        selected = (ProjectBOMRevision.query.filter_by(id=revision_id, contract_id=id).first_or_404()
                    if revision_id else current)
        versions = ProjectBOMRevision.query.filter_by(contract_id=id).order_by(
            ProjectBOMRevision.number.desc(),
        ).all()
        return render_template(
            'project_bom.html', contract=contract, current=current, selected=selected,
            has_sources=current and db.session.get(ProjectBOMSheet, f'version:{current.id}') is not None,
            versions=versions, items=[_project_bom_row(row) for row in selected.items] if selected else [],
            sales_changed=current and current.sales_quantities != project_sales_quantities(id),
            warehouses=get_active_warehouses(), work_order=work_order,
            location_enabled=location_management_enabled(),
        )

    @app.route('/contract/<int:id>/project-bom/preview', methods=['POST'])
    @require_role('production')
    @login_required
    def preview_project_bom(id):
        from pydantic import ValidationError

        contract = Contract.query.get_or_404(id)
        current = latest_project_bom(id)
        try:
            if request.files.get('file'):
                file = request.files['file']
                rows = _xlsx_rows(file)
                payload = ProjectBOMInput(
                    mode='patch' if current else 'replace', revision_id=request.form.get('revision_id') or None,
                    items=rows, source_name=Path(file.filename).name[:250],
                )
            else:
                payload = ProjectBOMInput.model_validate(request.get_json(silent=True) or {})
            candidate = _candidate(contract.id, current, payload)
        except (ValueError, ValidationError) as error:
            return _error(str(error))
        except (OSError, KeyError, TypeError, BadZipFile, InvalidFileException):
            return _error('无法读取工程 BOM 文件')
        changes = project_bom_difference(current, candidate)
        missing, unchanged = [], []
        if current and request.files.get('file'):
            submitted = {row.code.strip() for row in rows}
            changed = {row['code'] for row in changes}
            for row in candidate.values():
                if row['code'] not in changed:
                    (unchanged if row['code'] in submitted else missing).append(row)
        return jsonify(
            status='success', revision_id=current.id if current else None,
            stale=payload.revision_id != (current.id if current else None),
            changes=changes, missing=missing, unchanged=unchanged,
            payload=payload.model_dump(mode='json'),
        )

    @app.route('/contract/<int:id>/project-bom/save', methods=['POST'])
    @require_role('production')
    @login_required
    @web_document_command_idempotent
    def save_project_bom(id):
        from app import _acquire_order_write_lock
        from pydantic import ValidationError

        try:
            payload = ProjectBOMInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError as error:
            return _error(str(error))
        contract, locked = _acquire_order_write_lock(Contract, id, 'active')
        if not locked:
            return _error('合同未启用或当前正在修改，请刷新后重试', 409)
        current = latest_project_bom(id)
        if current and db.session.get(ProjectBOMSheet, f'version:{current.id}'):
            db.session.rollback()
            return _error('本工程已启用多来源明细，请在工程 BOM 工作台修改', 409)
        try:
            candidate = _candidate(id, current, payload)
        except ValueError as error:
            db.session.rollback()
            return _error(str(error), 409 if payload.revision_id != (current.id if current else None) else 400)
        changes = project_bom_difference(current, candidate)
        if payload.revision_id != (current.id if current else None):
            db.session.rollback()
            return _error('工程 BOM 已更新，请按最新版本预览后确认', 409,
                          revision_id=current.id if current else None, changes=changes)
        if not candidate and current is None:
            db.session.rollback()
            return _error('请填写工程用料')
        if current and not changes and current.sales_quantities == project_sales_quantities(id):
            response = {'status': 'success', 'id': current.id, 'number': current.number, 'msg': '工程 BOM 内容一致'}
        else:
            revision = save_project_bom_revision(
                contract, current, candidate, operator_id=current_user.id,
                source_name=payload.source_name, note=payload.note,
            )
            stage_order_audit('update', revision, target_name=contract.contract_no,
                              old={'version': current.number if current else None},
                              new={'version': revision.number, 'changes': changes})
            response = {'status': 'success', 'id': revision.id, 'number': revision.number, 'msg': '工程 BOM 已保存'}
        stage_document_response(response)
        db.session.commit()
        return jsonify(response)

    @app.route('/contract/<int:id>/project-bom/export')
    @login_required
    def export_project_bom(id):
        Contract.query.get_or_404(id)
        version = request.args.get('version', type=int)
        revision = (ProjectBOMRevision.query.filter_by(id=version, contract_id=id).first_or_404()
                    if version else latest_project_bom(id))
        book = Workbook()
        sheet = book.active
        sheet.append(['物料编码', '物料名称', '规格', '单位', '工程用量'])
        for row in revision.items if revision else ():
            sheet.append([row.code, row.name, row.spec, row.unit_name, row.quantity])
            for cell in sheet[sheet.max_row][:4]:
                cell.data_type = 's'
        stream = BytesIO()
        book.save(stream)
        stream.seek(0)
        return send_file(stream, as_attachment=True, download_name=f'工程BOM-{id}.xlsx')
