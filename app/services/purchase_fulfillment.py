"""Purchase receipt commitments and stock-neutral order fulfillment changes."""
from collections import defaultdict

from sqlalchemy import case, func, select

from core.settings import purchase_receipt_strict_order, purchase_over_receive_control_mode
from db import db
from models import InOrder, InOrderItem, OutOrder, OutOrderItem, PurchaseOrder, PurchaseOrderItem, Warehouse
from utils import STOCK_COMPARE_EPSILON, normalize_stock_quantity, round_money_product, round_to_2_decimals


RETURN_DISPOSITIONS = frozenset({'replace', 'terminate'})


# no-test:reason=test_apply_purchase_return_reservations 直接核对分处置的已完成退货聚合
def purchase_return_disposition_totals(item_ids, disposition):
    """Completed returns grouped by their explicit original purchase order line."""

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

    return dict(db.session.query(
        InOrderItem.source_purchase_order_item_id, db.func.sum(InOrderItem.quantity),
    ).join(InOrder, InOrder.id == InOrderItem.in_order_id).filter(
        InOrderItem.source_purchase_order_item_id.in_(item_ids), InOrder.status == 'completed',
        InOrder.warehouse.in_((warehouse.name, warehouse.code)),
    ).group_by(InOrderItem.source_purchase_order_item_id).all())


def remaining_confirmed_receipt(item, posted, outstanding):
    received = max(0, posted - (item.confirmed_receipt_base_qty or 0))
    return round(min(outstanding, max(0, (item.confirmed_receipt_quantity or 0) - received)), 4)


def _purchase_commitment_posted():
    # 确认时的基数只含目的仓逐行实收。退货改变未交量，不重新释放已兑现的承诺。
    return select(
        InOrderItem.source_purchase_order_item_id.label('item_id'),
        func.sum(InOrderItem.quantity).label('posted'),
    ).select_from(InOrderItem).join(InOrder, InOrder.id == InOrderItem.in_order_id).join(
        PurchaseOrderItem, PurchaseOrderItem.id == InOrderItem.source_purchase_order_item_id,
    ).join(Warehouse, Warehouse.id == PurchaseOrderItem.confirmed_warehouse_id).where(
        InOrder.status == 'completed',
        db.or_(InOrder.warehouse == Warehouse.name, InOrder.warehouse == Warehouse.code),
    ).group_by(InOrderItem.source_purchase_order_item_id).subquery()


def _purchase_delivery_fields(outstanding, posted, report_warehouse=None):
    """对应 purchase_delivery_split 的 SQL 表达式，供筛选、排序及分段汇总。"""
    item = PurchaseOrderItem
    promise = item.confirmed_receipt_date
    if report_warehouse:
        promise = case((item.confirmed_warehouse_id == report_warehouse, promise), else_=None)
    # 老数据只有行交期，没有承诺量，沿用行交期展示，但不作为已确认供应。
    original = case((item.confirmed_receipt_quantity.is_(None), func.coalesce(promise, PurchaseOrder.expected_date)),
                    else_=PurchaseOrder.expected_date)
    used = func.max(0, func.coalesce(posted, 0) - func.coalesce(item.confirmed_receipt_base_qty, 0))
    left = func.max(0, func.coalesce(item.confirmed_receipt_quantity, 0) - used)
    confirmed = case((promise.is_(None), 0), else_=func.round(func.min(outstanding, left), 4))
    return original, promise, confirmed


def _purchase_expected_date_sql(outstanding, posted, report_warehouse=None):
    original, promise, confirmed = _purchase_delivery_fields(outstanding, posted, report_warehouse)
    return case(
        (outstanding <= STOCK_COMPARE_EPSILON, func.coalesce(promise, original)),
        (confirmed <= STOCK_COMPARE_EPSILON, original),
        (db.and_(confirmed < outstanding - STOCK_COMPARE_EPSILON, original < promise), original),
        else_=promise,
    )


def purchase_delivery_split(item, original, outstanding, posted, today, *, active=True, report_warehouse=None):
    """确认的部分按承诺日，其余未交部分按原交期。已兑现量只扣目的仓实收。"""
    confirmed_due = getattr(item, 'confirmed_receipt_date', None)
    if report_warehouse and item.confirmed_warehouse_id != report_warehouse:
        confirmed_due = None
    if confirmed_due and getattr(item, 'confirmed_receipt_quantity', None) is None:
        original = confirmed_due
    confirmed = remaining_confirmed_receipt(item, posted, outstanding) if confirmed_due else 0
    unconfirmed = round(outstanding - confirmed, 4)
    pending = [(due, qty) for due, qty in ((confirmed_due, confirmed), (original, unconfirmed))
               if due and qty > STOCK_COMPARE_EPSILON]
    expected = min((d for d, _ in pending), default=(confirmed_due or original) if not outstanding else None)
    overdue = [(d, q) for d, q in pending if active and d < today]
    return dict(expected_date=expected, confirmed_due=confirmed_due, promised_quantity=confirmed,
                unconfirmed_remaining=unconfirmed, overdue_quantity=round(sum(q for _, q in overdue), 4),
                overdue_days=max(((today - d).days for d, _ in overdue), default=0))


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


def _locked_purchase_push_items(condition):
    """在读取待占用余量前锁定来源行，锁随本次下推事务释放（AUD-013：SQLite 避免 DEFERRED 读升级死锁）。"""
    from flask import g, has_request_context
    from sqlalchemy.orm import selectinload
    query = PurchaseOrderItem.query.filter(condition)
    if db.engine.dialect.name == 'sqlite':
        has_receipt = has_request_context() and getattr(g, 'web_document_receipt', None) is not None
        if not has_receipt:
            # 若尚无写事务/幂等凭据，先清理可能打开的 DEFERRED 读事务再 BEGIN IMMEDIATE，防止并发升级死锁 500
            db.session.rollback()
            conn = db.session.connection()
            driver = getattr(conn.connection, 'driver_connection', conn.connection)
            if not getattr(driver, 'in_transaction', False):
                conn.exec_driver_sql('BEGIN IMMEDIATE')
        else:
            # 保留已写入的幂等凭据：用原值 UPDATE 获取写锁
            query.update({PurchaseOrderItem.received_quantity: PurchaseOrderItem.received_quantity},
                         synchronize_session=False)
    return (query.options(selectinload(PurchaseOrderItem.purchase_order).selectinload(PurchaseOrder.supplier),
                          selectinload(PurchaseOrderItem.material))
            .order_by(PurchaseOrderItem.id).populate_existing().with_for_update().all())


def _purchase_reservation_error(source_item, saved_quantity=None, *, releasing=False):
    """Validate a server-owned PO counter/old row before an actual reservation write."""
    from services.warehouse_stock_service import _recorded_quantity_matches

    if source_item is None:
        return None
    try:
        reserved = float(source_item.received_quantity or 0)
        # 仅原采购量本身带尾量、精确占满且关联明细合计相符时，允许删除该结清草稿。
        if (releasing and saved_quantity is not None and reserved == source_item.quantity and
                reserved == round(reserved, 4) and reserved != normalize_stock_quantity(reserved) and
                _recorded_quantity_matches(reserved - saved_quantity, normalize_stock_quantity(reserved - saved_quantity))):
            linked = db.session.query(func.sum(InOrderItem.quantity)).filter(
                InOrderItem.source_purchase_order_item_id == source_item.id,
                InOrderItem.material_id == source_item.material_id).scalar()
            if linked is not None and _recorded_quantity_matches(linked, reserved):
                return None
        if not _recorded_quantity_matches(reserved, normalize_stock_quantity(reserved)):
            return '历史采购预留数量超过两位精度，无法证明本次变动数量，请先核对原始单据'
        if saved_quantity is not None:
            saved = float(saved_quantity or 0)
            if not _recorded_quantity_matches(saved, normalize_stock_quantity(saved)):
                return '历史入库明细数量超过两位精度，无法证明本行原采购预留，请先核对原始单据'
    except (TypeError, ValueError, OverflowError):
        return '历史采购预留数量无效，无法安全变动，请先核对原始单据'
    return None


def should_block_purchase_over_receive():
    return purchase_receipt_strict_order() and purchase_over_receive_control_mode() == 'forbid'


def update_purchase_order_status(order):
    if not order:
        return
    if order.status == 'closed':
        return
    items = list(order.items or [])
    if not items:
        order.status = 'pending'
        order.total_amount = 0
        return
    total_amount = 0
    received_qty = 0
    all_lines_received = True
    completed_by_item = {}
    item_ids = [item.id for item in items if item.id]
    if item_ids:
        # 扣除已完成采购退货出库量，使全收后发生退货的采购单可自动回落至 partial/pending。
        # 局部导入 sqlalchemy.case 并按 globals 探测 OutOrder 模型，兼容仅含入库原型表的孤立 AST 测试。
        _out_order_cls = globals().get('OutOrder')
        _out_item_cls = globals().get('OutOrderItem')
        if _out_order_cls is not None and _out_item_cls is not None:
            from sqlalchemy import case as _sa_case
            returned_by_in_item = db.session.query(
                _out_item_cls.source_in_order_item_id.label('in_item_id'),
                func.coalesce(func.sum(_out_item_cls.quantity), 0).label('ret_qty'),
            ).join(_out_order_cls, _out_item_cls.out_order_id == _out_order_cls.id).filter(
                _out_order_cls.business_type == '采购退货出库',
                _out_order_cls.status == 'completed',
                _out_item_cls.source_in_order_item_id.isnot(None),
            )
            disposition = getattr(_out_order_cls, 'purchase_return_disposition', None)
            if disposition is not None:
                returned_by_in_item = returned_by_in_item.filter(
                    db.or_(disposition.is_(None), disposition != 'terminate'),
                )
            returned_by_in_item = returned_by_in_item.group_by(_out_item_cls.source_in_order_item_id).subquery()
            net_in_qty = _sa_case(
                (InOrderItem.quantity - func.coalesce(returned_by_in_item.c.ret_qty, 0) > 0,
                 InOrderItem.quantity - func.coalesce(returned_by_in_item.c.ret_qty, 0)),
                else_=0,
            )
            completed_rows = db.session.query(
                InOrderItem.source_purchase_order_item_id,
                func.coalesce(func.sum(net_in_qty), 0),
            ).join(InOrder, InOrderItem.in_order_id == InOrder.id).outerjoin(
                returned_by_in_item, returned_by_in_item.c.in_item_id == InOrderItem.id,
            ).filter(
                InOrderItem.source_purchase_order_item_id.in_(item_ids),
                InOrder.status == 'completed',
            ).group_by(InOrderItem.source_purchase_order_item_id).all()
        else:
            completed_rows = db.session.query(
                InOrderItem.source_purchase_order_item_id,
                func.coalesce(func.sum(InOrderItem.quantity), 0),
            ).join(InOrder, InOrderItem.in_order_id == InOrder.id).filter(
                InOrderItem.source_purchase_order_item_id.in_(item_ids),
                InOrder.status == 'completed',
            ).group_by(InOrderItem.source_purchase_order_item_id).all()
        completed_by_item = {
            item_id: round(quantity or 0, 4)
            for item_id, quantity in completed_rows
        }
    for item in items:
        # Receipt/status changes must not reprice authored historical amounts.
        # New-order writers already set amount; only a missing legacy value is derived.
        if item.amount is None:
            item.amount = round_money_product(item.quantity or 0, item.price or 0)
        total_amount += item.amount or 0
        completed = completed_by_item.get(item.id, 0)
        received_qty += completed
        all_lines_received = all_lines_received and completed + STOCK_COMPARE_EPSILON >= (item.quantity or 0)
    order.total_amount = round_to_2_decimals(total_amount)
    if received_qty <= 0:
        order.status = 'pending'
    elif all_lines_received:
        order.status = 'completed'
    else:
        order.status = 'partial'
