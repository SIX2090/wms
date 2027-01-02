"""Purchase and requisition entry points for the effective project material list."""
from datetime import date

from flask import jsonify, request, url_for
from flask_login import current_user, login_required
from pydantic import BaseModel, Field, PositiveInt

from core.settings import location_management_enabled
from db import db
from models.documents import (
    ProductionRequisition, ProductionRequisitionItem, PurchaseRequest, PurchaseRequestItem, PurchaseOrder,
    PurchaseOrderItem, WorkOrder,
)
from models.master_data import Contract, Material
from models.documents import ProjectBOMRevision
from services.document_stock_audit import stage_order_audit
from services.document_result_links import _related_marker
from services.purchase_order_access import can_read_purchase_order
from services.project_bom import _select_work, _work_versions, latest_project_bom
from services.project_bom_supply import (
    calculate_project_shortages, project_issue_quantities, project_requested_quantities,
    project_work_order_contract, resolve_project_requisition,
)
from services.stock_primitives import _acquire_order_write_lock
from services.web_document_idempotency import stage_document_response, web_document_command_idempotent
from utils import require_role


class MaterialQuantity(BaseModel):
    material_id: PositiveInt
    quantity: float = Field(gt=0, le=999999999, allow_inf_nan=False)


class ProjectDocumentInput(BaseModel):
    revision_id: PositiveInt
    warehouse_id: PositiveInt
    expected_date: date | None = None
    work_order_id: PositiveInt | None = None
    reviewed_orders: dict[int, str] = Field(default_factory=dict)
    location: str = Field(default='', max_length=50)
    items: list[MaterialQuantity] = Field(min_length=1)


class ProjectReviewInput(BaseModel):
    revision_id: PositiveInt


def _error(message, status=400):
    return jsonify(status='error', msg=message), status


def _project_document_context(contract_id, payload, validate_inventory_warehouse, *, purchasing=False):
    contract, locked = _acquire_order_write_lock(Contract, contract_id, 'active')
    if not locked:
        raise ValueError('合同工程未启用或正在修改')
    work_order = _select_work(contract.id, payload.work_order_id)
    revision = latest_project_bom(contract.id, work_order.id if work_order else None)
    if revision and revision.id != payload.revision_id:
        raise ValueError('工单与工程 BOM 版本不一致或已更新，请重新核对')
    if not revision:
        raise ValueError('工程 BOM 已更新，请重新核对')
    warehouse, error = validate_inventory_warehouse(None, payload.warehouse_id)
    if error:
        raise ValueError(error)
    if payload.work_order_id and (
        work_order is None or project_work_order_contract(work_order) != contract.id
    ):
        raise ValueError('来源工单与当前合同工程不一致')
    allowed = ('draft', 'released', 'in_progress') if purchasing else ('released', 'in_progress')
    if work_order and work_order.status not in allowed:
        raise ValueError('来源工单状态不允许当前操作，领料前请先下达工单')
    if work_order and work_order.issue_warehouse_id != warehouse.id:
        name = work_order.issue_warehouse.name if work_order.issue_warehouse else '未设置'
        raise ValueError(f'工单发料仓为{name}，当前选择{warehouse.name}。请核对工单发料仓。')
    return contract, revision, warehouse, work_order


def _review_orders(rows):
    """Bind the review to current commitments, not to the material code alone."""
    import hashlib
    import json

    for row in rows.values():
        orders = row.get('open_orders', [])
        at_risk = round(sum(doc['remaining'] - doc['eligible'] for doc in orders), 2)
        row['overlap'] = min(row['requestable'], max(0, at_risk))
        if row['overlap']:
            snapshot = json.dumps([orders, row['requestable']], sort_keys=True)
            row['review_key'] = hashlib.sha256(snapshot.encode()).hexdigest()
            row['warning'] = ('；'.join(
                f"{doc['number']} {doc['vendor']} 已购 {doc['ordered']:g}、未到 {doc['remaining']:g}、"
                f"交期 {doc['due']}" for doc in orders
            ) if can_read_purchase_order(current_user) else
                f'有 {at_risk:g} 未按期确认的采购量，请联系采购核对。')


def _purchase_items(order, revision, contract, warehouse, selected):
    from utils import round_money_product, round_to_2_decimals

    materials = {entry.material_id: entry for entry in revision.items}
    for material_id, quantity in selected.items():
        row = materials[material_id]
        material = db.session.get(Material, material_id)
        if not material or material.status != 'active' or material.unit_id != row.unit_id:
            raise ValueError(f'{row.code} 已停用或库存单位已变更，请更新工程 BOM')
        price = round_to_2_decimals(material.price or 0)
        amount = round_money_product(quantity, price)
        db.session.add(PurchaseRequestItem(
            purchase_request_id=order.id, project_bom_revision_id=revision.id,
            project_warehouse_id=warehouse.id, material_id=material_id, material_code=row.code,
            material_name=row.name, spec=row.spec, unit_id=row.unit_id, quantity=quantity,
            estimated_price=price, estimated_amount=amount, supplier_id=material.supplier_id,
            contract_no=contract.contract_no, project_name=contract.project_name,
        ))
        order.total_amount += amount
    order.total_amount = round_to_2_decimals(order.total_amount)


def register_project_bom_operations(app, *, generate_order_no, validate_inventory_warehouse):
    @app.route('/contract/<int:id>/project-bom/shortage')
    @login_required
    def project_bom_shortage(id):
        contract = Contract.query.get_or_404(id)
        try:
            work = _select_work(id, request.args.get('work_order'))
        except ValueError as error:
            return _error(str(error), 409)
        wid = work.id if work else None
        revision = latest_project_bom(contract.id, wid)
        if not revision:
            return _error('请先保存工程 BOM')
        warehouse, error = validate_inventory_warehouse(None, request.args.get('warehouse_id', type=int))
        if error:
            return _error(error)
        try:
            due = date.fromisoformat(request.args.get('expected_date') or date.today().isoformat())
        except ValueError:
            return _error('需料日期无效')
        balances = calculate_project_shortages(revision, warehouse, due)
        _review_orders(balances)
        if not can_read_purchase_order(current_user):
            for row in balances.values():
                row.pop('open_orders', None)
                if current_user.role != 'production':
                    row.pop('warning', None)
                    row.pop('review_key', None)
        materials = Material.query.filter(Material.id.in_(balances)).order_by(Material.code).all()
        versions = _work_versions(id, wid).with_entities(ProjectBOMRevision.id)
        request_query = PurchaseRequest.query.join(PurchaseRequestItem).join(
            ProjectBOMRevision, PurchaseRequestItem.project_bom_revision_id == ProjectBOMRevision.id,
        ).filter(ProjectBOMRevision.id.in_(versions))
        purchases = PurchaseOrder.query.join(PurchaseOrderItem).join(
            PurchaseRequestItem, PurchaseRequestItem.id == PurchaseOrderItem.purchase_request_item_id,
        ).join(
            ProjectBOMRevision, PurchaseRequestItem.project_bom_revision_id == ProjectBOMRevision.id,
        ).filter(ProjectBOMRevision.id.in_(versions))
        documents = [dict(number=doc.request_no, status=doc.status,
                          url=url_for('purchase_request_detail', id=doc.id, from_result=_related_marker(doc)))
                     for doc in request_query.order_by(PurchaseRequest.id.desc()).all()]
        if can_read_purchase_order(current_user):
            documents += [dict(number=doc.order_no, status=doc.status,
                               url=url_for('purchase_order_detail', id=doc.id, from_result=_related_marker(doc)))
                          for doc in purchases.order_by(PurchaseOrder.id.desc()).all()]
        return jsonify(status='success', revision_id=revision.id, version=revision.number, documents=documents,
                       rows=[dict(material_id=row.id, code=row.code, name=row.name,
                                  spec=row.spec or '', **balances[row.id])
                             for row in materials])

    @app.route('/contract/<int:id>/project-bom/purchase-request', methods=['POST'])
    @require_role('production', 'purchase', 'warehouse')
    @login_required
    @web_document_command_idempotent
    def create_project_purchase_request(id):
        from pydantic import ValidationError

        try:
            payload = ProjectDocumentInput.model_validate(request.get_json(silent=True) or {})
            contract, revision, warehouse, _ = _project_document_context(
                id, payload, validate_inventory_warehouse, purchasing=True,
            )
            balances = calculate_project_shortages(revision, warehouse, payload.expected_date or date.today())
            selected = project_requested_quantities(payload.items, balances, field='requestable')
            _review_orders(balances)
            for mid in selected:
                key = balances[mid].get('review_key')
                if key and payload.reviewed_orders.get(mid) != key:
                    raise ValueError('有未到采购订单，请重新核算并核对重复采购风险后再追加')
            order = PurchaseRequest(
                request_no=generate_order_no('PR'), applicant=current_user.username, status='pending',
                expected_date=payload.expected_date, operator_id=current_user.id, total_amount=0,
                reason=f'{contract.contract_no} {contract.project_name} 工程 BOM 版本 {revision.number}',
            )
            db.session.add(order)
            db.session.flush()
            _purchase_items(order, revision, contract, warehouse, selected)
        except (ValidationError, ValueError) as error:
            db.session.rollback()
            return _error(str(error), 409)
        stage_order_audit('create_project_purchase_request', order, target_name=order.request_no,
                          new={'contract_id': id, 'revision_id': revision.id, 'warehouse': warehouse.name,
                               'materials': selected, 'reviewed_orders': payload.reviewed_orders})
        result = dict(status='success', id=order.id, order_no=order.request_no, msg='已生成工程采购申请草稿',
                      url=url_for('purchase_request_detail', id=order.id))
        stage_document_response(result)
        db.session.commit()
        return jsonify(result)

    @app.route('/contract/<int:id>/project-bom/requisition', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    @web_document_command_idempotent
    def create_project_requisition(id):
        from pydantic import ValidationError

        try:
            payload = ProjectDocumentInput.model_validate(request.get_json(silent=True) or {})
            contract, revision, warehouse, work_order = _project_document_context(
                id, payload, validate_inventory_warehouse,
            )
            if location_management_enabled() and not payload.location.strip():
                raise ValueError('库位管理已启用，请填写发料库位')
            selected = project_requested_quantities(payload.items, project_issue_quantities(revision),
                                                    field='available_to_issue')
            order = ProductionRequisition(
                req_no=generate_order_no('REQ'), status='pending', warehouse=warehouse.name,
                location=payload.location.strip(), operator_id=current_user.id,
                project_bom_revision_id=revision.id, work_order_id=work_order.id if work_order else None,
                production_order=work_order.work_order_no if work_order else None,
                purpose=f'{contract.contract_no} {contract.project_name} 工程领料',
            )
            db.session.add(order)
            db.session.flush()
            material_by_id = {row.id: row for row in Material.query.filter(Material.id.in_(selected)).all()}
            for row in revision.items:
                if row.material_id not in selected:
                    continue
                material = material_by_id.get(row.material_id)
                if not material or material.status != 'active' or material.unit_id != row.unit_id:
                    raise ValueError(f'{row.code} 已停用或库存单位已变更，请更新工程 BOM')
                db.session.add(ProductionRequisitionItem(
                    requisition_id=order.id, material_id=row.material_id, unit_id=row.unit_id,
                    quantity=selected[row.material_id],
                ))
        except (ValidationError, ValueError) as error:
            db.session.rollback()
            return _error(str(error), 409)
        stage_order_audit('create_project_requisition', order, target_name=order.req_no,
                          new={'contract_id': id, 'revision_id': revision.id, 'warehouse': warehouse.name,
                               'materials': selected, 'work_order_id': order.work_order_id})
        result = dict(status='success', id=order.id, order_no=order.req_no, msg='已生成工程领料草稿',
                      url=url_for('requisition_detail', id=order.id))
        stage_document_response(result)
        db.session.commit()
        return jsonify(result)

    @app.route('/requisition/<int:id>/project-bom/review', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    @web_document_command_idempotent
    def review_project_requisition(id):
        from pydantic import ValidationError

        try:
            payload = ProjectReviewInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError as error:
            return _error(str(error))
        requisition, locked = _acquire_order_write_lock(ProductionRequisition, id, 'pending')
        if not locked:
            return _error('领料单状态已变化', 409)
        saved, contract_id = resolve_project_requisition(requisition)
        if not contract_id or (saved and saved.contract_id != contract_id):
            db.session.rollback()
            return _error('领料单缺少有效的工程 BOM 归属', 409)
        contract = Contract.query.filter_by(id=contract_id).with_for_update().first()
        try:
            work = _select_work(contract_id, requisition.work_order_id)
        except ValueError as error:
            db.session.rollback()
            return _error(str(error), 409)
        if (work and not requisition.work_order_id) or (saved and saved.work_order_id not in (None, requisition.work_order_id)):
            db.session.rollback()
            return _error('领料归属不明或与工单总表不一致，请核对原单', 409)
        latest = latest_project_bom(contract.id, requisition.work_order_id) if contract and contract.status == 'active' else None
        if not latest or latest.id != payload.revision_id:
            db.session.rollback()
            return _error('工程 BOM 版本已变化，请重新核对', 409)
        requisition.project_bom_revision_id = latest.id
        stage_order_audit('review_project_bom', requisition, target_name=requisition.req_no,
                          old={'version': saved.number if saved else None}, new={'version': latest.number})
        result = dict(status='success', msg='已核对当前工程 BOM，用料数量保持原填写值')
        stage_document_response(result)
        db.session.commit()
        return jsonify(result)
