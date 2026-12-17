"""Read-only Excel report template rendering for browser preview and printing."""
from __future__ import annotations

import io
import re
from copy import copy, deepcopy
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries

from doc_print_excel import generate_report_builtin_template, report_print_item_fields
from print_fill import _Filler, _fill_sheet, validate_template_file
from services.excel_cell_presentation import _cell_css, _display_value, _number, _print_bounds
from services.print_report_values import (
    _PRICE_PLACEHOLDER_RE, _report_print_quantity, strip_price_placeholders_from_sheet, visible_report_data,
)
from services.excel_print_layout import (print_cell_width, print_column_width, print_row_height,
                                         worksheet_fixed_print_scale, worksheet_print_paper)

MAX_PREVIEW_ROWS = 5000
MAX_PREVIEW_CELLS = 150000


def build_report_print_preview(title, columns, rows, template_path=None, include_prices=True, report_type=None):
    """Fill an existing workbook entirely in memory; return escaped-template render data."""
    if len(rows) > MAX_PREVIEW_ROWS:
        raise ValueError('当前结果超过浏览器打印上限（5000 行），请缩小筛选范围后打印')
    full_columns = list(columns or [])
    columns, rows = visible_report_data(full_columns, rows, include_prices)
    if template_path:
        path = Path(template_path)
        if not path.is_file():
            raise ValueError('所选打印模板文件不存在，请重新选择或修复模板')
        if path.stat().st_size > 10 * 1024 * 1024:
            raise ValueError('打印模板文件过大，请精简模板')
        raw = path.read_bytes()
    else:
        content = generate_report_builtin_template(title, columns)
        if content is None:
            raise ValueError('报表没有可打印的字段')
        raw = content.getvalue()
    # Validate custom templates against full report columns so price placeholders
    # can be safely stripped below instead of blocking preview when prices are disabled.
    item_fields = report_print_item_fields(report_type, full_columns)
    error = validate_template_file(raw, item_fields=item_fields)
    if error:
        raise ValueError(error)
    workbook = load_workbook(io.BytesIO(raw), keep_links=False)
    if not include_prices:
        from services.stock_print_columns import remove_builtin_stock_price_columns
        remove_builtin_stock_price_columns(workbook, template_path)
    try:
        if len(workbook.worksheets) > 10:
            raise ValueError('模板工作表过多，请精简模板')
        amount_field = next(
            (f for f in ('amount', 'net_amount', 'stock_value', 'return_amount') if any(col['field'] == f for col in columns)),
            None,
        )
        from services.reconciliation_reports import report_print_amount

        order = SimpleNamespace(title=title, operator=SimpleNamespace(username=''),
            total_amount=report_print_amount(rows, amount_field if include_prices else None,
                by_currency=report_type in ('customer_reconciliation', 'sales_execution')))
        items = [SimpleNamespace(**{'quantity': row.get('quantity', 0), **row}) for row in rows]
        total_qty = (
            _report_print_quantity(rows)
            if report_type in ('in_detail', 'out_detail', 'requisition_detail', 'other_out_detail') or report_type in (
                'purchase_in_detail', 'supplier_reconciliation', 'customer_reconciliation', 'all_outbound_detail',
                'subcontract_fee_reconciliation',
            )
            else None
        )
        sheets = []
        for index, sheet in enumerate(workbook.worksheets):
            if sheet.sheet_state != 'visible':
                continue
            if sheet.max_row * sheet.max_column > MAX_PREVIEW_CELLS:
                raise ValueError('模板工作表规模过大，请精简模板')
            if (sheet.max_row + max(0, len(items) - 1)) * sheet.max_column > MAX_PREVIEW_CELLS:
                raise ValueError('展开后的打印内容过大，请缩小筛选范围后打印')
            # Only the generated built-in layout gets a wider date footer. Custom
            # workbook merges, wrapping and print areas remain authoritative.
            builtin_layout = (not template_path or
                              re.fullmatch(r'builtin_report_[a-z_]+_default\.xlsx', Path(template_path).name))
            requested_scale = worksheet_fixed_print_scale(sheet)
            setup = sheet.page_setup
            if (builtin_layout and requested_scale is None and setup.paperSize in (None, 9)
                    and setup.paperWidth is None and setup.paperHeight is None):
                sheet.page_setup.paperSize = '9'
                # Keep readable column proportions; use the extra width of A4
                # landscape when the generated columns exceed portrait space.
                natural_width = sum(print_column_width(sheet, col) for col in range(1, sheet.max_column + 1))
                sheet.page_setup.orientation = ('landscape' if natural_width > (210 - 20.32) * 96 / 25.4
                                                else 'portrait')
                for edge in ('top', 'bottom', 'left', 'right'):
                    setattr(sheet.page_margins, edge, .4)
            if builtin_layout and sheet.max_column >= 4:
                for cells in sheet.iter_rows():
                    for cell in cells:
                        if (cell.value == '打印日期：{print_date}' and
                                all(sheet.cell(cell.row, col).value is None
                                    for col in range(cell.column + 1, sheet.max_column + 1))):
                            sheet.merge_cells(start_row=cell.row, start_column=cell.column,
                                              end_row=cell.row, end_column=sheet.max_column)
                            alignment = copy(cell.alignment)
                            alignment.wrap_text = True
                            cell.alignment = alignment
            if sheet._images or sheet._charts:
                raise ValueError('此模板含图片或图表，浏览器暂不能完整呈现，请使用 Excel 模板文件打印')
            for cells in sheet.iter_rows():
                for cell in cells:
                    if builtin_layout and cell.row > 1:
                        font = copy(cell.font)
                        font.sz = 9
                        cell.font = font
                    if cell.data_type == 'f':
                        raise ValueError('此模板含 Excel 公式，浏览器无法重新计算；请下载 Excel 模板文件后打印')
                    if isinstance(cell.value, str) and re.search(r'\{img_(?:barcode|qrcode):', cell.value):
                        raise ValueError('此模板含条码或二维码图片，浏览器暂不能完整呈现，请使用 Excel 模板文件打印')
                    if not include_prices and isinstance(cell.value, str):
                        cell.value = _PRICE_PLACEHOLDER_RE.sub('', cell.value)
            _fill_sheet(sheet, _Filler(order, items, date.today().isoformat(), item_fields=item_fields,
                                       total_quantity=total_qty))
            if sheet.max_row * sheet.max_column > MAX_PREVIEW_CELLS:
                raise ValueError('打印内容过大，请缩小筛选范围后打印')
            # Print area is part of the selected template, never silently print excluded cells.
            bounds = (1, 1, sheet.max_column, sheet.max_row)
            if sheet.print_area:
                ranges = _print_bounds(sheet)
                if len(ranges) != 1:
                    raise ValueError('不连续打印区域暂不支持浏览器预览，请使用 Excel 模板文件打印')
                bounds = ranges[0]
            left, top, right, bottom = bounds
            if (right - left + 1) * (bottom - top + 1) > MAX_PREVIEW_CELLS:
                raise ValueError('模板打印区域过大，请精简打印区域')
            anchors, skipped = {}, set()
            for merged in sheet.merged_cells.ranges:
                anchors[merged.min_row, merged.min_col] = (merged.max_row - merged.min_row + 1, merged.max_col - merged.min_col + 1)
                skipped.update((r, c) for r in range(merged.min_row, merged.max_row + 1)
                               for c in range(merged.min_col, merged.max_col + 1)
                               if (r, c) != (merged.min_row, merged.min_col))
            rendered_rows = []
            for row in range(top, bottom + 1):
                if not print_row_height(sheet, row):
                    continue
                cells = []
                for col in range(left, right + 1):
                    if (row, col) in skipped or not print_column_width(sheet, col):
                        continue
                    cell = sheet.cell(row, col)
                    rowspan, colspan = anchors.get((row, col), (1, 1))
                    end_row, end_col = row + rowspan - 1, col + colspan - 1
                    if (row, col) not in anchors and isinstance(cell.value, str) and cell.value:
                        available = print_cell_width(sheet, cell, right)
                        used = print_column_width(sheet, col)
                        while end_col < right and used + print_column_width(sheet, end_col + 1) <= available:
                            end_col += 1
                            used += print_column_width(sheet, end_col)
                            skipped.add((row, end_col))
                    colspan = sum(bool(print_column_width(sheet, number)) for number in range(col, end_col + 1))
                    rowspan = sum(bool(print_row_height(sheet, number)) for number in range(row, end_row + 1))
                    css = _cell_css(cell)
                    if builtin_layout and row > 1:
                        css += ';font-size:9pt'
                    cells.append(dict(text=_display_value(cell), css=css, rowspan=rowspan, colspan=colspan))
                rendered_rows.append(dict(cells=cells, height=print_row_height(sheet, row),
                                          is_header=bool(builtin_layout and row <= 2)))
            paper, orientation, page_width, page_height = worksheet_print_paper(sheet)
            margins = {key: _number(getattr(sheet.page_margins, key), .5, 0, 3) * 25.4
                       for key in ('top', 'bottom', 'left', 'right')}
            widths = [print_column_width(sheet, col)
                      for col in range(left, right + 1) if print_column_width(sheet, col)]
            content_width = sum(widths)
            printable_width = page_width - margins['left'] - margins['right']
            if printable_width <= 0 or page_height - margins['top'] - margins['bottom'] <= 0:
                raise ValueError('模板页边距没有留下可打印区域')
            scale = None
            if requested_scale:
                if not content_width:
                    raise ValueError('打印区域没有可显示的列，请检查 Excel 模板')
                scale = min(requested_scale, printable_width * 96 / 25.4 / content_width)
            sheets.append(dict(name=sheet.title, page_name='reportSheet%d' % index, is_builtin=bool(builtin_layout),
                page_width=page_width, page_height=page_height,
                paper=paper, orientation=orientation, content_width=content_width,
                scale=scale, requested_scale=requested_scale,
                margins={key: '%gmm' % value for key, value in margins.items()},
                widths=widths, width_percentages=[width / content_width * 100 for width in widths],
                rows=rendered_rows))
        if not sheets:
            raise ValueError('模板没有可见工作表')
        return sheets
    finally:
        workbook.close()
