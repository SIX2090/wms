"""单据选仓校验与历史仓库可选范围。"""

from db import db
from models import SalesOrder, Warehouse
from services.stock_primitives import resolve_active_sales_warehouse
from services.warehouse_identity import resolve_warehouse_text


def _initial_warehouse_page(args):
    """Only shell navigation may preselect a warehouse. Empty filters are still a query."""
    return set(args) <= {'embedded', 'mobile'}


def get_warehouse_query_options():
    """Include inactive warehouses when filtering historical documents."""
    return Warehouse.query.order_by(Warehouse.code.asc(), Warehouse.id.asc()).all()


def validate_sales_warehouse(value=None, warehouse_id=None):
    warehouse = resolve_active_sales_warehouse(value, warehouse_id)
    if not warehouse:
        return None, '请选择有效且启用的发货仓库'
    return warehouse, None


def resolve_active_inventory_warehouse(value=None, warehouse_id=None):
    """Resolve an inventory warehouse (调拨/盘点/调整/普通出库) by ID, name, or code.

    INV-AUDIT-005：与销售仓库解析对称，但语义为"库存单据仓库"。
    - warehouse_id 优先解析为整数主键；
    - 否则用 value（仓库名或编码）匹配 Warehouse.name / Warehouse.code；
    - 必须存在且 status='active' 才返回，否则返回 None。
    - 未提供 value 与 warehouse_id 时返回 None（不自动回退默认仓库；
      回退由调用方决定，避免在多个分支重复默认仓逻辑）。
    """
    if warehouse_id:
        try:
            warehouse = db.session.get(Warehouse, int(warehouse_id))
        except (TypeError, ValueError):
            warehouse = None
        if warehouse and (warehouse.status or 'active') == 'active':
            return warehouse
        return None
    normalized = (value or '').strip()
    if not normalized:
        return None
    warehouse = resolve_warehouse_text(normalized)
    return warehouse if warehouse and warehouse.status == 'active' else None


def validate_inventory_warehouse(value=None, warehouse_id=None):
    """Validate a non-sales inventory warehouse, returning (warehouse, error).

    INV-AUDIT-005：调拨/盘点/调整/普通出库统一仓库存在性 + active 校验。
    返回的 warehouse 已确认 active，调用方仍需用 warehouse.name 写入单据
    字段以兼容历史字符串字段。
    """
    warehouse = resolve_active_inventory_warehouse(value, warehouse_id)
    if not warehouse:
        if value or warehouse_id:
            return None, f'仓库不存在或已停用：{value or warehouse_id}'
        return None, '请选择有效且启用的仓库'
    if (warehouse.status or 'active') != 'active':
        return None, f'仓库 [{warehouse.name}] 已停用'
    return warehouse, None


def validate_sales_outbound_warehouse(outbound):
    """Validate the canonical warehouse and every linked sales source row."""
    warehouse, error = validate_sales_warehouse(outbound.warehouse)
    if error:
        return None, error
    if outbound.source_sales_order_id:
        source_order = db.session.get(SalesOrder, outbound.source_sales_order_id)
        if source_order and source_order.warehouse_id and source_order.warehouse_id != warehouse.id:
            return None, '销售出库仓库必须与来源销售订单一致'
    for item in outbound.items:
        source_item = item.source_sales_order_item
        source_order = source_item.sales_order if source_item else None
        if source_order and source_order.warehouse_id and source_order.warehouse_id != warehouse.id:
            return None, '销售出库明细包含跨仓库来源，不能完成出库'
    outbound.warehouse = warehouse.name
    return warehouse, None
