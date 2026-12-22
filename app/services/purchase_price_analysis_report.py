"""按物料分析采购价格的 SQL 分页、排序和全集统计。"""

from sqlalchemy import case, func, tuple_ as sa_tuple

from db import db
from models import Material, PurchaseOrder, PurchaseOrderItem, Supplier, Unit
from services.ledger_references import _report_detail_url
from services.purchase_execution import _purchase_order_item_query
from services.report_columns import _purchase_price_analysis_columns
from services.report_filters import _paginate_rows, _safe_float, _sort_rows
from services.report_quantity_units import _apply_mixed_unit_summary
from utils import round_to_2_decimals


def _sql_paged_purchase_price_analysis_report(filters):
    """采购价格分析 SQL 分页 builder（BUG-2026-09-07-016）。

    返回 (columns, rows, summary, total)。
    """
    columns = _purchase_price_analysis_columns()
    # AGENTS.md 报表仓库必填，无仓库不返回数据（采购 4 表显式 all_warehouses=True 除外）
    if not filters.get('all_warehouses') and not filters.get('warehouse_id') and not filters.get('warehouse'):
        return columns, [], {'count': 0, 'quantity': 0, 'amount': 0}, 0

    base = _purchase_order_item_query(filters)
    # warehouse 分支 outerjoin 入库单会展开同一采购行：先按所需列 DISTINCT
    # 再聚合，避免 sum 被入库行数放大（与 013/014 同款防护）
    sub = base.with_entities(
        PurchaseOrderItem.id.label('item_id'),
        PurchaseOrder.id.label('order_id'),
        PurchaseOrder.status.label('order_status'),
        func.coalesce(PurchaseOrder.order_no, '').label('order_no'),
        PurchaseOrder.date.label('order_date'),
        func.coalesce(Supplier.name, '').label('supplier_name'),
        func.coalesce(Material.code, '').label('material_code'),
        func.coalesce(Material.name, '').label('material_name'),
        func.coalesce(Material.spec, '').label('material_spec'),
        func.coalesce(Unit.name, '').label('unit_name'),
        # price 列可空（默认 0）：统计价格极值/均价时排除 <= 0 的赠品或未定价行
        func.coalesce(PurchaseOrderItem.price, 0).label('price'),
        PurchaseOrderItem.quantity.label('quantity'),
        func.coalesce(PurchaseOrderItem.amount, 0).label('amount'),
    ).distinct().subquery()

    group_key = (sub.c.material_code, sub.c.material_name, sub.c.material_spec,
                 sub.c.supplier_name)
    # 金额口径：明细金额为 0/NULL 时回退「数量 × 单价」（与 _purchase_execution_row 一致）
    amount_expr = func.coalesce(
        func.nullif(sub.c.amount, 0),
        sub.c.quantity * sub.c.price,
    )
    positive_price_expr = case((sub.c.price > 0, sub.c.price), else_=None)
    priced_qty_expr = case((sub.c.price > 0, sub.c.quantity), else_=0)
    priced_amt_expr = case((sub.c.price > 0, amount_expr), else_=0)

    # 汇总：SQL 全量聚合（R2 汇总 = 明细全集），不受分桶/分页/排序影响；并识别跨单位
    totals = db.session.query(
        func.coalesce(func.sum(sub.c.quantity), 0),
        func.coalesce(func.sum(amount_expr), 0),
    ).select_from(sub).first()
    group_count = db.session.query(func.count()).select_from(
        db.session.query(*group_key).select_from(sub).distinct().subquery()
    ).scalar()
    unit_expr = func.coalesce(func.nullif(sub.c.unit_name, ''), '未设单位')
    unit_rows = db.session.query(
        unit_expr,
        func.coalesce(func.sum(sub.c.quantity), 0),
    ).select_from(sub).group_by(unit_expr).all()
    unit_totals = {u or '未设单位': _safe_float(q) for u, q in unit_rows}
    summary = _apply_mixed_unit_summary({
        'count': int(group_count or 0),
        'quantity': _safe_float(totals[0]),
        'amount': _safe_float(totals[1]),
    }, unit_totals)

    aggregated = db.session.query(
        sub.c.material_code,
        sub.c.material_name,
        sub.c.material_spec,
        sub.c.supplier_name,
        func.min(sub.c.unit_name).label('unit_name'),
        func.count(func.distinct(sub.c.order_id)).label('purchase_times'),
        func.coalesce(func.sum(sub.c.quantity), 0).label('quantity'),
        func.coalesce(func.sum(amount_expr), 0).label('amount'),
        func.coalesce(func.sum(priced_qty_expr), 0).label('priced_quantity'),
        func.coalesce(func.sum(priced_amt_expr), 0).label('priced_amount'),
        func.min(positive_price_expr).label('min_price'),
        func.max(positive_price_expr).label('max_price'),
        func.max(sub.c.order_date).label('last_purchase_date'),
    ).select_from(sub).group_by(*group_key).all()

    # ---- last_price/last_order_no/last_order_url：分组内「最新一行」（同日按最大单号/最大明细ID）----
    last_date_by_group = {}
    for agg in aggregated:
        if agg.last_purchase_date is not None:
            last_date_by_group[(agg.material_code, agg.material_name,
                                agg.material_spec, agg.supplier_name)] = \
                agg.last_purchase_date
    # ①分组最大日期 → 该日期内最大单号（与 material_purchase_summary 口径一致）
    order_no_by_group = {}
    if last_date_by_group:
        keys = [(code, name, spec, supplier, day)
                for (code, name, spec, supplier), day in last_date_by_group.items()]
        for code, name, spec, supplier, order_no in db.session.query(
                sub.c.material_code, sub.c.material_name, sub.c.material_spec,
                sub.c.supplier_name, func.max(sub.c.order_no),
        ).select_from(sub).filter(
            sa_tuple(sub.c.material_code, sub.c.material_name, sub.c.material_spec,
                     sub.c.supplier_name, sub.c.order_date).in_(keys)
        ).group_by(*group_key).all():
            order_no_by_group[(code, name, spec, supplier)] = order_no
    # ②(分组, 最大日期, 最大单号) → 该单号内最大明细ID
    item_id_by_group = {}
    if order_no_by_group:
        keys = [(code, name, spec, supplier,
                 last_date_by_group[(code, name, spec, supplier)], order_no)
                for (code, name, spec, supplier), order_no in order_no_by_group.items()]
        for code, name, spec, supplier, item_id in db.session.query(
                sub.c.material_code, sub.c.material_name, sub.c.material_spec,
                sub.c.supplier_name, func.max(sub.c.item_id),
        ).select_from(sub).filter(
            sa_tuple(sub.c.material_code, sub.c.material_name, sub.c.material_spec,
                     sub.c.supplier_name, sub.c.order_date, sub.c.order_no).in_(keys)
        ).group_by(*group_key).all():
            item_id_by_group[(code, name, spec, supplier)] = item_id
    # ③按明细ID取 (单号/价格/单据ID)，明细ID 在 DISTINCT 子查询内唯一
    winner = {}
    item_ids = [i for i in item_id_by_group.values() if i is not None]
    if item_ids:
        for item_id, order_id, order_no, price in db.session.query(
                sub.c.item_id, sub.c.order_id, sub.c.order_no, sub.c.price,
        ).select_from(sub).filter(sub.c.item_id.in_(item_ids)).all():
            winner[item_id] = (order_id, order_no, price or 0)

    all_rows = []
    for agg in aggregated:
        key = (agg.material_code, agg.material_name, agg.material_spec, agg.supplier_name)
        min_price = _safe_float(agg.min_price)
        max_price = _safe_float(agg.max_price)
        order_quantity = _safe_float(agg.quantity)
        amount = _safe_float(agg.amount)
        priced_quantity = _safe_float(agg.priced_quantity)
        priced_amount = _safe_float(agg.priced_amount)
        last_date = agg.last_purchase_date
        win_order_id, win_order_no, win_price = winner.get(item_id_by_group.get(key), (None, '', 0.0))
        all_rows.append({
            'material_code': agg.material_code,
            'material_name': agg.material_name,
            'spec': agg.material_spec,
            'unit': agg.unit_name or '',
            'supplier': agg.supplier_name or '未指定供应商',
            'purchase_times': int(agg.purchase_times or 0),
            'quantity': order_quantity,
            'amount': amount,
            'avg_price': round_to_2_decimals(priced_amount / priced_quantity) if priced_quantity else 0,
            'min_price': min_price,
            'max_price': max_price,
            'price_range': round_to_2_decimals(max_price - min_price),
            'last_price': win_price,
            'last_purchase_date': last_date.isoformat() if last_date else '',
            'last_order_no': win_order_no,
            'last_order_url': _report_detail_url('purchase_order_detail', win_order_id),
        })

    total = len(all_rows)
    sort_field = (filters.get('sort_field') or '').strip()
    if sort_field:
        all_rows = _sort_rows(all_rows, sort_field, filters.get('sort_order'))
    else:
        # 默认：最近采购日期倒序（同日期按物料编码/供应商升序稳定兜底）
        all_rows.sort(key=lambda row: (row['material_code'], row['supplier']))
        all_rows.sort(key=lambda row: row['last_purchase_date'], reverse=True)

    if filters.get('export') == 'excel':
        return columns, all_rows, summary, total
    page = max(int(filters.get('page') or 1), 1)
    page_size = max(int(filters.get('page_size') or 20), 1)
    return columns, _paginate_rows(all_rows, page, page_size), summary, total
