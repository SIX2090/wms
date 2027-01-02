"""Personal engineering worksheets and immutable source snapshots."""
from datetime import date
from uuid import uuid4

from flask import jsonify, render_template, request, url_for
from flask_login import current_user, login_required

from core.settings import location_management_enabled
from db import db
from models.documents import ProjectBOMRevision, ProjectBOMSheet
from models.master_data import Contract, Material, MaterialCategory, Unit
from services.document_stock_audit import stage_order_audit
from services.project_bom import (
    _select_work, _work_versions, latest_project_bom, project_bom_difference, project_sales_quantities, save_project_bom_revision,
)
from services.project_bom_sheet import PIECE_UNITS, SheetInput, calculate_sheet_totals
from services.project_bom_impact import project_bom_impact
from services.stock_primitives import _acquire_order_write_lock, get_active_warehouses
from services.web_document_idempotency import stage_document_response, web_document_command_idempotent
from utils import require_role


def _draft_key(contract_id, wid=None):
    if wid:
        return f'draft:{contract_id}:{current_user.id}:wo:{wid}'
    return f'draft:{contract_id}:{current_user.id}'


def _sheet_content(content):
    """Ignore retired source page numbers without modifying saved drafts or versions."""
    rows = [{k: v for k, v in row.items() if k != 'page'} for row in content['rows']]
    return {**content, 'rows': rows}


def _version_data(revision, source):
    # Older revisions contain an absolute total only. Do not add a second reserve.
    content = _sheet_content(source.content) if source else dict(scope='', rows=[
        dict(id=f'legacy-{item.material_id}', code=item.code, unit=item.unit_name, qty=f'{item.quantity:.2f}'.rstrip('0').rstrip('.'),
             page=None, cab='', pos='', note='', mode='历史汇总', arg='', ack=False)
        for item in revision.items
    ])
    return dict(**content, date=revision.created_at.strftime('%Y-%m-%d %H:%M'),
                author=revision.operator.username, note=revision.note, number=revision.number,
                materials=[dict(code=m.code, name=m.name, spec=m.spec, unit=m.unit_name, plan=m.quantity)
                           for m in revision.items])


def _reject(msg, status=400, **details):
    db.session.rollback()
    return jsonify(status='error', msg=msg, **details), status


def _invalid_input(exc):
    path = exc.errors()[0]['loc']
    where = f'第 {path[1]+1} 行' if len(path) > 1 and isinstance(path[1], int) else '单据'
    return _reject(f'{where}字段格式有误，请检查数量和文字长度，最多 2000 行')


def _write_sheet(contract_id, sheet, publish, *, preview=False):

    if len({line.id for line in sheet.rows}) != len(sheet.rows):
        return _reject('来源行标识重复')
    if preview:
        contract = Contract.query.get_or_404(contract_id)
        active = contract.status == 'active'
    else:
        contract, active = _acquire_order_write_lock(Contract, contract_id, 'active')
    if not active:
        return _reject('合同未启用或正在修改', 409)
    try:
        work = _select_work(contract_id, request.args.get('work_order'))
    except ValueError as error:
        return _reject(str(error), 409)
    wid = work.id if work else None
    current = latest_project_bom(contract_id, wid)
    # 预览只比较提交的行。后台保存个人草稿可能并发换令牌，发布仍须在原锁内核对。
    draft = None if preview else db.session.get(ProjectBOMSheet, _draft_key(contract_id, wid))
    stale = sheet.revision_id != (current.id if current else None) or (
        not preview and sheet.token != (draft.token if draft else ''))
    if stale and not (publish or preview):
        return _reject('版本或个人草稿已更新，请先导出本页再刷新核对', 409)
    # Drafts can be incomplete. Keep blanks and reject fractional pieces before rounding.
    from services.project_bom_sheet import _amount
    for idx, row in enumerate(sheet.rows, 1):
        for field in ('qty', 'arg'):
            raw = getattr(row, field)
            if not raw or '.' not in raw or len(raw.rsplit('.', 1)[-1]) <= 2:
                continue
            whole = row.unit in PIECE_UNITS and (field == 'qty' or row.mode == '固定量')
            try:
                value = _amount(raw, whole, idx)
            except ValueError as error:
                return _reject(str(error))
            setattr(row, field, str(value))
    content = sheet.model_dump(include={'rows', 'scope'})
    if not (publish or preview):
        content['cursor'] = sheet.cursor.model_dump() if sheet.cursor else None
        if not draft:
            draft = ProjectBOMSheet(key=_draft_key(contract_id, wid), contract_id=contract_id, owner_id=current_user.id)
            db.session.add(draft)
        draft.token, draft.content, draft.revision_id = uuid4().hex, content, sheet.revision_id
        token = draft.token
        db.session.commit()
        return jsonify(status='success', token=token)
    try:
        candidate = calculate_sheet_totals(sheet, current, preview=preview)
    except ValueError as error:
        if stale:
            return _reject('版本或个人草稿已更新，请先导出本页再刷新核对', 409)
        return _reject(str(error))
    impact = project_bom_impact(contract, work, current, candidate, current_user, content=content)
    if stale:
        return _reject('版本或个人草稿已更新，请先导出本页再刷新核对', 409, impact=impact)
    if preview:
        return jsonify(status='success', impact=impact, impact_token=impact['token'])
    if sheet.impact_token is not None and sheet.impact_token != impact['token']:
        return _reject('用料或执行记录已变化，请重新核对变更，刷新影响后再确认', 409,
                       impact=impact, code='IMPACT_CHANGED')
    changes = project_bom_difference(current, candidate)
    prior = db.session.get(ProjectBOMSheet, f'version:{current.id}') if current else None
    if prior and _sheet_content(prior.content) == content and not changes and current.sales_quantities == project_sales_quantities(contract_id, wid):
        return _reject('内容与当前版本一致')
    revision = save_project_bom_revision(contract, current, candidate, operator_id=current_user.id,
                                         source_name='工程 BOM 工作台', note=sheet.note.strip(), work_order_id=wid)
    db.session.add(ProjectBOMSheet(key=f'version:{revision.id}', contract_id=contract_id,
                                   owner_id=current_user.id, revision_id=revision.id, token='', content=content))
    if draft:
        db.session.delete(draft)
    stage_order_audit('update', revision, target_name=contract.contract_no,
                      old={'version': current.number if current else None},
                      new={'version': revision.number, 'changes': changes, 'scope': sheet.scope,
                           'source_count': len(sheet.rows), 'note': sheet.note.strip()})
    result = dict(status='success', id=revision.id, number=revision.number)
    stage_document_response(result)
    db.session.commit()
    return jsonify(result)


def register_project_sheet_routes(app):
    @app.route('/contract/<int:id>/project-bom/workbench')
    @require_role('production')
    @login_required
    def project_bom_workbench(id):

        contract = Contract.query.get_or_404(id)
        if contract.status != 'active':
            return _reject('合同已停用，请在生效总表查看历史版本', 409)
        try:
            work = _select_work(id, request.args.get('work_order'))
        except ValueError as error:
            return _reject(str(error), 409)
        wid = work.id if work else None
        revisions = _work_versions(id, wid).order_by(ProjectBOMRevision.number).all()
        current = revisions[-1] if revisions else None
        sources = {s.revision_id: s for s in ProjectBOMSheet.query.filter_by(contract_id=id, token='').all()}
        draft = db.session.get(ProjectBOMSheet, _draft_key(id, wid))
        materials = db.session.query(Material.code, Material.name, Material.spec, Unit.name, MaterialCategory.name
                                     ).join(Unit, Material.unit_id == Unit.id).outerjoin(
            MaterialCategory, Material.category_id == MaterialCategory.id
        ).filter(Material.status == 'active').order_by(Material.code).all()
        data = dict(
            root=url_for('project_bom_page', id=id), workId=wid, workNo=work.work_order_no if work else '',
            revision=current.id if current else None,
            versions=[_version_data(v, sources.get(v.id)) for v in revisions],
            draft=_sheet_content(draft.content) if draft else None, token=draft.token if draft else '',
            stale=bool(draft and draft.revision_id != (current.id if current else None)),
            salesChanged=bool(current and current.sales_quantities != project_sales_quantities(id, wid)),
            units=PIECE_UNITS, materials=[(c, n, s or '', u, cat or '') for c, n, s, u, cat in materials],
            location=location_management_enabled(),
            warehouses=[(w.id, w.name) for w in get_active_warehouses()], today=date.today().isoformat(),
        )
        return render_template('project_bom_workbench.html', contract=contract, data=data)

    @app.route('/contract/<int:id>/project-bom/draft', methods=['POST'])
    @require_role('production')
    @login_required
    def save_project_sheet(id):
        from pydantic import ValidationError

        try:
            sheet = SheetInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return _invalid_input(exc)
        return _write_sheet(id, sheet, publish=False)

    @app.route('/contract/<int:id>/project-bom/impact', methods=['POST'])
    @require_role('production')
    @login_required
    def preview_project_sheet(id):
        from pydantic import ValidationError

        try:
            sheet = SheetInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return _invalid_input(exc)
        return _write_sheet(id, sheet, publish=False, preview=True)

    @app.route('/contract/<int:id>/project-bom/publish', methods=['POST'])
    @require_role('production')
    @login_required
    @web_document_command_idempotent
    def publish_project_sheet(id):
        from pydantic import ValidationError

        try:
            sheet = SheetInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return _invalid_input(exc)
        return _write_sheet(id, sheet, publish=True)
