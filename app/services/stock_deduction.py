"""扣减语句构造和旧接口适配。执行仍归原子扣减与调用方事务。"""
from functools import lru_cache



def _bind_deduction(deduct_stock_atomic):
    def deduct_stock(material, quantity, transaction_type=None, reference_type=None, reference_id=None, remark=None, warehouse=None):
        """扣减库存，返回(是否成功, 错误信息)"""
        if not material:
            return False, '物料不存在'
        ok, error_msg, _ = deduct_stock_atomic(
            material.id,
            quantity,
            transaction_type=transaction_type,
            reference_type=reference_type,
            reference_id=reference_id,
            remark=remark,
            warehouse=warehouse,
        )
        return ok, error_msg

    return deduct_stock


@lru_cache(maxsize=1)
def _out_order_deduction_statement():
    """只复用语句结构。每次 UPDATE 均从本事务的流水重新计算本仓可用量。"""
    from sqlalchemy import bindparam, case, func, select
    from models import StockTransaction, Warehouse
    from utils import STOCK_COMPARE_EPSILON

    mid, wid, qty = bindparam('mid'), bindparam('wid'), bindparam('qty')
    txn = StockTransaction
    # 按物料索引聚合一次。空账、历史缺键、单仓都留给原有归属判据。
    balance = func.sum(case((txn.warehouse_id == wid, txn.quantity), else_=0))
    sufficient = (select(txn.material_id).where(txn.material_id == mid)
                  .group_by(txn.material_id)
                  .having(func.count(txn.id) == func.count(txn.warehouse_id),
                          balance - qty >= -STOCK_COMPARE_EPSILON).exists())
    return _deduction_statement(mid, qty, [select(Warehouse.id).offset(1).limit(1).exists(), sufficient])


def _deduction_statement(mid, qty, guards):
    """总账扣减只保留一份条件和尾差口径。仅允许负库存时 guards 为 None。"""
    from sqlalchemy import case, func, update
    from models import Material
    from utils import STOCK_COMPARE_EPSILON

    remaining = Material.stock - qty
    stmt = update(Material).where(Material.id == mid)
    if guards is not None:
        stmt = stmt.where(remaining >= -STOCK_COMPARE_EPSILON, *guards)
    return stmt.values(stock=case((func.abs(remaining) <= STOCK_COMPARE_EPSILON, 0.0), else_=remaining))
