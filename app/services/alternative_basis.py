"""工单发布和供需计算共用的用料行、原发料及退料换算。"""
from decimal import Decimal, ROUND_HALF_UP

from db import db
from models import (WorkAlternative, WorkOrder, ProductionRequisition as Req,
                    ProductionRequisitionItem as Line, InOrder, InOrderItem)


def _rules(wo):
    return WorkAlternative.query.filter_by(work_id=wo.id, work_no=wo.work_order_no, enabled=True)


def _freeze(wid, revision=None):
    wo = db.session.get(WorkOrder, wid) if wid else None
    if not wo:
        return
    db.session.flush()
    if not revision:
        for old in _rules(wo).filter(WorkAlternative.line_id.isnot(None), WorkAlternative.revision_id.is_(None)):
            old.enabled = False
    for rule in _rules(wo).filter_by(line_id=None):
        matches = [r for r in (revision.items if revision else wo.materials) if r.material_id == rule.original_id]
        if len(matches) == 1 and matches[0].unit_id == rule.original_unit:
            db.session.add(WorkAlternative(work_id=wo.id, work_no=wo.work_order_no, line_id=matches[0].id,
                           revision_id=revision.id if revision else None, operator_id=rule.operator_id,
                           original_id=rule.original_id, actual_id=rule.actual_id, ratio=rule.ratio,
                           original_unit=rule.original_unit, actual_unit=rule.actual_unit,
                           begin=rule.begin, end=rule.end))


def _equiv(qty, sub):
    return float((Decimal(str(qty)) / Decimal(sub['ratio'])).quantize(Decimal('.01'), rounding=ROUND_HALF_UP))


def _logical(item):
    sub = getattr(item, 'substitution', None)
    return (sub['original'], _equiv(item.quantity, sub)) if sub else (item.material_id, item.quantity)


def _returned(source, physical):
    sub = next((r.substitution for r in source.items if r.substitution), None)
    return {sub['original']: _equiv(physical.get(sub['actual'], 0), sub)} if sub else physical


def _shift(totals, sub, qty, sign=1):
    for mid, value in ((sub['actual'], -qty), (sub['original'], _equiv(qty, sub))):
        totals[mid] = round(totals.get(mid, 0) + sign * value, 6)
        if not totals[mid]:
            del totals[mid]


def _adjust(wids, *, issued=None, returned=None, pending=None, excluding=None, changing_return=None, net=None):
    # 每张替代领料单只允许一条明细。分次退回先汇总实际量，再按原比例折算。
    if not wids:
        return
    lines = db.session.query(Req.id, Req.work_order_id, Req.status, Line.substitution, Line.quantity).join(
        Line, Line.requisition_id == Req.id).filter(Req.work_order_id.in_(wids), Req.id != (excluding or 0),
        Req.status.in_(('completed', 'pending')), Line.substitution.isnot(None)).all()
    live = {}
    for rid, wid, status, sub, qty in lines:
        if not sub:
            continue
        if status == 'completed':
            live[rid] = (wid, sub)
        dest = pending if status == 'pending' else net[wid] if net is not None else issued
        if dest is not None:
            _shift(dest, sub, qty)
    if live and (returned is not None or net is not None):
        src = InOrder.source_project_requisition_id
        for rid, mid, qty in db.session.query(src, InOrderItem.material_id, db.func.sum(InOrderItem.quantity)).join(
                InOrderItem, InOrder.id == InOrderItem.in_order_id).filter(src.in_(live),
                InOrder.status == 'completed', InOrder.id != (changing_return or 0)).group_by(src, InOrderItem.material_id):
            wid, sub = live[rid]
            if mid == sub['actual']:
                _shift(net[wid] if net is not None else returned, sub, qty, -1 if net is not None else 1)
