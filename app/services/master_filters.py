"""基础资料列表与导出共用的筛选、排序和分类树。"""
from flask import request

from db import db
from models import Department, Warehouse


def build_category_tree_rows(categories, preserve_order=False):
    category_list = list(categories)
    by_parent = {}
    by_id = {cat.id: cat for cat in category_list}
    for cat in category_list:
        parent_id = cat.parent_id if cat.parent_id in by_id and cat.parent_id != cat.id else None
        by_parent.setdefault(parent_id, []).append(cat)

    for siblings in (() if preserve_order else by_parent.values()):
        siblings.sort(key=lambda item: ((item.code or '').lower(), (item.name or '').lower(), item.id))

    rows = []
    visited = set()

    def walk(parent_id, level, path):
        children = by_parent.get(parent_id, [])
        for index, cat in enumerate(children):
            if cat.id in visited:
                continue
            visited.add(cat.id)
            is_last = index == len(children) - 1
            branch_parts = []
            for ancestor_last in path:
                branch_parts.append('    ' if ancestor_last else '│   ')
            branch_parts.append('└─ ' if is_last else '├─ ')
            rows.append({
                'category': cat,
                'level': level,
                'branch': ''.join(branch_parts) if level > 0 else '',
                'has_children': bool(by_parent.get(cat.id)),
            })
            walk(cat.id, level + 1, path + [is_last])

    walk(None, 0, [])
    for cat in category_list:
        if cat.id not in visited:
            rows.append({'category': cat, 'level': 0, 'branch': '', 'has_children': bool(by_parent.get(cat.id))})
    return rows


def build_category_parent_options(categories, exclude_id=None):
    rows = build_category_tree_rows(categories)
    options = []
    for row in rows:
        cat = row['category']
        if exclude_id and cat.id == exclude_id:
            continue
        options.append({
            'id': cat.id,
            'label': f"{row['branch']}{cat.code} {cat.name}",
            'level': row['level'],
        })
    return options


def _status_from_master_keyword(keyword):
    keyword = str(keyword or '').strip().lower()
    active_terms = {'active', '启用', '正常', '激活'}
    inactive_terms = {'inactive', '停用', '禁用', '停用中'}
    if keyword in active_terms:
        return 'active'
    if keyword in inactive_terms:
        return 'inactive'
    return None


def _get_master_list_filters(default_sort='code'):
    """BUG-F02-01 修复：基础资料列表默认按 code 升序，方便人工查字典式浏览。
    历史默认是 created_at desc，每次进列表都是"最新创建在前"，不符合"按编码/名称查字典"的预期。
    """
    search = (request.args.get('search') or '').strip()
    status_filter = (request.args.get('status') or '').strip()
    sort_by = request.args.get('sort', default_sort)
    sort_order = request.args.get('order', 'asc')
    if sort_order not in ('asc', 'desc'):
        sort_order = 'asc'
    return search, status_filter, sort_by, sort_order


def _apply_simple_search(query, model, search, fields):
    if not search:
        return query
    search_like = f'%{search}%'
    return query.filter(db.or_(*(getattr(model, field).like(search_like) for field in fields)))


def _apply_master_order(query, model, sort_by, sort_order, allowed_sorts, default_sort='created_at'):
    if sort_by not in allowed_sorts:
        sort_by = default_sort
    sort_col = getattr(model, sort_by, getattr(model, default_sort))
    return query.order_by(sort_col.asc() if sort_order == 'asc' else sort_col.desc()), sort_by


def _apply_master_advanced_filters(query, model, fields, business_expr=None,
                                   date_field='created_at'):
    """基础资料列表/导出统一筛选入口（AI-WMS-FILTER-003）。

    在 _apply_simple_search 之上补三个维度：
      - search_field：把关键词限定到单个字段（编号/名称/联系人/电话/地址）
      - date_from / date_to：按 date_field 取闭区间（按天，含当天 23:59:59.999）
      - has_business：'yes' 有业务单据 / 'no' 从未发生业务（business_expr 由调用方给）

    调用约定：本函数已内部处理 search，调用方**不要**再叠加 _apply_simple_search，
    否则条件会重复。列表页与导出必须调用同一入口，避免「页面筛了、导出没筛」。

    返回 (query, filters)，filters 供模板回填与导出链接复用。
    """
    from datetime import datetime as _dt, timedelta as _td

    search = (request.args.get('search') or '').strip()
    search_field = (request.args.get('search_field') or '').strip()
    date_from = (request.args.get('date_from') or '').strip()
    date_to = (request.args.get('date_to') or '').strip()
    has_business = (request.args.get('has_business') or '').strip()

    if search:
        if search_field in fields:
            query = query.filter(getattr(model, search_field).like(f'%{search}%'))
        else:
            query = _apply_simple_search(query, model, search, fields)

    col = getattr(model, date_field, None)
    if col is not None:
        try:
            if date_from:
                query = query.filter(
                    col >= _dt.strptime(date_from, '%Y-%m-%d').strftime('%Y-%m-%d 00:00:00'))
            if date_to:
                # 用「次日零点」做开区间上界，避免漏掉当天 23:59:59 之后的毫秒部分
                _next_day = _dt.strptime(date_to, '%Y-%m-%d') + _td(days=1)
                query = query.filter(col < _next_day.strftime('%Y-%m-%d 00:00:00'))
        except ValueError:
            pass  # 日期参数非法时忽略该条件，不因脏参数让整页报错

    if business_expr is not None and has_business in ('yes', 'no'):
        if has_business == 'yes':
            query = query.filter(business_expr)
        else:
            query = query.filter(db.not_(business_expr))

    filters = {
        'search_field': search_field,
        'date_from': date_from,
        'date_to': date_to,
        'has_business': has_business,
    }
    return query, filters


def _warehouse_query_from_args():
    # BUG-F02-01 修复：仓库列表默认按 code 升序
    search, status_filter, sort_by, sort_order = _get_master_list_filters('code')
    query = Warehouse.query
    if search:
        status_from_search = _status_from_master_keyword(search)
        conditions = [
            Warehouse.code.like(f'%{search}%'),
            Warehouse.name.like(f'%{search}%'),
            Warehouse.type.like(f'%{search}%'),
            Warehouse.location.like(f'%{search}%'),
            Warehouse.remark.like(f'%{search}%'),
        ]
        if status_from_search:
            conditions.append(Warehouse.status.in_((status_from_search, '启用' if status_from_search == 'active' else '停用')))
        query = query.filter(db.or_(*conditions))
    if status_filter in ('active', 'inactive'):
        query = query.filter(Warehouse.status.in_((status_filter, '启用' if status_filter == 'active' else '停用')))
    query, sort_by = _apply_master_order(query, Warehouse, sort_by, sort_order, {'code', 'name', 'type', 'location', 'status', 'created_at'})
    return query, {'search': search, 'status': status_filter}, sort_by, sort_order


def _department_query_from_args():
    # BUG-F02-01 修复：部门列表默认按 code 升序
    search, status_filter, sort_by, sort_order = _get_master_list_filters('code')
    query = Department.query
    if search:
        status_from_search = _status_from_master_keyword(search)
        conditions = [
            Department.code.like(f'%{search}%'),
            Department.name.like(f'%{search}%'),
            Department.remark.like(f'%{search}%'),
        ]
        if status_from_search:
            conditions.append(Department.status.in_((status_from_search, '启用' if status_from_search == 'active' else '停用')))
        query = query.filter(db.or_(*conditions))
    if status_filter in ('active', 'inactive'):
        query = query.filter(Department.status.in_((status_filter, '启用' if status_filter == 'active' else '停用')))
    query, sort_by = _apply_master_order(query, Department, sort_by, sort_order, {'code', 'name', 'status', 'created_at'})
    return query, {'search': search, 'status': status_filter}, sort_by, sort_order
