"""采购执行、在途及待办查询。"""

from datetime import date

from sqlalchemy import case, func, select

from db import db
from services.purchase_fulfillment import _purchase_commitment_posted, _purchase_delivery_fields, purchase_delivery_split
from models import InOrder, InOrderItem, Material, PurchaseOrder, PurchaseOrderItem, Unit
from services.purchase_execution import (
    _purchase_completed_receipts_subquery, _purchase_pending_draft_receipts_subquery,
    _purchase_pending_receipt_line_expr,
)
from utils import round_to_2_decimals, STOCK_COMPARE_EPSILON


def has_inbound_reference(purchase_order_id):
    """检查采购订单是否被任意采购入库单（表头或行级来源）引用。

    PUR-AUDIT-002：多订单选单生成入库时 InOrder.source_purchase_order_id=None，
    真实来源仅保存在 InOrderItem.source_purchase_order_item_id。删除采购订单前
    必须同时检查两层引用，否则可删除仍被入库明细引用的订单，破坏来源追溯
    和 received_quantity 执行进度。

    返回 True 表示存在引用（不可删除），False 表示无引用。
    """
    # 表头级来源：单来源下推入库
    if InOrder.query.filter_by(source_purchase_order_id=purchase_order_id).first():
        return True
    # 行级来源：多来源选单入库
    referenced = db.session.query(InOrderItem.id).join(
        PurchaseOrderItem,
        InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id
    ).filter(
        PurchaseOrderItem.purchase_order_id == purchase_order_id
    ).first()
    return referenced is not None


def build_purchase_order_execution(order):
    items = list(order.items or [])
    item_ids = [item.id for item in items if item.id]
    completed_by_item = {}
    if item_ids:
        receipts = _purchase_completed_receipts_subquery(order_ids=[order.id], deduct_returns=True)
        rows = db.session.query(
            receipts.c.item_id, receipts.c.received_quantity, receipts.c.returned_quantity,
            receipts.c.terminated_quantity, receipts.c.replacement_quantity,
        ).filter(receipts.c.item_id.in_(item_ids)).all()
        for item_id, net_qty, returned_qty, terminated_qty, replaced_qty in rows:
            completed_by_item[item_id] = (net_qty, returned_qty, terminated_qty, replaced_qty)

    execution = {}
    for item in items:
        order_qty = round(item.quantity or 0, 4)
        pushed_qty = round(item.received_quantity or 0, 4)
        net_qty, returned_qty, terminated_qty, replaced_qty = completed_by_item.get(item.id) or (0, 0, 0, 0)
        completed_qty = round(net_qty + returned_qty, 4)
        fulfilled_qty = round(net_qty + terminated_qty, 4)
        pending_receive_qty = round(max(pushed_qty - completed_qty + replaced_qty, 0), 4)
        remaining_to_push = 0 if order.status == 'closed' else round(max(order_qty - pushed_qty, 0), 4)
        if order.status == 'closed':
            status = 'closed'
        elif fulfilled_qty + STOCK_COMPARE_EPSILON >= order_qty and order_qty > 0:
            status = 'completed'
        elif completed_qty > 0:
            status = 'partial_completed'
        elif pushed_qty > 0:
            status = 'pushed'
        else:
            status = 'pending'
        execution[item.id] = {
            'order_quantity': order_qty,
            'pushed_quantity': round(pushed_qty + replaced_qty, 4),
            'completed_quantity': completed_qty,
            'net_quantity': net_qty,
            'fulfilled_quantity': fulfilled_qty,
            'returned_quantity': returned_qty,
            'pending_receive_quantity': pending_receive_qty,
            'remaining_to_push': remaining_to_push,
            'status': status,
        }
    return execution


def purchase_order_status_label(status):
    return {
        'pending': '未入库',
        'partial': '部分入库',
        'completed': '已入库',
        'closed': '已关闭',
    }.get(status, status or '-')


def _purchase_in_transit_line_expr():
    """行级未下推数量表达式：max(quantity − coalesce(received_quantity, 0), 0)。"""
    quantity = func.coalesce(PurchaseOrderItem.quantity, 0)
    received = func.coalesce(PurchaseOrderItem.received_quantity, 0)
    return case((quantity <= received, 0), else_=quantity - received)


# P2-9 采购在途唯一口径（收口）
# 在途定义：Σ 行级 max(quantity − coalesce(received_quantity, 0), 0)，
# 默认仅统计 PurchaseOrder.status in ('pending', 'partial')。
# 收口原因：历史上至少 6 处消费点各自内联"quantity - received_quantity"
# 聚合，且截断层次不一致——有的行级截断（供应商履约）、有的聚合后截断
# （补货候选/缺料分析：一行超收 -5 + 一行未收 +10 被错误算成 5）、
# 有的完全不截断（采购待办 remaining_qty：负数直接进汇总）。
# 要点：
# 1. 行级 max(0)——超收行不得以负数抵消其他行的在途；
# 2. case 表达式实现跨库 max——MySQL 无标量 MAX(a,b)（需 GREATEST），
#    SQLite 两者皆有，case 两端通用；
# 3. received_quantity 可能为 NULL（历史数据/直写 SQL），coalesce 防御；
# 4. 新消费点一律经由本组函数取数，禁止再内联在途聚合
#    （与 INVENTORY_TRUTH.md"口径唯一"哲学一致）。
def get_purchase_in_transit(material_id=None, supplier_id=None, statuses=('pending', 'partial'),
                            include_draft_as_pending=True, *, by_unit=False):
    """采购待收数量（单值版，默认口径为有效采购订单尚未完成实收的数量）。

    Args:
        material_id: 按物料过滤（可选）。
        supplier_id: 按供应商过滤（可选）。
        statuses: 采购单状态过滤。补货/缺料/待办链路一律用默认值；
            仅当语义确需含 completed 尾差时显式传入（如供应商档案卡
            沿用原 != 'closed' 语义时传 ('pending','partial','completed')）。
        include_draft_as_pending: 默认 True 返回尚未完成实收的采购待收量；
            传入 False 时返回扣除草稿占用后的未下推量。
        by_unit: 分单位返回有余额的数量，供跨物料的供应商画像等使用。

    Returns:
        float: 待收按收货精度，未下推按订单精度，无匹配行时为 0。
    """
    if not include_draft_as_pending:
        line_expr = _purchase_in_transit_line_expr()
        query = db.session.query(
            func.coalesce(func.sum(line_expr), 0)
        ).select_from(PurchaseOrderItem).join(PurchaseOrder, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id).filter(
            PurchaseOrder.status.in_(statuses)
        )
    else:
        open_order_ids = select(PurchaseOrder.id).where(PurchaseOrder.status.in_(statuses))
        receipts = _purchase_completed_receipts_subquery(order_ids=open_order_ids, deduct_returns=True)
        drafts = _purchase_pending_draft_receipts_subquery(order_ids=open_order_ids)
        line_expr = _purchase_pending_receipt_line_expr(
            receipts.c.received_quantity + receipts.c.terminated_quantity,
            drafts.c.draft_quantity, receipts.c.returned_quantity,
        )
        query = db.session.query(
            func.coalesce(func.sum(line_expr), 0)
        ).select_from(PurchaseOrderItem).join(PurchaseOrder, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id).outerjoin(
            receipts, receipts.c.item_id == PurchaseOrderItem.id
        ).outerjoin(
            drafts, drafts.c.item_id == PurchaseOrderItem.id
        ).filter(
            PurchaseOrder.status.in_(statuses)
        )
    if material_id is not None:
        query = query.filter(PurchaseOrderItem.material_id == material_id)
    if supplier_id is not None:
        query = query.filter(PurchaseOrder.supplier_id == supplier_id)
    if by_unit:
        rows = (query.outerjoin(Material, Material.id == PurchaseOrderItem.material_id)
                .outerjoin(Unit, Unit.id == Material.unit_id)
                .with_entities(Unit.name, func.sum(line_expr)).group_by(Unit.name).order_by(Unit.name))
        return {unit: round(qty, 4) for unit, qty in rows if qty and qty > STOCK_COMPARE_EPSILON}
    row = query.first()
    if not include_draft_as_pending:
        return round(float(row[0] or 0), 4) if row else 0
    return round_to_2_decimals(row[0] if row else 0)


def purchase_due_summary(orders, today):
    """按当前页的采购行汇总实际到货与承诺，避免按行重复查询。"""
    ids = [order.id for order in orders if order.status in ('pending', 'partial')]
    if not ids:
        return {}
    receipts = _purchase_completed_receipts_subquery(order_ids=ids, deduct_returns=True)
    promises = _purchase_commitment_posted()
    rows = db.session.query(
        PurchaseOrderItem, PurchaseOrder.expected_date, promises.c.posted,
        func.coalesce(receipts.c.received_quantity + receipts.c.terminated_quantity, 0),
    ).select_from(PurchaseOrderItem).join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderItem.purchase_order_id
    ).outerjoin(receipts, receipts.c.item_id == PurchaseOrderItem.id
    ).outerjoin(promises, promises.c.item_id == PurchaseOrderItem.id).filter(PurchaseOrder.id.in_(ids))
    result = {}
    for line, original, posted, fulfilled in rows:
        left = round(line.quantity - fulfilled, 4)
        if left <= STOCK_COMPARE_EPSILON:
            continue
        segment = purchase_delivery_split(line, original, left, posted or 0, today)
        stats = result.setdefault(line.purchase_order_id, dict(effective_date=None, overdue_quantity=0, promised_quantity=0))
        due = segment['expected_date']
        if due and (not stats['effective_date'] or due < stats['effective_date']):
            stats['effective_date'] = due
        for key in ('promised_quantity', 'overdue_quantity'):
            stats[key] = round(stats[key] + segment[key], 4)
    return result


def purchase_delivery_segments():
    """每行的待收量仅分配一次。实收取净收和终止量，确认段只由目的仓实收兑现。"""
    order, item = PurchaseOrder, PurchaseOrderItem
    opened = order.status.in_(('pending', 'partial'))
    receipts = _purchase_completed_receipts_subquery(order_ids=select(order.id).where(opened), deduct_returns=True)
    promises = _purchase_commitment_posted()
    outstanding = func.round(item.quantity - func.coalesce(receipts.c.received_quantity, 0)
                             - func.coalesce(receipts.c.terminated_quantity, 0), 4)
    original, promise, confirmed = _purchase_delivery_fields(outstanding, promises.c.posted)
    lines = select(
        order.id.label('order_id'), item.id.label('item_id'), outstanding.label('qty'),
        original.label('original'), promise.label('promise'),
        case((promise == original, 0), else_=confirmed).label('confirmed'),
        func.round(func.min(outstanding, _purchase_in_transit_line_expr()), 4).label('push'),
    ).select_from(item).join(order, order.id == item.purchase_order_id).outerjoin(
        receipts, receipts.c.item_id == item.id,
    ).outerjoin(promises, promises.c.item_id == item.id).where(opened, outstanding > STOCK_COMPARE_EPSILON).cte()
    c = lines.c
    rest = func.round(c.qty - c.confirmed, 4)
    # 草稿只占原行。提示时把可下推余额优先列在较早的交期，避免两个队列重复显示同一余额。
    promised_push = case(
        (db.or_(c.original.is_(None), c.promise < c.original), func.min(c.confirmed, c.push)),
        else_=func.max(0, c.push - rest),
    )
    return select(
        c.order_id, c.item_id, c.original.label('due'), rest.label('qty'),
        func.round(c.push - promised_push, 4).label('push'),
    ).where(rest > STOCK_COMPARE_EPSILON).union_all(select(
        c.order_id, c.item_id, c.promise, c.confirmed, func.round(promised_push, 4),
    ).where(c.confirmed > STOCK_COMPARE_EPSILON)).subquery()


def pending_purchase_lines():
    """返回按交期分段的明细查询及列，调用方先筛选再分页。"""
    segments = purchase_delivery_segments()
    c = segments.c
    query = db.session.query(
        PurchaseOrderItem, PurchaseOrder, c.qty, c.due, c.push,
    ).select_from(PurchaseOrderItem).join(
        PurchaseOrder, PurchaseOrder.id == PurchaseOrderItem.purchase_order_id,
    ).join(segments, c.item_id == PurchaseOrderItem.id)
    return query, c


def purchase_due_orders(*, start=None, end=None):
    """区间内按采购单去重，取本区间的最早交期。"""
    segments = purchase_delivery_segments()
    c = segments.c
    earliest = func.min(c.due)
    query = db.session.query(PurchaseOrder, earliest).join(segments, c.order_id == PurchaseOrder.id)
    if start is not None:
        query = query.filter(c.due >= start)
    if end is not None:
        query = query.filter(c.due <= end)
    return query.group_by(PurchaseOrder.id).order_by(earliest.asc().nullslast(), PurchaseOrder.id)


def purchase_order_overdue_filter(today):
    segments = purchase_delivery_segments()
    return PurchaseOrder.id.in_(select(segments.c.order_id).where(segments.c.due < today))


def build_purchase_order_todo_summary():
    summary_rows = db.session.query(
        PurchaseOrder.status,
        func.count(PurchaseOrder.id),
        func.coalesce(func.sum(PurchaseOrder.total_amount), 0)
    ).group_by(PurchaseOrder.status).all()
    summary = {
        'pending_count': 0,
        'partial_count': 0,
        'completed_count': 0,
        'closed_count': 0,
        'pending_amount': 0,
        'partial_amount': 0,
        'completed_amount': 0,
        'closed_amount': 0,
        'open_count': 0,
        'open_amount': 0,
        'overdue_count': 0,
        'remaining_qty': 0,
    }
    for status, count, amount in summary_rows:
        summary[f'{status}_count'] = count or 0
        summary[f'{status}_amount'] = round_to_2_decimals(amount or 0)
    # P2-9 收口：未下推量扣除草稿占用，行级 max(0) 防超收行拉低汇总
    summary['remaining_qty'] = get_purchase_in_transit(include_draft_as_pending=False)
    # 首页待收货按已完成入库事实计算；remaining_qty 仍表示未下推量。
    summary['pending_receipt_qty'] = 0
    if summary['pending_count'] + summary['partial_count']:
        open_orders = select(PurchaseOrder.id).where(PurchaseOrder.status.in_(('pending', 'partial')))
        receipts = _purchase_completed_receipts_subquery(order_ids=open_orders, deduct_returns=True)
        remaining = (func.coalesce(PurchaseOrderItem.quantity, 0) - func.coalesce(receipts.c.received_quantity, 0)
                     - func.coalesce(receipts.c.terminated_quantity, 0))
        summary['pending_receipt_qty'] = float(db.session.query(
            func.coalesce(func.sum(case((remaining > 0, remaining), else_=0)), 0)
        ).outerjoin(receipts, receipts.c.item_id == PurchaseOrderItem.id).filter(
            PurchaseOrderItem.purchase_order_id.in_(open_orders)).scalar() or 0)
    summary['overdue_count'] = PurchaseOrder.query.filter(purchase_order_overdue_filter(date.today())).count()
    summary['open_count'] = summary['pending_count'] + summary['partial_count']
    summary['open_amount'] = round_to_2_decimals(summary['pending_amount'] + summary['partial_amount'])
    return summary


def get_purchase_in_transit_by_material(material_ids, statuses=('pending', 'partial'),
                                        include_draft_as_pending=True):
    """get_purchase_in_transit 的按物料批量版，返回 {material_id: qty}。

    默认返回有效采购订单尚未完成实收的“采购待收”数量，供补货预测、缺料分析、
    智能补货等消费点使用，单次查询防 N+1；material_ids 为空时返回 {}。
    """
    if not material_ids:
        return {}
    if not include_draft_as_pending:
        rows = db.session.query(
            PurchaseOrderItem.material_id,
            func.coalesce(func.sum(_purchase_in_transit_line_expr()), 0),
        ).join(PurchaseOrder, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id).filter(
            PurchaseOrderItem.material_id.in_(material_ids),
            PurchaseOrder.status.in_(statuses),
        ).group_by(PurchaseOrderItem.material_id).all()
    else:
        open_order_ids = select(PurchaseOrder.id).where(PurchaseOrder.status.in_(statuses))
        receipts = _purchase_completed_receipts_subquery(order_ids=open_order_ids, deduct_returns=True)
        drafts = _purchase_pending_draft_receipts_subquery(order_ids=open_order_ids)
        line_expr = _purchase_pending_receipt_line_expr(
            receipts.c.received_quantity + receipts.c.terminated_quantity,
            drafts.c.draft_quantity, receipts.c.returned_quantity,
        )
        rows = db.session.query(
            PurchaseOrderItem.material_id,
            func.coalesce(func.sum(line_expr), 0),
        ).join(PurchaseOrder, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id).outerjoin(
            receipts, receipts.c.item_id == PurchaseOrderItem.id
        ).outerjoin(
            drafts, drafts.c.item_id == PurchaseOrderItem.id
        ).filter(
            PurchaseOrderItem.material_id.in_(material_ids),
            PurchaseOrder.status.in_(statuses),
        ).group_by(PurchaseOrderItem.material_id).all()
    return {material_id: round_to_2_decimals(qty or 0) for material_id, qty in rows}
