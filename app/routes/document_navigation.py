"""Read-only document navigation in the same business and list scope."""
from flask import jsonify, request
from flask_login import current_user, login_required
from sqlalchemy.orm import Query

from core.responses import api_error
from db import db
from models import AdjustmentOrder, Warehouse
from services.warehouse_scope import _warehouse_document_match_clause
from utils import is_read_only_role


# Resolve only registered business endpoints. Request parameters cannot pick a view.
_ENDPOINTS = {
    'opening_stock': ('opening_stock_list', 'opening_stock_doc_detail'),
    'purchase_order': ('purchase_order_list', 'purchase_order_detail'),
    'sales': ('sales_order_list', 'sales_order_detail'),
    'sales_shipment': ('sales_shipment_list', 'sales_shipment_form'),
    'subcontract_issue': ('subcontract_issue_list', 'subcontract_issue_detail_fragment'),
    'subcontract_receive': ('subcontract_receive_list', 'subcontract_receive_detail_fragment'),
    'mrp': ('mrp_workbench', 'mrp_detail'),
}


def _visible(app, key):
    listing, detail = _ENDPOINTS.get(key, (key + '_list', key + '_detail'))
    role = current_user.role
    if role in ('user', 'viewer') or (key == 'sales_shipment' and role == 'finance'):
        return False
    for name in (listing, detail):
        view = app.view_functions.get(name)
        if not view:
            return False
        roles = getattr(view, '_required_roles', None)
        if roles and role != 'admin' and role not in roles and not is_read_only_role(role):
            return False
    return True


def _business_filter(query, key, model, current, legacy_scan_type):
    inbound = key == 'in_order'
    default = '采购入库' if inbound else '领料单'
    kind = (current.business_type or default) if current else (request.args.get('business_type') or '').strip()
    if not kind:
        return query
    if not inbound and kind in ('领料单', '生产出库', 'requisition', legacy_scan_type):
        return query.filter(model.requisition_filter())
    if inbound and kind == default:
        return query.filter(db.or_(model.business_type.in_([default, '']), model.business_type.is_(None)))
    allowed = ('产品入库', '其他入库', '销售退货入库') if inbound else ('销售出库', '其他出库', '采购退货出库')
    if kind not in allowed:
        return None
    return query.filter(model.business_type == kind)


def _ranked_headers(query, model):
    # Sort the actual list rows first. A multi-line document occupies the
    # position of its first matching line, including when sorted by line amount.
    order = tuple(query.statement._order_by_clauses) + (model.id,)
    rows = query.enable_eagerloads(False).order_by(None).with_entities(
        model.id.label('doc_id'), db.func.row_number().over(order_by=order).label('seq')
    ).subquery()
    return db.session.query(rows.c.doc_id, db.func.min(rows.c.seq).label('seq')).group_by(rows.c.doc_id).subquery()


def _neighbours(headers, current_id):
    key, seq = headers.c.doc_id, headers.c.seq
    ranked = db.session.query(
        key, db.func.row_number().over(order_by=seq).label('position'),
        db.func.count().over().label('total'),
        db.func.first_value(key).over(order_by=seq).label('first_id'),
        db.func.lag(key).over(order_by=seq).label('prev_id'),
        db.func.lead(key).over(order_by=seq).label('next_id'),
        db.func.first_value(key).over(order_by=seq.desc()).label('last_id'),
    ).subquery()
    lookup = db.session.query(ranked)
    if current_id:
        lookup = lookup.filter(ranked.c.doc_id == current_id)
    else:
        lookup = lookup.filter(ranked.c.position == 1)
    row = lookup.first()
    return dict(current_id=current_id if row else None, total=row.total if row else 0,
                position=row.position if row and current_id else 0,
                first_id=row.first_id if row else None, last_id=row.last_id if row else None,
                prev_id=row.prev_id if row and current_id else None,
                next_id=row.next_id if row and current_id else None)


def register_document_navigation_routes(
    app, *, modules, serialize_item, matches, legacy_scan_type,
):
    @app.route('/api/document_navigation/<module_key>')
    @login_required
    def api_document_navigation(module_key):
        config = modules.get(module_key)
        if not config:
            return jsonify({'status': 'error', 'msg': '暂不支持该单据导航'}), 404
        if not _visible(app, module_key):
            return api_error('无权浏览此类单据', 403)
        current_id = request.args.get('current_id', type=int)
        model = config['model']
        current = db.session.get(model, current_id) if current_id else None
        if 'current_id' in request.args and not current:
            return api_error('单据不存在或已移除，请返回列表刷新', 404)
        source_list = request.args.get('nav_list') == '1'
        if source_list and module_key != 'mrp':
            # Reuse the authenticated GET list's filters before its pagination.
            endpoint = _ENDPOINTS.get(module_key, (module_key + '_list',))[0]
            query = app.view_functions[endpoint](navigation=True)
            if module_key == 'work_order' and isinstance(query, list):
                ids = query
                query = model.query.filter(model.id.in_(ids))
                if ids:
                    query = query.order_by(db.case({v: i for i, v in enumerate(ids)}, value=model.id))
            if not isinstance(query, Query):
                return api_error('列表条件已失效，请返回列表刷新', 400)
        else:
            query = model.query
            if source_list:
                query = query.order_by(model.id.desc())
            elif request.args.get('nav_scope') == '1':
                query = query.order_by(getattr(model, config['date']), model.id)
        if module_key == 'adjustment':
            query = query.filter(AdjustmentOrder.status.is_distinct_from('deleted'))
        if module_key in ('in_order', 'out_order'):
            query = _business_filter(query, module_key, model, current, legacy_scan_type)
            if query is None:
                return api_error('单据业务类型不正确', 400)
        if not source_list and module_key in (
            'in_order', 'out_order', 'after_sale_out', 'sales', 'check', 'adjustment',
            'requisition', 'subcontract', 'subcontract_issue', 'subcontract_receive',
        ):
            if request.args.get('warehouse_id'):
                wh_id = request.args.get('warehouse_id', type=int)
                wh = db.session.get(Warehouse, wh_id) if wh_id else None
                if wh is None:
                    return api_error('仓库不存在，请重新选择', 400)
                clause = _warehouse_document_match_clause(model.warehouse, wh)
                if current and not model.query.filter(model.id == current.id, clause).first():
                    return api_error('当前单据不在所选仓库，请返回列表刷新', 400)
                query = query.filter(clause)
            elif current:
                # 旧工具栏只传 current_id。nav_scope 决定排序，不能放宽直达翻单的仓库。
                wh = Warehouse.query.filter_by(name=current.warehouse).first()
                if not wh:
                    wh = Warehouse.query.filter_by(code=current.warehouse).first()
                query = query.filter(_warehouse_document_match_clause(model.warehouse, wh)
                                     if wh else model.warehouse == current.warehouse)

        elif not source_list and module_key in ('opening_stock', 'work_order', 'mrp'):
            field = model.issue_warehouse_id if module_key == 'work_order' else model.warehouse_id
            if request.args.get('warehouse_id'):
                wh_id = request.args.get('warehouse_id', type=int)
                if not wh_id or db.session.get(Warehouse, wh_id) is None:
                    return api_error('仓库不存在，请重新选择', 400)
                if current and getattr(current, field.key) != wh_id:
                    return api_error('当前单据不在所选仓库，请返回列表刷新', 400)
                query = query.filter(field == wh_id)
            elif current:
                query = query.filter(field == getattr(current, field.key))
        elif not source_list and module_key == 'transfer' and (current or request.args.get('nav_scope') == '1'):
            origin = current.from_warehouse if current else request.args.get('from_warehouse')
            if current or origin:
                query = query.filter(model.from_warehouse == origin)

        keyword = (request.args.get('nav_q', '' if source_list else request.args.get('q', '')) or '').strip().lower()

        page = min(2147483647, max(1, request.args.get('nav_page', 1, type=int)))
        size = 80
        start = (page - 1) * size
        headers = _ranked_headers(query, model)
        records = model.query.join(headers, model.id == headers.c.doc_id).order_by(headers.c.seq)
        if not keyword:
            info = _neighbours(headers, current_id)
            rows = [] if request.args.get('nav_only') == '1' else [
                serialize_item(item, config) for item in records.offset(start).limit(size)]
            return jsonify(status='success', list=rows, page=page, **info)

        # The existing material/remark matcher includes computed status labels.
        # Keep only the requested page and the adjacent IDs, not every ORM row.
        rows = []
        first = last = previous = following = None
        total = position = 0
        for item in records.yield_per(100):
            row = serialize_item(item, config)
            if not matches(item, row, config, keyword):
                continue
            if request.args.get('nav_only') != '1' and start <= total < start + size:
                rows.append(row)
            total += 1
            if item.id == current_id:
                previous, position = last, total
            elif last == current_id and current_id:
                following = item.id
            first, last = first or item.id, item.id
        return jsonify(status='success', list=rows, page=page, total=total, position=position,
                       current_id=current_id if position else None, first_id=first, last_id=last,
                       prev_id=previous, next_id=following)
