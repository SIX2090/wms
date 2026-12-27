"""报表查询的 SQL 分页、内存分页和关价响应协议。"""
from flask import g

from services.report_catalog import _get_report_definition
from services.report_filters import _paginate_rows, sort_report_rows
from services.report_request import _NEW_REPORT_TYPES, _OUT_DETAIL_REPORT_TYPES


def _build_report_payload(report_type, filters, *, report_builders, sql_builders):
    builder = report_builders.get(report_type)
    definition = _get_report_definition(report_type, filters.get('business_type'))
    if builder is None or definition is None:
        raise ValueError('unsupported report type')

    price_aggregate = report_type in ('summary', 'purchase_order_execution', 'supplier_purchase_summary', 'material_purchase_summary')
    if (report_type == 'in_detail' or report_type in _OUT_DETAIL_REPORT_TYPES or report_type == 'purchase_in_detail'
            or report_type in _NEW_REPORT_TYPES or report_type in ('inventory', 'inventory_analysis', 'inventory_aging', 'requisition')
            or price_aggregate) and not filters.get('include_prices', True):
        definition = dict(definition, **{key: {k: v for k, v in definition[key].items() if k != 'amount'}
                                        for key in ('summary_labels', 'summary_types')})

    # BUG-2026-09-07-004：已下沉 SQL 的报表走分页路径——rows 即当页数据，
    # total 为筛选后真实总数，summary 由 SQL 聚合（与分页解耦）。
    sql_builder = sql_builders.get(report_type)
    if sql_builder is not None:
        columns, rows, summary, total = sql_builder(filters)
        if price_aggregate and not filters.get('include_prices', True):
            from services.report_print_preview import visible_report_data
            columns, rows = visible_report_data(columns, rows, include_prices=False)
            _, (summary,) = visible_report_data([], [summary], include_prices=False)
        truncated = bool(filters['export'] == 'excel' and total > len(rows))
        # 导出路径的截断已由 total > len(rows) 显式表达，
        # g 标记读后即清，防止同一上下文二次查询串值（与内存路径一致）
        try:
            g._report_truncated_total = 0
        except RuntimeError:
            pass
        page_size = max(int(filters.get('page_size') or 20), 1)
        return {
            'title': definition['title'],
            'columns': columns,
            'rows': rows,
            'all_rows': rows,
            'summary': summary,
            'total': total,
            'truncated': truncated,
            'raw_total': total,
            'total_pages': max(1, -(-total // page_size)),
            'summary_labels': definition['summary_labels'],
            'summary_types': definition['summary_types'],
        }

    columns, rows, summary = builder(filters)
    rows = sort_report_rows(report_type, rows, filters['sort_field'], filters['sort_order'])
    total = len(rows)
    paged_rows = rows if filters['export'] == 'excel' else _paginate_rows(rows, filters['page'], filters['page_size'])
    # BUG-2026-09-07-003：collect 层超限截断的真实行数透传给前端，
    # 页面显式提示「结果已截断、汇总按截断数据统计」，不再静默失真。
    truncated_total = 0
    try:
        truncated_total = getattr(g, '_report_truncated_total', 0) or 0
        g._report_truncated_total = 0  # 读后即清，防止同一上下文二次查询串值
    except RuntimeError:
        pass
    page_size = max(int(filters.get('page_size') or 20), 1)
    return {
        'title': definition['title'],
        'columns': columns,
        'rows': paged_rows,
        'all_rows': rows,
        'summary': summary,
        'total': total,
        'truncated': bool(truncated_total),
        'raw_total': truncated_total or total,
        'total_pages': max(1, -(-total // page_size)),
        'summary_labels': definition['summary_labels'],
        'summary_types': definition['summary_types'],
    }
