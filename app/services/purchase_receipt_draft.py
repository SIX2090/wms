"""按采购单建立入库草稿，延续调用层的锁、提交和回滚边界。"""

from datetime import date

from flask import url_for
from flask_login import current_user

from core.audit import log_operation
from core.settings import purchase_order_to_in_order_enabled
from db import db
from models import InOrder, InOrderItem, PurchaseOrder, PurchaseOrderItem
from services.document_line_values import resolve_item_contract
from services.order_numbering import generate_order_no
from services.purchase_fulfillment import (
    _locked_purchase_push_items, _purchase_reservation_error, update_purchase_order_status,
)
from services.purchase_line_checks import validate_purchase_receive_quantity
from services.stock_primitives import get_default_warehouse
from services.warehouse_validation import validate_inventory_warehouse
from utils import recalculate_order_total, round_money_product, round_to_2_decimals


def _create_in_order_from_purchase_order_core(order, warehouse='', remark='', submitted_qty_by_id=None, *,
                                              receipt_date=None, response_out=None, commit=True):
    from flask import g, has_request_context
    _web_command_receipt = has_request_context() and getattr(g, 'web_document_receipt', None)
    if not purchase_order_to_in_order_enabled():
        return None, '系统已关闭采购订单下推入库单'
    source_items = _locked_purchase_push_items(PurchaseOrderItem.purchase_order_id == order.id)
    order = db.session.get(PurchaseOrder, order.id, populate_existing=True) or order
    if order.status == 'completed':
        return None, '该采购单已全部入库'
    if order.status == 'closed':
        return None, '该采购单已关闭，不能继续入库'

    if not order.supplier:
        return None, '采购单缺少有效供应商，请先核对原单'

    warehouse_obj, warehouse_error = validate_inventory_warehouse(warehouse) if warehouse else (get_default_warehouse(), None)
    if not warehouse_obj:
        return None, warehouse_error or '请选择入库仓库'
    warehouse = warehouse_obj.name
    submitted_qty_by_id = submitted_qty_by_id if isinstance(submitted_qty_by_id, dict) else {}
    receivable_items = []
    for item in source_items:
        remain_qty = round((item.quantity or 0) - (item.received_quantity or 0), 4)
        if remain_qty <= 0:
            continue
        if submitted_qty_by_id:
            if item.id not in submitted_qty_by_id:
                continue
            requested = submitted_qty_by_id.get(item.id) or 0
            receive_qty = remain_qty if requested == remain_qty else round_to_2_decimals(requested)
            if item.quantity != round_to_2_decimals(item.quantity) and receive_qty > remain_qty:
                return None, '入库数量不能大于采购单未入库数量'
            if receive_qty <= 0:
                continue
        else:
            receive_qty = remain_qty
        reservation_error = _purchase_reservation_error(item)
        if reservation_error:
            return None, reservation_error
        valid_qty, qty_msg = validate_purchase_receive_quantity(
            item,
            receive_qty,
            item.material.code if item.material else item.material_id,
        )
        if not valid_qty:
            return None, qty_msg
        receivable_items.append((item, receive_qty))
    if not receivable_items:
        update_purchase_order_status(order)
        if commit and not _web_command_receipt:
            db.session.commit()
        return None, '该采购单没有可入库数量'

    in_order = InOrder(
        order_no=generate_order_no('IN'),
        date=receipt_date or date.today(),
        supplier_id=order.supplier_id,
        business_type='采购入库',
        purpose=f'采购单 {order.order_no} 入库',
        warehouse=warehouse,
        source_purchase_order_id=order.id,
        remark=remark or f'由采购单 {order.order_no} 下推生成',
        status='pending',
        operator_id=current_user.id,
    )
    db.session.add(in_order)
    db.session.flush()

    for item, receive_qty in receivable_items:
        price = round_to_2_decimals(item.price if item.price is not None else ((item.material.price if item.material else 0) or 0))
        # BUG-2026-09-18-013：入库明细的合同归属取采购明细（业务真实来源），采购明细
        # 为空时再退回采购单表头 —— 与 resolve_item_contract 的优先级保持一致。
        # 用户明确诉求：「采购入库单有合同编号」，下推时不能丢。
        item_contract_id, item_contract_no, item_project_name = resolve_item_contract(
            in_order,
            source_purchase_order_item=item,
        )
        from services.packing import _child
        db.session.add(InOrderItem(
            in_order_id=in_order.id,
            material_id=item.material_id,
            source_purchase_order_item_id=item.id,
            quantity=receive_qty,
            **_child(item, receive_qty, price, round_money_product(receive_qty, price)),
            contract_id=item_contract_id,
            contract_no=item_contract_no,
            project_name=item_project_name,
        ))
        item.received_quantity = round((item.received_quantity or 0) + receive_qty, 4)

    recalculate_order_total(in_order)
    update_purchase_order_status(order)
    if _web_command_receipt or response_out is not None:
        from services.web_document_idempotency import stage_document_response
        # 单张采购下推的首次响应与重复请求都必须使用提交前的入库单身份。
        payload = response_out if response_out is not None else {}
        payload.update({
            'status': 'success', 'msg': '已生成采购入库草稿，尚未入库，请核对后办理。',
            'id': in_order.id, 'order_no': in_order.order_no,
            'redirect_url': url_for('in_order_detail', id=in_order.id),
        })
        stage_document_response(payload)
    log_operation('采购单下推采购入库单', f'{order.order_no} -> {in_order.order_no}', 'in_order', in_order.id, commit=False)
    if commit:
        db.session.commit()
    return in_order, None
