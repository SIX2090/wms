"""Purchase receipt commitments and stock-neutral order fulfillment changes."""
from collections import defaultdict


RETURN_DISPOSITIONS = frozenset({'replace', 'terminate'})


# no-test:reason=test_apply_purchase_return_reservations 直接核对分处置的已完成退货聚合
def purchase_return_disposition_totals(item_ids, disposition):
    """Completed returns grouped by their explicit original purchase order line."""
    from app import InOrderItem, OutOrder, OutOrderItem, db

    return dict(db.session.query(
        InOrderItem.source_purchase_order_item_id, db.func.sum(OutOrderItem.quantity),
    ).select_from(InOrderItem).join(
        OutOrderItem, OutOrderItem.source_in_order_item_id == InOrderItem.id,
    ).join(OutOrder, OutOrder.id == OutOrderItem.out_order_id).filter(
        InOrderItem.source_purchase_order_item_id.in_(item_ids),
        OutOrder.status == 'completed', OutOrder.business_type == '采购退货出库',
        OutOrder.purchase_return_disposition == disposition,
    ).group_by(InOrderItem.source_purchase_order_item_id).all())


# no-test:reason=采购退货完成场景经 test_apply_purchase_return_reservations 验证原采购行映射
def purchase_return_sources(order):
    """Map explicitly linked procurement lines to returned quantities."""
    from app import InOrderItem, db, round_to_2_decimals

    quantities = defaultdict(float)
    for row in order.items:
        source = db.session.get(InOrderItem, row.source_in_order_item_id) if row.source_in_order_item_id else None
        if source is None or source.source_purchase_order_item_id is None:
            if getattr(order, 'purchase_return_disposition', None) == 'replace':
                raise ValueError('供应商补发需要逐行关联采购订单来源，请选择原采购入库明细')
            continue
        item_id = source.source_purchase_order_item_id
        quantities[item_id] = round_to_2_decimals(quantities[item_id] + row.quantity)
    return quantities


def apply_purchase_return_reservations(order, *, reverse=False):
    """Release replacement capacity on completion and reclaim it on reversal."""
    from app import PurchaseOrderItem, STOCK_COMPARE_EPSILON, _locked_purchase_push_items
    from app import _purchase_reservation_error, round_to_2_decimals
    from services.purchase_return_validation import validate_purchase_return_order

    mode = getattr(order, 'purchase_return_disposition', None)
    if mode not in RETURN_DISPOSITIONS:
        return None
    try:
        quantities = purchase_return_sources(order)
    except ValueError as error:
        return str(error)
    if not quantities:
        return None
    sources = _locked_purchase_push_items(PurchaseOrderItem.id.in_(quantities))
    if len(sources) != len(quantities):
        return '来源采购订单明细不存在，请核对原单'
    if not reverse:
        ok, message = validate_purchase_return_order(order, check_requires_order=True)
        if not ok:
            return message
    if mode != 'replace':
        return None
    changes = []
    for item in sources:
        error = _purchase_reservation_error(item)
        if error:
            return error
        quantity = quantities[item.id]
        reserved = item.received_quantity or 0
        revised = round_to_2_decimals(reserved + quantity if reverse else reserved - quantity)
        if reverse and revised - item.quantity > STOCK_COMPARE_EPSILON:
            return '退货补发余量已被补收入库单占用，请先处理关联补收单再反提交退货'
        if revised < 0:
            return '原采购订单的收货占用量不足以释放补发余量，请先核对原单'
        changes.append((item, revised))
    for item, revised in changes:
        item.received_quantity = revised
    return None


# no-test:reason=test_work_order_purchase_followup 直接核对到仓累计收货
def purchase_receipt_totals_in_warehouse(item_ids, warehouse):
    """Cumulative posted purchases at the commitment's destination."""
    from app import InOrder, InOrderItem, db

    return dict(db.session.query(
        InOrderItem.source_purchase_order_item_id, db.func.sum(InOrderItem.quantity),
    ).join(InOrder, InOrder.id == InOrderItem.in_order_id).filter(
        InOrderItem.source_purchase_order_item_id.in_(item_ids), InOrder.status == 'completed',
        InOrder.warehouse.in_((warehouse.name, warehouse.code)),
    ).group_by(InOrderItem.source_purchase_order_item_id).all())


def remaining_confirmed_receipt(item, posted, outstanding):
    received = max(0, posted - (item.confirmed_receipt_base_qty or 0))
    return round(min(outstanding, max(0, (item.confirmed_receipt_quantity or 0) - received)), 2)


def purchase_change_quantity(current, reserved, fulfilled, requested, *, terminate=False):
    """Compute a safe order-line quantity after an ordered-quantity change."""
    floor = max(reserved, fulfilled)
    if terminate and reserved > fulfilled:
        raise ValueError('存在占用余量的入库草稿或历史收货，请先核对关联入库单')
    if terminate:
        return fulfilled
    if requested is None:
        return current
    if requested < floor:
        raise ValueError('订单数量不能低于已履约数量和入库草稿占用量')
    return requested
