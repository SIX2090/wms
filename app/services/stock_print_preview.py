"""Read-only stock print inputs shared by Excel downloads and browser preview."""
from pathlib import Path


def collect_stock_print_data(args):
    """Use the screen's full filtered query and warehouse ledger, never its page limit."""
    from core.settings import inventory_alert_enabled
    from services.stock_primitives import _alert_status_for, get_warehouse_stock_quantities, resolve_request_warehouse
    from services.report_material_category import report_category_clause
    from models import master_data
    from services.stock_query_filters import build_stock_material_query, get_stock_query_filters
    warehouse, error = resolve_request_warehouse(args, allow_default=False)
    if error:
        raise ValueError(error)
    quantities = get_warehouse_stock_quantities(warehouse)
    filters = get_stock_query_filters(args, inventory_alert_enabled=inventory_alert_enabled)
    materials = build_stock_material_query(
        filters, quantities, models=master_data,
        alert_status=_alert_status_for, category_clause=report_category_clause,
    ).all()
    return warehouse, materials, quantities


def resolve_stock_print_template(args, static_folder):
    """Validate an explicit choice without silently replacing the requested template."""
    from models import ExcelPrintTemplate
    from print_fill import template_file_abspath
    raw_id = (args.get('template_id') or '').strip()
    query = ExcelPrintTemplate.query.filter_by(
        target_type='list', target_code='stock_query', template_type='excel')
    if raw_id:
        if not raw_id.isdecimal() or len(raw_id) > 18 or int(raw_id) <= 0:
            raise ValueError('所选打印模板无效，请重新选择')
        template = query.filter_by(id=int(raw_id)).first()
        if template is None:
            raise ValueError('所选模板不存在或不属于库存查询，请重新选择')
    else:
        template = query.filter_by(is_default=True).first() or query.order_by(
            ExcelPrintTemplate.updated_at.desc()).first()
    if template is None:
        return None, None
    candidate = template_file_abspath(template.excel_template_path, static_folder)
    candidate = Path(candidate) if candidate else None
    if candidate and candidate.is_file():
        return template, candidate
    if raw_id:
        raise ValueError('所选打印模板文件不存在或不可用，请修复或重新选择模板')
    return None, None


def stock_print_rows(warehouse, materials, quantities, include_prices=True):
    """Keep legacy stock template keys, withholding price values when disabled."""
    rows = []
    for material in materials:
        stock = quantities.get(material.id, 0)
        price = material.price or 0
        rows.append(dict(warehouse=warehouse.name or '', code=material.code or '',
            brand=material.brand or '', name=material.name or '', spec=material.spec or '',
            unit=material.unit.name if material.unit else '', stock=stock, quantity=stock,
            price=price if include_prices else '', amount=stock * price if include_prices else ''))
    return rows


def stock_print_columns():
    """Keep the existing stock namespace column keys for the in-memory default."""
    from doc_print_excel import TABLE_EXCEL_PRINT_TYPES
    return [{'field': key, 'title': title}
        for title, key, _width in TABLE_EXCEL_PRINT_TYPES['stock_query']['sheets'][0]['columns']]


def remove_builtin_stock_price_columns(workbook, template_path):
    """Filter only the built-in output copy, retaining custom layouts and valid merges."""
    if not template_path or Path(template_path).name != 'builtin_stock_query_default.xlsx':
        return
    for sheet in workbook.worksheets:
        columns = {cell.column for row in sheet for cell in row
                   if isinstance(cell.value, str) and
                   any(token in cell.value for token in ('{item.price}', '{item.amount}'))}
        if not columns:
            continue
        merges = [merged.bounds for merged in sheet.merged_cells.ranges]
        for merged in list(sheet.merged_cells.ranges):
            sheet.unmerge_cells(str(merged))
        for column in sorted(columns, reverse=True):
            sheet.delete_cols(column)
        for left, top, right, bottom in merges:
            remaining = [column for column in range(left, right + 1) if column not in columns]
            if not remaining:
                continue
            new_left = remaining[0] - sum(column < remaining[0] for column in columns)
            new_right = remaining[-1] - sum(column < remaining[-1] for column in columns)
            if new_left != new_right or top != bottom:
                sheet.merge_cells(start_row=top, end_row=bottom, start_column=new_left, end_column=new_right)


def build_stock_excel_print(title, rows, include_prices=True, template_path=None):
    """Fill selected or built-in stock layouts in memory, matching browser row expansion."""
    import io
    from datetime import date
    from types import SimpleNamespace
    from openpyxl import load_workbook
    from doc_print_excel import generate_report_builtin_template
    from print_fill import _Filler, validate_template_file
    from services.report_print_preview import (MAX_PREVIEW_ROWS, MAX_PREVIEW_CELLS,
        _fill_sheet, strip_price_placeholders_from_sheet, visible_report_data)
    if len(rows) > MAX_PREVIEW_ROWS:
        raise ValueError('当前结果超过模板打印上限（5000 行），请缩小筛选范围')
    full_columns = stock_print_columns()
    columns, rows = visible_report_data(full_columns, rows, include_prices)
    if template_path:
        path = Path(template_path)
        if not path.is_file():
            raise ValueError('所选打印模板文件不存在')
        if path.stat().st_size > 10 * 1024 * 1024:
            raise ValueError('打印模板文件过大，请精简模板')
        raw = path.read_bytes()
    else:
        raw = generate_report_builtin_template(title, columns).getvalue()
    from print_display import _field_paths
    item_fields = _field_paths('item', columns=[column['field'] for column in full_columns])
    error = validate_template_file(raw, item_fields=item_fields)
    if error:
        raise ValueError(error)
    workbook = load_workbook(io.BytesIO(raw), keep_links=False)
    if not include_prices:
        remove_builtin_stock_price_columns(workbook, template_path)
    order = SimpleNamespace(title=title, operator=SimpleNamespace(username=''),
        total_amount=sum(float(row.get('amount') or 0) for row in rows) if include_prices else '')
    try:
        if len(workbook.worksheets) > 10:
            raise ValueError('模板工作表过多，请精简模板')
        items = [SimpleNamespace(**row) for row in rows]
        for sheet in workbook.worksheets:
            if sheet.sheet_state != 'visible':
                continue
            if (sheet.max_row + max(0, len(items) - 1)) * sheet.max_column > MAX_PREVIEW_CELLS:
                raise ValueError('展开后的打印内容过大，请缩小筛选范围')
            if not include_prices:
                strip_price_placeholders_from_sheet(sheet)
            _fill_sheet(sheet, _Filler(order, items, date.today().isoformat(), item_fields=item_fields))
            if sheet.max_row * sheet.max_column > MAX_PREVIEW_CELLS:
                raise ValueError('打印内容过大，请缩小筛选范围')
        output = io.BytesIO()
        workbook.save(output)
        output.seek(0)
        return output
    finally:
        workbook.close()
