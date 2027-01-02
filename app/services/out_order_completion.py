"""出库单锁内办理。失败返回原因，持锁调用方提交或回滚。"""
from core.settings import location_management_enabled
from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
from services.stock_primitives import assert_warehouse_active, get_default_warehouse
from services.warehouse_identity import resolve_warehouse_text
from utils import recalculate_order_total


def _out_order_party_label(business_type):
    return {'其他出库': '客户/领用单位', '采购退货出库': '供应商',
            '销售出库': '客户'}.get(business_type, '领料部门')


def post_out_order_in_transaction(
        order, *, force_submit, check_anomalies, validate_sales_outbound_warehouse,
        sales_outbound_remaining_check, purchase_return_remaining_check, stock_error_for,
        sync_sales_order_shipment):
    from services.warehouse_stock_service import apply_stock_delta
    audit_checkpoint = stock_document_audit_checkpoint(order)
    if not order.items:
        return '请至少添加一条出库明细' if order.business_type == '销售出库' else '请至少添加一条领料明细'
    # 加锁后再做仓库赋值与必填校验，避免锁前修改被 rollback 丢弃。
    if not order.warehouse:
        default_wh = get_default_warehouse()
        if default_wh:
            order.warehouse = default_wh.name
    if not order.warehouse:
        return '请选择仓库'
    # BUG-2026-08-16-021：完成前复核仓库 active（销售出库走专属校验，其余走通用断言）
    if order.business_type != '销售出库':
        wh_ok, wh_err = assert_warehouse_active(order.warehouse, allow_empty=False)
        if not wh_ok:
            return wh_err or '仓库已停用，请先切换有效仓库'
    # SALES-AUDIT-008：草稿保存后仓库可能被停用，完成前必须复核
    # active 状态（对照 PUR-AUDIT-003 的 in_order.py:1389 修复模式）。
    if order.business_type == '销售出库':
        wh_ok, wh_err = validate_sales_outbound_warehouse(order)
        if not wh_ok:
            return wh_err or '仓库已停用，请先切换有效仓库'
    # P1-BUGFIX: 库位管理启用时 location 必填（AGENTS.md 规则二）
    if location_management_enabled() and not (order.location or '').strip():
        return '库位管理已启用，请选择库位'
    # P2-3 收敛：use_location 判定下沉到 apply_stock_delta 内部。
    # SALES-AUDIT-006：完成前校验每条有来源的明细数量不超过销售订单行
    # 未发货数量，防止"生成小数量草稿→编辑改大→完成"超量出库。
    if order.business_type == '销售出库':
        remaining_ok, remaining_err = sales_outbound_remaining_check(order)
        if not remaining_ok:
            return remaining_err or '出库数量超过销售订单未发货数量'
    # P1-7 / D-01 / D-02 采购退货出库：完成前整单全要素校验（加锁后调用，含开关重检）。
    if order.business_type == '采购退货出库':
        remaining_ok, remaining_err = purchase_return_remaining_check(order, check_requires_order=True)
        if not remaining_ok:
            return remaining_err or '退货数量超过采购入库单可退数量'
        from services.purchase_fulfillment import apply_purchase_return_reservations
        error = apply_purchase_return_reservations(order)
        if error:
            return error
    stock_error = stock_error_for(order)
    if stock_error:
        return stock_error
    # 在本单锁内复用已确认的仓库。历史编码仍按原文写入流水位置。
    target = resolve_warehouse_text(order.warehouse, strict=True)
    warehouse = target if target and target.name == order.warehouse else order.warehouse
    from services.stock_trace import _out_order_trace_batch
    with _out_order_trace_batch(order):
        for item in order.items:
            if not item.material_id:
                continue
            material_code = item.material.code if item.material else str(item.material_id)
            # P2-3 收敛：总账+流水+库位账经单点入口，delta 取负（出库）。
            # 原 deduct_location_inventory_atomic 与入口内部 update_location_inventory
            # 同参同仓（仓库 id 由入口统一解析，失败语义一致）。
            ok, err = apply_stock_delta(
                item.material, -(item.quantity or 0),
                transaction_type='out',
                reference_type='out_order',
                reference_id=order.id, line=item,
                warehouse=warehouse,
                location=order.location,
            )
            if not ok:
                return err or f'物料 {material_code} 库存不足'
    order.status = 'completed'
    sync_sales_order_shipment(order, quantity_sign=1)
    if order.business_type == '采购退货出库':
        from services.report_detail_summary import sync_purchase_orders_for_return_out_order
        sync_purchase_orders_for_return_out_order(order)
    recalculate_order_total(order)
    audit_reason = '完成出库单'
    if force_submit:
        ignored_dups = [a.get('existing_order') for a in check_anomalies(order) if a.get('existing_order')]
        if ignored_dups:
            audit_reason = f'完成出库单（人工确认忽略疑似重复提醒：{"、".join(ignored_dups[:3])}）'
    stage_stock_document_snapshot(
        order, deleting=False, operation='complete_out_order',
        checkpoint=audit_checkpoint, reason=audit_reason,
    )
    return None
