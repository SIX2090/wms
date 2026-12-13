"""Read-only project overview and human follow-up entries."""
from datetime import date
from io import BytesIO
from typing import Literal

from flask import jsonify, render_template, request, send_file
from flask_login import current_user, login_required
from openpyxl import Workbook
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from db import db
from models.documents import ProjectFollowUp, SubcontractOrder
from models.master_data import Contract
from services.document_stock_audit import stage_order_audit
from services.project_progress import project_progress_rows
from services.web_document_idempotency import stage_document_response, web_document_command_idempotent
from utils import _sanitize_excel_cell, require_role


class ProjectEvent(BaseModel):
    version: int = Field(ge=0)
    issue_warehouse_id: int | None = Field(default=None, gt=0)
    stage: Literal['备料', '设计', '装配', '调试', '签收', '售后', '异常', '委外']
    state: Literal['进行中', '完成', '受阻', '关联', '解除']
    owner: str = Field(min_length=1, max_length=50)
    due: date | None = None
    note: str = Field(min_length=1, max_length=400)
    number: str = Field(default='', max_length=50)


def _workbook(groups, warehouse):
    book = Workbook()
    sheet = book.active
    sheet.title = '工程进度'
    sheet.append(['合同', '工程', '客户', '发料仓', '最近待办日期', '环节', '来源', '实际进度', '异常'])
    sheet.freeze_panes = 'C2'
    for group in groups:
        contract = group['contract']
        for stage, number, _, text in group['details'] or [('接单', '', '', '无已确认明细')]:
            sheet.append([_sanitize_excel_cell(str(cell)) for cell in (
                contract.contract_no, contract.project_name, '、'.join(group['customers']),
                warehouse.name, group['due'] or '', stage, number, text, '；'.join(group['issues']),
            )])
    for col, width in zip('ABCDEFGHI', (22, 26, 24, 18, 18, 15, 22, 85, 60)):
        sheet.column_dimensions[col].width = width
    sheet.auto_filter.ref = sheet.dimensions
    stream = BytesIO()
    book.save(stream)
    stream.seek(0)
    return send_file(stream, as_attachment=True, download_name='工程全过程进度.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def register_project_progress(app):
    @app.route('/contract/progress')
    @login_required
    def project_progress():
        from app import get_active_warehouses

        stores = list(get_active_warehouses())
        warehouse = next((w for w in stores if w.id == request.args.get('warehouse_id', type=int)), None)
        view = request.args.get('view', '')
        term = request.args.get('q', '').strip()
        if view not in ('', 'pending', 'short', 'issues', 'overdue', 'soon'):
            return '无效的进度筛选', 400
        if not warehouse and ('warehouse_id' in request.args or request.args.get('format')):
            return '请选择仓库', 400
        groups = project_progress_rows(warehouse, current_user.role, term, view) if warehouse else []
        if request.args.get('format') == 'xlsx':
            return _workbook(groups, warehouse)
        return render_template('project_progress.html', groups=groups, stores=stores, warehouse=warehouse,
                               term=term, view=view)

    @app.route('/contract/<int:id>/progress', methods=['POST'])
    @require_role('production')
    @login_required
    @web_document_command_idempotent
    def add_project_follow_up(id):
        from pydantic import ValidationError
        from app import _acquire_order_write_lock

        try:
            data = ProjectEvent.model_validate(request.get_json(silent=True) or {})
        except ValidationError:
            return jsonify(status='error', msg='请核对阶段、状态、负责人、日期及说明'), 400
        try:
            contract, locked = _acquire_order_write_lock(Contract, id, 'active')
            if not locked:
                raise ValueError('工程已停用或正在修改')
            last = ProjectFollowUp.query.filter_by(contract_id=id).order_by(ProjectFollowUp.id.desc()).first()
            if data.version != (last.id if last else 0):
                raise ValueError('工程跟进已更新，请刷新后核对')
            if not data.owner.strip() or not data.note.strip():
                raise ValueError('请填写负责人和说明')
            if (data.stage == '委外') != (data.state in ('关联', '解除')):
                raise ValueError('委外请选择关联或解除，其他阶段请选择进度状态')
            if (data.stage == '异常' or data.state == '受阻') and data.state != '完成' and not data.due:
                raise ValueError('请填写预计解决日期')
            event = ProjectFollowUp(contract_id=id, stage=data.stage, state=data.state, owner=data.owner.strip(),
                                    due=data.due, note=data.note.strip(), operator_id=current_user.id)
            if data.stage == '备料':
                from models.master_data import Warehouse
                store = db.session.get(Warehouse, data.issue_warehouse_id) if data.issue_warehouse_id else None
                if not store or store.status != 'active' or not data.due:
                    raise ValueError('登记备料须选择有效发料仓并填写需料日')
                event.issue_warehouse_id = store.id
                event.note = store.name + ' · ' + event.note
            if data.stage == '委外':
                order = SubcontractOrder.query.filter_by(order_no=data.number.strip()).with_for_update().first()
                if not order:
                    raise ValueError('请输入完整的委外单号')
                linked = ProjectFollowUp.query.filter_by(subcontract_order_id=order.id).first()
                if data.state == '关联':
                    if linked:
                        raise ValueError('委外单已关联工程，请先核对原工程')
                    event.subcontract_order_id = order.id
                elif linked and linked.contract_id == id:
                    linked.subcontract_order_id = None
                else:
                    raise ValueError('该委外单未关联本工程')
                event.note = order.order_no + ' · ' + event.note
            db.session.add(event)
            db.session.flush()
            stage_order_audit('project_follow_up', event, target_name=contract.contract_no,
                              new=data.model_dump(mode='json'))
            result = dict(status='success', id=event.id, msg='已登记工程跟进')
            stage_document_response(result)
            db.session.commit()
            return jsonify(result)
        except (ValueError, IntegrityError) as error:
            db.session.rollback()
            message = str(error) if isinstance(error, ValueError) else '关联已更新，请刷新后核对'
            return jsonify(status='error', msg=message), 409
