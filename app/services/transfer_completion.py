"""调拨办理只变更当前事务，路由负责提交或回滚。"""
from datetime import date

from sqlalchemy.orm import selectinload

from core.settings import location_management_enabled
from models.documents import TransferOrder
from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
from services.stock_primitives import (
    ORDER_NOT_LOCKED,
    _acquire_order_write_lock, assert_warehouse_active, get_warehouse_stock_quantities,
)
from services.warehouse_stock_service import apply_transfer_pair, _check_recorded_transfer_completion
from utils import normalize_stock_quantity


def post_transfer_in_transaction(transfer):
    if transfer.status != 'pending':
        return '当前调拨单状态不可完成'

    if not transfer.items:
        return '调拨单没有明细，无法完成'

    # 加写锁并重新读取状态，避免多 worker 并发重复扣库位库存
    locked, ok = _acquire_order_write_lock(TransferOrder, transfer.id, 'pending', selectinload(TransferOrder.items))
    if not ok:
        return ORDER_NOT_LOCKED if locked is None else '该调拨单已提交，不能重复操作'
    transfer = locked
    if transfer.date and transfer.date > date.today():
        return '调拨日期不能晚于今天'
    if not transfer.items:
        return '调拨单没有明细，无法完成'
    # 使用本次过账写锁内的仓库状态，包含另一账号刚提交的停用。
    from_warehouse = (transfer.from_warehouse or '').strip()
    to_warehouse = (transfer.to_warehouse or '').strip()
    if not from_warehouse:
        return '调拨单缺少调出仓库，无法完成'
    if not to_warehouse:
        return '调拨单缺少调入仓库，无法完成'
    wh_ok, wh_err = assert_warehouse_active(from_warehouse, allow_empty=False)
    if not wh_ok:
        return f'调出{wh_err}'
    wh_ok, wh_err = assert_warehouse_active(to_warehouse, allow_empty=False)
    if not wh_ok:
        return f'调入{wh_err}'
    # AUD-027：同仓校验优先比对解析后的仓库 ID（避免名称/编码不同写法绕过同仓校验）
    from services.warehouse_identity import resolve_warehouse_text
    _from_wh_chk = resolve_warehouse_text(from_warehouse, strict=True)
    _to_wh_chk = resolve_warehouse_text(to_warehouse, strict=True)
    _same_wh = (
        (_from_wh_chk is not None and _to_wh_chk is not None and _from_wh_chk.id == _to_wh_chk.id)
        or from_warehouse == to_warehouse
    )
    if _same_wh and (
            not location_management_enabled() or (transfer.from_location or '').strip() == (transfer.to_location or '').strip()):
        return '调出和调入仓库、库位不能相同'
    history_ok, history_error = _check_recorded_transfer_completion(transfer)
    if not history_ok:
        return history_error
    # BUG-2026-08-02-013：与入库/出库对齐，未开启库位管理时不写 LocationInventory。
    # 调拨不改变总库存：开启库位管理时在 from_location 原子扣减、to_location 累加；
    # 未开启时只记录双向流水（审计用），不动 LocationInventory。
    use_location = location_management_enabled()
    # P1-BUGFIX: 开启库位管理时 from_location/to_location 必填（AGENTS.md 规则二），
    # 防止存量草稿或绕过前端校验的请求把仓库名当作库位维度扣减。
    if use_location:
        if not (transfer.from_location or '').strip():
            return '库位管理已启用，请选择调出库位'
        if not (transfer.to_location or '').strip():
            return '库位管理已启用，请选择调入库位'
    else:
        # BUG-2026-08-16-008：关库位管理分支校验源仓库库存（依赖 BUG-006
        # 的仓库级口径 get_warehouse_stock_quantities），防止从 0 库存仓库
        # "空手套白狼"调出任意数量。找不到仓库主数据时跳过（无法聚合）。
        from_wh_obj = None
        if (transfer.from_warehouse or '').strip():
            wh_key = transfer.from_warehouse.strip()
            from_wh_obj = resolve_warehouse_text(wh_key, strict=True)
        if from_wh_obj:
            src_stock = get_warehouse_stock_quantities(from_wh_obj)
            required = {}
            for item in transfer.items:
                if not item.material_id:
                    continue
                qty = normalize_stock_quantity(item.quantity or 0)
                required[item.material_id] = required.get(item.material_id, 0) + qty
                if qty > 0 and (src_stock.get(item.material_id, 0) + 1e-9) < required[item.material_id]:
                    mat_code = item.material.code if item.material else str(item.material_id)
                    available = src_stock.get(item.material_id, 0)
                    return f'调出仓库 {transfer.from_warehouse} 库存不足：{mat_code}（需要 {required[item.material_id]}，可用 {available:.2f}）'
    audit_checkpoint = stock_document_audit_checkpoint(transfer, reference_type='transfer')
    for item in transfer.items:
        if not item.material_id:
            continue
        # P1-7（2026-09-25）：调拨收敛到专用入口 apply_transfer_pair
        # — 写双向流水 + 库位账，①总账不动（物料没离开公司）。
        ok, err = apply_transfer_pair(
            item.material, item.quantity or 0,
            from_warehouse=transfer.from_warehouse,
            to_warehouse=transfer.to_warehouse,
            from_location=transfer.from_location,
            to_location=transfer.to_location,
            reference_id=transfer.id, line=item,
            out_remark=f'调拨到 {transfer.to_location}',
            in_remark=f'来自 {transfer.from_location}',
        )
        if not ok:
            return err

    transfer.status = 'completed'
    stage_stock_document_snapshot(
        transfer, deleting=False, operation='complete_transfer', checkpoint=audit_checkpoint,
        reference_type='transfer', target_name=transfer.transfer_no, reason='完成调拨',
        warehouse=f'{transfer.from_warehouse} → {transfer.to_warehouse}',
    )
    return None
