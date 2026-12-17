"""物料表单载荷和调整明细。"""

from core.settings import price_dimension_enabled
from services.stock_primitives import get_warehouse_stock_quantities


def serialize_material_with_stock(material, warehouse, stock_map=None, *, quantity_only=False):
    """单据页物料序列化：stock 改为单据仓库口径（审计 B11/A11）。

    旧 serialize_material 给的是全局 Material.stock，多仓下前端看到合计库存、
    会放行超量，提交时才被仓库级校验拒绝。warehouse=None 时保持全局口径。

    stock_map 必须由调用方**只算一次**传进来（1300 物料逐条重算会导致单据页
    16 秒级卡死，2026-10-18 实测 out_order/add 16015ms）；不传时才自己查。
    """
    from utils import serialize_material
    data = serialize_material(material, quantity_only=quantity_only)
    if stock_map is None and warehouse is not None:
        stock_map = get_warehouse_stock_quantities(warehouse)
    if stock_map is not None:
        data['stock'] = float(stock_map.get(material.id, 0) or 0)
    return data


def serialize_material_without_stock(material):
    """无单据仓库上下文的选料页（采购申请/采购单）：不展示库存（用户 2026-10-18 拍板）。

    这些页面没有"单据仓库"，展示全局合计会误导（多仓下 A 仓做单看到 A+B+C+D），
    因此直接从序列化结果移除 stock 字段，由人工判断数量，避免前端放行超量。
    """
    from utils import serialize_material
    data = serialize_material(material, quantity_only=not price_dimension_enabled())
    data.pop('stock', None)
    return data


def _serialize_adjustment_item_for_form(item, stock_map):
    """Serialize adjustment detail rows for the table editor."""
    material = item.material
    unit_name = ''
    if item.unit:
        unit_name = item.unit.name or ''
    elif material and material.unit:
        unit_name = material.unit.name or ''
    return {
        'id': item.id,
        'material_id': item.material_id,
        'code': material.code if material else '',
        'name': material.name if material else '',
        'spec': material.spec if material else '',
        'unit': unit_name,
        'stock': float(stock_map.get(item.material_id, 0) or 0),
        'quantity': abs(float(item.quantity or 0)),
        'location': item.location or '',
        'reason': item.reason or '',
    }
