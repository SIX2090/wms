"""检查仓库和部门的业务引用，不执行删除或提交。"""
from db import db
from models import (
    AdjustmentOrder, AdjustmentOrderItem, Employee, InOrder, InventoryCheck, InventoryCheckScan,
    LocationInventory, OutOrder, PurchaseRequest, SalesOrder, StockTransaction, TransferOrder,
)


def _nonempty_reference_values(*values):
    result = []
    seen = set()
    for value in values:
        text = str(value or '').strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _format_delete_blockers(blockers):
    return '；'.join(item if isinstance(item, str) else f'{item[0]} {item[1]} 条'
                    for item in blockers if item and (isinstance(item, str) or item[1]))


def _warehouse_delete_blockers(warehouse):
    """仓库删除阻断检查（F3.9，审计 §3.4）。

    - 有 warehouse_id 外键的表（SalesOrder/LocationInventory/StockTransaction）
      一律按 ID 精确匹配——名称与编码撞车的两个仓库互不误伤；
    - 补齐此前漏检的 stock_transaction.warehouse_id；
    - 仅字符串列的表（InOrder/OutOrder/TransferOrder/AdjustmentOrder）保持
      名称/编码全等匹配（in_ 为精确匹配，不做相似匹配）；
    - 历史行 warehouse_id 可能为 NULL（回填前的存量流水/库位库存），
      用 location 字符串兜底防漏检；旧调拨单 from_warehouse 为空时
      from_location/to_location 存的是仓库名，一并保留字符串兜底。
    """
    values = _nonempty_reference_values(warehouse.name, warehouse.code)
    checks = [
        ('销售订单', SalesOrder.query.filter(SalesOrder.warehouse_id == warehouse.id).count()),
        ('库位库存', LocationInventory.query.filter(LocationInventory.warehouse_id == warehouse.id).count()),
        ('库存流水', StockTransaction.query.filter(StockTransaction.warehouse_id == warehouse.id).count()),
    ]
    if values:
        checks.extend([
            ('入库单', InOrder.query.filter(InOrder.warehouse.in_(values)).count()),
            ('领料单', OutOrder.query.filter(OutOrder.warehouse.in_(values)).count()),
            ('调拨单', TransferOrder.query.filter(db.or_(
                TransferOrder.from_warehouse.in_(values),
                TransferOrder.to_warehouse.in_(values),
                TransferOrder.from_location.in_(values),
                TransferOrder.to_location.in_(values))).count()),
            ('库存调整单', AdjustmentOrder.query.filter(AdjustmentOrder.warehouse.in_(values)).count()),
            ('库存调整明细', AdjustmentOrderItem.query.filter(AdjustmentOrderItem.location.in_(values)).count()),
            ('库存盘点单', InventoryCheck.query.filter(InventoryCheck.warehouse.in_(values)).count()),
            ('扫码盘点单', InventoryCheckScan.query.filter(InventoryCheckScan.warehouse.in_(values)).count()),
            # 历史未归属行（warehouse_id IS NULL）字符串兜底
            ('库位库存(历史未归属)', LocationInventory.query.filter(
                LocationInventory.warehouse_id.is_(None),
                LocationInventory.location.in_(values)).count()),
            ('库存流水(历史未归属)', StockTransaction.query.filter(
                StockTransaction.warehouse_id.is_(None),
                StockTransaction.location.in_(values)).count()),
        ])
    return [(label, count) for label, count in checks if count]


def _department_delete_blockers(department):
    values = _nonempty_reference_values(department.name, department.code)
    checks = [
        ('员工档案', Employee.query.filter(Employee.department_id == department.id).count()),
        ('领料单', OutOrder.query.filter(OutOrder.department_id == department.id).count()),
    ]
    if values:
        checks.extend([
            ('领料单文本部门', OutOrder.query.filter(OutOrder.customer.in_(values)).count()),
            ('采购申请部门', PurchaseRequest.query.filter(PurchaseRequest.department.in_(values)).count()),
        ])
    return [(label, count) for label, count in checks if count]
