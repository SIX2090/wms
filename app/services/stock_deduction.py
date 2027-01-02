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


def _read_material_and_movements(mat, mid, location_on):
    """读取核账所需的总账值和流水合计，核账判定仍归原服务。"""
    from math import fsum
    from sqlalchemy import inspect
    from db import db
    from models import StockTransaction
    from models.inventory import StockTransactionTrace

    # BUG-2026-12-29-404：整单扣减使 stock 过期，核账只需要总量和带符号的流水量。
    # 仍逐笔 flush，读回同事务的真实结果（包括 ORM 事件），不从预期扣量推算。
    pending = db.session.new
    # 手机、扫码等单行入口还会同时暂存该流水的分摊。其他待写对象仍沿用完整核对。
    movement = next((row for row in pending if isinstance(row, StockTransaction)), None)
    if (not location_on and mat is not None and movement is not None
            and all(row is movement or (isinstance(row, StockTransactionTrace) and row.transaction is movement)
                    for row in pending)
            and movement.material_id == mid and movement.reference_type == 'out_order'
            and movement.transaction_type == 'out' and db.session.autoflush
            and db.engine.dialect.name == 'sqlite' and 'stock' in inspect(mat).expired_attributes):
        from itertools import chain
        from sqlalchemy.orm.attributes import set_committed_value

        db.session.flush()
        rows = db.session.connection().exec_driver_sql(
            'SELECT m.stock, t.quantity FROM material AS m '
            'LEFT JOIN stock_transaction AS t ON t.material_id = m.id WHERE m.id = ?', (mid,)
        )
        first = rows.fetchone()
        if first is not None:
            # 仅恢复原子扣减后失效的列，与读取 mat.stock 后的实例状态一致。
            set_committed_value(mat, 'stock', first[0])
            return float(first[0] or 0), fsum(q or 0 for _, q in chain((first,), rows))
    one = float(mat.stock or 0) if mat else 0.0
    three = fsum(r.quantity or 0 for r in StockTransaction.query.filter_by(material_id=mid).all())
    return one, three
