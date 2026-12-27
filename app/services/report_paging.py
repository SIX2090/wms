"""报表查询的截断提示、稳定排序与单据分页。上限由各报表调用时指定。"""
import logging

from flask import g


LEDGER_ROW_LIMIT = 50000
# WMS-AUDIT-2026-08-29 (2): 台账明细单次加载上限。原实现写死 .limit(5000)
# 且按 material_id 升序截断——流水超过上限后，物料 ID 较大的流水会整段丢失，
# 结存静默归零且无任何提示。此处提高上限，并在真正超限时显式告警。

# BUG-2026-08-30-003：入库/出库/盘点明细报表同样存在 .limit(5000) 静默截断——
# 数据超过 5000 行时第 5001 行起被静默丢弃，分页 total 失真、导出缺行。
# 统一提高上限并在超限时显式告警，便于事后排查。
REPORT_ROW_LIMIT = 50000

# BUG-2026-09-07-020：分批全量导出的批大小。SQL 分页报表导出循环按此批取回，
# 突破 REPORT_ROW_LIMIT 单次上限；批过大抬高内存峰值，过小则批次数与
# count/聚合重复开销增多，5000 在 5–10 万行筛选下批次数 ≤ 20、内存可控。
REPORT_EXPORT_BATCH_SIZE = 5000


def _report_check_row_limit(query, limit, label):
    """报表明细统一截断检查（BUG-2026-09-07-003）。

    超限不再"只写日志、页面无感知"：先 query.count() 取真实行数，
    超限时记 warning 日志，并把真实行数记入 flask.g（_report_truncated_total，
    多次截断取最大值），由 _build_report_payload 透传给前端显式提示
    「结果已截断、汇总按截断数据统计」；无 flask 上下文（脚本调用）仅记日志。
    返回按 limit 截断后的 query，调用方再 .all()。
    """
    _warn_report_row_limit(query.count(), limit, label)
    return query.limit(limit)


def _warn_report_row_limit(real_total, limit, label):
    if real_total > limit:
        logging.getLogger('app').warning(
            '[REPORT] %s %s 行超过上限 %s，结果已截断，请缩小查询范围',
            label, real_total, limit)
        try:
            current = getattr(g, '_report_truncated_total', 0) or 0
            g._report_truncated_total = max(current, real_total)
        except RuntimeError:
            pass  # 非请求/应用上下文（脚本直跑）只留日志


def _sql_order_by(query, sort_map, sort_field, sort_order, default_order, tiebreaker_col):
    """SQL 排序：命中映射按指定列，未命中用默认排序；行 id 做稳定 tiebreaker。"""
    sort_col = sort_map.get((sort_field or '').strip())
    if sort_col is None:
        return query.order_by(*default_order)
    if sort_order == 'desc':
        return query.order_by(sort_col.desc(), tiebreaker_col.desc())
    return query.order_by(sort_col.asc(), tiebreaker_col.asc())


def _quantity_report_page_ids(selected, filters, order):
    if filters.get('sort_field') or filters.get('export') == 'excel':
        return selected
    page_size = max(int(filters.get('page_size') or 20), 1)
    page = max(int(filters.get('page') or 1), 1)
    return selected.order_by(order.date.desc(), order.id.desc()).offset((page - 1) * page_size).limit(page_size)
