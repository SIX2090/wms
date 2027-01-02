"""跨工单供给明细。已确认、未确认与未转申请互斥，保留来源及分配过程。"""
from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import joinedload, selectinload

from db import db
from models import (
    PurchaseOrder, PurchaseOrderItem, PurchaseRequestItem, SubcontractOrder, SubcontractReceive, Warehouse,
)
from services.mrp_reservations import _work_request_shares
from services.purchase_execution import (
    _purchase_completed_receipts_subquery, _purchase_pending_draft_receipts_subquery,
    _purchase_pending_receipt_line_expr,
)
from services.purchase_fulfillment import _purchase_commitment_posted, purchase_delivery_split
from services.subcontract_receipts import subcontract_receipt_balances


def _plan(kind, doc, number, line, mid, warehouse_id, quantity, due, *, owner=None, confirmed=False,
          invalid='', roots=None, key='', replacement=0):
    return dict(kind=kind, document_id=doc, number=number, line_id=line, material_id=mid,
                warehouse_id=warehouse_id, quantity=round(float(quantity), 4), date=str(due or ''),
                owner_id=owner, confirmed=confirmed, invalid=invalid, roots=roots,
                allocated=0, uses=[], held=0, key=key, replacement=replacement)


def _orders(mids):
    po, item = PurchaseOrder, PurchaseOrderItem
    scope = select(item.purchase_order_id).where(item.material_id.in_(mids))
    receipts = _purchase_completed_receipts_subquery(order_ids=scope, deduct_returns=True)
    drafts = _purchase_pending_draft_receipts_subquery(order_ids=scope)
    posted = _purchase_commitment_posted()
    pending = _purchase_pending_receipt_line_expr(receipts.c.received_quantity + receipts.c.terminated_quantity,
                                                 drafts.c.draft_quantity, receipts.c.returned_quantity)
    return db.session.query(
        item, po, pending, posted.c.posted, receipts.c.received_quantity, receipts.c.returned_quantity,
        receipts.c.replacement_quantity,
    ).select_from(item).join(po, po.id == item.purchase_order_id).options(joinedload(po.supplier)).outerjoin(
        receipts, receipts.c.item_id == item.id).outerjoin(drafts, drafts.c.item_id == item.id).outerjoin(
        posted, posted.c.item_id == item.id).filter(item.material_id.in_(mids)).order_by(item.id)


def _purchase_plans(materials, owners):
    mids = list(materials)
    requests = {line.id: line for line in PurchaseRequestItem.query.options(
        joinedload(PurchaseRequestItem.purchase_request)).filter(
            PurchaseRequestItem.material_id.in_(mids)).order_by(PurchaseRequestItem.id)}
    grouped = defaultdict(list)
    for line in requests.values():
        grouped[line.purchase_request_id, line.material_id].append(line)
    shares = defaultdict(lambda: defaultdict(float))
    for document, root, quantity in _work_request_shares(mids):
        shares[document][root] += quantity

    def _origin(line, mid):
        if not line:
            return None, '', None
        revision = line.project_bom_revision_id
        doc = line.purchase_request
        owner = owners.get(revision)
        if not doc or line.material_id != mid or (revision and not owner):
            return None, '专属来源待核', None
        if line.unit_id and line.unit_id != materials[mid].unit_id:
            return owner, '请购单位待核', None
        return owner, '', shares.get((doc.id, doc.request_no, mid))

    converted = defaultdict(float)
    unlinked = defaultdict(float)
    for item, order, pending, posted, received, returned, replacement in _orders(mids):
        mid = item.material_id
        request = requests.get(item.purchase_request_item_id)
        # 与申请单执行进度一致，结案仅保留已办理的原收货份额。未结订单整行视为已转。
        converted_qty = ((received or 0) + (returned or 0)) if order.status == 'closed' else item.quantity
        if request and request.material_id == mid:
            converted[request.id] += converted_qty
        elif not item.purchase_request_item_id and order.purchase_request_id:
            related = grouped[order.purchase_request_id, mid]
            unlinked[order.purchase_request_id, mid] += converted_qty
            if len(related) == 1:
                request = related[0]
        if order.status not in ('pending', 'partial') or not pending:
            continue
        owner, invalid, roots = _origin(request, mid)
        if not order.supplier:
            invalid = '供应商待核'
        elif (request and order.purchase_request_id and request.purchase_request_id != order.purchase_request_id
              or not request and (item.purchase_request_item_id or order.purchase_request_id)
              or not owner and (item.contract_id or order.contract_id)):
            invalid = '采购归属待核'
        parts = purchase_delivery_split(item, order.expected_date, pending, posted or 0, date.today())
        wh = item.confirmed_warehouse_id or (request and request.project_warehouse_id)
        # 未承诺仓库时，原申请仓仅供防重，不得自动升级为已确认入库。
        for confirmed, qty, due in (
            (True, parts['promised_quantity'], parts['confirmed_due']),
            (False, parts['unconfirmed_remaining'], order.expected_date),
        ):
            if qty > 0:
                yield _plan('采购', order.id, order.order_no, item.id, mid, wh, qty, due,
                            owner=owner, invalid=invalid, roots=roots,
                            confirmed=bool(confirmed and item.confirmed_warehouse_id),
                            replacement=min(qty, replacement or 0) if not confirmed else 0)

    for line in requests.values():
        request = line.purchase_request
        if not request or request.status not in ('pending', 'approved'):
            continue
        mid = line.material_id
        remaining = max(0, round(line.quantity - converted[line.id], 4))
        # 老采购仅带申请单头时，按申请内原行先后扣已转份额，不跨申请借用。
        used = min(remaining, unlinked[request.id, mid])
        unlinked[request.id, mid] -= used
        if remaining > used:
            owner, invalid, roots = _origin(line, mid)
            yield _plan('请购', request.id, request.request_no, line.id, mid, line.project_warehouse_id,
                        remaining - used, request.expected_date, owner=owner, invalid=invalid, roots=roots)


def _production_plans(materials, sources, dates, aliases):
    for source in sources.values():
        work = source['work']
        origin = (work.bom_snapshot or {}).get('source')
        if work.material_id not in materials or work.source_sales_order_item_id:
            continue
        if work.status == 'draft' and not origin:
            continue
        owner, invalid = None, ''
        if origin:
            parent = sources.get(work.parent_work_order_id, {}).get('work')
            if (not parent or parent.id != origin.get('parent_id') or parent.work_order_no != origin.get('parent_no')
                    or work.material_id != origin.get('material_id')
                    or work.receipt_warehouse_id != parent.issue_warehouse_id):
                invalid = '母单来源待核'
            else:
                owner = parent.id
        remaining = round(work.planned_quantity - (work.completed_quantity or 0), 4)
        if remaining > 0:
            key = f'wo:{work.id}' if work.status != 'draft' else ''
            due = dates.get(key)
            yield _plan('在制', work.id, work.work_order_no, None, work.material_id, work.receipt_warehouse_id,
                        remaining, due, key=key, owner=owner, confirmed=bool(due), invalid=invalid)
    subcontracts = SubcontractOrder.query.options(
        selectinload(SubcontractOrder.items),
        selectinload(SubcontractOrder.receive_orders).selectinload(SubcontractReceive.items),
    ).filter(SubcontractOrder.status.in_(('pending', 'processing', 'partial'))).order_by(SubcontractOrder.id)
    for order in subcontracts:
        candidates = aliases[(order.warehouse or '').strip()]
        wh = next(iter(candidates)) if len(candidates) == 1 else None
        key = f'sc:{order.id}'
        for mid, (total, received) in subcontract_receipt_balances(order).items():
            if mid not in materials or total <= received:
                continue
            lines = [line for line in order.items if line.material_id == mid]
            invalid = '' if wh else '委外仓库待核'
            if any(line.unit_id and line.unit_id != materials[mid].unit_id for line in lines):
                invalid = '委外单位待核'
            # 委外按原单产品合并收货，保留全部原行，不能将同一已收数逐行重复扣减。
            yield _plan('委外', order.id, order.order_no, ','.join(str(line.id) for line in lines),
                        mid, wh, total - received, dates.get(key), key=key,
                        confirmed=bool(dates.get(key)), invalid=invalid)


def _demand_supplies(materials, sources, owners, dates):
    supply = defaultdict(list)
    if not materials:
        return supply
    aliases = defaultdict(set)
    stores = {}
    for store in Warehouse.query.all():
        stores[store.id] = store.name
        for label in (store.name, store.code):
            if label:
                aliases[label].add(store.id)
    for plan in (*_purchase_plans(materials, owners), *_production_plans(materials, sources, dates, aliases)):
        mid = plan['material_id']
        plan.update(code=materials[mid].code, unit=materials[mid].unit.name if materials[mid].unit else '',
                    owner=sources[plan['owner_id']]['work'].work_order_no if plan['owner_id'] else '',
                    warehouse=stores.get(plan['warehouse_id'], '待核'))
        supply[mid].append(plan)
    for plans in supply.values():
        plans.sort(key=lambda p: (p['date'] or '9999', p['kind'], p['document_id'], p['line_id'] or 0))
    return supply
