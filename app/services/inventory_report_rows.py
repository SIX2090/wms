"""库存明细的分仓行集、列定义、类别/供应商/零库存筛选与报表构建。库存量只读取现有分仓查询。"""
from core.settings import inventory_alert_enabled as _core_inventory_alert_enabled
from models import Material, MaterialCategory, Supplier, Unit, Warehouse
from services.report_filters import (
    _hide_report_prices,
    _material_filter_clause,
    _safe_float,
    _supplier_filter_clause,
)
from services.report_material_category import report_material_scope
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
    # BUG-2026-09-07-015：只取展示列，不实例化整批物料及关联对象。
    # 三个多对一关系各关联一次，保留无分类、单位或供应商的物料。
    query = (Material.query.with_entities(
        Material.id, Material.code, Material.name, Material.spec, Material.storage_location,
        Material.price, Material.min_stock, Material.max_stock,
        MaterialCategory.name.label('category_name'), Unit.name.label('unit_name'),
        Supplier.name.label('supplier_name'),
    ).outerjoin(Material.category).outerjoin(Material.unit).outerjoin(Material.supplier)
        .order_by(Material.code.asc(), Material.id.asc()))
    material_scope = report_material_scope(filters)
    if material_scope is not None:
        query = query.filter(material_scope)
    if filters['supplier_id']:
        query = query.filter(Material.supplier_id == filters['supplier_id'])
    supplier_clause = _supplier_filter_clause(filters.get('supplier'))
    if supplier_clause is not None:
        query = query.filter(supplier_clause)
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
            'category': material.category_name or '',
            'unit': material.unit_name or '',
            'supplier': material.supplier_name or '',
            'stock': stock,
            'storage_location': (material.storage_location or '').strip(),
            'price': price,
            'stock_value': stock * price,
            'min_stock': _safe_float(material.min_stock),
            'max_stock': _safe_float(material.max_stock),
        })
    return rows


def _inventory_columns(*, alert_enabled_fn=None):
    check_alert = _core_inventory_alert_enabled if alert_enabled_fn is None else alert_enabled_fn
    columns = [
        {'field': 'code', 'title': '物料编码'},
        {'field': 'name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'category', 'title': '分类'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'supplier', 'title': '供应商'},
        {'field': 'stock', 'title': '当前库存'},
        {'field': 'storage_location', 'title': '库位'},
        {'field': 'price', 'title': '单价', 'type': 'money'},
        {'field': 'stock_value', 'title': '库存金额', 'type': 'money'},
        {'field': 'max_stock', 'title': '最高库存'},
    ]
    if check_alert():
        columns.insert(-1, {'field': 'min_stock', 'title': '最低库存'})
    return columns


def _build_inventory_report(filters, *, alert_enabled_fn=None, columns_fn=None, collect_rows_fn=None):
    row_collector = _collect_inventory_rows if collect_rows_fn is None else collect_rows_fn
    rows = row_collector(filters)
    quantities = {}
    for row in rows:
        unit = row['unit'] or '未设单位'
        quantities[unit] = quantities.get(unit, 0) + row['stock']
    summary = {
        'count': len(rows),
        'quantity': next(iter(quantities.values()), 0) if len(quantities) <= 1 else None,
        'unit_totals': [{'unit': unit, 'quantity': qty} for unit, qty in sorted(quantities.items())],
    }
    include_prices = filters.get('include_prices', True)
    if include_prices:
        summary['amount'] = sum(row['stock_value'] for row in rows)
    base_columns = (
        columns_fn()
        if columns_fn is not None
        else _inventory_columns(alert_enabled_fn=alert_enabled_fn)
    )
    columns, rows = _hide_report_prices(base_columns, rows, include_prices)
    return columns, rows, summary
