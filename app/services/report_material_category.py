"""库存报表共用的物料分类与档案库位筛选。"""
import re

from sqlalchemy import and_, func, select

# 周转率报表通过 turnover_filters 单独解析分类和标准周转天数。
CATEGORY_FILTER_REPORTS = frozenset({
    'inventory', 'inventory_aging', 'warehouse_monthly', 'material_movement', 'summary',
})


def parse_report_category(args):
    from services.stock_primitives import ReportFilterError

    category_id = (args.get('category_id') or '').strip()
    if category_id and category_id != 'uncategorized' and (
            not re.fullmatch(r'[0-9]{1,19}', category_id) or not 0 < int(category_id) < 2**63):
        raise ReportFilterError('请选择有效的物料分类')
    return category_id


def report_material_scope(filters):
    """只限定物料档案，分仓归属和库存流水仍按报表原规则处理。"""
    from models import Material

    category = report_category_clause(filters.get('category_id'))
    keyword = (filters.get('storage_location') or '').strip()
    if filters.get('storage_location_empty'):
        location = func.trim(func.coalesce(Material.storage_location, ''), ' \t\r\n　') == ''
    elif keyword:
        location = Material.storage_location.icontains(keyword, autoescape=True)
    else:
        return category
    return and_(category, location) if category is not None else location


def report_category_clause(category_id):
    from models import Material, MaterialCategory

    if not category_id:
        return None
    if category_id == 'uncategorized':
        return Material.category_id.is_(None)
    tree = select(MaterialCategory.id).where(MaterialCategory.id == int(category_id)).cte(recursive=True)
    tree = tree.union(select(MaterialCategory.id).join(tree, MaterialCategory.parent_id == tree.c.id))
    return Material.category_id.in_(select(tree.c.id))
