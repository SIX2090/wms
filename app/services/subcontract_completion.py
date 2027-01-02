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
    from services.device_quantities import check_device_quantity
    for item in issue.items:
        error = material_error(item.material, item.unit_id)
        if error:
            return error, 400
        if item.material:
            try:
                check_device_quantity(item.material, item.quantity)
            except ValueError as exc:
                return str(exc), 400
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
                reference_id=issue.id, line=item,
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


def post_subcontract_receive_in_transaction(receive, parent_order, *, material_error):
    """只按已确认的产品和数量入库，保留累计实收触发的自动完结规则。"""
    from services.subcontract_receipts import refresh_subcontract_receipts, unlisted_receipt_error
    from services.warehouse_stock_service import apply_stock_delta
    from services.device_quantities import check_device_quantity
    for row in receive.items:
        error = material_error(row.material, row.unit_id)
        if error:
            return error
        if row.material:
            try:
                check_device_quantity(row.material, row.quantity)
                if row.scrap_quantity not in (None, '', 0):
                    check_device_quantity(row.material, row.scrap_quantity)
            except ValueError as exc:
                return str(exc)
    plan_error = unlisted_receipt_error(parent_order if receive.subcontract_order_id else None, [row.material_id for row in receive.items])
    if plan_error:
        return plan_error
    # 增加库存
    audit_checkpoint = stock_document_audit_checkpoint(receive)
    total_quantity = 0
    total_scrap = 0
    for item in receive.items:
        if (item.scrap_quantity or 0) < 0:
            return '收货明细报废数量不能为负数'
        if (item.price or 0) < 0:
            return '收货明细加工费单价不能为负数'
        # P2-3 收敛：与 quick_receive_subcontract 对称，经单点入口
        # （库位同步由入口内部完成，库位键与存量逐字一致）。
        ok, err = apply_stock_delta(
            item.material, item.quantity or 0,
            transaction_type='subcontract_receive',
            reference_type='subcontract_receive',
            reference_id=receive.id, line=item,
            remark=f'完成委外收货 {receive.receive_no}',
            warehouse=receive.warehouse,
            location=receive.location,
        )
        if not ok:
            return err or '库存增加失败'
        total_quantity += item.quantity or 0
        total_scrap += item.scrap_quantity or 0

    receive.status = 'completed'
    receive.total_quantity = total_quantity
    receive.total_scrap = total_scrap
    refresh_subcontract_receipts(receive.subcontract_order_id)
    stage_stock_document_snapshot(
        receive, deleting=False, operation='complete_subcontract_receive', checkpoint=audit_checkpoint,
        target_name=receive.receive_no, reason='完成委外收货',
    )
    return None
