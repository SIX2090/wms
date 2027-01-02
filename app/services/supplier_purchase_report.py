"""按供应商汇总采购执行的 SQL 分页、排序和全集统计。"""
from datetime import date

from sqlalchemy import case, func

from db import db
from models import Material, PurchaseOrder, PurchaseOrderItem, Supplier, Unit
from services.purchase_execution import _purchase_completed_receipts_subquery, _purchase_order_item_query
from services.purchase_fulfillment import _purchase_commitment_posted, _purchase_expected_date_sql
from services.report_columns import _supplier_purchase_summary_columns
from services.report_filters import _paginate_rows, _safe_float, _sort_rows
from services.report_quantity_units import _apply_mixed_unit_summary
from utils import STOCK_COMPARE_EPSILON, round_to_2_decimals


def _sql_paged_supplier_purchase_report(filters):
    """供应商采购汇总 SQL 分页 builder（BUG-2026-09-07-013）。"""
    columns = _supplier_purchase_summary_columns()
    # AGENTS.md 报表仓库必填，无仓库不返回数据（采购 4 表显式 all_warehouses=True 除外）
    if not filters.get('all_warehouses') and not filters.get('warehouse_id') and not filters.get('warehouse'):
        return columns, [], {'count': 0, 'quantity': 0, 'amount': 0}, 0

    receipts = _purchase_completed_receipts_subquery(filters, deduct_returns=True)
    base = _purchase_order_item_query(filters).outerjoin(receipts, receipts.c.item_id == PurchaseOrderItem.id)
    promises = _purchase_commitment_posted()
    base = base.outerjoin(promises, promises.c.item_id == PurchaseOrderItem.id)
    remaining = (PurchaseOrderItem.quantity - func.coalesce(receipts.c.received_quantity, 0)
                 - func.coalesce(receipts.c.terminated_quantity, 0))
    report_wh = None if filters.get('all_warehouses') else filters.get('warehouse_id')
    # warehouse 分支 outerjoin 入库单会展开同一采购行：先按所需列 DISTINCT
    # 再聚合，避免 sum 被入库行数放大
    sub = base.with_entities(
        PurchaseOrderItem.id.label('item_id'),
        PurchaseOrderItem.quantity.label('quantity'),
        func.coalesce(receipts.c.received_quantity, 0).label('received_quantity'),
        func.coalesce(receipts.c.returned_quantity, 0).label('returned_quantity'),
        func.coalesce(receipts.c.terminated_quantity, 0).label('terminated_quantity'),
        PurchaseOrderItem.price.label('price'),
        PurchaseOrderItem.amount.label('amount'),
        PurchaseOrder.id.label('order_id'),
        PurchaseOrder.date.label('order_date'),
        _purchase_expected_date_sql(remaining, promises.c.posted, report_wh).label('expected_date'),
        PurchaseOrder.status.label('order_status'),
        Supplier.name.label('supplier_name'),
        Material.code.label('material_code'),
        func.coalesce(func.nullif(Unit.name, ''), '未设单位').label('unit_name'),
    ).distinct().subquery()

    # 剩余量口径与 _purchase_execution_row 一致：单行剩余量下限为 0，已关闭单清零
    remaining_unclamped = sub.c.quantity - sub.c.received_quantity - sub.c.terminated_quantity
    remaining_expr = case(
        (db.and_(
            sub.c.order_status != 'closed',
            remaining_unclamped > STOCK_COMPARE_EPSILON,
        ), remaining_unclamped),
        else_=0,
    )
    # 金额口径：明细金额为 0/NULL 时回退「数量 × 单价」（与 _purchase_execution_row 一致）
    amount_expr = func.coalesce(
        func.nullif(sub.c.amount, 0),
        sub.c.quantity * sub.c.price,
    )
    today_value = date.today()
    overdue_expr = case(
        (db.and_(
            sub.c.expected_date.isnot(None),
            remaining_expr > STOCK_COMPARE_EPSILON,
            sub.c.order_status.notin_(('completed', 'closed')),
            sub.c.expected_date < today_value,
        ), 1),
        else_=0,
    )
    supplier_name_expr = func.coalesce(
        func.nullif(sub.c.supplier_name, ''), '未指定供应商')

    # 汇总：SQL 全量聚合（R2 汇总 = 明细全集），不受分桶/分页/排序影响；并识别跨单位
    totals = db.session.query(
        func.count(func.distinct(supplier_name_expr)),
        func.coalesce(func.sum(sub.c.quantity), 0),
        func.coalesce(func.sum(amount_expr), 0),
    ).select_from(sub).first()
    unit_rows = db.session.query(
        sub.c.unit_name,
        func.coalesce(func.sum(sub.c.quantity), 0),
    ).select_from(sub).group_by(sub.c.unit_name).all()
    unit_totals = {u or '未设单位': _safe_float(q) for u, q in unit_rows}
    summary = _apply_mixed_unit_summary({
        'count': int(totals[0] or 0),
        'quantity': _safe_float(totals[1]),
        'amount': _safe_float(totals[2]),
    }, unit_totals)

    aggregated = db.session.query(
        supplier_name_expr.label('supplier'),
        func.count(func.distinct(sub.c.order_id)).label('order_count'),
        # 物料数按非空物料编码去重（与内存路径 `if row['material_code']` 一致）
        func.count(func.distinct(func.nullif(sub.c.material_code, ''))).label('material_count'),
        func.count(func.distinct(sub.c.unit_name)).label('unit_count'),
        func.coalesce(func.sum(sub.c.quantity), 0).label('order_quantity'),
        func.coalesce(func.sum(sub.c.received_quantity), 0).label('received_quantity'),
        func.coalesce(func.sum(sub.c.returned_quantity), 0).label('returned_quantity'),
        func.coalesce(func.sum(remaining_expr), 0).label('remaining_quantity'),
        func.coalesce(func.sum(amount_expr), 0).label('amount'),
        func.coalesce(func.sum(sub.c.received_quantity * sub.c.price), 0).label('received_amount'),
        func.coalesce(func.sum(remaining_expr * sub.c.price), 0).label('remaining_amount'),
        func.coalesce(func.sum(overdue_expr), 0).label('overdue_count'),
        func.max(sub.c.order_date).label('last_purchase_date'),
    ).select_from(sub).group_by(supplier_name_expr).all()

    # 供应商编码：仅查命中供应商，避免全表 Supplier.query.all()
    matched_names = [agg.supplier for agg in aggregated if agg.supplier and agg.supplier != '未指定供应商']
    code_by_name = (
        {supplier.name: (supplier.code or '')
         for supplier in Supplier.query.filter(Supplier.name.in_(matched_names)).all()}
        if matched_names else {}
    )
    all_rows = []
    for agg in aggregated:
        order_quantity = _safe_float(agg.order_quantity)
        amount = _safe_float(agg.amount)
        last_date = agg.last_purchase_date
        mixed_units = int(agg.unit_count or 0) > 1
        all_rows.append({
            'supplier_code': code_by_name.get(agg.supplier, ''),
            'supplier': agg.supplier,
            'order_count': int(agg.order_count or 0),
            'material_count': int(agg.material_count or 0),
            'order_quantity': order_quantity,
            'received_quantity': _safe_float(agg.received_quantity),
            'returned_quantity': _safe_float(agg.returned_quantity),
            'remaining_quantity': round_to_2_decimals(_safe_float(agg.remaining_quantity)),
            'amount': amount,
            'received_amount': round_to_2_decimals(_safe_float(agg.received_amount)),
            'remaining_amount': round_to_2_decimals(_safe_float(agg.remaining_amount)),
            'avg_price': None if mixed_units else (round_to_2_decimals(amount / order_quantity) if order_quantity else 0),
            'overdue_count': int(agg.overdue_count or 0),
            'last_purchase_date': last_date.isoformat() if last_date else '',
        })

    total = len(all_rows)
    sort_field = (filters.get('sort_field') or '').strip()
    if sort_field:
        all_rows = _sort_rows(all_rows, sort_field, filters.get('sort_order'))
    else:
        all_rows.sort(key=lambda row: (row['last_purchase_date'], row['supplier']),
                      reverse=True)

    if filters.get('export') == 'excel':
        return columns, all_rows, summary, total
    page = max(int(filters.get('page') or 1), 1)
    page_size = max(int(filters.get('page_size') or 20), 1)
    return columns, _paginate_rows(all_rows, page, page_size), summary, total
