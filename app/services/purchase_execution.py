"""采购来源执行进度与待收数量。只读查询不拥有事务。"""
from sqlalchemy import case, func, literal, select, union_all
from sqlalchemy.orm import joinedload

from db import db
from models import (
    InOrder, InOrderItem, Material, OutOrder, OutOrderItem, PurchaseOrder,
    PurchaseOrderItem, PurchaseRequest, PurchaseRequestItem, Supplier, Unit,
)
from services.report_filters import _document_warehouse_scope, _material_filter_clause, _supplier_filter_clause
from utils import STOCK_COMPARE_EPSILON, round_to_2_decimals


def _purchase_order_item_query(filters):
    """采购执行明细带全部筛选条件的 query（不含排序/分页）。

    BUG-2026-09-07-011：Supplier/Unit/PurchaseRequest 统一 outerjoin（排序映射用；
    supplier 关键词筛选原为 INNER JOIN，outerjoin+filter 语义等价）；
    排序移交给调用方（内存路径默认排序 / SQL 分页路径排序映射）。
    """
    query = PurchaseOrderItem.query.join(PurchaseOrder).join(Material, PurchaseOrderItem.material_id == Material.id)\
        .outerjoin(Supplier, PurchaseOrder.supplier_id == Supplier.id)\
        .outerjoin(Unit, Material.unit_id == Unit.id)\
        .outerjoin(PurchaseRequest, PurchaseOrder.purchase_request_id == PurchaseRequest.id)
    if filters.get('start_date'):
        query = query.filter(PurchaseOrder.date >= filters['start_date'])
    if filters.get('end_date'):
        query = query.filter(PurchaseOrder.date <= filters['end_date'])
    if filters.get('supplier_id'):
        query = query.filter(PurchaseOrder.supplier_id == filters['supplier_id'])
    supplier_clause = _supplier_filter_clause(filters.get('supplier'))
    if supplier_clause is not None:
        # BUG-2026-09-07-011：Supplier 已在查询构造时统一 outerjoin，此处只过滤
        query = query.filter(supplier_clause)
    if filters.get('status'):
        query = query.filter(PurchaseOrder.status == filters['status'])
    material_clause = _material_filter_clause(filters.get('material_code'))
    if material_clause is not None:
        query = query.filter(material_clause)
    # 采购订单本身不记录仓库；以来源采购入库明细或入库单主表关联的
    # 入库单仓库作为报表归属口径。未发生入库的采购订单尚无可确认的
    # 仓库归属，因此不纳入。
    #
    # BUG-2026-09-22-014：入库单 warehouse 字段存在「仓库名 / 仓库编码」
    # 两种历史写法——Web 端 in_order_add.html 下拉 value 取 warehouse.name，
    # 移动端 native_api 取 payload.warehouse_code（如 WH-TEST）。此前这里
    # 只用仓库名单边等值匹配，导致移动端录入的采购入库单全部落在过滤条件
    # 之外，采购执行/供应商汇总/物料汇总/价格分析四张报表恒为「当前条件下
    # 没有数据」。与仓库内其余报表一致改为 名称 OR 编码 双匹配（R6 同根因
    # 收敛；同型修复见 BUG-2026-08-17-002 / BUG-2026-08-18-004）。
    if filters.get('purchase_scope') in ('expected', 'unknown'):
        # 按计划到仓选来源行；实收跨仓合并一次，避免在另一仓收货后仍催整单。
        query = query.filter(PurchaseOrder.status.notin_(('draft', 'closed', 'completed', 'cancelled')))
        if filters.get('purchase_scope') == 'unknown':
            return query.filter(PurchaseOrderItem.confirmed_warehouse_id.is_(None)) if filters.get('all_warehouses') else query.filter(db.false())
        if not filters.get('all_warehouses'):
            return query.filter(PurchaseOrderItem.confirmed_warehouse_id == filters.get('warehouse_id'))
        return query.filter(PurchaseOrderItem.confirmed_warehouse_id.isnot(None))
    if filters.get('warehouse') and not filters.get('all_warehouses'):
        match_clause = _document_warehouse_scope(InOrder, filters)
        query = query.outerjoin(
            InOrderItem,
            InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id,
        ).outerjoin(
            InOrder,
            db.or_(
                InOrderItem.in_order_id == InOrder.id,
                InOrder.source_purchase_order_id == PurchaseOrder.id,
            ),
        ).filter(match_clause).distinct()
    return query


def _purchase_completed_receipts_subquery(filters=None, order_ids=None, deduct_returns=False):
    """Completed inbound facts, including old header-only links, without per-row queries.

    Explicit source-line links win. Legacy rows without a source line are assigned
    once in receipt-ID/order-line-ID order within the same order and material.
    The last order line retains historical over-receipts instead of hiding them.
    Allocation precedes warehouse filtering so splitting warehouses never duplicates
    a legacy receipt. When deduct_returns=True (purchase reports), completed
    「采购退货出库」 quantities are deducted from net receipts and exposed as
    returned_quantity. This only reads facts; it never repairs or rewrites documents.
    """
    if order_ids is None and filters is not None:
        allowed = _purchase_order_item_query(filters).with_entities(
            PurchaseOrderItem.purchase_order_id.label('order_id')).distinct().subquery()
        order_ids = select(allowed.c.order_id)
    if deduct_returns:
        disposition = getattr(OutOrder, 'purchase_return_disposition', literal(None))
        return_query = select(
            OutOrderItem.source_in_order_item_id.label('in_item_id'),
            func.sum(OutOrderItem.quantity).label('returned_quantity'),
            func.sum(case((disposition == 'terminate', OutOrderItem.quantity), else_=0)).label('terminated_quantity'),
            func.sum(case((disposition == 'replace', OutOrderItem.quantity), else_=0)).label('replacement_quantity'),
        ).join(OutOrder, OutOrderItem.out_order_id == OutOrder.id).where(
            OutOrder.business_type == '采购退货出库',
            OutOrder.status == 'completed',
            OutOrderItem.source_in_order_item_id.isnot(None),
        )
        if filters and filters.get('end_date'):
            return_query = return_query.where(OutOrder.date <= filters['end_date'])
        returned_by_in_item = return_query.group_by(OutOrderItem.source_in_order_item_id).cte()
        ret_col = func.coalesce(returned_by_in_item.c.returned_quantity, 0)
        net_in_qty = case(
            (InOrderItem.quantity - ret_col > 0, InOrderItem.quantity - ret_col),
            else_=0,
        )
        linked_query = select(
            InOrderItem.source_purchase_order_item_id.label('item_id'),
            InOrder.id.label('receipt_order_id'),
            func.sum(net_in_qty).label('received_quantity'),
            func.sum(ret_col).label('returned_quantity'),
            func.sum(func.coalesce(returned_by_in_item.c.terminated_quantity, 0)).label('terminated_quantity'),
            func.sum(func.coalesce(returned_by_in_item.c.replacement_quantity, 0)).label('replacement_quantity'),
        ).join(InOrder, InOrderItem.in_order_id == InOrder.id).join(
            PurchaseOrderItem, InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id,
        ).outerjoin(
            returned_by_in_item, returned_by_in_item.c.in_item_id == InOrderItem.id,
        ).where(
            InOrder.status == 'completed',
            InOrderItem.source_purchase_order_item_id.isnot(None),
        )
    else:
        returned_by_in_item = None
        linked_query = select(
            InOrderItem.source_purchase_order_item_id.label('item_id'),
            InOrder.id.label('receipt_order_id'),
            func.sum(InOrderItem.quantity).label('received_quantity'),
            literal(0.0).label('returned_quantity'),
            literal(0.0).label('terminated_quantity'),
            literal(0.0).label('replacement_quantity'),
        ).join(InOrder, InOrderItem.in_order_id == InOrder.id).join(
            PurchaseOrderItem, InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id,
        ).where(
            InOrder.status == 'completed',
            InOrderItem.source_purchase_order_item_id.isnot(None),
        )
    if order_ids is not None:
        linked_query = linked_query.where(PurchaseOrderItem.purchase_order_id.in_(order_ids))
    linked = linked_query.group_by(InOrderItem.source_purchase_order_item_id, InOrder.id).cte()
    direct = select(linked.c.item_id, func.sum(linked.c.received_quantity).label('quantity')).group_by(linked.c.item_id).cte()
    available = func.coalesce(PurchaseOrderItem.quantity, 0) - func.coalesce(direct.c.quantity, 0)
    capacity_query = select(
        PurchaseOrderItem.id.label('item_id'), PurchaseOrderItem.purchase_order_id.label('order_id'),
        PurchaseOrderItem.material_id.label('material_id'),
        case((available > 0, available), else_=0).label('capacity'),
    ).outerjoin(direct, direct.c.item_id == PurchaseOrderItem.id)
    if order_ids is not None:
        capacity_query = capacity_query.where(PurchaseOrderItem.purchase_order_id.in_(order_ids))
    capacity = capacity_query.cte()
    partition = [capacity.c.order_id, capacity.c.material_id]
    ranges = select(
        capacity.c.item_id, capacity.c.order_id, capacity.c.material_id,
        func.coalesce(func.sum(capacity.c.capacity).over(
            partition_by=partition, order_by=capacity.c.item_id, rows=(None, -1)), 0).label('start_qty'),
        func.sum(capacity.c.capacity).over(
            partition_by=partition, order_by=capacity.c.item_id, rows=(None, 0)).label('end_qty'),
        func.row_number().over(partition_by=partition, order_by=capacity.c.item_id.desc()).label('reverse_row'),
    ).cte()
    if deduct_returns:
        legacy_ret = func.coalesce(returned_by_in_item.c.returned_quantity, 0)
        legacy_net = case(
            (InOrderItem.quantity - legacy_ret > 0, InOrderItem.quantity - legacy_ret),
            else_=0,
        )
        legacy_query = select(
            InOrderItem.id.label('receipt_id'), InOrder.source_purchase_order_id.label('order_id'),
            InOrderItem.material_id.label('material_id'), InOrder.id.label('receipt_order_id'),
            legacy_net.label('quantity'),
            legacy_ret.label('returned_quantity'),
        ).join(InOrder, InOrderItem.in_order_id == InOrder.id).outerjoin(
            returned_by_in_item, returned_by_in_item.c.in_item_id == InOrderItem.id,
        ).where(
            InOrder.status == 'completed', InOrder.source_purchase_order_id.isnot(None),
            InOrderItem.source_purchase_order_item_id.is_(None),
            db.or_(legacy_net > 0, legacy_ret > 0),
        )
    else:
        legacy_query = select(
            InOrderItem.id.label('receipt_id'), InOrder.source_purchase_order_id.label('order_id'),
            InOrderItem.material_id.label('material_id'), InOrder.id.label('receipt_order_id'),
            InOrderItem.quantity.label('quantity'),
            literal(0.0).label('returned_quantity'),
        ).join(InOrder, InOrderItem.in_order_id == InOrder.id).where(
            InOrder.status == 'completed', InOrder.source_purchase_order_id.isnot(None),
            InOrderItem.source_purchase_order_item_id.is_(None), InOrderItem.quantity > 0,
        )
    if order_ids is not None:
        legacy_query = legacy_query.where(InOrder.source_purchase_order_id.in_(order_ids))
    legacy = legacy_query.cte()
    legacy_ranges = select(
        *legacy.c,
        func.sum(legacy.c.quantity).over(partition_by=[legacy.c.order_id, legacy.c.material_id],
                                       order_by=legacy.c.receipt_id, rows=(None, 0)).label('end_qty'),
    ).cte()
    legacy_start = legacy_ranges.c.end_qty - legacy_ranges.c.quantity
    lower = case((ranges.c.start_qty > legacy_start, ranges.c.start_qty), else_=legacy_start)
    upper = case((ranges.c.reverse_row == 1, legacy_ranges.c.end_qty),
                 (ranges.c.end_qty < legacy_ranges.c.end_qty, ranges.c.end_qty), else_=legacy_ranges.c.end_qty)
    # AUD-020：历史单头关联采购退货按分配比例准确投影，不再硬编码 0.0
    allocated_qty = case((upper > lower, upper - lower), else_=0.0)
    allocated_ret = case(
        (db.and_(legacy_ranges.c.quantity > 0, upper > lower),
         allocated_qty * legacy_ranges.c.returned_quantity / legacy_ranges.c.quantity),
        (db.and_(legacy_ranges.c.quantity <= 0, legacy_ranges.c.returned_quantity > 0, ranges.c.reverse_row == 1),
         legacy_ranges.c.returned_quantity),
        else_=0.0,
    )
    allocated = select(
        ranges.c.item_id, legacy_ranges.c.receipt_order_id,
        func.sum(allocated_qty).label('received_quantity'),
        func.sum(allocated_ret).label('returned_quantity'),
        literal(0.0).label('terminated_quantity'),
        literal(0.0).label('replacement_quantity'),
    ).select_from(ranges.join(legacy_ranges, db.and_(
        ranges.c.order_id == legacy_ranges.c.order_id, ranges.c.material_id == legacy_ranges.c.material_id,
    ))).where(
        db.or_(
            upper > lower,
            db.and_(legacy_ranges.c.quantity <= 0, legacy_ranges.c.returned_quantity > 0, ranges.c.reverse_row == 1),
        )
    ).group_by(ranges.c.item_id, legacy_ranges.c.receipt_order_id)
    receipts = union_all(
        select(linked.c.item_id, linked.c.receipt_order_id, linked.c.received_quantity, linked.c.returned_quantity,
               linked.c.terminated_quantity, linked.c.replacement_quantity),
        allocated,
    ).subquery()
    query = select(
        receipts.c.item_id,
        func.round(func.sum(receipts.c.received_quantity), 4).label('received_quantity'),
        func.round(func.sum(receipts.c.returned_quantity), 4).label('returned_quantity'),
        func.round(func.sum(receipts.c.terminated_quantity), 4).label('terminated_quantity'),
        func.round(func.sum(receipts.c.replacement_quantity), 4).label('replacement_quantity'),
    )
    if filters is not None and not filters.get('all_warehouses') and filters.get('purchase_scope') not in ('expected', 'unknown'):
        # 历史同名入库可属于不同仓。跨仓分摊完后才按原入库单核对本次过账仓。
        scope = _document_warehouse_scope(InOrder, filters)
        if scope is not None:
            query = query.join(InOrder, InOrder.id == receipts.c.receipt_order_id).where(scope)
    return query.group_by(receipts.c.item_id).subquery()


def _purchase_pending_draft_receipts_subquery(order_ids=None, *, filters=None):
    """按采购订单明细统计待完成入库草稿占用数量，避免将草稿占用误算为已完成实收。"""
    q = select(
        InOrderItem.source_purchase_order_item_id.label('item_id'),
        func.coalesce(func.sum(InOrderItem.quantity), 0).label('draft_quantity'),
    ).join(InOrder, InOrderItem.in_order_id == InOrder.id).where(
        InOrder.status == 'pending',
        InOrderItem.source_purchase_order_item_id.isnot(None),
    )
    if order_ids is not None:
        q = q.join(
            PurchaseOrderItem,
            InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id,
        ).where(PurchaseOrderItem.purchase_order_id.in_(order_ids))
    if filters is not None and not filters.get('all_warehouses') and filters.get('purchase_scope') not in ('expected', 'unknown'):
        q = q.where(_document_warehouse_scope(InOrder, filters))
    return q.group_by(InOrderItem.source_purchase_order_item_id).subquery()


def _purchase_pending_receipt_line_expr(completed_col, draft_col, returned_col=None):
    """行级采购待收表达式：有效采购订单尚未完成实收的数量（AUD-009a）。

    - 存在关联待完成入库草稿时，扣除草稿占用，只按已完成实收扣减订购量；
    - 存在已完成采购退货冲减（returned > 0）时，直接以扣除退货后的真实净实收 completed 为准，
      防止未同步扣减的 PurchaseOrderItem.received_quantity 把退货后的在途量顶回 0；
    - 无退货且无关联入库单的历史直写数据（draft=0 且 completed=0）兼容沿用 received_quantity。
    """
    quantity = func.coalesce(PurchaseOrderItem.quantity, 0)
    reserved = func.coalesce(PurchaseOrderItem.received_quantity, 0)
    completed = func.coalesce(completed_col, 0)
    draft = func.coalesce(draft_col, 0)
    returned = func.coalesce(returned_col, 0) if returned_col is not None else 0
    net_without_draft = case((reserved > draft, reserved - draft), else_=0)
    effective_received = case(
        (returned > STOCK_COMPARE_EPSILON, completed),
        (completed >= net_without_draft, completed),
        else_=net_without_draft,
    )
    return case((quantity <= effective_received, 0), else_=quantity - effective_received)


def build_purchase_request_execution(valid_items, request_order=None):
    item_ids = [item.id for item in valid_items if item.id]
    ordered_by_item = {item_id: 0 for item_id in item_ids}
    received_by_item = {item_id: 0 for item_id in item_ids}
    if item_ids:
        from sqlalchemy import case as sa_case
        # BUG-2026-10-29-015 / PC-P1-01（2026-11-26 拍板）：
        # 未关闭采购单按整行采购量占用申请额度；已关闭采购单仅保留已完成实收量，
        # 释放未收货余量，防止关闭部分入库采购单后实收清零引发超额重复采购。
        receipts = _purchase_completed_receipts_subquery(order_ids=select(
            PurchaseOrderItem.purchase_order_id).where(
                PurchaseOrderItem.purchase_request_item_id.in_(item_ids)))
        effective_ordered = sa_case(
            (PurchaseOrder.status == 'closed', func.coalesce(receipts.c.received_quantity, 0)),
            else_=PurchaseOrderItem.quantity,
        )
        rows = db.session.query(
            PurchaseOrderItem.purchase_request_item_id,
            func.coalesce(func.sum(effective_ordered), 0),
            func.coalesce(func.sum(receipts.c.received_quantity), 0),
        ).join(PurchaseOrder, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id).outerjoin(
            receipts, receipts.c.item_id == PurchaseOrderItem.id,
        ).filter(
            PurchaseOrderItem.purchase_request_item_id.in_(item_ids),
        ).group_by(PurchaseOrderItem.purchase_request_item_id).all()
        for item_id, ordered_qty, received_qty in rows:
            ordered_by_item[item_id] = round(ordered_qty or 0, 4)
            received_by_item[item_id] = round(received_qty or 0, 4)

    # BUG-2026-09-22-016：手工建单（采购单新增/编辑保存、Excel 导入、复制采购单）
    # 的三条落库路径**都不写** purchase_request_item_id（见 purchase_order.py 的
    # 566/842/357 三处 PurchaseOrderItem(...) 构造），于是上面按
    # purchase_request_item_id 聚合的 ordered_by_item 对它们恒为 0 ——
    # 采购申请详情页的「已下推/未下推」永远显示满额未下推，同一申请可被**反复下推**
    # （实测：申请 100 → 手工采购 100 → 再次下推又生成 100，实际采购 200）。
    #
    # 兜底口径：把这些「挂在同一采购申请下、但明细未标记来源行」的采购量，
    # 按 **material_id** 回填到本申请的同物料申请行上。
    #
    # 两条关联线索都要用，缺一不可：
    #   ① purchase_order.purchase_request_id == 本申请（显式来源，最可靠）；
    #   ② 该采购单下推自本申请但表头字段缺失的历史数据 —— 用
    #      remark 反查（下推生成的备注固定为 '由采购申请 {request_no} 下推生成'，
    #      见 routes/purchase_request.py 下推路径），兼容早期版本未写表头字段的单据。
    # 两者取并集，且只取 purchase_request_item_id IS NULL 的明细（已显式关联的不重复计）。
    #
    # 分摊口径（**按行序先到先得**，已与产品确认）：同一物料在本申请里出现多行时
    # （如两行各 50），把手工采购量依次填满第 1 行、剩余才进第 2 行 —— 与下推接口
    # 按行分配时的直觉一致，结果确定可复现；平均分摊会产生「每行都不是整数」且
    # 与实际采购行为对不上的账面，更难解释。
    #
    # 刻意不做的事：不因为这条兜底去回写 purchase_request_item_id ——
    # 手工单本来就与具体申请行无绑定关系，硬写会篡改用户没表达过的意图，
    # 也会让「编辑采购单」在整批重建明细时丢掉该字段（重回本 BUG）。
    if item_ids:
        request_ids = set()
        # 优先用调用方显式传入的申请单（最可靠）；否则从明细的 FK 上取。
        if request_order is not None and getattr(request_order, 'id', None):
            request_ids.add(request_order.id)
        else:
            for item in valid_items:
                rid = getattr(item, 'purchase_request_id', None)
                if rid:
                    request_ids.add(rid)
        request_nos = set()
        if request_order is not None and getattr(request_order, 'request_no', None):
            request_nos.add(request_order.request_no)
        else:
            for request_id in request_ids:
                req = db.session.get(PurchaseRequest, request_id)
                if req is not None and req.request_no:
                    request_nos.add(req.request_no)

        or_clauses = [PurchaseOrder.purchase_request_id.in_(request_ids)] if request_ids else []
        if request_nos:
            # 历史数据线索：备注里带本申请单号（用 like 而非等值，容忍备注前后缀）。
            for request_no in request_nos:
                or_clauses.append(PurchaseOrder.remark.like(f'%{request_no}%'))

        if or_clauses:
            from sqlalchemy import case as sa_case
            receipts = _purchase_completed_receipts_subquery(order_ids=select(
                PurchaseOrder.id).where(db.or_(*or_clauses)))
            effective_unlinked_ordered = sa_case(
                (PurchaseOrder.status == 'closed', func.coalesce(receipts.c.received_quantity, 0)),
                else_=PurchaseOrderItem.quantity,
            )
            unlinked_rows = db.session.query(
                PurchaseOrderItem.material_id,
                func.coalesce(func.sum(effective_unlinked_ordered), 0),
                func.coalesce(func.sum(receipts.c.received_quantity), 0),
            ).join(PurchaseOrder, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id).outerjoin(
                receipts, receipts.c.item_id == PurchaseOrderItem.id,
            ).filter(
                db.or_(*or_clauses),
                PurchaseOrderItem.purchase_request_item_id.is_(None),
                PurchaseOrderItem.material_id.in_(
                    [item.material_id for item in valid_items if item.material_id]
                ),
            ).group_by(PurchaseOrderItem.material_id).all()

            unlinked_by_material = {}
            for material_id, qty, received_qty in unlinked_rows:
                unlinked_by_material[material_id] = {
                    'ordered': round(qty or 0, 4),
                    'received': round(received_qty or 0, 4),
                }

            # 按行序先到先得：同一物料的多行申请按 id 升序依次取用兜底额度。
            for material_id in list(unlinked_by_material.keys()):
                bucket = unlinked_by_material[material_id]
                remaining_ordered = bucket['ordered']
                remaining_received = bucket['received']
                same_material_items = sorted(
                    (it for it in valid_items if it.material_id == material_id and it.id),
                    key=lambda it: it.id,
                )
                for item in same_material_items:
                    if remaining_ordered <= STOCK_COMPARE_EPSILON:
                        break
                    if item.id not in ordered_by_item:
                        continue
                    take = min(remaining_ordered, max(
                        round(item.quantity or 0, 4) - ordered_by_item[item.id], 0))
                    if take <= STOCK_COMPARE_EPSILON:
                        continue
                    ordered_by_item[item.id] = round(ordered_by_item[item.id] + take, 4)
                    remaining_ordered = round(remaining_ordered - take, 4)
                    # 已入库量按同比例（不超过已计下推量）回填，保证
                    # remaining_to_receive = ordered - received 不出现负数。
                    take_received = min(remaining_received, take)
                    if take_received > STOCK_COMPARE_EPSILON:
                        received_by_item[item.id] = round(received_by_item.get(item.id, 0) + take_received, 4)
                        remaining_received = round(remaining_received - take_received, 4)

    execution = {}
    for item in valid_items:
        request_qty = round(item.quantity or 0, 4)
        ordered_qty = round(ordered_by_item.get(item.id, 0), 4)
        received_qty = round(received_by_item.get(item.id, 0), 4)
        remaining_to_order = round(max(request_qty - ordered_qty, 0), 4)
        remaining_to_receive = round(max(ordered_qty - received_qty, 0), 4)
        if received_qty + STOCK_COMPARE_EPSILON >= request_qty and request_qty > 0:
            status = 'completed'
        elif ordered_qty > 0 or received_qty > 0:
            status = 'partial'
        else:
            status = 'pending'
        execution[item.id] = {
            'request_quantity': request_qty,
            'ordered_quantity': ordered_qty,
            'received_quantity': received_qty,
            'remaining_to_order': remaining_to_order,
            'remaining_to_receive': remaining_to_receive,
            'status': status,
        }
    return execution


def unplaced_request_quantities(id_filter, warehouse):
    """未下推申请只统计本仓，未分仓行只参与全局汇总。"""
    pr_by_mat = {}
    pr_query = (
        PurchaseRequest.query.options(joinedload(PurchaseRequest.items))
        .filter(PurchaseRequest.status.in_(('pending', 'approved')))
        .order_by(PurchaseRequest.id.asc())
    )
    if id_filter is not None:
        pr_query = pr_query.filter(PurchaseRequest.items.any(PurchaseRequestItem.material_id.in_(id_filter)))
    if warehouse is not None:
        pr_query = pr_query.filter(PurchaseRequest.items.any(PurchaseRequestItem.project_warehouse_id == warehouse.id))
    for req in pr_query.all():
        valid_items = [
            it for it in (req.items or [])
            if it.material_id and (id_filter is None or int(it.material_id) in id_filter)
        ]
        if not valid_items:
            continue
        execution = build_purchase_request_execution(valid_items, req)
        for it in valid_items:
            # 先逐单分摊历史未标来源行的下推数量，再按仓筛选，避免同料多行重复抵扣。
            if warehouse is not None and it.project_warehouse_id != warehouse.id:
                continue
            rem = round_to_2_decimals(
                (execution.get(it.id) or {}).get('remaining_to_order', 0)
            )
            if rem > 0:
                mid = int(it.material_id)
                pr_by_mat[mid] = round_to_2_decimals(pr_by_mat.get(mid, 0) + rem)
    return pr_by_mat
