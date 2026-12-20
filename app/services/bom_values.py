"""普通产品 BOM 检索和成本口径。"""

import math

from sqlalchemy.orm import selectinload

from db import db
from models import BOM, BOMItem, Material
from services.master_filters import _get_master_list_filters, _status_from_master_keyword
from core.settings import price_dimension_enabled
from utils import round_money_product, round_to_2_decimals


def _bom_recorded_values_known(item):
    values = (item.quantity, item.unit_cost, item.total_cost)
    return (all(value is not None and math.isfinite(value) for value in values)
            and item.quantity > 0 and item.unit_cost >= 0 and item.total_cost >= 0)


def _bom_query_from_args():
    search, status_filter, sort_by, sort_order = _get_master_list_filters()
    allowed_sorts = {'bom_no', 'product_code', 'product_name', 'version', 'level', 'status', 'total_cost', 'created_at'}
    if sort_by not in allowed_sorts or (sort_by == 'total_cost' and not price_dimension_enabled()):
        sort_by = 'created_at'
    query = BOM.query.options(selectinload(BOM.items).joinedload(BOMItem.material))
    if search:
        search_like = f'%{search}%'
        status_from_search = _status_from_master_keyword(search)
        conditions = [
            BOM.bom_no.like(search_like),
            BOM.product_code.like(search_like),
            BOM.product_name.like(search_like),
            BOM.version.like(search_like),
            BOM.remark.like(search_like),
            Material.code.like(search_like),
            Material.name.like(search_like),
            Material.spec.like(search_like),
        ]
        if status_from_search:
            conditions.append(BOM.status == status_from_search)
        query = query.outerjoin(BOMItem, BOMItem.bom_id == BOM.id).outerjoin(Material, BOMItem.material_id == Material.id).filter(db.or_(*conditions)).distinct()
    if status_filter in ('active', 'inactive'):
        query = query.filter(BOM.status == status_filter)
    sort_col = getattr(BOM, sort_by, BOM.created_at)
    query = query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc())
    return query, {'search': search, 'status': status_filter}, sort_by, sort_order


def calculate_bom_cost_value(bom, refresh_unit_cost=True, *, preserve_recorded_costs=False):
    from services.stock_unit_guard import require_stock_unit
    for item in bom.items:
        if item.material:
            require_stock_unit(item.material, item.unit_id)
    total_cost = 0
    for item in bom.items:
        if preserve_recorded_costs and not refresh_unit_cost:
            if _bom_recorded_values_known(item):
                total_cost += item.total_cost
                continue
        if refresh_unit_cost:
            item.unit_cost = (item.material.price if item.material else 0) or 0
        else:
            item.unit_cost = item.unit_cost or 0
        item.total_cost = round_money_product(item.quantity or 0, item.unit_cost)
        total_cost += item.total_cost
    bom.total_cost = round_to_2_decimals(total_cost)
    return bom.total_cost
