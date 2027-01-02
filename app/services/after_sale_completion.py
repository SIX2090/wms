"""售后出库办理。失败返回原因与状态码，由持有事务的路由统一回滚。"""
from sqlalchemy.orm import selectinload

from core.settings import allow_negative_stock, location_management_enabled
from db import db
from models.documents import AfterSaleOutOrder, DocumentPushLine, InOrder
from models.master_data import Material
from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
from services.sales_returns import RETURN_KIND, exchange_return_error
from services.stock_primitives import (
    ORDER_NOT_LOCKED,
    _acquire_order_write_lock, _material_stock_unattributed, assert_warehouse_active,
    get_default_warehouse, get_warehouse_stock_quantities,
)
from utils import is_stock_sufficient, normalize_stock_quantity


def post_after_sale_in_transaction(order):
    from services.warehouse_stock_service import apply_stock_delta
    if order.status != 'pending':
        return '该售后出库单已提交，不能重复操作', 400
    if not order.items:
        return '请至少添加一条售后出库明细', 400

    locked, ok = _acquire_order_write_lock(
        AfterSaleOutOrder, order.id, 'pending', selectinload(AfterSaleOutOrder.items)
    )
    if not ok:
        return ORDER_NOT_LOCKED if locked is None else '该售后出库单状态已变化，不能重复完成', 409
    order = locked
    exchange_links = DocumentPushLine.query.filter_by(
        source_document_type=RETURN_KIND, target_document_type='after_sale_out',
        target_document_id=order.id, status='active',
    ).all()
    if exchange_links:
        source_ids = {link.source_document_id for link in exchange_links}
        target_ids = {link.target_item_id for link in exchange_links}
        source = (db.session.get(InOrder, next(iter(source_ids))) if len(source_ids) == 1 else None)
        source_items = {item.id: item for item in source.items} if source else {}
        if (not source or len(exchange_links) != len(order.items) or
                target_ids != {item.id for item in order.items} or any(
                    link.target_document_no != order.order_no or link.source_document_no != source.order_no
                    or link.source_item_id not in source_items for link in exchange_links)):
            return '补发单与原退货明细的关联待核，请先核对原单', 409
        reason = exchange_return_error(source, [source_items[link.source_item_id] for link in exchange_links],
                                       order.customer_id)
        if reason:
            return reason, 409
    from services.device_quantities import check_device_quantity
    try:
        links_by_item = {link.target_item_id: link for link in exchange_links}
        for item in order.items:
            link = links_by_item.get(item.id)
            original = source_items[link.source_item_id] if link else None
            check_device_quantity(item.material, item.quantity, serialized=bool(original and original.box_no))
            if original and (original.box_no or item.replacement_box_no):
                from services.sales_returns import check_replacement_box
                check_replacement_box(original, item.material_id, item.replacement_box_no, exclude_item_id=item.id)
            if original:
                check_device_quantity(original.material, item.quantity, serialized=bool(original.box_no))
    except ValueError as error:
        return str(error), 400
    from datetime import date as _today_date
    if order.date and order.date > _today_date.today():
        return '出库日期不能晚于今天', 400

    # BUG-2026-08-02-006 修复：售后出库完成时仓库必填校验，与出库单一致。
    # 存量未填仓库的 pending 单据完成时先自动带入默认仓库，无默认仓库才拒绝。
    if not order.warehouse:
        default_wh = get_default_warehouse()
        if default_wh:
            order.warehouse = default_wh.name
    if not order.warehouse:
        return '请选择仓库', 400

    wh_ok, wh_err = assert_warehouse_active(order.warehouse, allow_empty=False)
    if not wh_ok:
        return wh_err or '仓库已停用，请先切换有效仓库', 400

    # P1-BUGFIX: 库位管理启用时 location 必填（AGENTS.md 规则二）
    if location_management_enabled() and not (order.location or '').strip():
        return '库位管理已启用，请选择库位', 400

    # BUG-2026-09-19-001：完成校验改为按「单据仓库」口径（get_warehouse_stock_quantities），
    # 不再用全局 Material.stock —— 否则 A 仓库存会掩护 B 仓超卖（A11 / R2，
    # BUG-2026-08-16-009 同类）。兜底：库存全部来自无法归属仓库的历史遗留流水时
    # （warehouse_id/location 全空），仓库级必然查不到，回退全局口径，避免
    # "有库存却拒绝完成"（BUG-2026-08-18-002 同类，R2 历史脏数据兼容）。
    wh_name = (order.warehouse or '').strip()
    from services.warehouse_identity import resolve_warehouse_text
    wh_obj = resolve_warehouse_text(wh_name, strict=True) if wh_name else None
    warehouse_stock = get_warehouse_stock_quantities(wh_obj) if wh_obj else None
    # BUG-2026-10-17-013-F01：按物料合计校验，避免多行同物料逐行通过、
    # 合计超过单仓库存（审计 I2）。
    required_by_material = {}
    for item in order.items:
        required_by_material[item.material_id] = (
            required_by_material.get(item.material_id, 0)
            + normalize_stock_quantity(item.quantity or 0))
    for material_id, quantity in required_by_material.items():
        material = db.session.get(Material, material_id)
        if material:
            if warehouse_stock is not None:
                current_stock = normalize_stock_quantity(warehouse_stock.get(material.id, 0))
                if (not is_stock_sufficient(current_stock, quantity)
                        and _material_stock_unattributed(material.id)):
                    # stock-truth: reason=无法归属仓库的历史遗留库存兜底，与 deduct_stock_atomic 口径一致
                    current_stock = normalize_stock_quantity(material.stock or 0)
            else:
                # stock-truth: reason=仓库名无法解析为仓库档案（脏数据），回退全局口径保持原行为
                current_stock = normalize_stock_quantity(material.stock or 0)
            if not allow_negative_stock() and not is_stock_sufficient(current_stock, quantity):
                return f'物料 {material.code} 库存不足，当前库存：{current_stock:.2f}', 400

    audit_checkpoint = stock_document_audit_checkpoint(order)
    for item in order.items:
        material = db.session.get(Material, item.material_id)
        if material:
            # P2-3 收敛：总账+流水+库位账经单点入口，delta 取负（出库）。
            # 库位键口径与存量逐字一致（(order.location or '').strip() or warehouse）。
            ok, error_msg = apply_stock_delta(
                material, -(item.quantity or 0),
                transaction_type='after_sale_out',
                reference_type='after_sale_out_order',
                reference_id=order.id, line=item,
                remark=f'After-sales outbound order {order.order_no}',
                warehouse=order.warehouse,
                location=order.location,
            )
            if not ok:
                return error_msg or '库存扣减失败', 400

    order.status = 'completed'
    stage_stock_document_snapshot(
        order, deleting=False, operation='complete_after_sale_out',
        checkpoint=audit_checkpoint, reason='完成售后出库',
    )
    return None
