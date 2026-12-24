# -*- coding: utf-8 -*-
# 入出库明细按业务类型分项汇总与采购退货来源采购单状态同步辅助服务。
from __future__ import annotations

DEFAULT_RETURN_BUSINESS_TYPES = frozenset({'销售退货入库', '采购退货出库'})


def summarize_detail_by_business_type(grouped_rows, return_types=DEFAULT_RETURN_BUSINESS_TYPES):
    """按业务类型汇总入/出库明细，显式区分退货类单据并计算净额。

    Args:
        grouped_rows: 可迭代元组 (business_type, unit_name, row_count, qty, amount)。
        return_types: 视为退货冲减方向的业务类型集合。

    Returns:
        dict: {
            'by_business_type': [...],
            'has_returns': bool,
            'net_amount': float,
            'net_unit_totals': [{'unit': ..., 'quantity': ...}, ...],
            'net_quantity': float | None,
        }
    """
    return_set = frozenset(return_types or ())
    buckets = {}
    net_by_unit = {}
    net_amount = 0.0
    has_returns = False

    for raw_bt, raw_unit, raw_cnt, raw_qty, raw_amt in grouped_rows or ():
        bt = (raw_bt or '').strip() or '未分类业务'
        unit = (raw_unit or '').strip() or '未设单位'
        cnt = int(raw_cnt or 0)
        qty = float(raw_qty or 0.0)
        amt = float(raw_amt or 0.0)
        is_ret = bt in return_set
        if is_ret and (cnt > 0 or abs(qty) > 1e-9):
            has_returns = True

        bucket = buckets.setdefault(bt, {
            'business_type': bt,
            'count': 0,
            'unit_map': {},
            'amount': 0.0,
            'is_return': is_ret,
        })
        bucket['count'] += cnt
        bucket['unit_map'][unit] = bucket['unit_map'].get(unit, 0.0) + qty
        bucket['amount'] += amt

        sign = -1.0 if is_ret else 1.0
        net_by_unit[unit] = net_by_unit.get(unit, 0.0) + sign * qty
        net_amount += sign * amt

    by_business_type = []
    for bt in sorted(buckets):
        b = buckets[bt]
        unit_totals = [
            {'unit': u, 'quantity': round(q, 4)}
            for u, q in sorted(b['unit_map'].items())
        ]
        by_business_type.append({
            'business_type': b['business_type'],
            'count': b['count'],
            'quantity': unit_totals[0]['quantity'] if len(unit_totals) == 1 else (None if unit_totals else 0),
            'unit_totals': unit_totals,
            'amount': round(b['amount'], 2),
            'is_return': b['is_return'],
        })

    net_unit_totals = [
        {'unit': u, 'quantity': round(q, 4)}
        for u, q in sorted(net_by_unit.items())
    ]
    net_quantity = (
        net_unit_totals[0]['quantity']
        if len(net_unit_totals) == 1
        else (None if net_unit_totals else 0)
    )
    return {
        'by_business_type': by_business_type,
        'has_returns': has_returns,
        'net_amount': round(net_amount, 2),
        'net_unit_totals': net_unit_totals,
        'net_quantity': net_quantity,
    }


def sync_purchase_orders_for_return_out_order(out_order):
    """采购退货出库单完成或反提交后，同步刷新关联来源采购订单状态。"""
    if not out_order or getattr(out_order, 'business_type', None) != '采购退货出库':
        return []
    from db import db
    from models import InOrder, InOrderItem, PurchaseOrder, PurchaseOrderItem
    from services.purchase_fulfillment import update_purchase_order_status

    db.session.flush()
    in_item_ids = {
        item.source_in_order_item_id
        for item in (out_order.items or [])
        if getattr(item, 'source_in_order_item_id', None)
    }
    po_ids = set()
    if in_item_ids:
        rows = (
            db.session.query(
                PurchaseOrderItem.purchase_order_id,
                InOrder.source_purchase_order_id,
            )
            .select_from(InOrderItem)
            .join(InOrder, InOrderItem.in_order_id == InOrder.id)
            .outerjoin(
                PurchaseOrderItem,
                InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id,
            )
            .filter(InOrderItem.id.in_(in_item_ids))
            .all()
        )
        for item_po_id, header_po_id in rows:
            if item_po_id:
                po_ids.add(item_po_id)
            elif header_po_id:
                po_ids.add(header_po_id)
    if getattr(out_order, 'source_in_order_id', None):
        src_in = db.session.get(InOrder, out_order.source_in_order_id)
        if src_in and src_in.source_purchase_order_id:
            po_ids.add(src_in.source_purchase_order_id)

    refreshed = []
    for po_id in sorted(po_ids):
        po = db.session.get(PurchaseOrder, po_id)
        if po is not None:
            update_purchase_order_status(po)
            refreshed.append(po.id)
    return refreshed


def _detail_unit_summary(base, item):
    """入/出库明细报表共用的按单位分组计数、数量与金额 SQL 聚合。"""
    from sqlalchemy import func
    from models import Unit
    from services.report_filters import _safe_float

    groups = (
        base.with_entities(
            Unit.name,
            func.count(item.id),
            func.sum(item.quantity),
            func.sum(item.amount),
        )
        .group_by(Unit.id, Unit.name)
        .order_by(Unit.name, Unit.id)
        .all()
    )
    totals = [{'unit': unit or '未设单位', 'quantity': _safe_float(qty)} for unit, _, qty, _ in groups]
    return {
        'count': sum(count for _, count, _, _ in groups),
        'quantity': totals[0]['quantity'] if len(totals) == 1 else (None if totals else 0),
        'unit_totals': totals,
        'amount': sum(_safe_float(amount) for _, _, _, amount in groups),
    }
