"""Quantity rules for equipment recorded by the unit 台 or by device identity."""
from decimal import Decimal, InvalidOperation


def load_quantity_materials(session, values, *, by_code=False):
    """整单装入数量校验所需的单位和分类，停用状态及是否沿用历史行仍由调用方判断。"""
    if not values:
        return {}
    from sqlalchemy.orm import joinedload
    from models.master_data import Material
    from services.query_batches import iter_id_batches

    column = Material.code if by_code else Material.id
    query = session.query(Material).options(joinedload(Material.unit), joinedload(Material.category))
    return {(m.code if by_code else m.id): m for batch in iter_id_batches(values)
            for m in query.filter(column.in_(batch))}


def requires_whole_quantity(material, *, unit_hint=None):
    """批量查料预检和服务端过账共用整台判据，箱号另由单据行判断。"""
    unit = getattr(getattr(material, 'unit', None), 'name', '') or unit_hint
    category = getattr(getattr(material, 'category', None), 'name', '')
    return str(unit or '').strip() == '台' or category in ('配电柜', '配电箱')


def check_device_quantity(material, quantity, *, serialized=False, unit_hint=None):
    """Check quantity before currency or inventory precision handling.

    The caller still checks sign, availability and document state. Signed
    adjustments and zero counts use the same whole-number rule.
    """
    if not serialized and not requires_whole_quantity(material, unit_hint=unit_hint):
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


def device_quantity_error(material, raw, *, serialized=False, unit_hint=None):
    """校验单个物料数量是否符合整台规则，失败返回中文错误文本，通过返回 None。"""
    try:
        check_device_quantity(material, raw, serialized=serialized, unit_hint=unit_hint)
    except ValueError as exc:
        return str(exc)
    return None
