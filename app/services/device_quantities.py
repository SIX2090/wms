"""Quantity rules for equipment recorded by the unit 台 or by device identity."""
from decimal import Decimal, InvalidOperation


def check_device_quantity(material, quantity, *, serialized=False, unit_hint=None):
    """Check quantity before currency or inventory precision handling.

    The caller still checks sign, availability and document state. Signed
    adjustments and zero counts use the same whole-number rule.
    """
    unit = getattr(getattr(material, 'unit', None), 'name', '') or unit_hint
    category = getattr(getattr(material, 'category', None), 'name', '')
    if not serialized and str(unit or '').strip() != '台' and category not in ('配电柜', '配电箱'):
        return
    try:
        amount = Decimal(str(quantity))
    except InvalidOperation:
        amount = Decimal('NaN')
    if not amount.is_finite() or amount != amount.to_integral_value():
        raise ValueError('设备数量必须为整台，请输入整数。')
    if serialized and amount != 1:
        raise ValueError('每个箱体编号的数量固定为 1 台')


def equipment_document_error(order):
    """Recheck pending legacy documents before posting, including batch actions."""
    for index, item in enumerate(order.items, 1):
        try:
            check_device_quantity(item.material, item.quantity,
                                  serialized=bool(getattr(item, 'box_no', None)
                                                  or getattr(item, 'sales_equipment_id', None)))
        except ValueError as error:
            return f'{order.order_no} 第 {index} 行数量 {item.quantity}，{error}请核对原明细'
    return None


def device_line_error(material, raw, index, *, document='', code='', name='', unit='', serialized=False):
    try:
        check_device_quantity(material, raw, serialized=serialized, unit_hint=unit)
    except ValueError as exc:
        code = getattr(material, 'code', None) or code
        name = getattr(material, 'name', None) or name
        return f'{document} 第{index}行，{code} {name}，数量 {raw}：{str(exc).rstrip("。")}，请修改后重新保存。'
    return None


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
