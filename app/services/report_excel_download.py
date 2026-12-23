"""报表流式 Excel 下载响应构造服务（write_only 逐批写出，不一次性物化全量行）。"""

import io
import re
from datetime import datetime

from flask import send_file

from services.report_catalog import _get_report_definition, _serialize_excel_value
from services.report_export_batches import _iter_report_export_batches, _report_export_truncation

_OUT_DETAIL_REPORT_TYPES = frozenset({'out_detail', 'requisition_detail', 'other_out_detail'})


def _build_report_excel_download(
    report_type,
    filters,
    *,
    iter_batches_fn=None,
    truncation_fn=None,
    serialize_value_fn=None,
    get_definition_fn=None,
    out_detail_report_types=None,
):
    """分批流式导出 Excel（BUG-2026-09-07-020）：write_only 逐批写，内存峰值恒为单批。

    SQL 分页报表不再有 5 万行上限（此前 export=excel 全量分支被
    REPORT_ROW_LIMIT 截断、导出缺行）；内存路径报表仍截断并在文件尾部
    追加提示行（BUG-2026-09-07-019 引入的文件级提示，随本函数迁移）。
    """
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    definition_lookup = _get_report_definition if get_definition_fn is None else get_definition_fn
    value_serializer = _serialize_excel_value if serialize_value_fn is None else serialize_value_fn
    truncation_lookup = _report_export_truncation if truncation_fn is None else truncation_fn
    out_detail_types = _OUT_DETAIL_REPORT_TYPES if out_detail_report_types is None else out_detail_report_types

    definition = definition_lookup(report_type, filters.get('business_type'))
    raw_sheet_title = (definition.get('title') if definition else '') or '报表'
    sheet_title = re.sub(r'[\\/*?:\[\]]', '_', str(raw_sheet_title))[:31] or '报表'
    hide_money_columns = (
        report_type in ('summary', 'purchase_order_execution', 'supplier_purchase_summary', 'material_purchase_summary', 'requisition')
        and not filters.get('include_prices', True)
    )
    workbook = Workbook(write_only=True)
    worksheet = workbook.create_sheet(sheet_title)
    columns = None
    written = 0
    batch_iter = (
        _iter_report_export_batches(report_type, filters)
        if iter_batches_fn is None
        else iter_batches_fn(report_type, filters)
    )
    for batch_columns, rows in batch_iter:
        if columns is None:
            columns = (
                [c for c in batch_columns if c.get('type') != 'money']
                if hide_money_columns else batch_columns
            )
            header_cells = []
            for column in columns:
                hcell = WriteOnlyCell(worksheet, value=str(column['title']))
                hcell.data_type = 's'
                header_cells.append(hcell)
            worksheet.append(header_cells)
        for row in rows:
            cells = []
            for column in columns:
                value = value_serializer(column, row)
                cell = WriteOnlyCell(worksheet, value=value)
                if isinstance(value, str):
                    cell.data_type = 's'
                cells.append(cell)
            worksheet.append(cells)
        written += len(rows)
    if columns is None:
        raise ValueError('unsupported report type')
    truncated, raw_total = truncation_lookup(report_type, written)
    # BUG-2026-09-07-019/020：导出超限时文件尾部显式标注——下载后的 Excel
    # 脱离系统页面完全无感知，缺行文件被直接用于对账即成事故。
    if truncated:
        worksheet.append([])
        worksheet.append([
            f'⚠ 导出截断提示：当前筛选结果共 {raw_total} 行，超出单次导出上限，'
            f'本文件仅含部分结果，共输出 {written} 行（含报表合计等展示行）；请缩小筛选范围（如按日期分段）后'
            f'分批导出，避免缺行对账。'])

    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    filename = f'{report_type}_report.xlsx'
    if definition:
        status_suffix = ''
        if report_type in ('in_detail', 'purchase_in_detail', 'summary') or report_type in out_detail_types:
            status_val = filters.get('status')
            if status_val == '':
                status_suffix = '_含草稿'
            elif status_val == 'pending':
                status_suffix = '_仅草稿'
        filename = f"{report_type}{status_suffix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return send_file(
        output,
        download_name=filename,
        as_attachment=True,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
