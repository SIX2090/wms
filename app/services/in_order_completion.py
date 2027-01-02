# -*- coding: utf-8 -*-
"""Shared inbound completion helpers for PC single, batch, and mobile confirmation paths."""
from __future__ import annotations

from uuid import uuid4

from models import DocumentPushLine


def check_inbound_materials(order):
    """Recheck live material status after acquiring the receipt write lock."""
    if getattr(order, 'business_type', None) == '其他入库' and getattr(order, 'id', None):
        from services.subcontract_returns import _return_error
        reason = _return_error(order)
        if reason:
            return reason
    inactive_return = False
    for item in order.items:
        if not item.material:
            return '入库明细物料不存在，请核对'
        if (item.material.status == 'inactive' and order.business_type == '销售退货入库'):
            inactive_return = True
            continue
        if (item.material.status or 'active') != 'active':
            return f'物料 {item.material.code} 已停用，禁止完成入库'
    if inactive_return:
        from services.sales_returns import check_shipment_return
        valid, message = check_shipment_return(order, posting=True)
        return None if valid else message
    return None


def check_supplied_receipt_order(order):
    """Validate customer-supplied inbound ownership rules across all completion paths."""
    if any(getattr(row, 'is_customer_supplied', False) for row in (order.items or [])):
        if order.business_type != '其他入库':
            return '含客供料的单据只能使用其他入库类型'
        if not order.customer_id:
            return '含客供料的其他入库单必须选择客户'
    return None


def find_pending_in_orders_for_purchase_order(purchase_order_id):
    """查询与采购订单关联（表头或明细行级）且尚未完成的采购入库草稿列表（按 ID 升序去重）。"""
    from sqlalchemy import or_
    from db import db
    from models import InOrder, InOrderItem, PurchaseOrderItem

    if not purchase_order_id:
        return []
    line_subq = (
        db.session.query(InOrderItem.in_order_id)
        .join(PurchaseOrderItem, InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id)
        .filter(PurchaseOrderItem.purchase_order_id == purchase_order_id)
    )
    return (
        InOrder.query.filter(
            InOrder.status == 'pending',
            or_(
                InOrder.source_purchase_order_id == purchase_order_id,
                InOrder.id.in_(line_subq),
            ),
        )
        .populate_existing()
        .order_by(InOrder.id.asc())
        .all()
    )


def get_purchase_order_completed_receipt_signature(purchase_order_id):
    """返回采购订单当前已完成关联入库事实签名 (completed_order_count, completed_qty_sum)。

    供关单锁前/锁后比对，防止 partial -> partial 场景下并发完成入库与关单同时成功。
    """
    from sqlalchemy import func as sa_func, or_
    from db import db
    from models import InOrder, InOrderItem, PurchaseOrderItem
    from utils import round_to_2_decimals

    if not purchase_order_id:
        return (0, 0.0)
    line_subq = (
        db.session.query(InOrderItem.in_order_id)
        .join(PurchaseOrderItem, InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id)
        .filter(PurchaseOrderItem.purchase_order_id == purchase_order_id)
    )
    completed_ids = [
        row[0]
        for row in db.session.query(InOrder.id)
        .filter(
            InOrder.status == 'completed',
            or_(
                InOrder.source_purchase_order_id == purchase_order_id,
                InOrder.id.in_(line_subq),
            ),
        )
        .all()
    ]
    if not completed_ids:
        return (0, 0.0)
    qty_sum = (
        db.session.query(sa_func.coalesce(sa_func.sum(InOrderItem.quantity), 0))
        .filter(InOrderItem.in_order_id.in_(completed_ids))
        .scalar()
        or 0
    )
    return (len(completed_ids), round_to_2_decimals(qty_sum))


def check_purchase_order_not_closed_for_inbound(order, *, lock_purchase_orders=True):
    """校验入库单关联的所有采购订单当前均未关闭（D-04）。

    不自动删除草稿，也不自动重开采购订单；发现任一关联采购订单为 closed 时返回
    (False, 提示先重新打开采购单的中文错误信息)。
    """
    from db import db
    from models import PurchaseOrder, PurchaseOrderItem

    if not order:
        return True, None
    po_ids = set()
    if getattr(order, 'source_purchase_order_id', None):
        po_ids.add(int(order.source_purchase_order_id))
    missing_item_ids = set()
    for item in (order.items or []):
        src = getattr(item, 'source_purchase_order_item', None)
        if src is not None and getattr(src, 'purchase_order_id', None):
            po_ids.add(int(src.purchase_order_id))
        elif getattr(item, 'source_purchase_order_item_id', None):
            missing_item_ids.add(int(item.source_purchase_order_item_id))
    if missing_item_ids:
        rows = (
            db.session.query(PurchaseOrderItem.purchase_order_id)
            .filter(PurchaseOrderItem.id.in_(missing_item_ids))
            .all()
        )
        for (pid,) in rows:
            if pid:
                po_ids.add(int(pid))
    if not po_ids:
        return True, None

    query = PurchaseOrder.query.filter(PurchaseOrder.id.in_(sorted(po_ids))).populate_existing()
    if lock_purchase_orders and db.engine.dialect.name != 'sqlite':
        query = query.order_by(PurchaseOrder.id.asc()).with_for_update()
    pos = query.all()
    closed_nos = sorted({
        (po.order_no or f'PO#{po.id}')
        for po in pos
        if (po.status or '').strip() == 'closed'
    })
    if closed_nos:
        return (
            False,
            f'关联采购订单 {"、".join(closed_nos)} 已关闭，请先重新打开采购单后再完成入库',
        )
    if len(pos) != len(po_ids) or any(not po.supplier for po in pos):
        return False, '来源采购订单缺少有效供应商，请先核对原单'
    if any(po.supplier_id != order.supplier_id for po in pos):
        return False, '采购入库单供应商与来源采购订单不一致，请先核对原单'
    return True, None


def check_purchase_over_receive_for_order(order):
    """Validate purchase over-receive limits for a pending inbound order under write lock."""
    from sqlalchemy import func as sa_func
    from db import db
    from models import InOrderItem
    from services.purchase_fulfillment import should_block_purchase_over_receive
    from utils import STOCK_COMPARE_EPSILON, round_to_2_decimals

    has_po_source = any(
        getattr(item, 'source_purchase_order_item_id', None) and getattr(item, 'source_purchase_order_item', None)
        for item in (order.items or [])
    )
    if not has_po_source:
        return True, None
    if not should_block_purchase_over_receive():
        return True, None

    qty_by_source = {}
    source_by_id = {}
    code_by_source = {}
    for item in (order.items or []):
        if not item.source_purchase_order_item_id or not item.source_purchase_order_item:
            continue
        sid = item.source_purchase_order_item_id
        qty_by_source[sid] = round(qty_by_source.get(sid, 0) + (item.quantity or 0), 4)
        source_by_id[sid] = item.source_purchase_order_item
        code_by_source[sid] = item.material.code if item.material else str(item.material_id)

    from services.purchase_fulfillment import purchase_return_disposition_totals
    # Both aggregates run under the caller's original write lock. Include drafts,
    # exclude this document, and keep validation in first-seen line order below.
    source_ids = list(qty_by_source)
    replacements, linked = {}, {}
    source_id = InOrderItem.source_purchase_order_item_id
    for offset in range(0, len(source_ids), 400):
        chunk = source_ids[offset:offset + 400]
        replacements.update(purchase_return_disposition_totals(chunk, 'replace'))
        linked.update(db.session.query(source_id, sa_func.sum(InOrderItem.quantity)).filter(
            source_id.in_(chunk), InOrderItem.in_order_id != order.id,
        ).group_by(source_id).all())

    for sid, this_order_qty in qty_by_source.items():
        source_item = source_by_id[sid]
        other_linked_qty = float(linked.get(sid) or 0)
        other_reserved = max(
            other_linked_qty - float(replacements.get(sid, 0)),
            max(0.0, float(source_item.received_quantity or 0) - this_order_qty),
        )
        effective_remain = round((source_item.quantity or 0) - other_reserved, 4)
        if (
            this_order_qty - effective_remain > STOCK_COMPARE_EPSILON
            or float(source_item.received_quantity or 0) - float(source_item.quantity or 0) > STOCK_COMPARE_EPSILON
        ):
            return False, f'物料 {code_by_source[sid]} 入库数量不能大于采购单未入库数量'
    return True, None


def sync_in_order_purchase_order_statuses(order):
    """Recalculate statuses for every purchase order linked at header or item level."""
    from models import PurchaseOrder
    from services.purchase_fulfillment import update_purchase_order_status

    affected_ids = set()
    if getattr(order, 'source_purchase_order_id', None):
        affected_ids.add(order.source_purchase_order_id)
    for item in (order.items or []):
        src = getattr(item, 'source_purchase_order_item', None)
        if src is not None and getattr(src, 'purchase_order_id', None):
            affected_ids.add(src.purchase_order_id)
    if not affected_ids:
        return []
    pos = PurchaseOrder.query.filter(PurchaseOrder.id.in_(affected_ids)).all()
    for po in pos:
        update_purchase_order_status(po)
    return pos


def execute_auto_push_requisition(order, actor=None, *, generate_order_no, reason='采购入库自动完成领料'):
    """Create and post the paired completed requisition inside the caller's locked transaction.

    Returns (auto_requisition, error_message). Does NOT commit or rollback; the caller
    owns transaction commit/rollback so inbound + requisition + audit remain atomic.
    """
    from flask_login import current_user
    from db import db
    from models import DocumentPushLine, OutOrder, OutOrderItem
    from utils import recalculate_order_total, round_money_product, round_to_2_decimals
    from services.document_stock_audit import (
        stage_stock_document_snapshot,
        stock_document_audit_checkpoint,
    )
    from services.warehouse_stock_service import apply_stock_delta

    if not getattr(order, 'auto_push_requisition', False):
        return None, None
    if order.business_type != '采购入库':
        return None, '仅采购入库单可以自动下推领料单'
    if _source_has_active_push(order.id):
        return None, '自动下推领料单已处理，不能重复操作'

    resolved_actor = actor if actor is not None else (
        current_user if getattr(current_user, 'is_authenticated', False) else None
    )
    actor_id = getattr(resolved_actor, 'id', None) or order.operator_id
    request_id = f'auto-requisition-{order.id}-{uuid4().hex}'
    auto_requisition = OutOrder(
        order_no=generate_order_no('OUT'),
        date=order.date,
        business_type='领料单',
        warehouse=order.warehouse,
        location=order.location,
        purpose='自动下推领料单',
        contract_id=order.contract_id,
        contract_no=order.contract_no,
        project_name=order.project_name,
        status='completed',
        operator_id=actor_id,
        remark=f'由采购入库单 {order.order_no} 自动下推并完成领料',
    )
    db.session.add(auto_requisition)
    db.session.flush()
    requisition_checkpoint = stock_document_audit_checkpoint(auto_requisition, created=True)

    for source_item in (order.items or []):
        price = round_to_2_decimals(source_item.material.price or 0) if source_item.material else 0
        target_item = OutOrderItem(
            out_order_id=auto_requisition.id,
            material_id=source_item.material_id,
            quantity=source_item.quantity,
            price=price,
            amount=round_money_product(source_item.quantity or 0, price),
            contract_id=source_item.contract_id,
            contract_no=source_item.contract_no,
            project_name=source_item.project_name,
            remark=source_item.remark,
        )
        db.session.add(target_item)
        db.session.flush()
        db.session.add(DocumentPushLine(
            source_document_type='purchase_in_order',
            source_document_id=order.id,
            source_document_no=order.order_no,
            source_item_id=source_item.id,
            target_document_type='requisition',
            target_document_id=auto_requisition.id,
            target_document_no=auto_requisition.order_no,
            target_item_id=target_item.id,
            pushed_quantity=source_item.quantity or 0,
            status='active',
            request_id=request_id,
            created_by=actor_id,
        ))
    # 自动办理也先保存全套来源关联，过账时与人工下推使用同一份行级依据。
    db.session.flush()
    for target_item in auto_requisition.items:
        stock_ok, stock_error = apply_stock_delta(
            target_item.material,
            -(target_item.quantity or 0),
            transaction_type='out',
            reference_type='out_order',
            reference_id=auto_requisition.id, line=target_item,
            warehouse=order.warehouse,
            location=order.location,
            operator_id=actor_id,
        )
        if not stock_ok:
            return None, stock_error or '自动下推领料单扣减库存失败'
    recalculate_order_total(auto_requisition)
    stage_stock_document_snapshot(
        auto_requisition,
        deleting=False,
        actor=resolved_actor,
        operation='complete_out_order',
        checkpoint=requisition_checkpoint,
        reason=reason,
    )
    return auto_requisition, None


def _active_in_order_push_lines(order_id):
    return DocumentPushLine.query.filter_by(
        source_document_id=order_id, status='active'
    ).filter(DocumentPushLine.source_document_type.in_(('purchase_in_order', 'other_in_order', 'product_in_order', 'sales_return')))


def _source_has_active_push(order_id):
    return _active_in_order_push_lines(order_id).first() is not None


def post_in_order_in_transaction(order, *, actor, generate_order_no, supplied_receipt_error,
                                 sales_return_remaining_check):
    """持有单据写锁后办理入库及自动领料。返回领料单和错误，调用方决定提交或回滚。"""
    from core.settings import location_management_enabled
    from services.stock_primitives import assert_warehouse_active, get_default_warehouse
    from services.warehouse_stock_service import apply_stock_delta
    from utils import round_to_2_decimals
    if not order.items:
        return None, '请至少添加一条入库明细'
    from services.device_quantities import equipment_document_error
    ownership_error = check_inbound_materials(order) or supplied_receipt_error(order) or equipment_document_error(order)
    if ownership_error:
        return None, ownership_error
    # 加锁后再做仓库赋值与必填校验，避免锁前修改被 rollback 丢弃。
    # 未填写时若开启“录单优先取默认仓库”，自动带入默认仓库。
    if not order.warehouse:
        default_wh = get_default_warehouse()
        if default_wh:
            order.warehouse = default_wh.name
    if not order.warehouse:
        return None, '入库单必须填写仓库'
    # PUR-AUDIT-003：草稿保存后仓库可能被停用，完成前必须复核 active 状态
    wh_ok, wh_msg = assert_warehouse_active(order.warehouse, allow_empty=False)
    if not wh_ok:
        return None, wh_msg
    # P1-BUGFIX: 库位管理启用时 location 必填（AGENTS.md 规则二）
    if location_management_enabled() and not (order.location or '').strip():
        return None, '库位管理已启用，请选择库位'
    # P1-5 销售退货入库：防超退真闸（加锁后校验，关闭"两单并发完成同一
    # 原行都通过锁前校验"的竞态窗口。pending 单不在已退量聚合内，不自斥）
    if order.business_type == '销售退货入库':
        ret_ok, ret_msg = sales_return_remaining_check(order, require_shipment=True)
        if not ret_ok:
            return None, ret_msg
    if (getattr(order, 'source_work_order_id', None) or getattr(order, 'source_project_requisition_id', None)
            or (getattr(order, 'purpose', '') or '').startswith('生产退料：原领料单 ')):
        from services.work_order_sync import check_work_order_return_remaining
        wo_ret_ok, wo_ret_msg = check_work_order_return_remaining(order)
        if not wo_ret_ok:
            return None, wo_ret_msg
    if getattr(order, 'source_work_order_id', None):
        from services.work_order_sync import check_work_order_finished_receipt

        finish_error = check_work_order_finished_receipt(order)
        if finish_error:
            return None, finish_error
    po_open_ok, po_open_msg = check_purchase_order_not_closed_for_inbound(order, lock_purchase_orders=True)
    if not po_open_ok:
        return None, po_open_msg
    po_ok, po_msg = check_purchase_over_receive_for_order(order)
    if not po_ok:
        return None, po_msg
    # BUG-2026-08-04-015 修复：移除 is_recompleted 递增。
    # 反提交（revert_in_order）不再释放 received_quantity 预留，
    # 因此重新完成时无需再次递增，避免 反提交→编辑→重新完成 双计数。
    # 采购单 received_quantity 由 /in_order/add 保存、update_completed、
    # delete_in_order 处维护，完成仅代表库存入账，不改变接收数量。
    # P2-3 收敛：库位开关判定下沉到 apply_stock_delta 内部（请求级缓存，
    # 与 BUG-2026-08-23-002 提升开关到循环外的优化等效）。
    for item in order.items:
        if item.material:
            ok, err = apply_stock_delta(
                item.material, item.quantity or 0,
                transaction_type='in',
                reference_type='in_order',
                reference_id=order.id, line=item,
                warehouse=order.warehouse,
                location=order.location,
            )
            if not ok:
                return None, err or '库存增加失败'

    order.status = 'completed'
    order.total_amount = round_to_2_decimals(sum((item.amount or 0) for item in order.items))
    sync_in_order_purchase_order_statuses(order)
    if getattr(order, 'source_work_order_id', None):
        from services.work_order_sync import sync_work_order_execution_from_db
        sync_work_order_execution_from_db(order.source_work_order_id)
    auto_requisition, req_err = execute_auto_push_requisition(
        order, actor=actor, generate_order_no=generate_order_no, reason='采购入库自动完成领料',
    )
    if req_err:
        return None, req_err
    return auto_requisition, None
