"""入库单关联下推的历史明细和导航。"""

import hashlib
import json

from flask import redirect, request, url_for

from db import db
from models import AfterSaleOutOrder, DocumentPushLine, OutOrder
from services.document_result_links import _read_result, _stale_result
from services.in_order_completion import _active_in_order_push_lines
from utils import normalize_stock_quantity


INBOUND_PUSH_TARGETS = {
    'requisition': {'label': '领料单', 'business_type': '领料单'},
    'other_out': {'label': '其他出库单', 'business_type': '其他出库'},
    'after_sale_out': {'label': '售后出库单', 'business_type': None},
}


def _in_order_push_source_type(order):
    if order.business_type == '采购入库':
        return 'purchase_in_order'
    if order.business_type == '其他入库':
        return 'other_in_order'
    if order.business_type == '销售退货入库':
        return 'sales_return'
    return None


def _in_order_push_quantities(order):
    rows = _active_in_order_push_lines(order.id).with_entities(
        DocumentPushLine.source_item_id,
        db.func.coalesce(db.func.sum(DocumentPushLine.pushed_quantity), 0),
    ).group_by(DocumentPushLine.source_item_id).all()
    return {item_id: normalize_stock_quantity(quantity) for item_id, quantity in rows}


def _outbound_fingerprint(order, links=None):
    """Bind the link to one creation and its active allocations, not to editable fields."""
    if links is None:
        types = ('after_sale_out',) if isinstance(order, AfterSaleOutOrder) else ('requisition', 'other_out', 'sales_out')
        links = DocumentPushLine.query.filter_by(target_document_id=order.id, status='active').filter(
            DocumentPushLine.target_document_type.in_(types)).all()
    allocations = sorted((row.id, row.source_document_id, row.source_item_id, row.target_item_id)
                         for row in links if row.released_at is None)
    if not order.created_at and not allocations:
        return None
    created = order.created_at.isoformat() if order.created_at else None
    identity = [order.__tablename__, order.id, order.order_no, created, allocations]
    return hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()


def _outbound_endpoint(order):
    return 'after_sale_out_detail' if isinstance(order, AfterSaleOutOrder) else 'out_order_detail'


def _outbound_redirect(order):
    """编辑页转到查看页时保留刚核验过的链接标记。"""
    return redirect(url_for(_outbound_endpoint(order), id=order.id, from_push=request.args.get('from_push'),
                            from_result=request.args.get('from_result')))


def _outbound_open_url(order, links=None):
    """Build the actual navigation URL while the creator still holds the transaction."""
    return url_for(_outbound_endpoint(order), id=order.id, from_push=_outbound_fingerprint(order, links) or 'unverified')


def _read_outbound(query, order_id):
    """Check the object being rendered. List navigation and manual lookup keep their URLs."""
    refs = request.args.getlist('from_push')
    if not refs:
        return _read_result(query, order_id)
    if 'from_result' in request.args:
        _stale_result()
    order = query.get(order_id)
    if order is not None and refs == [_outbound_fingerprint(order)]:
        return order
    _stale_result()


def _push_target_url(target_type, target_id):
    if target_type in ('requisition', 'other_out', 'sales_out'):
        return url_for('out_order_detail', id=target_id)
    return url_for('after_sale_out_detail', id=target_id)


def verified_push_target(order, links, target_type, requested=None):
    """Only navigate to the live allocation. SQLite can reuse both IDs and numbers."""
    if not links or any(row.status != 'active' or row.released_at is not None for row in links):
        return None
    source_type = _in_order_push_source_type(order)
    if order.business_type == '产品入库':
        source_type = 'product_in_order'
        if target_type != 'sales_out':
            return None
    elif not source_type or target_type not in INBOUND_PUSH_TARGETS:
        return None
    if source_type == 'sales_return' and target_type != 'after_sale_out':
        return None
    model = AfterSaleOutOrder if target_type == 'after_sale_out' else OutOrder
    target = db.session.get(model, links[0].target_document_id)
    if not target or target.status not in ('pending', 'completed'):
        return None
    if model is OutOrder:
        business = '销售出库' if target_type == 'sales_out' else INBOUND_PUSH_TARGETS[target_type]['business_type']
        if target.business_type != business:
            return None

    sources = {item.id: item for item in order.items}
    targets = {item.id: item for item in target.items}
    if len(links) != len({row.source_item_id for row in links}):
        return None
    if len(links) != len({row.target_item_id for row in links}):
        return None
    if requested is not None and set(requested) != {row.source_item_id for row in links}:
        return None
    for row in links:
        if ((row.source_document_type, row.source_document_id, row.source_document_no)
                != (source_type, order.id, order.order_no)
                or (row.target_document_type, row.target_document_id, row.target_document_no)
                != (target_type, target.id, target.order_no)):
            return None
        source = sources.get(row.source_item_id)
        item = targets.get(row.target_item_id)
        if not source or not item:
            return None
        if source_type != 'sales_return' and item.material_id != source.material_id:
            return None
        quantity = normalize_stock_quantity(row.pushed_quantity)
        if quantity <= 0 or quantity != normalize_stock_quantity(item.quantity):
            return None
        if requested is not None and requested[source.id] != quantity:
            return None
    return target


def _in_order_push_history(order):
    rows = DocumentPushLine.query.filter_by(source_document_id=order.id, source_document_no=order.order_no).filter(
        DocumentPushLine.source_document_type.in_(('purchase_in_order', 'other_in_order', 'product_in_order', 'sales_return'))
    ).order_by(DocumentPushLine.created_at.desc(), DocumentPushLine.id.desc()).all()
    grouped = {}
    for row in rows:
        key = (row.target_document_type, row.target_document_id, row.target_document_no,
               row.created_by, row.request_id, row.status)
        grouped.setdefault(key, []).append(row)
    history = []
    for links in grouped.values():
        row = links[0]
        target = verified_push_target(order, links, row.target_document_type)
        history.append({
            'target_type': row.target_document_type,
            'target_label': ('销售出库单' if row.target_document_type == 'sales_out' else INBOUND_PUSH_TARGETS.get(row.target_document_type, {}).get('label', row.target_document_type)),
            'target_id': row.target_document_id,
            'target_no': row.target_document_no,
            'status': target.status if target else ('released' if row.status == 'released' else 'missing'),
            'link_status': row.status,
            'creator': row.creator,
            'created_at': row.created_at,
            'quantity': sum(link.pushed_quantity or 0 for link in links),
            'open_url': _outbound_open_url(target, links) if target else None,
            'url': _push_target_url(row.target_document_type, row.target_document_id) if target else None,
        })
    return history
