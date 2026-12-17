"""Sheet import adapter for the shared equipment quantity policy."""
from services.device_quantities import device_line_error


def import_quantity_error(sheet, columns, document):
    """Validate raw cells before importers round values or create master data."""
    from models import Material
    from sqlalchemy.orm import joinedload

    keys = [key for key in ('quantity', 'actual_stock', 'scrap_quantity') if key in columns]
    if not keys or 'material_code' not in columns:
        return None

    def cell(row, key):
        index = columns.get(key)
        return str(row[index]).strip() if index is not None and row[index] is not None else ''

    codes = {cell(row, 'material_code') for row in sheet.iter_rows(min_row=2, values_only=True)}
    codes = sorted(codes - {''})
    materials = {}
    for offset in range(0, len(codes), 500):
        query = Material.query.options(joinedload(Material.unit), joinedload(Material.category))
        materials.update((m.code, m) for m in query.filter(Material.code.in_(codes[offset:offset + 500])))
    for number, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), 2):
        code = cell(row, 'material_code')
        if not code:
            continue
        for key in keys:
            raw = cell(row, key)
            if not raw:
                continue
            error = device_line_error(
                materials.get(code), raw, number, document=document + ' ' + cell(row, 'order_no'),
                code=code, name=cell(row, 'material_name'), unit=cell(row, 'unit'),
                serialized=bool(cell(row, 'box_no') or cell(row, 'replacement_box_no')))
            if error:
                return error
    return None
