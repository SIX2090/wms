"""Read a saved Excel layout as one physical 90x50 label per material, without writes."""
import base64
from copy import copy, deepcopy
from datetime import date
import io
from pathlib import Path
from types import SimpleNamespace

from openpyxl import load_workbook

from print_fill import _Filler, _match_image_cell, _render_placeholder_image, _resolve_path, validate_template_file
from services.material_label import material_label_qr
from services.excel_cell_presentation import _cell_css, _display_value, _print_bounds
from services.excel_print_layout import fit_print_rows, print_cell_width, print_column_width, print_row_height


def _standard_material_card(sheet):
    """Only adjust generated copies matching the original v4 material card."""
    setup = sheet.page_setup
    return (
        (setup.paperWidth, setup.paperHeight, setup.orientation) == ('90mm', '50mm', 'portrait')
        and setup.scale is None and not setup.fitToWidth and not setup.fitToHeight
        and not sheet._images and not sheet._charts
        and _print_bounds(sheet) == [(1, 1, 2, 3)]
        and [str(area) for area in sheet.merged_cells.ranges] == ['B2:B3']
        and [print_column_width(sheet, i) for i in (1, 2)] == [194, 131]
        and [print_row_height(sheet, i) for i in (1, 2, 3)] == [28, 54, 54]
        and not any(getattr(sheet.page_margins, side) for side in ('top', 'bottom', 'left', 'right'))
        and sheet['A1'].value is None and sheet['B2'].value == '{img_qrcode:item.code}'
        and all(sheet[pos].value == token and sheet[pos].font.sz == size
                and sheet[pos].font.name == '黑体' and sheet[pos].font.bold
                and sheet[pos].alignment.wrap_text
                for pos, token, size in [('A2', '{item.name}', 16), ('A3', '{item.spec}', 14),
                                         ('B1', '{item.code}', 16)])
    )


def fit_label_rows(sheet, standard, *, strict=False):
    """Fit long text before scaling the whole label, retaining full QR quiet zones."""
    if not standard:
        fit_print_rows(sheet, strict=strict)
        return
    # A tall wrapped cell would shrink the entire design into the left of a 90×50 card.
    # Widen both columns proportionally and remeasure against the usable 86×46 mm.
    for step in range(9):
        factor = 1 + step * 0.15
        sheet.column_dimensions['A'].width = 27 * factor
        sheet.column_dimensions['B'].width = 18 * factor
        for row, height in enumerate((28, 54, 54), 1):
            sheet.row_dimensions[row].height = height
        fit_print_rows(sheet, strict=strict)
        width = sum(print_column_width(sheet, col) for col in (1, 2))
        height = sum(print_row_height(sheet, row) for row in (1, 2, 3)) * 96 / 72
        if width / height >= 0.9 * 86 / 46:
            break
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = sheet.page_setup.fitToHeight = 1
    sheet.print_options.horizontalCentered = sheet.print_options.verticalCentered = True
    for image in sheet._images:
        if image.anchor == 'B2':
            available = (print_row_height(sheet, 2) + print_row_height(sheet, 3)) * 96 / 72
            image.width = image.height = min(print_column_width(sheet, 2), available) - 4


def _png_data(image):
    from PIL import Image
    with Image.open(io.BytesIO(image._data())) as pixels:
        output = io.BytesIO()
        pixels.save(output, format='PNG')
        return 'data:image/png;base64,' + base64.b64encode(output.getvalue()).decode('ascii')


def _sheet_layout(sheet):
    if sheet._charts:
        raise ValueError('标签模板含图表，请在模板设计中改为文字或图片后打印')
    bounds = _print_bounds(sheet)
    if len(bounds) > 1:
        raise ValueError('标签模板有多个打印区域，请在模板设计中保留一个标签区域')
    left, top, right, bottom = bounds[0] if bounds else (1, 1, sheet.max_column, sheet.max_row)
    if (right - left + 1) * (bottom - top + 1) > 20000:
        raise ValueError('标签模板打印区域过大，请精简模板')
    widths = {col: print_column_width(sheet, col)
              for col in range(left, right + 1)}
    heights = {row: print_row_height(sheet, row) * 96 / 72
               for row in range(top, bottom + 1)}
    width, height = sum(widths.values()), sum(heights.values())
    if not width or not height:
        raise ValueError('标签模板打印区域没有可见单元格')
    xs, ys = {left: 0}, {top: 0}
    for col in widths:
        xs[col + 1] = xs[col] + widths[col]
    for row in heights:
        ys[row + 1] = ys[row] + heights[row]
    merges, skipped = {}, set()
    for merged in sheet.merged_cells.ranges:
        if merged.max_col < left or merged.min_col > right or merged.max_row < top or merged.min_row > bottom:
            continue
        if merged.min_col < left or merged.min_row < top or merged.max_col > right or merged.max_row > bottom:
            raise ValueError('标签打印区域截断了合并单元格，请调整打印区域')
        merges[merged.min_row, merged.min_col] = (merged.max_row, merged.max_col)
        skipped.update((row, col) for row in range(merged.min_row, merged.max_row + 1)
                       for col in range(merged.min_col, merged.max_col + 1)
                       if (row, col) != (merged.min_row, merged.min_col))
    cells = []
    for row in heights:
        for col in widths:
            if not heights[row] or not widths[col] or (row, col) in skipped:
                continue
            cell = sheet.cell(row, col)
            if cell.data_type == 'f':
                raise ValueError('标签模板含 Excel 公式，请在模板设计中改为确定的值后打印')
            end_row, end_col = merges.get((row, col), (row, col))
            cell_width = xs[end_col + 1] - xs[col]
            if (row, col) not in merges and isinstance(cell.value, str) and cell.value and not _match_image_cell(cell.value):
                cell_width = print_cell_width(sheet, cell, right)
            cells.append((cell, dict(left=xs[col], top=ys[row],
                                    width=cell_width, height=ys[end_row + 1] - ys[row])))
    images = []
    if len(sheet._images) > 40:
        raise ValueError('标签模板图片过多，请精简模板')
    for image in sheet._images:
        anchor = image.anchor
        marker = getattr(anchor, '_from', None)
        if marker is None:
            raise ValueError('标签图片定位无法识别，请在模板设计中重新放置图片')
        row, col = marker.row + 1, marker.col + 1
        if row not in ys or col not in xs or row > bottom or col > right:
            continue
        ext = getattr(anchor, 'ext', None)
        end = getattr(anchor, 'to', None)
        image_width, image_height = image.width, image.height
        if ext is not None:
            image_width, image_height = ext.cx / 9525, ext.cy / 9525
        elif end is not None:
            if end.col + 1 not in xs or end.row + 1 not in ys:
                raise ValueError('标签图片超出打印区域，请调整图片位置')
            image_width = xs[end.col + 1] - xs[col] + (end.colOff - marker.colOff) / 9525
            image_height = ys[end.row + 1] - ys[row] + (end.rowOff - marker.rowOff) / 9525
        images.append(dict(left=xs[col] + marker.colOff / 9525, top=ys[row] + marker.rowOff / 9525,
                           width=image_width, height=image_height, src=_png_data(image)))
    label_width, label_height = 90, 50
    try:
        from services.excel_print_layout import worksheet_print_paper
        paper, _, paper_w, paper_h = worksheet_print_paper(sheet)
        if paper == 'custom' and 20 <= paper_w <= 220 and 15 <= paper_h <= 220:
            label_width, label_height = round(paper_w, 2), round(paper_h, 2)
    except ValueError:
        pass
    pad_w = max(1, label_width - 4)
    pad_h = max(1, label_height - 4)
    return dict(width=label_width, height=label_height, content_width=width, content_height=height,
                scale=min(pad_w * 96 / 25.4 / width, pad_h * 96 / 25.4 / height), cells=cells, images=images)


def build_excel_label_preview(template_path, materials, qr_base_url=None):
    """Preserve merged multiline layouts; fill each label independently with shared tokens."""
    if len(materials) > 500:
        raise ValueError('单次最多预览500个标签，请分批打印')
    path = Path(template_path)
    if not path.is_file():
        raise ValueError('所选 Excel 模板文件不存在，请在模板管理中修复或重新选择')
    if path.stat().st_size > 10 * 1024 * 1024:
        raise ValueError('标签模板文件过大，请精简模板')
    raw = path.read_bytes()
    error = validate_template_file(raw)
    if error:
        raise ValueError(error)
    book = load_workbook(io.BytesIO(raw), keep_links=False)
    try:
        visible = [sheet for sheet in book.worksheets if sheet.sheet_state == 'visible']
        if len(visible) != 1:
            raise ValueError('物料标签模板需保留一个可见工作表，请在模板设计中调整')
        source_sheet = visible[0]
        drawings = [(image, image._data()) for image in source_sheet._images]
        for image, raw_image in drawings:
            image.ref = io.BytesIO(raw_image)
        layout = _sheet_layout(source_sheet)
        standard = _standard_material_card(source_sheet)
        if len(layout['cells']) * len(materials) > 200000:
            raise ValueError('本批标签预览内容过大，请减少物料数量后打印')
        labels = []
        order = SimpleNamespace(title='物料标签', operator=SimpleNamespace(username=''), total_amount=0)
        for material in materials:
            item = SimpleNamespace(**material)
            filler = _Filler(order, [item], date.today().isoformat())
            item = filler.items[0]
            prepared = {}
            for source, geometry in layout['cells']:
                cell = copy(source)
                image = _match_image_cell(cell.value)
                result = dict(**geometry, css=_cell_css(cell), text='')
                if image:
                    kind, scope, attr = image
                    value = _resolve_path(item if scope == 'item' else filler.order, attr.split('.'))
                    if kind == 'qrcode' and scope == 'item' and attr in ('code', 'barcode', 'qrcode'):
                        qr = material_label_qr(material['code'], qr_base_url)
                        result['image'] = 'data:image/png;base64,' + qr['qrcode_png']
                    else:
                        pixels = _render_placeholder_image(kind, value)
                        if pixels is None:
                            raise ValueError('标签条码或二维码生成失败，请检查模板字段与物料编码')
                        output = io.BytesIO()
                        pixels.save(output, format='PNG')
                        result['image'] = 'data:image/png;base64,' + base64.b64encode(output.getvalue()).decode('ascii')
                        pixels.close()
                else:
                    cell.value = filler._replace_cell(cell.value, lambda token: filler.item_value(token, item))
                    result['text'] = _display_value(cell)
                prepared[source.row, source.column] = result
            # Each material gets independent row heights; no label can resize the
            # following material or the saved template. copy_worksheet omits images.
            sheet = book.copy_worksheet(source_sheet)
            try:
                if source_sheet.print_area:
                    sheet.print_area = source_sheet.print_area
                from openpyxl.drawing.image import Image
                for original, raw_image in drawings:
                    image = Image(io.BytesIO(raw_image))
                    image.anchor = deepcopy(original.anchor)
                    sheet.add_image(image)
                for (row, column), result in prepared.items():
                    if not result.get('image'):
                        cell = sheet.cell(row, column)
                        cell.value = result['text']
                        cell.data_type = 's'
                fit_label_rows(sheet, standard, strict=True)
                fitted = _sheet_layout(sheet)
                cells = [dict(prepared[cell.row, cell.column], **geometry, css=_cell_css(cell))
                         for cell, geometry in fitted['cells']]
                labels.append({**fitted, 'cells': cells})
            finally:
                book.remove(sheet)
        return labels
    finally:
        book.close()
