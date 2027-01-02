"""Dated purchasing supply for production material requirements."""
from db import db
from models import Material, PurchaseOrder, PurchaseOrderItem, Warehouse, WorkOrder, WorkOrderMaterial
from services.purchase_execution import (
    _purchase_completed_receipts_subquery, _purchase_pending_draft_receipts_subquery,
    _purchase_pending_receipt_line_expr, unplaced_request_quantities,
)
from services.stock_primitives import get_warehouse_stock_quantities
from sqlalchemy import select
from collections import defaultdict
from datetime import date


def allocate_purchase_supply(demands, stock_map, commitments, *, today):
    """Consume warehouse stock and dated receipts only once in requirement order."""
    stock = {material_id: max(0, quantity) for material_id, quantity in stock_map.items()}
    plans = defaultdict(list)
    for plan in sorted(commitments, key=lambda row: (row['receipt_date'], row['item_id'])):
        if plan['receipt_date'] >= today and plan['quantity'] > 0:
            plans[plan['material_id']].append({**plan})
    rows = []
    for demand in sorted(demands, key=lambda row: (row['required_date'] or date.max, row['id'])):
        mid = demand['material_id']
        # Four decimals match the existing work-order and MRP requirements.
        required = round(demand['quantity'], 4)
        from_stock = round(min(required, stock.get(mid, 0)), 4)
        stock[mid] = round(stock.get(mid, 0) - from_stock, 4)
        remaining = round(required - from_stock, 4)
        arrivals = []
        for plan in plans[mid]:
            if remaining <= 0 or demand['required_date'] is None or plan['receipt_date'] > demand['required_date']:
                break
            if plan.get('target_work_id') and plan['target_work_id'] != demand.get('work_order_id'):
                continue
            used = round(min(remaining, plan['quantity']), 4)
            if used > 0:
                remaining = round(remaining - used, 4)
                plan['quantity'] = round(plan['quantity'] - used, 4)
                arrivals.append({**plan, 'quantity': used})
        rows.append({**demand, 'stock_used': from_stock, 'arrivals': arrivals,
                     'arrival_quantity': round(sum(row['quantity'] for row in arrivals), 4), 'shortage': remaining})
    return rows


# no-test:reason=test_work_order_purchase_followup 直接核对到货承诺及跨仓隔离
def purchase_followup_supply(material_ids, warehouse):
    """Read confirmed and unconfirmed supply while preserving warehouse boundaries."""
    from services.purchase_fulfillment import purchase_receipt_totals_in_warehouse, remaining_confirmed_receipt

    order_ids = select(PurchaseOrder.id).where(PurchaseOrder.status.in_(('pending', 'partial')))
    receipts = _purchase_completed_receipts_subquery(order_ids=order_ids, deduct_returns=True)
    drafts = _purchase_pending_draft_receipts_subquery(order_ids=order_ids)
    pending = _purchase_pending_receipt_line_expr(receipts.c.received_quantity + receipts.c.terminated_quantity,
                                                    drafts.c.draft_quantity, receipts.c.returned_quantity)
    rows = db.session.query(PurchaseOrderItem, PurchaseOrder.order_no, PurchaseOrder.expected_date, pending).join(
        PurchaseOrder, PurchaseOrder.id == PurchaseOrderItem.purchase_order_id,
    ).outerjoin(receipts, receipts.c.item_id == PurchaseOrderItem.id).outerjoin(
        drafts, drafts.c.item_id == PurchaseOrderItem.id,
    ).filter(PurchaseOrder.id.in_(order_ids), PurchaseOrderItem.material_id.in_(material_ids)).all()
    targets = [warehouse] if warehouse is not None else []
    if warehouse is None:
        warehouse_ids = {item.confirmed_warehouse_id for item, *_ in rows if item.confirmed_warehouse_id}
        if warehouse_ids:
            targets = Warehouse.query.filter(Warehouse.id.in_(warehouse_ids), Warehouse.status == 'active').all()
    posted = {}
    included = {wh.id for wh in targets}
    for wh in targets:
        posted.update(purchase_receipt_totals_in_warehouse(
            [item.id for item, *_ in rows if item.confirmed_warehouse_id == wh.id], wh))
    confirmed = []
    unconfirmed = defaultdict(list)
    for item, order_no, planned_date, pending_qty in rows:
        outstanding = round(float(pending_qty or 0), 2)
        if outstanding <= 0:
            continue
        allocatable = 0.0
        if item.confirmed_warehouse_id in included and item.confirmed_receipt_date:
            allocatable = remaining_confirmed_receipt(item, posted.get(item.id, 0) or 0, outstanding)
            if allocatable:
                confirmed.append({'item_id': item.id, 'material_id': item.material_id, 'receipt_date': item.confirmed_receipt_date,
                                  'quantity': allocatable, 'order_id': item.purchase_order_id, 'order_no': order_no})
        if outstanding > allocatable and (warehouse is None or item.confirmed_warehouse_id in (warehouse.id, None)):
            unconfirmed[item.material_id].append({'order_id': item.purchase_order_id, 'order_no': order_no,
                                                  'planned_date': planned_date, 'quantity': round(outstanding - allocatable, 2)})
    return confirmed, unconfirmed


def work_order_purchase_followup(warehouse):
    """Build live material commitments for open work orders issuing from this warehouse."""
    from sqlalchemy.orm import joinedload, selectinload

    orders = WorkOrder.query.options(
        selectinload(WorkOrder.materials).joinedload(WorkOrderMaterial.material).joinedload(Material.unit),
    ).filter(WorkOrder.issue_warehouse_id == warehouse.id, WorkOrder.status.in_(('draft', 'released', 'in_progress'))).all()
    demands = []
    for order in orders:
        for line in order.materials:
            issued = max(0, (line.issued_qty or 0) - (line.returned_qty or 0))
            remaining = round(max(0, line.planned_qty - issued), 4)
            if remaining > 0:
                demands.append({'id': (order.id, line.id), 'work_order': order, 'material': line.material,
                                'material_id': line.material_id, 'required_date': order.planned_start_date or order.planned_end_date,
                                'quantity': remaining})
    if not demands:
        return []
    material_ids = {row['material_id'] for row in demands}
    commitments, unconfirmed = purchase_followup_supply(material_ids, warehouse)
    applications = unplaced_request_quantities(material_ids, warehouse)
    today = date.today()
    rows = allocate_purchase_supply(demands, get_warehouse_stock_quantities(warehouse), commitments, today=today)
    by_material = defaultdict(list)
    for plan in commitments:
        by_material[plan['material_id']].append(plan)
    for row in rows:
        mid = row['material_id']
        row['unconfirmed'] = unconfirmed.get(mid, [])
        row['off_schedule'] = []
        for plan in by_material[mid]:
            if plan['receipt_date'] < today:
                reason = '承诺已逾期'
            elif row['required_date'] is None:
                reason = '需料日待定'
            elif plan['receipt_date'] > row['required_date']:
                reason = '预计迟到'
            else:
                continue
            row['off_schedule'].append({**plan, 'reason': reason})
        row['unplaced_quantity'] = applications.get(mid, 0)
    return rows
