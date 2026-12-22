"""库存明细的分仓行集和类别、供应商、零库存筛选。库存量只读取现有分仓查询。"""
from sqlalchemy.orm import selectinload

from models import Material, Warehouse
from services.report_filters import _material_filter_clause, _safe_float, _supplier_filter_clause
from services.report_material_category import report_category_clause
from services.stock_primitives import get_warehouse_stock_quantities
from utils import STOCK_COMPARE_EPSILON


def _collect_inventory_rows(filters):
    # BUG-2026-08-02-014：AGENTS.md 报表仓库必填，无仓库不返回数据
    if not filters.get('warehouse_id') and not filters.get('warehouse'):
        return []
    # BUG-2026-08-17-00X：库存报表按仓库级口径展示（与库存查询一致），
    # 不再使用跨仓的 Material.stock 全局数。
    warehouse = None
    if filters.get('warehouse_id'):
        warehouse = Warehouse.query.get(filters['warehouse_id'])
    warehouse_stock_map = get_warehouse_stock_quantities(warehouse) if warehouse else {}
    # BUG-2026-09-07-015：category/unit/supplier 三个 many-to-one 关系此前靠懒加载，
    # 物料分属不同供应商时逐行触发查询（实测 2000 物料 → 2008 条 SQL，0.38s）。
    # 统一 selectinload 预加载；用 selectinload 而非 joinedload，避免与下方
    # supplier 关键词筛选的 join(Material.supplier) 产生连接冲突。
    query = Material.query.options(
        selectinload(Material.category),
        selectinload(Material.unit),
        selectinload(Material.supplier),
    ).order_by(Material.code.asc(), Material.id.asc())
    category_clause = report_category_clause(filters.get('category_id'))
    if category_clause is not None:
        query = query.filter(category_clause)
    if filters['supplier_id']:
        query = query.filter(Material.supplier_id == filters['supplier_id'])
    supplier_clause = _supplier_filter_clause(filters.get('supplier'))
    if supplier_clause is not None:
        query = query.join(Material.supplier).filter(supplier_clause)
    material_clause = _material_filter_clause(filters.get('material_code'))
    if material_clause is not None:
        query = query.filter(material_clause)

    rows = []
    for material in query.all():
        # BUG-2026-10-26-001：行集也按本仓库存记录筛选；有记录但净额为零仍保留。
        if material.id not in warehouse_stock_map:
            continue
        stock = _safe_float(warehouse_stock_map.get(material.id) or 0)
        price = _safe_float(material.price)
        # BUG-2026-08-18-00X：hide_zero 选项过滤掉库存为 0 的行
        if filters.get('hide_zero') and abs(stock) < STOCK_COMPARE_EPSILON:
            continue
        rows.append({
            'code': material.code or '',
            'name': material.name or '',
            'spec': material.spec or '',
            'category': material.category.name if material.category else '',
            'unit': material.unit.name if material.unit else '',
            'supplier': material.supplier.name if material.supplier else '',
            'stock': stock,
            'price': price,
            'stock_value': stock * price,
            'min_stock': _safe_float(material.min_stock),
            'max_stock': _safe_float(material.max_stock),
        })
    return rows
