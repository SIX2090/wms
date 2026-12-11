"""Read-only Excel report template rendering for browser preview and printing."""
from __future__ import annotations

import io
import math
import re
from copy import copy, deepcopy
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

from openpyxl import load_workbook
from openpyxl.styles.numbers import is_date_format
from openpyxl.utils import get_column_letter, range_boundaries

from doc_print_excel import generate_report_builtin_template, report_print_item_fields
from print_fill import _Filler, _color_to_hex, _has_item_placeholder, validate_template_file
from services.excel_print_layout import (print_cell_width, print_column_width, print_row_height,
                                         worksheet_fixed_print_scale, worksheet_print_paper)

MAX_PREVIEW_ROWS = 5000
MAX_PREVIEW_CELLS = 150000
_MONEY = re.compile(r'price|amount|value|cost', re.I)
_PRICE_PLACEHOLDER_RE = re.compile(
    r'\{(?:item|order)\.[^{}]*(?:price|amount|value|cost|tax)[^{}]*\}|\{total_amount\}',
    re.I,
)


def strip_price_placeholders_from_sheet(sheet):
    """Strip price/amount/cost placeholders from a worksheet copy when prices are disabled."""
    for cells in sheet.iter_rows():
        for cell in cells:
            if isinstance(cell.value, str):
                cell.value = _PRICE_PLACEHOLDER_RE.sub('', cell.value)


def visible_report_data(columns, rows, include_prices=True):
    """Hide price dimensions in both default and user-supplied template inputs."""
    if include_prices:
        return columns, rows
    columns = [column for column in columns if column.get('type') != 'money'
               and not _MONEY.search(column.get('field', ''))]
    rows = [{key: value for key, value in row.items() if not _MONEY.search(key)}
            for row in rows]
    return columns, rows


def _number(value, default=0, minimum=0, maximum=1000):
    try:
        result = float(value)
        return min(maximum, max(minimum, result)) if math.isfinite(result) else default
    except (ValueError, TypeError):
        return default


def _cell_css(cell):
    font, alignment = cell.font, cell.alignment
    # Font names are data from uploaded workbooks; allow names, never CSS syntax.
    font_name = re.sub(r'[^\w \-]', '', str(font.name or 'Arial'))[:80]
    parts = ['font-family:"%s",Arial,"Microsoft YaHei",sans-serif' % font_name,
             'font-size:%gpt' % _number(font.sz, 11, 6, 72),
             'font-weight:' + ('bold' if font.bold else 'normal'),
             'font-style:' + ('italic' if font.italic else 'normal')]
    if font.underline:
        parts.append('text-decoration:underline')
    for prop, color in (('color', font.color),
                        ('background-color', cell.fill.fgColor if cell.fill.patternType == 'solid' else None)):
        value = _color_to_hex(color)
        if value:
            parts.append('%s:%s' % (prop, value))
    horizontal = alignment.horizontal
    if horizontal not in ('left', 'center', 'right', 'justify'):
        horizontal = 'right' if isinstance(cell.value, (int, float)) else 'left'
    parts.append('text-align:' + horizontal)
    parts.append('vertical-align:' + {'center': 'middle', 'top': 'top', 'bottom': 'bottom'}.get(alignment.vertical, 'middle'))
    parts.append('--excel-vertical-align:' + {'top': 'flex-start', 'bottom': 'flex-end'}.get(alignment.vertical, 'center'))
    parts.append('white-space:' + ('pre-wrap' if alignment.wrap_text else 'pre'))
    for edge in ('top', 'bottom', 'left', 'right'):
        side = getattr(cell.border, edge)
        if side is not None and side.style:
            style = 'dashed' if 'dash' in side.style.lower() else ('dotted' if side.style == 'dotted' else 'solid')
            width = 2 if side.style in ('medium', 'thick', 'double') else 1
            parts.append('border-%s:%dpx %s %s' % (edge, width, style, _color_to_hex(side.color) or '#333333'))
    return ';'.join(parts)


def _display_value(cell):
    value = cell.value
    if value is None:
        return ''
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=' ') if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, bool):
        return '是' if value else '否'
    if not isinstance(value, (int, float)):
        return str(value)
    if not math.isfinite(value):
        raise ValueError('模板数据包含无效数值，无法打印')
    fmt = cell.number_format or 'General'
    if fmt in ('General', '@'):
        # Excel General displays at most 15 significant digits, hiding binary tails.
        return format(value, '.15g') if isinstance(value, float) else str(value)
    if is_date_format(fmt):
        raise ValueError('模板日期格式与数值数据不匹配，请修正模板')
    section = fmt.split(';')[1 if value < 0 and ';' in fmt else 0]
    section = re.sub(r'\[[^]]*\]', '', section)
    decimals = re.search(r'\.([0#]+)', section)
    if not re.search(r'[0#]', section) or re.search(r'[Ee][+-]|[?]|/', section):
        raise ValueError('模板包含浏览器暂不支持的数字格式，请使用 Excel 模板文件打印')
    number = value * (100 if '%' in section else 1)
    digits = len(decimals.group(1)) if decimals else 0
    rendered = format(abs(number) if '(' in section and value < 0 else number,
                      (',' if ',' in section else '') + '.' + str(digits) + 'f')
    if value < 0 and '(' in section:
        rendered = '(' + rendered + ')'
    if '%' in section:
        rendered += '%'
    if '¥' in section or '￥' in section:
        rendered = '¥' + rendered
    elif '$' in section:
        rendered = '$' + rendered
    return rendered


def _print_bounds(sheet):
    # openpyxl 3.0 returns a list, 3.1 returns a sheet-qualified string.
    area = sheet.print_area
    if not area:
        return []
    refs = re.findall(r'\$?[A-Z]+\$?\d+:\$?[A-Z]+\$?\d+', str(area))
    if not refs:
        raise ValueError('模板打印区域无法识别，请检查模板')
    return [range_boundaries(ref) for ref in refs]


def _fill_sheet(sheet, filler):
    """Retain merges and styles when the shared filler expands detail rows."""
    detail = next((row[0].row for row in sheet.iter_rows()
                   if any(_has_item_placeholder(cell.value) for cell in row)), None)
    merges = list(sheet.merged_cells.ranges)
    new_merges = []
    if detail is not None:
        boundary = filler._find_boundary(sheet, detail, sheet.max_row, sheet.max_column)
        capacity = boundary - detail if boundary else 1
        count = max(1, len(filler.items))
        delta = count - capacity
        source = [(cell.value, copy(cell._style)) for cell in sheet[detail]]
        dimensions = {row: copy(dimension) for row, dimension in sheet.row_dimensions.items() if row >= detail}
        images = [(image, deepcopy(image.anchor)) for image in sheet._images]
        for merged in merges:
            if merged.min_row < detail <= merged.max_row or (merged.min_row == detail and merged.max_row > detail):
                raise ValueError('明细行跨行合并暂不支持浏览器预览，请使用 Excel 模板文件打印')
            if merged.min_row == merged.max_row == detail:
                new_merges.extend((merged.min_col, detail + offset, merged.max_col, detail + offset)
                                  for offset in range(count))
            elif detail < merged.min_row < detail + capacity:
                if merged.max_row >= detail + capacity:
                    raise ValueError('明细示例区跨行合并到页脚，请调整模板后打印')
            else:
                shift = delta if merged.min_row > detail else 0
                new_merges.append((merged.min_col, merged.min_row + shift,
                                   merged.max_col, merged.max_row + shift))
        for merged in merges:
            sheet.unmerge_cells(str(merged))
        # openpyxl does not update print areas on insert_rows; expand them explicitly.
        original_areas = _print_bounds(sheet)
        filler.fill(sheet)
        if not filler.items and capacity > 1:
            sheet.delete_rows(detail + 1, capacity - 1)
        for image, anchor in images:
            if isinstance(anchor, str):
                match = re.fullmatch(r'([A-Z]+)(\d+)', anchor)
                if match and int(match[2]) >= detail + capacity:
                    anchor = f'{match[1]}{int(match[2]) + delta}'
            else:
                for marker in (getattr(anchor, '_from', None), getattr(anchor, 'to', None)):
                    if marker is not None and marker.row + 1 >= detail + capacity:
                        marker.row += delta
            image.anchor = anchor
        # openpyxl moves cell values, but not row dimensions, on insert/delete.
        for row in list(sheet.row_dimensions):
            if row >= detail:
                del sheet.row_dimensions[row]
        for row, dimension in dimensions.items():
            targets = range(detail, detail + count) if row == detail else (
                [row + delta] if row >= detail + capacity else [])
            for target in targets:
                moved = copy(dimension)
                moved.index = target
                sheet.row_dimensions[target] = moved
        for offset in range(count):
            for index, (value, style) in enumerate(source, 1):
                cell = sheet.cell(detail + offset, index)
                cell._style = copy(style)
                if not _has_item_placeholder(value):
                    filler._set_filled_cell(cell, value, filler.order_value)
        for left, top, right, bottom in new_merges:
            sheet.merge_cells(start_row=top, start_column=left, end_row=bottom, end_column=right)
        if original_areas:
            areas = []
            for left, top, right, bottom in original_areas:
                if top > detail:
                    top += delta
                if bottom >= detail:
                    bottom += delta
                areas.append('%s%d:%s%d' % (get_column_letter(left), top, get_column_letter(right), bottom))
            sheet.print_area = areas
    else:
        filler.fill(sheet)
    from services.excel_print_layout import fit_print_rows
    fit_print_rows(sheet)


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
        from services.stock_print_preview import remove_builtin_stock_price_columns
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
        from doc_print_excel import _report_print_quantity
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
