"""报表导出与模板打印的分批数据迭代、截断标记读取与行收集服务。"""

from flask import g

from services.report_filters import sort_report_rows

SQL_PAGED_REPORT_BUILDERS = {}
REPORT_BUILDERS = {}
REPORT_EXPORT_BATCH_SIZE = 5000


def _iter_report_export_batches(
    report_type,
    filters,
    *,
    sql_paged_builders=None,
    report_builders=None,
    batch_size=5000,
    sort_rows_fn=None,
):
    """按当前筛选迭代导出行（BUG-2026-09-07-020 分批全量导出），yield (columns, rows)。

    - SQL 分页报表：循环 builder 的分页分支逐批取回（每批 batch_size），
      突破 REPORT_ROW_LIMIT 单次上限——builder 的 export=excel 全量分支不再用于下载。
      批间行序由 builder 内排序（含表头 sort_field 的全量排序回退）保证连续，
      退出条件 page*batch >= total，多批拼接 = 筛选全集、无重复无遗漏。
    - 内存路径报表（台账/月报）：单次全量构建——结存/期末倒推是运行期值，
      台账超出期间明细上限时直接报错。其他构建器若发生截断，截断信息由
      调用方读 flask.g（_report_truncated_total）并在文件内提示。
    """
    paged_registry = SQL_PAGED_REPORT_BUILDERS if sql_paged_builders is None else sql_paged_builders
    mem_registry = REPORT_BUILDERS if report_builders is None else report_builders

    sql_builder = paged_registry.get(report_type)
    if sql_builder is not None:
        batch = REPORT_EXPORT_BATCH_SIZE if batch_size is None else batch_size
        page = 1
        total = None
        while True:
            batch_filters = dict(
                filters,
                page=page,
                page_size=batch,
                export='',
                _skip_summary=True,
                _known_total=total,
            )
            columns, rows, _summary, batch_total = sql_builder(batch_filters)
            if total is None:
                total = batch_total
            yield columns, rows
            if not rows or page * batch >= total:
                return
            page += 1

    builder = mem_registry.get(report_type)
    if builder is None:
        raise ValueError('unsupported report type')
    columns, rows, _summary = builder(filters)
    if sort_rows_fn is None:
        rows = sort_report_rows(report_type, rows, filters.get('sort_field'), filters.get('sort_order'))
    else:
        rows = sort_rows_fn(report_type, rows, filters.get('sort_field'), filters.get('sort_order'))
    yield columns, rows


def _report_export_truncation(report_type, written, *, sql_paged_builders=None):
    """导出截断信息：SQL 分页报表分批全量取回不截断；内存路径报表读 g 标记。"""
    paged_registry = SQL_PAGED_REPORT_BUILDERS if sql_paged_builders is None else sql_paged_builders
    if report_type in paged_registry:
        return False, None
    truncated_total = 0
    try:
        truncated_total = getattr(g, '_report_truncated_total', 0) or 0
        g._report_truncated_total = 0  # 读后即清，防同一上下文二次查询串值
    except RuntimeError:
        pass  # 非请求上下文（脚本直跑）只按行数判定
    truncated = bool(truncated_total)  # 输出另含期初与合计行，不能用输出行数判断流水是否取全。
    return truncated, (truncated_total if truncated else written)


def _collect_report_export_rows(
    report_type,
    filters,
    *,
    iter_batches_fn=None,
    truncation_fn=None,
    sql_paged_builders=None,
    report_builders=None,
    batch_size=5000,
):
    """导出行物化收集（模板打印 print_excel 用）：返回 (columns, rows, truncated, raw_total)。"""
    columns = None
    rows_out = []
    batch_iter = (
        iter_batches_fn(report_type, filters)
        if iter_batches_fn is not None
        else _iter_report_export_batches(
            report_type,
            filters,
            sql_paged_builders=sql_paged_builders,
            report_builders=report_builders,
            batch_size=batch_size,
        )
    )
    for batch_columns, rows in batch_iter:
        if columns is None:
            columns = batch_columns
        rows_out.extend(rows)
    if truncation_fn is not None:
        truncated, raw_total = truncation_fn(report_type, len(rows_out))
    else:
        truncated, raw_total = _report_export_truncation(
            report_type, len(rows_out), sql_paged_builders=sql_paged_builders
        )
    return columns, rows_out, truncated, raw_total


def _bind_export_batches(iterate, *, sql_builders, builders, batch_size, sort_rows):
    def _iter_report_export_batches(report_type, filters):
        yield from iterate(
            report_type, filters, sql_paged_builders=sql_builders(), report_builders=builders(),
            batch_size=batch_size(), sort_rows_fn=sort_rows,
        )

    return _iter_report_export_batches
