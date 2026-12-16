"""Read-only business fields shared by document details and print outputs."""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from db import db


def document_list_return(source_url, allowed_paths):
    """Keep the source list filters while limiting navigation to document lists."""
    if not source_url:
        return None
    try:
        source = urlsplit(source_url)
    except ValueError:
        return None
    if source.scheme or source.netloc or source.path not in allowed_paths:
        return None
    filter_names = {
        'type', 'business_type', 'warehouse_id', 'warehouse_code', 'warehouse', 'status', 'search',
        'date_start', 'date_end', 'sort', 'order', 'page', 'per_page',
        'contract_no', 'project_name', 'supplier_id', 'supplier_name', 'picker',
        'customer_id', 'salesperson_id', 'shipment_status',
        'adjustment_type', 'deadline_start', 'deadline_end',
    }
    filters = [(key, value) for key, value in parse_qsl(source.query, keep_blank_values=True)
               if key in filter_names]
    return urlunsplit(('', '', source.path, urlencode(filters), ''))


def get_out_order_box_numbers(order):
    """Resolve cabinets by active source/target item identity, never by material alone."""
    if order.business_type != '销售出库':
        return {}
    from models import DocumentPushLine, InOrder, InOrderItem
    target_items = {item.id: item.material_id for item in order.items}
    if not target_items:
        return {}
    registered = {item.id: item.box_no for item in order.items if getattr(item, 'box_no', None)}
    target_items = {item_id: material_id for item_id, material_id in target_items.items()
                    if item_id not in registered}
    if not target_items:
        return registered
    links = (db.session.query(DocumentPushLine, InOrderItem, InOrder)
             .outerjoin(InOrderItem, DocumentPushLine.source_item_id == InOrderItem.id)
             .outerjoin(InOrder, DocumentPushLine.source_document_id == InOrder.id)
             .filter(DocumentPushLine.source_document_type == 'product_in_order',
                     DocumentPushLine.target_document_type == 'sales_out',
                     DocumentPushLine.target_document_id == order.id,
                     DocumentPushLine.target_item_id.in_(target_items),
                     DocumentPushLine.status == 'active')
             .order_by(DocumentPushLine.id).all())
    boxes = {}
    for link, source_item, source in links:
        if (not source or source.business_type != '产品入库' or not source_item
                or source_item.in_order_id != source.id
                or source_item.material_id != target_items[link.target_item_id]):
            continue
        values = boxes.setdefault(link.target_item_id, [])
        if source_item.box_no and source_item.box_no not in values:
            values.append(source_item.box_no)
    return {**registered, **{item_id: '、'.join(values) for item_id, values in boxes.items()}}
