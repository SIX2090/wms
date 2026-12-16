"""委外单据锁内过账，事务由保存或独立完成入口持有。"""
from core.settings import allow_negative_stock
from services.document_stock_audit import stage_stock_document_snapshot, stock_document_audit_checkpoint
from services.stock_primitives import get_warehouse_stock_quantities
from utils import is_stock_sufficient, normalize_stock_quantity


def post_subcontract_issue_in_transaction(issue, parent_order, *, validate_inventory_warehouse, material_error):
    """返回错误及原接口状态码。旧客户端以 200 加业务错误识别分仓缺料。"""
    from services.warehouse_stock_service import apply_stock_delta
    # 先检查库存是否充足
    warehouse_obj, warehouse_err = validate_inventory_warehouse(issue.warehouse)
    if warehouse_err:
        return warehouse_err, 400
    warehouse_stock = get_warehouse_stock_quantities(warehouse_obj)
    required_by_material = {}
    materials_by_id = {}
    for item in issue.items:
        error = material_error(item.material, item.unit_id)
        if error:
            return error, 400
        if item.material:
            required_by_material[item.material_id] = required_by_material.get(item.material_id, 0) + normalize_stock_quantity(item.quantity or 0)
            materials_by_id[item.material_id] = item.material
    if not allow_negative_stock():
        for material_id, required_quantity in required_by_material.items():
            material = materials_by_id[material_id]
            current_stock = normalize_stock_quantity(warehouse_stock.get(material_id, 0) or 0)
            if not is_stock_sufficient(current_stock, required_quantity):
                return f'物料 {material.code} 库存不足：当前库存 {current_stock:.2f}，需要 {required_quantity:.2f}', 200

    # 扣减库存（P2-3 收敛：经单点入口，原子扣减与库位同步由入口内部完成，
    # 并发超卖与失败仍标记 completed 的防护语义保留；
    # 库位键 issue.location or issue.warehouse 与 BUG-2026-08-16-001 逐字一致）
    audit_checkpoint = stock_document_audit_checkpoint(issue)
    for item in issue.items:
        if item.material:
            ok, error_msg = apply_stock_delta(
                item.material, -(item.quantity or 0),
                transaction_type='subcontract_issue',
                reference_type='subcontract_issue',
                reference_id=issue.id,
                warehouse=issue.warehouse,
                location=issue.location,
            )
            if not ok:
                return error_msg or '库存扣减失败', 400

    issue.status = 'completed'
    if issue.subcontract_order_id and parent_order.status == 'pending':
        parent_order.status = 'processing'
    stage_stock_document_snapshot(
        issue, deleting=False, operation='complete_subcontract_issue', checkpoint=audit_checkpoint,
        target_name=issue.issue_no, reason='完成委外发料',
    )
    return None
