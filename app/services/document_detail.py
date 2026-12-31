"""Read-only business fields shared by document details and print outputs."""
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flask import current_app, request, url_for
from flask_login import current_user
from sqlalchemy import func

from db import db
from models import DocumentPushLine, InOrder, InOrderItem, OutOrder, OutOrderItem, ProductionRequisition, SalesOrderItem
from services.warehouse_validation import validate_inventory_warehouse
from utils import STOCK_COMPARE_EPSILON, round_to_2_decimals


# Only list filters accept the historical product shortcut. Creation and
# work-order redirects retain their own source and permission checks.
INBOUND_LIST_TYPES = {
    'purchase_in': '采购入库', 'product_in': '产品入库', 'product': '产品入库',
    'other_in': '其他入库', 'sales_return': '销售退货入库',
}


def _selected_inbound_rows(ids, amount_order):
    """勾选导出按勾选顺序取齐明细，保留空单和显式金额排序。"""
    from sqlalchemy.orm import joinedload
    from models import Material

    query = db.session.query(InOrder, InOrderItem).outerjoin(
        InOrderItem, InOrderItem.in_order_id == InOrder.id,
    ).options(
        joinedload(InOrder.supplier),
        joinedload(InOrderItem.material).joinedload(Material.unit),
    ).filter(InOrder.id.in_(ids))
    if amount_order in ('asc', 'desc'):
        amount = db.func.coalesce(InOrderItem.amount, InOrder.total_amount)
        query = query.order_by(amount.asc() if amount_order == 'asc' else amount.desc())
    rows = query.order_by(InOrder.id, InOrderItem.id).all()
    if amount_order not in ('asc', 'desc'):
        position = {order_id: i for i, order_id in enumerate(dict.fromkeys(ids))}
        rows.sort(key=lambda row: position[row[0].id])
    return rows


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
        'customer_id', 'salesperson_id', 'shipment_status', 'confirm_status',
        'adjustment_type', 'deadline_start', 'deadline_end', 'view', 'zero_issue', 'pending_fee',
        'q', 'customer', 'department_id', 'employee_id', 'receipt', 'source_id', 'from_warehouse_id',
        'to_warehouse_id', 'material_id', 'category_id', 'overdue', 'order_id', 'start_date', 'end_date',
        'product_id', 'source_type', 'purchase_order_id', 'subcontract_order_id',
    }
    filters = [(key, value) for key, value in parse_qsl(source.query, keep_blank_values=True)
               if key in filter_names]
    return urlunsplit(('', '', source.path, urlencode(filters), ''))


def get_out_order_box_numbers(order):
    """Resolve cabinets by active source/target item identity, never by material alone."""
    if order.business_type != '销售出库':
        return {}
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


def _release_document_push_lines(target_type, target_id, reason):
    """释放指定目标单据上的活跃下推占用记录（调用方持有事务与写锁）。"""
    now = datetime.now()
    rows = DocumentPushLine.query.filter_by(
        target_document_type=target_type,
        target_document_id=target_id,
        status='active',
    ).all()
    for row in rows:
        row.status = 'released'
        row.released_at = now
        row.release_reason = reason
    return len(rows)


def find_pending_sales_outbound_by_source_line(order):
    """同一销售订单只保留一张待处理草稿，兼容表头和跨单选单明细来源。"""
    return OutOrder.query.filter(
        OutOrder.status == 'pending',
        db.or_(
            OutOrder.source_sales_order_id == order.id,
            OutOrder.purpose == f'来源销售订单 {order.order_no}',
            OutOrder.items.any(OutOrderItem.source_sales_order_item.has(
                SalesOrderItem.sales_order_id == order.id)),
        ),
    ).order_by(OutOrder.id.desc()).first()


def _sales_returned_quantity_by_source_item(source_item_ids):
    """P1-5：按来源销售订单行聚合已完成销售退货入库量（派生聚合）。"""
    from services.sales_report_analytics import sales_quantity
    if not source_item_ids:
        return {}
    rows = db.session.query(
        InOrderItem.source_sales_order_item_id,
        func.coalesce(func.sum(InOrderItem.quantity), 0),
    ).join(InOrder, InOrderItem.in_order_id == InOrder.id).filter(
        InOrder.business_type == '销售退货入库',
        InOrder.status == 'completed',
        InOrderItem.source_sales_order_item_id.in_(source_item_ids),
    ).group_by(InOrderItem.source_sales_order_item_id).all()
    return {
        sid: sales_quantity(qty)
        for sid, qty in rows
        if sales_quantity(qty or 0) > STOCK_COMPARE_EPSILON
    }


def _purchase_returned_quantity_by_source_item(source_item_ids):
    """P1-7：按来源采购入库行聚合已完成采购退货出库量（派生聚合）。"""
    if not source_item_ids:
        return {}
    rows = db.session.query(
        OutOrderItem.source_in_order_item_id,
        func.coalesce(func.sum(OutOrderItem.quantity), 0),
    ).join(OutOrder, OutOrderItem.out_order_id == OutOrder.id).filter(
        OutOrder.business_type == '采购退货出库',
        OutOrder.status == 'completed',
        OutOrderItem.source_in_order_item_id.in_(source_item_ids),
    ).group_by(OutOrderItem.source_in_order_item_id).all()
    return {
        sid: round_to_2_decimals(qty)
        for sid, qty in rows
        if round_to_2_decimals(qty or 0) > STOCK_COMPARE_EPSILON
    }


def find_pending_sales_outbounds_for_orders(orders):
    """批量查询多张销售订单各自最新的待处理销售出库草稿 {sales_order_id: OutOrder}，消除 N+1 子查询。"""
    order_list = [o for o in (orders or ()) if o is not None and getattr(o, 'id', None) is not None]
    if not order_list:
        return {}
    order_ids = [o.id for o in order_list]
    purpose_to_order_id = {f'来源销售订单 {o.order_no}': o.id for o in order_list if getattr(o, 'order_no', None)}
    best = {}

    def _consider(so_id, draft):
        if so_id is None or draft is None:
            return
        prev = best.get(so_id)
        if prev is None or draft.id > prev.id:
            best[so_id] = draft

    # 1) 表头 source_sales_order_id 或历史 purpose 命中
    header_conds = [OutOrder.source_sales_order_id.in_(order_ids)]
    if purpose_to_order_id:
        header_conds.append(OutOrder.purpose.in_(list(purpose_to_order_id.keys())))
    for draft in OutOrder.query.filter(
        OutOrder.status == 'pending',
        db.or_(*header_conds),
    ).order_by(OutOrder.id.desc()).all():
        if draft.source_sales_order_id in order_ids:
            _consider(draft.source_sales_order_id, draft)
        if draft.purpose in purpose_to_order_id:
            _consider(purpose_to_order_id[draft.purpose], draft)

    # 2) 明细行 source_sales_order_item_id 命中（跨单选单场景）
    line_rows = (
        db.session.query(SalesOrderItem.sales_order_id, OutOrder)
        .select_from(OutOrderItem)
        .join(OutOrder, OutOrder.id == OutOrderItem.out_order_id)
        .join(SalesOrderItem, SalesOrderItem.id == OutOrderItem.source_sales_order_item_id)
        .filter(
            OutOrder.status == 'pending',
            SalesOrderItem.sales_order_id.in_(order_ids),
        )
        .order_by(OutOrder.id.desc())
        .all()
    )
    for so_id, draft in line_rows:
        _consider(so_id, draft)

    return best


def _other_order_navigation(mode, current_id=None):
    """Bounded same-type navigation; IDs need not be contiguous."""
    model = OutOrder if mode == 'out' else InOrder
    kind = '其他出库' if mode == 'out' else '其他入库'
    query = model.query.filter_by(business_type=kind)
    first = query.order_by(model.id.asc()).first()
    last = query.order_by(model.id.desc()).first()
    previous = query.filter(model.id < current_id).order_by(model.id.desc()).first() if current_id else None
    following = query.filter(model.id > current_id).order_by(model.id.asc()).first() if current_id else None
    endpoint = 'out_order_detail' if mode == 'out' else 'in_order_detail'
    return {key: url_for(endpoint, id=row.id, embedded=request.args.get('embedded') or None)
            if row and row.id != current_id else None
            for key, row in [('first', first), ('prev', previous), ('next', following), ('last', last)]}


def _return_source_work_order(order):
    """只展示经原领料单和退料单共同确认的来源，不从用途、合同反推。"""
    if (not order or order.business_type != '其他入库' or order.work_order_in_kind != 'production_return'
            or not order.source_project_requisition_id or not order.source_work_order_id
            or order.source_purchase_order_id or order.source_sales_order_id):
        return None
    view = current_app.view_functions.get('work_order_detail')
    roles = getattr(view, '_required_roles', ())
    if not roles or (current_user.role != 'admin' and current_user.role not in roles):
        return None
    source = db.session.get(ProductionRequisition, order.source_project_requisition_id)
    work = order.source_work_order
    if (not source or source.status != 'completed' or not work or not work.created_at
            or work.id != order.source_work_order_id or source.work_order_id != work.id):
        return None
    # 退回原发料仓。成品收货仓可能不同。
    warehouse, _ = validate_inventory_warehouse(order.warehouse)
    issued, _ = validate_inventory_warehouse(source.warehouse)
    if not warehouse or not issued or warehouse.id != issued.id or issued.id != work.issue_warehouse_id:
        return None
    materials = {row.material_id for row in source.items}
    if not order.items or any(row.source_purchase_order_item_id or row.source_sales_order_item_id
                              or row.material_id not in materials for row in order.items):
        return None
    return work
