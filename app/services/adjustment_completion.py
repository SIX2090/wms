"""库存调整共用办理。独立完成与人工整单由路由提交，关联盘点由盘点事务提交。"""
from sqlalchemy.orm import selectinload

from models.documents import AdjustmentOrder
from services.stock_primitives import ORDER_NOT_LOCKED, _acquire_order_write_lock


def post_adjustment_in_transaction(adjustment, *, validate_inventory_warehouse):
    """调用方持有写锁或新建本单。失败返回原因，由调用方统一回滚。"""
    from datetime import date
    from services.stock_primitives import assert_warehouse_active
    from core.settings import location_management_enabled
    from services.stocktake import validate_stocktake_adjustment
    from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
    from services.warehouse_stock_service import apply_stock_delta

    if adjustment.status != 'pending':
        return '只有草稿状态的调整单可以完成'
    if adjustment.date and adjustment.date > date.today():
        return '调整日期不能晚于今天'
    warehouse_ok, message = assert_warehouse_active(adjustment.warehouse, allow_empty=False)
    if not warehouse_ok:
        return message
    if not adjustment.items:
        return '调整单没有明细，无法完成'
    warehouse, error = validate_inventory_warehouse(adjustment.warehouse)
    error = error or validate_stocktake_adjustment(adjustment, warehouse)
    if error:
        return error
    use_location = location_management_enabled()
    for item in adjustment.items:
        if not item.material_id or not item.material:
            return '调整单物料不存在，请核对明细'
        if use_location and not (item.location or '').strip():
            return f'库位管理已启用，物料 {item.material.code or item.material_id} 请填写库位'

    checkpoint = stock_document_audit_checkpoint(adjustment, reference_type='adjustment')
    for item in adjustment.items:
        quantity = item.quantity or 0
        if not quantity:
            continue
        ok, error = apply_stock_delta(
            item.material, quantity,
            transaction_type='adjustment_in' if quantity > 0 else 'adjustment_out',
            reference_type='adjustment', reference_id=adjustment.id, line=item,
            remark=item.reason or adjustment.remark or '',
            warehouse=adjustment.warehouse, location=item.location,
        )
        if not ok:
            return error or '调整库存失败'

    adjustment.status = 'completed'
    stage_stock_document_snapshot(
        adjustment, deleting=False, operation='complete_adjustment',
        checkpoint=checkpoint, reason='完成库存调整',
        reference_type='adjustment', target_name=adjustment.adjustment_no,
    )
    return None


def complete_pending_adjustment(adjustment, *, validate_inventory_warehouse):
    """先校验草稿，加锁后重新读取状态和明细，失败时由调用方回滚。"""
    if adjustment.status != 'pending':
        return '只有草稿状态的调整单可以完成'
    if not adjustment.items:
        return '调整单没有明细，无法完成'
    if not adjustment.warehouse:
        return '调整单未指定仓库，无法完成'
    locked, ok = _acquire_order_write_lock(
        AdjustmentOrder, adjustment.id, 'pending', selectinload(AdjustmentOrder.items))
    if not ok:
        return ORDER_NOT_LOCKED if locked is None else '该调整单已提交，不能重复操作'
    return post_adjustment_in_transaction(
        locked, validate_inventory_warehouse=validate_inventory_warehouse)
