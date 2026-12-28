"""Trace finished goods back to a verified sales row without guessing by material."""

from flask import url_for

from db import db
from models import DocumentPushLine, InOrder, OutOrder, OutOrderItem, SalesOrderItem, WorkOrder


def resolve_work_order_receipt_sales_line(receipt):
    """Return (sales row, error). An independent product receipt has neither."""
    if receipt.business_type != '产品入库' or not receipt.source_work_order_id:
        return None, ''
    work_order = receipt.source_work_order
    if work_order:
        line = work_order.source_sales_order_item
        if line:
            if (line.sales_order and line.material_id == work_order.material_id
                    and work_order.source_sales_order_id in (None, line.sales_order_id)
                    and receipt.source_sales_order_id in (None, line.sales_order_id)
                    and receipt.customer_id in (None, line.sales_order.customer_id)
                    and any(item.material_id == line.material_id and (item.quantity or 0) > 0 for item in receipt.items)):
                return line, ''
        elif (not work_order.source_sales_order_id and not work_order.source_sales_order_item_id
              and not receipt.source_sales_order_id and work_order.source_type in ('manual', 'parent_wo')):
            return None, ''
    return None, '工单完工入库的销售来源待核对，请先核实原销售订单及明细。'


def work_order_receipt_sales_url(receipt, sales_line, *, destinations=False):
    from services.incoming_links import _outbound_open_url
    from services.document_detail import find_pending_sales_outbound_by_source_line

    draft = find_pending_sales_outbound_by_source_line(sales_line.sales_order)
    if (draft and draft.business_type == '销售出库'
            and any(item.source_sales_order_item_id == sales_line.id for item in draft.items)):
        canonical = url_for('out_order_detail', id=draft.id)
        destination = _outbound_open_url(draft)
    else:
        canonical = destination = url_for('sales_order_detail', id=sales_line.sales_order_id,
                                           from_product_receipt=receipt.id, _anchor=f'sales-item-{sales_line.id}')
    return (canonical, destination) if destinations else destination


def check_work_order_receipt_outbound(outbound):
    """Keep legacy independent conversions usable and stop unlinked job shipments."""
    if not getattr(outbound, 'id', None):
        return ''
    if any(getattr(item, 'sales_equipment_id', None) for item in outbound.items):
        from services.sales_equipment import validate_equipment_outbound

        error = validate_equipment_outbound(outbound)
        if error:
            return error
    product_links = db.session.query(DocumentPushLine.target_item_id, InOrder).select_from(DocumentPushLine).join(
        InOrder, InOrder.id == DocumentPushLine.source_document_id,
    ).filter(
        DocumentPushLine.source_document_type == 'product_in_order',
        DocumentPushLine.target_document_type == 'sales_out',
        DocumentPushLine.target_document_id == outbound.id,
        DocumentPushLine.status == 'active',
        InOrder.source_work_order_id.is_not(None),
    ).all()
    items_by_id = {item.id: item for item in outbound.items} if product_links else {}
    for target_item_id, receipt in product_links:
        sales_line, error = resolve_work_order_receipt_sales_line(receipt)
        if error:
            return error
        if sales_line:
            target = items_by_id.get(target_item_id)
            if (not target or target.source_sales_order_item_id != sales_line.id
                    or target.material_id != sales_line.material_id
                    or outbound.source_sales_order_id not in (None, sales_line.sales_order_id)):
                return '此出库草稿缺少正确的销售来源行，请先处理原草稿，再从原销售订单发货。'
    return ''


def find_unreconciled_work_order_shipment(sales_line_ids):
    """Find a posted conversion whose stock moved but whose sales row was not credited."""
    if not sales_line_ids:
        return None
    return db.session.query(OutOrder).select_from(DocumentPushLine).join(
        InOrder, InOrder.id == DocumentPushLine.source_document_id,
    ).join(WorkOrder, WorkOrder.id == InOrder.source_work_order_id).join(
        SalesOrderItem, SalesOrderItem.id == WorkOrder.source_sales_order_item_id,
    ).join(OutOrder, OutOrder.id == DocumentPushLine.target_document_id).outerjoin(
        OutOrderItem, db.and_(OutOrderItem.id == DocumentPushLine.target_item_id, OutOrderItem.out_order_id == OutOrder.id),
    ).filter(
        DocumentPushLine.source_document_type == 'product_in_order',
        DocumentPushLine.target_document_type == 'sales_out',
        DocumentPushLine.status == 'active',
        InOrder.business_type == '产品入库',
        OutOrder.business_type == '销售出库',
        OutOrder.status == 'completed',
        SalesOrderItem.id.in_(sales_line_ids),
        db.or_(
            OutOrderItem.source_sales_order_item_id.is_distinct_from(SalesOrderItem.id),
            db.and_(OutOrder.source_sales_order_id.is_not(None), OutOrder.source_sales_order_id != SalesOrderItem.sales_order_id),
        ),
    ).order_by(OutOrder.id).first()
