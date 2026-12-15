"""Common inventory list and full-print selection. No HTTP or pagination policy."""
from db import db


def get_stock_query_filters(args):
    """Normalize the existing inventory-list filters for both screen and print."""
    from app import inventory_alert_enabled
    sort_by = args.get('sort', 'code')
    sort_order = args.get('order', 'asc')
    allowed_sorts = {'code', 'name', 'spec', 'stock', 'min_stock', 'price', 'created_at', 'category_id', 'supplier_id'}
    if sort_by not in allowed_sorts:
        sort_by = 'code'
    if sort_order not in ('asc', 'desc'):
        sort_order = 'asc'
    stock_filter = (args.get('stock_filter') or '').strip()
    if stock_filter not in ('low', 'normal') or not inventory_alert_enabled():
        stock_filter = ''
    raw_category = (args.get('category_id') or '').strip()
    if raw_category == 'uncategorized':
        category_id = 'uncategorized'
    else:
        parsed_cat = args.get('category_id', type=int)
        category_id = parsed_cat if (parsed_cat and parsed_cat > 0) else ''
    return {
        'search': (args.get('search') or '').strip(),
        'category_id': category_id,
        'stock_filter': stock_filter,
        'sort': sort_by,
        'order': sort_order,
    }


def build_stock_material_query(filters, warehouse_stock_map):
    """Reuse list candidates/order; callers choose pagination or the full result."""
    from sqlalchemy.orm import joinedload
    from app import Material, Supplier, MaterialCategory, Unit, _alert_status_for

    def _base_query(with_options):
        q = Material.query
        if with_options:
            q = q.options(joinedload(Material.unit), joinedload(Material.category), joinedload(Material.supplier))
        if filters['search']:
            search_like = f"%{filters['search']}%"
            q = q.filter(db.or_(
                Material.code.like(search_like), Material.name.like(search_like),
                Material.spec.like(search_like), Material.purpose.like(search_like),
                Supplier.name.like(search_like), MaterialCategory.name.like(search_like),
                Unit.name.like(search_like),
            )).outerjoin(Supplier, Material.supplier_id == Supplier.id).outerjoin(
                MaterialCategory, Material.category_id == MaterialCategory.id
            ).outerjoin(Unit, Material.unit_id == Unit.id)
        if filters['category_id']:
            from services.report_material_category import report_category_clause
            cat_clause = report_category_clause(filters['category_id'])
            if cat_clause is not None:
                q = q.filter(cat_clause)
        return q

    query = _base_query(True)
    if filters['stock_filter']:
        # Preserve the warehouse helper's existing quantity and two-level alert
        # rules. Normal includes disabled alerts; low includes low and danger.
        candidates = _base_query(False).with_entities(
            Material.id, Material.min_stock, Material.reorder_point).all()
        if filters['stock_filter'] == 'low':
            matched = [mid for mid, ms, rp in candidates
                       if _alert_status_for(warehouse_stock_map.get(mid) or 0, ms, rp)
                       in ('low', 'danger')]
        else:
            matched = [mid for mid, ms, rp in candidates
                       if _alert_status_for(warehouse_stock_map.get(mid) or 0, ms, rp)
                       not in ('low', 'danger')]
        hit = set(matched)
        miss = [mid for mid, _ms, _rp in candidates if mid not in hit]
        # Keep the smaller IN/complement, avoiding SQLite parameter limits.
        if len(matched) <= len(miss):
            query = query.filter(Material.id.in_(matched))
        else:
            query = query.filter(Material.id.notin_(miss))
    if filters['sort'] == 'stock':
        # PC-P1-07：按所选仓库实时库存排序，不再按全局 Material.stock 排序（A11/R2）
        nonzero = [
            (int(mid), float(qty))
            for mid, qty in (warehouse_stock_map or {}).items()
            if abs(float(qty or 0)) > 1e-9
        ]
        if nonzero:
            from sqlalchemy import case as sa_case
            chunk_exprs = [
                sa_case(dict(nonzero[i:i + 400]), value=Material.id, else_=0.0)
                for i in range(0, len(nonzero), 400)
            ]
            sort_expr = chunk_exprs[0]
            for extra_expr in chunk_exprs[1:]:
                sort_expr = sort_expr + extra_expr
        else:
            from sqlalchemy import literal as sa_literal
            sort_expr = sa_literal(0.0)
        return query.order_by(
            sort_expr.asc() if filters['order'] == 'asc' else sort_expr.desc(),
            Material.code.asc(),
        )
    sort_col = getattr(Material, filters['sort'], Material.code)
    return query.order_by(sort_col.asc() if filters['order'] == 'asc' else sort_col.desc())


# no-test:reason=路由注册辅助函数，能力由 stock_query_* 各路由测试覆盖
