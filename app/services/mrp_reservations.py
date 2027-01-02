"""MRP 下推以原批次行和下游单据身份为准，保留释放记录。"""
import json
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from sqlalchemy.orm import selectinload
from models import MrpRun
from services.mrp_engine import compute_mrp_run_status


def _mark_work_assignments(demands, wo_by_id, demand_wo_ids):
    # 子单承接属于已安排的生产任务，不等于已到货。按母工单行单独限制再次下推。
    assigned = {}
    for child in wo_by_id.values():
        origin = (child.bom_snapshot or {}).get('source')
        if not origin or child.parent_work_order_id not in demand_wo_ids:
            continue
        parent = wo_by_id[child.parent_work_order_id]
        if (origin['parent_id'] != parent.id or origin['parent_no'] != parent.work_order_no
                or origin['material_id'] != child.material_id or child.receipt_warehouse_id != parent.issue_warehouse_id):
            raise ValueError('子工单承接来源与母单不符，请先核对')
        key = parent.id, child.material_id
        assigned[key] = assigned.get(key, 0) + max(0, child.planned_quantity - child.completed_quantity)
    for demand in demands:
        if demand['source_type'] == 'work_order':
            demand['assigned_qty'] = assigned.get((demand['source_id'], demand['material_id']), 0)
            order = wo_by_id[demand['source_id']]
            snapshot = order.bom_snapshot
            if snapshot:
                root = snapshot.get('root') or [order.id, order.work_order_no]
                demand['work_root'] = [*root, order.issue_warehouse_id]


def _dated_supplies(material_ids, target_wh, req, source_meta, all_open_wos, demand_wo_ids, reserved_wo_ids):
    from models import SubcontractOrder
    from services.purchase_followup import purchase_followup_supply
    from services.sqlite_tx_guard import warehouse_matches_target
    from services.subcontract_receipts import subcontract_receipt_balances

    # 仅本次明确确认的在制、委外到货日参加按期分配。预计完工日不等同于到仓承诺。
    purchase_plans = []
    pending_plans = {}
    production_plans = {}

    def record_supply(key, kind, number, mid, quantity, target_work_id=None):
        confirmed = req.supply_dates.get(key)
        plan = dict(material_id=mid, item_id=-(len(production_plans) + 1),
                    order_no=number, supply_kind=kind, quantity=quantity, receipt_date=confirmed)
        if target_work_id:
            plan['target_work_id'] = target_work_id
        production_plans.setdefault(mid, []).append(plan)
        if confirmed:
            purchase_plans.append(plan)

    if req.include_in_transit:
        source_meta['supply_dates'] = {key: value.isoformat() for key, value in req.supply_dates.items()}
        purchase_plans, pending_plans = purchase_followup_supply(material_ids, target_wh)
        for wo in all_open_wos:
            linked = (wo.bom_snapshot or {}).get('source')
            if wo.id in reserved_wo_ids or wo.status not in ('released', 'in_progress'):
                continue
            if wo.id in demand_wo_ids and not (linked and wo.parent_work_order_id in demand_wo_ids):
                continue
            if linked and wo.parent_work_order_id not in demand_wo_ids:
                continue
            if target_wh is not None and wo.receipt_warehouse_id != target_wh.id:
                continue
            rem_fg = max(0.0, float(wo.planned_quantity or 0) - float(wo.completed_quantity or 0))
            if rem_fg > 1e-6:
                record_supply(f'wo:{wo.id}', '在制', wo.work_order_no, wo.material_id, rem_fg,
                              wo.parent_work_order_id if linked else None)
        open_scs = (
            SubcontractOrder.query.options(
                selectinload(SubcontractOrder.items),
                selectinload(SubcontractOrder.receive_orders),
            )
            .filter(SubcontractOrder.status.in_(['pending', 'processing']))
            .all()
        )
        for sc in open_scs:
            if not warehouse_matches_target(sc.warehouse, target_wh):
                continue
            for mid, (planned, received) in subcontract_receipt_balances(sc).items():
                rem_sc = max(0.0, float(planned - received))
                if rem_sc > 1e-6:
                    record_supply(f'sc:{sc.id}', '委外', sc.order_no, int(mid), rem_sc)
    return purchase_plans, pending_plans, production_plans


def _resize_push(kind, doc_id, number, quantities=None):
    """调用方已取得下游写锁。仅变更同时命中类型、主键、单号的下推，拒绝猜测旧来源。"""
    candidates = (MrpRun.query.filter(MrpRun.source_ids_json.contains(
        json.dumps(number, ensure_ascii=False), autoescape=True))
        .options(selectinload(MrpRun.items)).with_for_update().populate_existing())
    for run in candidates:
        meta = json.loads(run.source_ids_json)
        if not isinstance(meta, dict):
            continue
        history = meta.get('push_history') or {}
        changed = False
        seen = set()
        for row in run.items:
            records = history.get(str(row.id), [])
            matched = [r for r in records if (r.get('doc_type'), r.get('doc_id'), r.get('doc_no'))
                       == (kind, doc_id, number)]
            if not matched:
                continue
            if len(matched) != 1 or row.material_id in seen:
                raise ValueError(f'算料批次 {run.run_no} 的下推明细不唯一，请核对原单')
            seen.add(row.material_id)
            entry = matched[0]
            before = Decimal(str(entry['qty']))
            after = (quantities or {}).get(row.material_id, Decimal('0'))
            if after == before:
                continue
            new_total = Decimal(str(row.pushed_qty)) - before + after
            if new_total < 0 or new_total > Decimal(str(row.suggested_qty)):
                raise ValueError(f'数量与算料批次 {run.run_no} 剩余可下推量不符，请重新核对')
            changed = True
            meta.setdefault('push_changes', []).append(dict(entry, item_id=row.id,
                new_qty=float(after), changed_at=datetime.now().isoformat(timespec='seconds')))
            if after:
                entry['qty'] = float(after)
            else:
                records.remove(entry)
            row.pushed_qty = float(new_total)
            latest = records[-1] if records else {}
            row.pushed_doc_id = latest.get('doc_id')
            row.pushed_doc_no = latest.get('doc_no')
            row.pushed_doc_type = latest.get('doc_type')
        if changed:
            run.source_ids_json = json.dumps(meta, ensure_ascii=False)
            run.status = compute_mrp_run_status([dict(suggested_qty=i.suggested_qty,
                                                      pushed_qty=i.pushed_qty) for i in run.items])


def _sync_lines(kind, order, number):
    from db import db
    db.session.flush()
    db.session.expire(order, ['items'])
    quantities = defaultdict(Decimal)
    for item in order.items:
        quantities[item.material_id] += Decimal(str(item.quantity))
    _resize_push(kind, order.id, number, quantities)


def _open_work_requests(request_ids, material_ids, arrivals):
    """以对应申请、采购来源行核对未结量，排除实收及本次已按期抵扣的部分。"""
    from db import db
    from models import PurchaseOrder, PurchaseOrderItem, PurchaseRequest, PurchaseRequestItem
    from services.purchase_execution import (
        _purchase_completed_receipts_subquery, _purchase_pending_draft_receipts_subquery,
        _purchase_pending_receipt_line_expr,
    )
    from sqlalchemy import select

    req, line = PurchaseRequest, PurchaseRequestItem
    order, item = PurchaseOrder, PurchaseOrderItem
    orders = select(item.purchase_order_id).join(line, line.id == item.purchase_request_item_id).where(
        line.purchase_request_id.in_(request_ids))
    receipts = _purchase_completed_receipts_subquery(order_ids=orders, deduct_returns=True)
    drafts = _purchase_pending_draft_receipts_subquery(order_ids=orders)
    pending = _purchase_pending_receipt_line_expr(receipts.c.received_quantity + receipts.c.terminated_quantity,
                                                 drafts.c.draft_quantity, receipts.c.returned_quantity)
    rows = db.session.query(req.id, req.request_no, req.status, line, order.status, item,
                            receipts.c.received_quantity, pending).select_from(req).join(
        line, line.purchase_request_id == req.id).outerjoin(
        item, item.purchase_request_item_id == line.id).outerjoin(
        order, order.id == item.purchase_order_id).outerjoin(
        receipts, receipts.c.item_id == item.id).outerjoin(drafts, drafts.c.item_id == item.id).filter(
        req.id.in_(request_ids), req.status.in_(('pending', 'approved', 'completed')),
        line.material_id.in_(material_ids))
    unplaced = {}
    on_order = defaultdict(float)
    for rid, number, status, requested, state, ordered, received, outstanding in rows:
        key = rid, number, requested.material_id
        unplaced.setdefault(key, requested.quantity if status != 'completed' else 0)
        if not ordered or ordered.material_id != requested.material_id:
            continue
        unplaced[key] -= (received or 0) if state == 'closed' else ordered.quantity
        if state in ('pending', 'partial'):
            on_order[key, ordered.confirmed_warehouse_id] += max(0, outstanding - arrivals[ordered.id])
    return unplaced, on_order


def _work_request_shares(mids, *, exclude_run_id=None):
    """还原请购来源份额，供普通下推和跨工单只读试算共同防重。"""
    from db import db
    from models import MrpRunItem
    from services.mrp_engine import extract_mrp_item_push_history

    history = db.session.query(MrpRunItem, MrpRun.source_ids_json).join(MrpRun).filter(
        MrpRunItem.material_id.in_(mids), MrpRunItem.pushed_qty > 0,
        MrpRunItem.mrp_run_id != (exclude_run_id or 0), MrpRunItem.source_breakdown_json.contains('"work_root"'))
    # 同料混合批次按来源顺序分摊已下推量，每张下游单据只占一次。
    pushes = []
    for prior, meta in history:
        sources = json.loads(prior.source_breakdown_json)
        available = [max(0, src['net_qty'] - src.get('assigned_shortage', 0) - src.get('request_held', 0))
                     for src in sources]
        for entry in extract_mrp_item_push_history(meta, prior.id):
            remaining = entry['qty']
            for index, src in enumerate(sources):
                share = min(remaining, available[index])
                available[index] -= share
                remaining -= share
                root = tuple(src.get('work_root', ()))
                if share > 0 and root and entry['doc_type'] == 'purchase_request':
                    pushes.append(((entry['doc_id'], entry['doc_no'], prior.material_id), root, share))
                if remaining <= 1e-6:
                    break
    return pushes


def _reserve_work_requests(items, *, exclude_run_id=None):
    """按工单树、发料仓和物料限制重复请购。只影响建议下推数，不冲销现场缺料。"""
    from db import db
    from models import WorkOrder

    roots = {tuple(s['work_root']) for row in items for s in row['source_breakdown'] if s.get('work_root')}
    if not roots:
        return
    if exclude_run_id:
        # 不同批次可指向同一任务。SQLite 已取得写锁，其他数据库按母单串行复核。
        db.session.query(WorkOrder.id).filter(WorkOrder.id.in_({k[0] for k in roots})).order_by(
            WorkOrder.id).with_for_update().all()
    mids = {row['material_id'] for row in items}
    pushes = [part for part in _work_request_shares(mids, exclude_run_id=exclude_run_id) if part[1] in roots]
    if not pushes:
        return
    arrivals = defaultdict(float)
    for row in items:
        for src in row['source_breakdown']:
            for arrival in src.get('arrivals', ()):
                arrivals[arrival['item_id']] += arrival['quantity']
    unplaced, on_order = _open_work_requests({doc[0] for doc, _, _ in pushes}, mids, arrivals)
    held = defaultdict(float)
    for doc, root, qty in pushes:
        for wh in (root[2], None):
            used = min(qty, on_order[doc, wh])
            on_order[doc, wh] -= used
            qty -= used
            held[doc[2], root] += used
        used = min(qty, max(0, unplaced.get(doc, 0)))
        unplaced[doc] = unplaced.get(doc, 0) - used
        held[doc[2], root] += used

    for row in items:
        covered = 0
        assigned = 0
        for src in row['source_breakdown']:
            assigned += src.get('assigned_shortage', 0)
            if not src.get('work_root'):
                continue
            key = row['material_id'], tuple(src['work_root'])
            used = min(held[key], max(0, src['net_qty'] - src.get('assigned_shortage', 0)))
            held[key] -= used
            covered += used
            src['request_held'] = round(used, 4)
        if covered > 1e-6:
            row['suggested_qty'] = round(max(0, row['net_requirement'] - assigned - covered), 4)
            note = f'本工单已有未结请购或采购 {covered:g}，不重复请购，仍须跟进到仓'
            row['source_breakdown'][0].setdefault('production_supply', []).append(note)
            row['remark'] = '；'.join(filter(None, (row.get('remark'), note)))
