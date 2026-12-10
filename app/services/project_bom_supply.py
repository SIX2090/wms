"""Live procurement and warehouse quantities for a contract project."""
from collections import defaultdict
from datetime import date

from db import db
from models.documents import (
    InOrder, ProductionRequisition, ProductionRequisitionItem, PurchaseOrder,
    PurchaseOrderItem, PurchaseRequest, PurchaseRequestItem, SalesOrder, SalesOrderItem, WorkOrder,
)
from models.inventory import StockTransaction
from models.master_data import Contract
from models.documents import ProjectBOMRevision
from services.project_bom import latest_project_bom
from services.purchase_fulfillment import purchase_receipt_totals_in_warehouse, remaining_confirmed_receipt


def project_work_order_contract(work_order):
    line = work_order.source_sales_order_item
    order = work_order.source_sales_order or (line.sales_order if line else None)
    return (line.contract_id if line else None) or (order.contract_id if order else None)


def project_mrp_scope(sales_ids, work_ids):
    """Find an engineering demand already covered by the project BOM entry."""
    if not sales_ids and not work_ids:
        return None
    contract_ids = {order.contract_id for order in SalesOrder.query.filter(SalesOrder.id.in_(sales_ids)).all()
                    if order.contract_id}
    contract_ids.update(row.contract_id for row in SalesOrderItem.query.filter(
        SalesOrderItem.sales_order_id.in_(sales_ids), SalesOrderItem.contract_id.isnot(None),
    ).all())
    contract_ids.update(contract_id for work_order in WorkOrder.query.filter(WorkOrder.id.in_(work_ids)).all()
                        if (contract_id := project_work_order_contract(work_order)))
    if contract_ids:
        return db.session.query(ProjectBOMRevision.contract_id).filter(
            ProjectBOMRevision.contract_id.in_(contract_ids),
        ).order_by(ProjectBOMRevision.contract_id).first()


def _legacy_project_work_order_ids(contract_id):
    return db.session.query(WorkOrder.id).outerjoin(
        SalesOrderItem, WorkOrder.source_sales_order_item_id == SalesOrderItem.id,
    ).outerjoin(
        SalesOrder, SalesOrder.id == db.func.coalesce(SalesOrderItem.sales_order_id, WorkOrder.source_sales_order_id),
    ).filter(db.func.coalesce(SalesOrderItem.contract_id, SalesOrder.contract_id) == contract_id)


def _project_issue_source(contract_id):
    return db.or_(
        ProjectBOMRevision.contract_id == contract_id,
        db.and_(ProductionRequisition.project_bom_revision_id.is_(None),
                ProductionRequisition.work_order_id.in_(_legacy_project_work_order_ids(contract_id))),
    )


def _net_issued(contract_id):
    issued = db.session.query(StockTransaction.material_id, db.func.sum(StockTransaction.quantity)).join(
        ProductionRequisition, ProductionRequisition.id == StockTransaction.reference_id,
    ).outerjoin(ProjectBOMRevision, ProductionRequisition.project_bom_revision_id == ProjectBOMRevision.id).filter(
        _project_issue_source(contract_id), StockTransaction.reference_type == 'requisition',
    ).group_by(StockTransaction.material_id).all()
    returned = db.session.query(StockTransaction.material_id, db.func.sum(StockTransaction.quantity)).join(
        InOrder, InOrder.id == StockTransaction.reference_id,
    ).outerjoin(ProductionRequisition, ProductionRequisition.id == InOrder.source_project_requisition_id).outerjoin(
        ProjectBOMRevision, ProductionRequisition.project_bom_revision_id == ProjectBOMRevision.id,
    ).filter(
        StockTransaction.reference_type == 'in_order',
        db.or_(ProjectBOMRevision.contract_id == contract_id,
               db.and_(InOrder.source_project_requisition_id.is_(None),
                       InOrder.work_order_in_kind == 'production_return',
                       InOrder.source_work_order_id.in_(_legacy_project_work_order_ids(contract_id)))),
    ).group_by(StockTransaction.material_id).all()
    return {material_id: round(-quantity, 2) for material_id, quantity in issued}, dict(returned)


def _pending_issues(contract_id, exclude_id):
    return dict(db.session.query(
        ProductionRequisitionItem.material_id, db.func.sum(ProductionRequisitionItem.quantity),
    ).join(ProductionRequisition).outerjoin(
        ProjectBOMRevision, ProductionRequisition.project_bom_revision_id == ProjectBOMRevision.id,
    ).filter(
        _project_issue_source(contract_id), ProductionRequisition.status == 'pending',
        ProductionRequisition.id != (exclude_id or 0),
    ).group_by(ProductionRequisitionItem.material_id).all())


def project_issue_quantities(revision, *, exclude_id=None):
    issued, returned = _net_issued(revision.contract_id)
    pending = _pending_issues(revision.contract_id, exclude_id)
    desired = {row.material_id: row.quantity for row in revision.items}
    return {mid: _issue_balance(desired.get(mid, 0), issued.get(mid, 0), returned.get(mid, 0), pending.get(mid, 0))
            for mid in desired.keys() | issued.keys() | returned.keys() | pending.keys()}


def _issue_balance(total, issued, returned, pending):
    net = round(issued - returned, 2)
    return dict(total=total, issued=issued, returned=returned, net=net, pending_issue=pending,
                available_to_issue=max(0, round(total - net - pending, 2)),
                surplus=max(0, round(net - total, 2)))


def _project_request_lines(contract_id):
    return PurchaseRequestItem.query.join(PurchaseRequest).join(
        ProjectBOMRevision, PurchaseRequestItem.project_bom_revision_id == ProjectBOMRevision.id,
    ).filter(ProjectBOMRevision.contract_id == contract_id)


def _purchase_coverage(contract_id, warehouse, required_date):
    from app import _purchase_completed_receipts_subquery

    requests = {line.id: line for line in _project_request_lines(contract_id).all()}
    if not requests:
        return {}
    lines = db.session.query(PurchaseOrderItem, PurchaseOrder).join(PurchaseOrder).filter(
        PurchaseOrderItem.purchase_request_item_id.in_(requests),
        PurchaseOrder.status.in_(('pending', 'partial', 'completed', 'closed')),
    ).all()
    order_ids = {order.id for _, order in lines}
    received = {}
    terminated = {}
    if order_ids:
        receipts = _purchase_completed_receipts_subquery(order_ids=order_ids, deduct_returns=True)
        for item_id, quantity, ended in db.session.query(
            receipts.c.item_id, db.func.sum(receipts.c.received_quantity),
            db.func.sum(receipts.c.terminated_quantity),
        ).group_by(receipts.c.item_id):
            received[item_id] = quantity
            terminated[item_id] = ended or 0

    warehouse_id = warehouse.id
    same_warehouse_posted = purchase_receipt_totals_in_warehouse(
        [line.id for line, _ in lines if line.confirmed_warehouse_id == warehouse_id], warehouse,
    )
    converted = defaultdict(float)
    coverage = defaultdict(lambda: dict(unordered=0, inbound=0, other_supply=0, received=0))
    for line, order in lines:
        request = requests[line.purchase_request_item_id]
        converted[request.id] += line.quantity
        covered = coverage[line.material_id]
        posted = received.get(line.id, 0)
        covered['received'] += posted
        if order.status not in ('pending', 'partial'):
            continue
        outstanding = max(0, round(line.quantity - posted - terminated.get(line.id, 0), 2))
        arrival_date = line.confirmed_receipt_date
        eligible = (line.confirmed_warehouse_id == warehouse_id and order.supplier_id
                    and arrival_date and date.today() <= arrival_date <= required_date)
        confirmed = remaining_confirmed_receipt(line, same_warehouse_posted.get(line.id, 0), outstanding) if eligible else 0
        covered['inbound'] += confirmed
        covered['other_supply'] += outstanding - confirmed
    for request in requests.values():
        if request.purchase_request.status not in ('pending', 'approved'):
            continue
        remaining = max(0, round(request.quantity - converted[request.id], 2))
        if request.project_warehouse_id == warehouse_id:
            coverage[request.material_id]['unordered'] += remaining
        else:
            coverage[request.material_id]['other_supply'] += remaining
    return coverage


def calculate_project_shortages(revision, warehouse, required_date):
    from app import get_committed_quantities, get_warehouse_stock_quantities_for_materials

    balances = project_issue_quantities(revision)
    coverage = _purchase_coverage(revision.contract_id, warehouse, required_date)
    material_ids = balances.keys() | coverage.keys()
    stock = get_warehouse_stock_quantities_for_materials(warehouse, material_ids=material_ids)
    committed = get_committed_quantities(warehouse.id)
    result = {}
    for material_id in material_ids:
        usage = balances.get(material_id) or _issue_balance(0, 0, 0, 0)
        supply = coverage.get(material_id) or dict(unordered=0, inbound=0, other_supply=0, received=0)
        available = max(0, round(stock.get(material_id, 0) - committed.get(material_id, 0), 2))
        result[material_id] = {**usage, **supply, **_project_purchase_balance(usage, supply, available)}
    return result


def _project_purchase_balance(usage, supply, available):
    need = max(0, round(usage['total'] - usage['net'], 2))
    shortage = max(0, round(need - available - supply['unordered'] - supply['inbound'], 2))
    # Outstanding orders assigned elsewhere remain visible and cannot generate duplicate purchases.
    return dict(stock=available, shortage=shortage,
                requestable=max(0, round(shortage - supply['other_supply'], 2)))


def project_requested_quantities(items, balances, *, field):
    requested = {}
    for item in items:
        material_id, quantity = item.material_id, round(item.quantity, 2)
        if material_id in requested:
            raise ValueError('同一物料只填写一行')
        maximum = balances.get(material_id, {}).get(field, 0)
        if quantity <= 0 or quantity > maximum:
            raise ValueError(f'物料明细（ID {material_id}）可办理量为 {maximum:g}，请按最新余量调整')
        requested[material_id] = quantity
    return requested


def resolve_project_requisition(requisition):
    revision_id = getattr(requisition, 'project_bom_revision_id', None)
    saved = db.session.get(ProjectBOMRevision, revision_id) if revision_id else None
    work_order = getattr(requisition, 'work_order', None)
    work_contract_id = project_work_order_contract(work_order) if work_order else None
    return saved, work_contract_id or (saved.contract_id if saved else None)


def validate_project_requisition(requisition):
    saved, contract_id = resolve_project_requisition(requisition)
    if getattr(requisition, 'project_bom_revision_id', None) and saved is None:
        return '工程 BOM 版本不存在'
    if saved is None and (not contract_id or latest_project_bom(contract_id) is None):
        return ''
    if saved is None:
        return '关联工单已有工程 BOM，请在领料详情核对当前版本后再完成'
    if saved.contract_id != contract_id:
        return '工程 BOM 与工单所属合同不一致'
    work_order = getattr(requisition, 'work_order', None)
    if work_order and (not work_order.issue_warehouse
                       or work_order.issue_warehouse.name != requisition.warehouse):
        return '领料仓与工单发料仓不一致'
    contract = Contract.query.filter_by(id=contract_id).with_for_update().first()
    if not contract or contract.status != 'active':
        return '合同工程未启用'
    latest = latest_project_bom(contract.id)
    if latest is None or latest.id != saved.id:
        return '工程 BOM 已更新，请在领料详情核对新版后再完成'
    balances = project_issue_quantities(latest, exclude_id=requisition.id)
    try:
        project_requested_quantities(requisition.items, balances, field='available_to_issue')
    except ValueError as error:
        return str(error)
    return ''
