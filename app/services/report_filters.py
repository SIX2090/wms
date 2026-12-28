"""报表查询与采购实收共用的仓库、物料及供应商条件。"""
from sqlalchemy import func, select

from db import db
from models import Customer, Material, StockTransaction, Supplier, Warehouse
from services.print_report_values import visible_report_data
from services.stock_primitives import ReportFilterError, _warehouse_location_filter_values, resolve_inventory_warehouse_id
from services.warehouse_identity import warehouse_aliases


def _keyword_tokens(keyword):
    return [token for token in str(keyword or '').split() if token]


def _material_filter_clause(keyword):
    clauses = []
    for token in _keyword_tokens(keyword):
        clauses.append(db.or_(
            Material.code.icontains(token, autoescape=True),
            Material.name.icontains(token, autoescape=True),
            Material.spec.icontains(token, autoescape=True),
        ))
    return db.and_(*clauses) if clauses else None


def _supplier_filter_clause(keyword):
    clauses = []
    for token in _keyword_tokens(keyword):
        clauses.append(db.or_(
            Supplier.code.icontains(token, autoescape=True),
            Supplier.name.icontains(token, autoescape=True),
        ))
    return db.and_(*clauses) if clauses else None


def _document_warehouse_scope(model, filters):
    """单据表仓库过滤的唯一入口（R6 收口，2026-09-25）。

    此前报表链路有 7 处手写 `match_any = [X.warehouse == filters['warehouse']]`
    重复片段，是「仓库」根因（台账 198 次，第一大来源）反复复发的温床：
    修一处漏一处。现统一委托 services.warehouse_scope.document_warehouse_filter。

    返回 SQLAlchemy 条件；无条件时返回 None，调用方须跳过过滤
    （不得改成 filter(True) 之类的等价写法，以免语义漂移）。
    """
    from services.warehouse_scope import _posted_order_warehouse_clause, document_warehouse_filter

    posted_order = getattr(model, '__tablename__', None) in ('in_order', 'out_order')
    warehouse_id = filters.get('warehouse_id')
    warehouse = None
    if warehouse_id:
        warehouse = db.session.execute(
            select(Warehouse.id, Warehouse.name, Warehouse.code)
            .where(Warehouse.id == warehouse_id)).one_or_none()
        if warehouse is None:
            return db.false()
    elif posted_order:
        # 只读助手仍有使用名称、编码的旧入口。没有档案时沿用历史文本查询。
        keys = {v.strip() for v in (filters.get('warehouse'), filters.get('warehouse_code')) if v and v.strip()}
        if keys:
            matches = db.session.execute(select(Warehouse.id, Warehouse.name, Warehouse.code).where(
                db.or_(Warehouse.name.in_(keys), Warehouse.code.in_(keys)))).all()
            if len(matches) > 1:
                raise ReportFilterError('仓库名称与编码归属待核，请先核对仓库档案')
            warehouse = matches[0] if matches else None
    if warehouse is not None:
        aliases = warehouse_aliases(warehouse)
        if set(aliases) != {v.strip() for v in (warehouse.name, warehouse.code) if v and v.strip()}:
            raise ReportFilterError('仓库名称与其他仓库编码重名，历史单据归属待核，请先核对仓库档案')
        if posted_order:
            return _posted_order_warehouse_clause(model, warehouse.id, aliases)
        return model.warehouse.in_(aliases)
    return document_warehouse_filter(
        model, filters.get('warehouse'), filters.get('warehouse_code'))


def _sort_rows(rows, sort_field, sort_order):
    if not sort_field or not rows or sort_field not in rows[0]:
        return rows

    def sort_key(row):
        value = row.get(sort_field)
        if value is None:
            return (1, '')
        if isinstance(value, (int, float)):
            return (0, value)
        return (0, str(value).lower())

    return sorted(rows, key=sort_key, reverse=(sort_order == 'desc'))


def _warehouse_scoped_txn_condition(filters):
    """按仓库过滤 StockTransaction 的 SQL 条件（台账/月报/库存汇总共用口径）。

    返回 (loc_names, condition, warehouse_id)：
    - 未选仓库或单仓库：([], None, None)——不按仓库过滤。单仓库时全部流水必属该仓库
      （含历史空 location 流水，BUG-2026-08-27-002 口径）。
    - 多仓库：loc_names 为归属唯一的仓库名、编码或库位名，
      warehouse_id = 所选仓库主键。C-2026-08-27（治本）：condition 优先走
      warehouse_id 外键精确命中（B 步骤后新流水与已回填历史行），未回填行
      （warehouse_id IS NULL）退回 location 字符串兜底，并放行空 location 流水
      （BUG-2026-08-27-003/004），由调用方用 _filter_txn_list_by_warehouse_scope
      按来源单据仓库归属过滤。仓库解析失败（wid=None）时整体降级为 location 口径。

    台账与月报此前各持一份过滤逻辑、多次修复漏改一处（BUG-2026-08-27-004 的直接起因），
    现统一收拢到本函数，改口径只改这里。
    """
    if not (filters.get('warehouse') or filters.get('warehouse_id')):
        return [], None, None
    if Warehouse.query.count() == 1:
        return [], None, None
    wid = resolve_inventory_warehouse_id(
        filters.get('warehouse_id') or filters.get('warehouse') or filters.get('warehouse_code'))
    loc_names = _warehouse_location_filter_values(wid, filters.get('warehouse'), filters.get('warehouse_code'))
    if not loc_names and wid is None:
        return [], None, None
    if wid is not None:
        # C-2026-08-27：外键精确命中优先；未回填行退回 location 字符串兜底。
        condition = db.or_(
            StockTransaction.warehouse_id == wid,
            db.and_(
                StockTransaction.warehouse_id.is_(None),
                db.or_(
                    func.trim(StockTransaction.location).in_(loc_names),
                    StockTransaction.location.is_(None),
                    func.trim(StockTransaction.location) == '',
                ),
            ),
        )
    else:
        condition = db.or_(
            func.trim(StockTransaction.location).in_(loc_names),
            StockTransaction.location.is_(None),
            StockTransaction.location == '',
        )
    return loc_names, condition, wid


def _safe_float(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def sort_report_rows(report_type, rows, sort_field, sort_order):
    """按报表类型执行行排序；库存台账强依赖时间顺序与累计结存，禁止打乱行序。"""
    if report_type == 'ledger':
        return rows
    return _sort_rows(rows, sort_field, sort_order)


def _paginate_rows(rows, page, page_size):
    start = (page - 1) * page_size
    end = start + page_size
    return rows[start:end]


def _statement_scope_ready(filters):
    return bool(filters.get('all_warehouses') or filters.get('warehouse_id') or filters.get('warehouse'))


def _parse_positive_int(value, default):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _hide_report_prices(columns, rows, include_prices):
    if include_prices:
        return columns, rows
    return visible_report_data(columns, rows, include_prices=False)


def _material_matches(material, keyword):
    if not keyword:
        return True
    if material is None:
        return False
    haystack = ' '.join(
        str(part or '').lower()
        for part in (material.code, material.name, material.spec)
    )
    return all(token.lower() in haystack for token in keyword.split() if token)


def _supplier_matches(supplier, keyword):
    if not keyword:
        return True
    if supplier is None:
        return False
    haystack = ' '.join(
        str(part or '').lower()
        for part in (supplier.code, supplier.name)
    )
    return all(token.lower() in haystack for token in keyword.split() if token)


def _within_date_range(value, start_date=None, end_date=None):
    if value is None:
        return False
    if start_date and value < start_date:
        return False
    if end_date and value > end_date:
        return False
    return True


def _customer_like_clause(customer_relation, token):
    return customer_relation.has(db.or_(
        Customer.name.icontains(token, autoescape=True),
        Customer.code.icontains(token, autoescape=True),
    ))


def _scope_statement_query(query, header, item_model, filters):
    if not filters.get('all_warehouses'):
        clause = _document_warehouse_scope(header, filters)
        if clause is not None:
            query = query.filter(clause)
    if filters.get('start_date'):
        query = query.filter(header.date >= filters['start_date'])
    if filters.get('end_date'):
        query = query.filter(header.date <= filters['end_date'])
    if filters.get('material_id'):
        query = query.filter(item_model.material_id == filters['material_id'])
    material_clause = _material_filter_clause(filters.get('material_code'))
    if material_clause is not None:
        query = query.filter(material_clause)
    return query
