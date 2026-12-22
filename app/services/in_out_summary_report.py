"""出入库汇总按明细查询范围分日、分单位聚合，再按报表排序分页。"""
from sqlalchemy import func

from models import InOrder, InOrderItem, OutOrder, OutOrderItem, Unit
from services.in_detail_report import _filtered_in_detail_query
from services.out_detail_report import _filtered_out_detail_query
from services.report_columns import _summary_columns
from services.report_filters import _paginate_rows, _safe_float, _sort_rows
from services.report_material_category import report_category_clause


def _build_summary_report(filters):
    columns, rows, summary, _ = _sql_paged_summary_report(dict(filters, export='excel'))
    return columns, rows, summary


def _summary_empty_bucket(date_key):
    """出入库汇总日期桶空壳（in/out 两侧合并用）。"""
    return {
        'date': date_key,
        'in_count': 0, 'in_quantity': 0.0, 'in_amount': 0.0,
        'out_count': 0, 'out_quantity': 0.0, 'out_amount': 0.0,
    }


def _sql_paged_summary_report(filters):
    """出入库汇总报表 SQL 分页 builder（BUG-2026-09-07-012）。

    返回 (columns, rows, summary, total)。
    原内存路径 `_build_summary_report` 把入库明细与出库明细**各物化最多
    REPORT_ROW_LIMIT(5 万) 行**再在 Python 里按日期分桶——长周期查询极易超限，
    且汇总卡片基于截断后的分桶结果计算（违反 R2「汇总 = 明细全集」）。
    因汇总报表同时消费入库+出库两条明细流，它是所有报表里最先触达失真的一类。

    SQL 路径分工：
      - 汇总：SQL 聚合筛选后全集，与分页/分桶解耦（R2）；
      - 分桶：按日期 GROUP BY 在库内完成，只产出「日期桶」行
        （行数 = 期间天数，通常数十~数百行），不再物化明细行；
      - 净变动/排序/分页：在日期桶这个极小结果集上用 Python 完成；
        net_quantity/net_amount 是 in-out 计算列，SQL 侧排序需子查询包裹，
        在如此小的结果集上 Python 排序成本可忽略。
    默认排序由内存路径的「首次出现顺序」改为**日期倒序**——原顺序会把
    「仅出库日期」追加在所有入库日期之后，并非全局有序（既有缺陷，一并按期修正）。
    """
    columns = _summary_columns()
    # AGENTS.md 报表仓库必填，无仓库不返回数据
    if not filters.get('warehouse_id') and not filters.get('warehouse'):
        return columns, [], {'count': 0, 'quantity': 0, 'amount': 0}, 0

    from services.report_quantity_units import format_quantities
    sources = [('in', _filtered_in_detail_query(filters), InOrder, InOrderItem)]
    if not (filters.get('supplier_id') or filters.get('supplier')):
        sources.append(('out', _filtered_out_detail_query(filters), OutOrder, OutOrderItem))
    category_clause = report_category_clause(filters.get('category_id'))
    buckets = {}
    quantities = {}
    for direction, query, order, item in sources:
        if category_clause is not None:
            query = query.filter(category_clause)
        grouped = query.with_entities(order.date, Unit.name, func.count(item.id),
            func.sum(item.quantity), func.sum(item.amount)).group_by(order.date, Unit.name)
        for day, unit_name, count, qty, amount in grouped:
            day_key = day.isoformat() if day else ''
            unit = unit_name or '未设单位'
            row = buckets.setdefault((day_key, unit), dict(_summary_empty_bucket(day_key), unit=unit))
            row[direction + '_count'] = count
            row[direction + '_quantity'] = _safe_float(qty)
            row[direction + '_amount'] = _safe_float(amount)
            quantities[unit] = quantities.get(unit, 0) + _safe_float(qty)
    all_rows = [buckets[key] for key in sorted(buckets)]
    for row in all_rows:
        row['net_quantity'] = row['in_quantity'] - row['out_quantity']
        row['net_amount'] = row['in_amount'] - row['out_amount']
    total = len(all_rows)
    in_quantities = {}
    out_quantities = {}
    net_quantities = {}
    for row in all_rows:
        unit = row['unit']
        in_quantities[unit] = in_quantities.get(unit, 0.0) + row['in_quantity']
        out_quantities[unit] = out_quantities.get(unit, 0.0) + row['out_quantity']
        net_quantities[unit] = net_quantities.get(unit, 0.0) + row['net_quantity']
    in_amount_total = sum(row['in_amount'] for row in all_rows)
    out_amount_total = sum(row['out_amount'] for row in all_rows)
    summary = {
        'count': len({row['date'] for row in all_rows}),
        'quantity': next(iter(quantities.values()), 0) if len(quantities) <= 1 else None,
        'amount': in_amount_total + out_amount_total,
        'in_quantity_total': next(iter(in_quantities.values()), 0) if len(in_quantities) <= 1 else None,
        'out_quantity_total': next(iter(out_quantities.values()), 0) if len(out_quantities) <= 1 else None,
        'net_quantity_total': next(iter(net_quantities.values()), 0) if len(net_quantities) <= 1 else None,
        'in_amount_total': in_amount_total,
        'out_amount_total': out_amount_total,
        'net_amount_total': in_amount_total - out_amount_total,
    }
    if quantities:
        summary['quantity_text'] = format_quantities(quantities)
        summary['in_quantity_text'] = format_quantities(in_quantities)
        summary['out_quantity_text'] = format_quantities(out_quantities)
        summary['net_quantity_text'] = format_quantities(net_quantities)

    sort_field = (filters.get('sort_field') or '').strip()
    if sort_field:
        all_rows = _sort_rows(all_rows, sort_field, filters.get('sort_order'))
    else:
        all_rows.sort(key=lambda row: row['date'], reverse=True)

    if filters.get('export') == 'excel':
        # 日期桶天然远小于明细行数，导出即全量，无 REPORT_ROW_LIMIT 截断
        return columns, all_rows, summary, total

    page = max(int(filters.get('page') or 1), 1)
    page_size = max(int(filters.get('page_size') or 20), 1)
    return columns, _paginate_rows(all_rows, page, page_size), summary, total
