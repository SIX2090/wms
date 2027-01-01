"""AI-C12 仓库净消耗、近期入库及销售承诺量的只读来源。"""
from datetime import datetime, timedelta
from db import db
from models import OutOrder, SalesOrder, SalesOrderItem, StockTransaction
from services.stock_primitives import get_committed_quantities
from sqlalchemy import case, func
from utils import STOCK_COMPARE_EPSILON, round_to_2_decimals


def _ai_warehouse_txn_filter(query, warehouse):
    """为 StockTransaction 查询附加可选仓库过滤条件（兼容 warehouse_id 与旧文本 location）。"""
    if warehouse is None:
        return query
    wh_tokens = [tok for tok in {warehouse.name, warehouse.code} if tok]
    clauses = [StockTransaction.warehouse_id == warehouse.id]
    if wh_tokens:
        clauses.append(db.and_(StockTransaction.warehouse_id.is_(None), StockTransaction.location.in_(wh_tokens)))
    return query.filter(db.or_(*clauses))


# AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
def _ai_net_consumption_by_material(days=30, offset_days=0, warehouse=None, *, as_of=None, period=None):
    """按真实业务消耗口径聚合净出库量（排除调拨出、盘亏、采购退货与入库冲回，并净扣反提交冲回）。"""
    from services.stock_consumption import REAL_CONSUMPTION_TXN_TYPES

    offset_days = max(int(offset_days or 0), 0)
    days = max(int(days or 30), 1)
    end_cutoff = (as_of or datetime.now()) - timedelta(days=offset_days)
    start_cutoff = end_cutoff - timedelta(days=days)
    if period:
        start_cutoff, end_cutoff = period
    real_out_types = set(REAL_CONSUMPTION_TXN_TYPES)
    reversal_types = {
        'revert_out',
        'revert_requisition',
        'revert_subcontract_issue',
        'revert_after_sale_out',
    }

    query = db.session.query(
        StockTransaction.material_id,
        StockTransaction.transaction_type,
        StockTransaction.quantity,
        StockTransaction.reference_type,
        StockTransaction.reference_id,
    ).filter(
        StockTransaction.created_at >= start_cutoff,
        # 当前查询包含与数据库提交同刻的流水。上期仍不含本期起点，避免重复。
        (StockTransaction.created_at < end_cutoff if offset_days or period else StockTransaction.created_at <= end_cutoff),
        StockTransaction.transaction_type.in_(list(real_out_types | reversal_types)),
    )
    query = _ai_warehouse_txn_filter(query, warehouse)
    txn_rows = query.all()
    if not txn_rows:
        return {}

    out_order_ids = {
        ref_id for _, _, _, ref_type, ref_id in txn_rows
        if ref_type == 'out_order' and ref_id is not None
    }
    purchase_return_ids = set()
    if out_order_ids:
        ret_rows = db.session.query(OutOrder.id).filter(
            OutOrder.id.in_(list(out_order_ids)),
            OutOrder.business_type == '采购退货出库',
        ).all()
        purchase_return_ids = {row[0] for row in ret_rows}

    buckets = {}
    for mid, txn_type, qty, ref_type, ref_id in txn_rows:
        if not mid:
            continue
        if ref_type == 'out_order' and ref_id in purchase_return_ids:
            continue
        amount = abs(float(qty or 0))
        if amount <= STOCK_COMPARE_EPSILON:
            continue
        has_ref = bool(ref_type) and ref_id is not None
        key = (mid, str(ref_type), ref_id) if has_ref else (mid, None, None)
        if txn_type in real_out_types:
            buckets[key] = buckets.get(key, 0.0) + amount
        elif txn_type in reversal_types and has_ref:
            buckets[key] = buckets.get(key, 0.0) - amount

    totals = {}
    for (mid, _ref_type, _ref_id), net_qty in buckets.items():
        if net_qty > STOCK_COMPARE_EPSILON:
            totals[mid] = totals.get(mid, 0.0) + net_qty
    return {mid: round_to_2_decimals(val) for mid, val in totals.items()}


def _ai_recent_inbound_material_ids(days=90, warehouse=None, *, as_of=None):
    """返回近 N 天内存在真实正向入库流水的物料 ID 集合（防止刚入库的新货当天误判呆滞）。"""
    cutoff = (as_of or datetime.now()) - timedelta(days=max(int(days or 90), 1))
    query = db.session.query(StockTransaction.material_id).filter(
        StockTransaction.created_at >= cutoff,
        StockTransaction.quantity > 0,
        StockTransaction.transaction_type.in_(('in', 'subcontract_receive', 'opening', 'opening_stock', 'material_initial')),
    )
    query = _ai_warehouse_txn_filter(query, warehouse)
    return {row[0] for row in query.distinct().all() if row[0]}


def _ai_sales_committed_qty_by_material(material_ids, warehouse=None):
    """返回 {material_id: 已确认未发完销售占用量}（选单仓时复用 get_committed_quantities，全仓时全量汇总）。"""
    if not material_ids:
        return {}
    if warehouse is not None:
        committed = get_committed_quantities(warehouse.id)
        id_set = set(material_ids)
        return {mid: qty for mid, qty in committed.items() if mid in id_set}
    remaining = SalesOrderItem.quantity - func.coalesce(SalesOrderItem.shipped_quantity, 0)
    rows = (
        db.session.query(
            SalesOrderItem.material_id,
            func.coalesce(func.sum(case((remaining > 0, remaining), else_=0)), 0),
        )
        .join(SalesOrder, SalesOrderItem.sales_order_id == SalesOrder.id)
        .filter(
            SalesOrderItem.material_id.in_(list(material_ids)),
            SalesOrder.status == 'confirmed',
            SalesOrder.shipment_status.notin_(['shipped', 'closed']),
        )
        .group_by(SalesOrderItem.material_id)
        .all()
    )
    result = {}
    for mid, total in rows:
        qty = round_to_2_decimals(float(total or 0))
        if qty > STOCK_COMPARE_EPSILON:
            result[mid] = qty
    return result


def _ai_replenishment_out_qty_by_material(days=30, warehouse=None, *, as_of=None):
    return _ai_net_consumption_by_material(days=days, offset_days=0, warehouse=warehouse, as_of=as_of)
