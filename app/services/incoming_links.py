"""入库单关联下推的历史明细和导航。"""

from flask import url_for

from db import db
from models import AfterSaleOutOrder, DocumentPushLine, OutOrder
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


def _push_target_url(target_type, target_id):
    if target_type in ('requisition', 'other_out', 'sales_out'):
        return url_for('out_order_detail', id=target_id)
    return url_for('after_sale_out_detail', id=target_id)


def _in_order_push_history(order):
    rows = DocumentPushLine.query.filter_by(source_document_id=order.id, source_document_no=order.order_no).filter(
        DocumentPushLine.source_document_type.in_(('purchase_in_order', 'other_in_order', 'product_in_order', 'sales_return'))
    ).order_by(DocumentPushLine.created_at.desc(), DocumentPushLine.id.desc()).all()
    grouped = {}
    for row in rows:
        key = (row.target_document_type, row.target_document_id, row.target_document_no,
               row.created_by, row.request_id, row.status)
        if key not in grouped:
            target = None
            if row.status == 'active':
                model = OutOrder if row.target_document_type in ('requisition', 'other_out', 'sales_out') else AfterSaleOutOrder
                target = db.session.get(model, row.target_document_id)
                if target and target.order_no != row.target_document_no:
                    target = None
            grouped[key] = {
                'target_type': row.target_document_type,
                'target_label': ('销售出库单' if row.target_document_type == 'sales_out' else INBOUND_PUSH_TARGETS.get(row.target_document_type, {}).get('label', row.target_document_type)),
                'target_id': row.target_document_id,
                'target_no': row.target_document_no,
                'status': target.status if target else ('released' if row.status == 'released' else 'missing'),
                'link_status': row.status,
                'creator': row.creator,
                'created_at': row.created_at,
                'quantity': 0,
                'url': _push_target_url(row.target_document_type, row.target_document_id) if target else None,
            }
        grouped[key]['quantity'] += row.pushed_quantity or 0
    return list(grouped.values())
