# -*- coding: utf-8 -*-
# 仓库级“本仓业务物料”唯一范围判定服务。
# 供电脑端 /alert、电脑端首页 /、移动端 /api/mobile/alert/list 与 /api/mobile/dashboard 共用，
# 消除多处重复判定导致的口径漂移、负库存漏报及历史 warehouse_id 为空流水漏判（R2/R6）。
from __future__ import annotations

from db import db
from services.stock_consumption import (
    OUTFLOW_REVERSAL_TXN_TYPES,
    WAREHOUSE_ACTIVITY_OUT_TXN_TYPES,
    net_warehouse_outflow_material_ids,
)

_SCOPE_TXN_TYPES = WAREHOUSE_ACTIVITY_OUT_TXN_TYPES + OUTFLOW_REVERSAL_TXN_TYPES


def get_warehouse_scoped_material_ids(warehouse, warehouse_quantities=None):
    """返回指定仓库的“本仓业务物料” ID 集合。

    满足以下任一判据即为本仓业务物料，参与该仓预警判定：
      a. 库位账存在该仓记录（含数量为 0 的历史行，兼容 warehouse_id IS NULL + location 命中名称/编码）；
      b. 本仓实时库存数量非零（abs(qty) >= STOCK_COMPARE_EPSILON，含负库存 qty < 0，且天然复用
         get_warehouse_stock_quantities 对历史 warehouse_id IS NULL 流水的归属解析）；
      c. 本仓存在净发出 > 0 的真实业务发出流水（含 out/requisition/subcontract_issue/after_sale_out/
         transfer_out/adjustment_out，按同来源单据抵消对应 revert_* 冲回），用于识别“真用光归零”
         并排除“误录入库或误录出库已完全冲回”。
    """
    from models import LocationInventory, StockTransaction
    from services.stock_primitives import get_warehouse_stock_quantities
    from utils import STOCK_COMPARE_EPSILON

    if warehouse is None:
        return set((warehouse_quantities or {}).keys())

    quantities = (
        warehouse_quantities
        if warehouse_quantities is not None
        else get_warehouse_stock_quantities(warehouse)
    )
    scoped = {
        material_id
        for material_id, qty in (quantities or {}).items()
        if abs(float(qty or 0)) >= STOCK_COMPARE_EPSILON
    }

    wh_name = (warehouse.name or '').strip()
    wh_code = (warehouse.code or '').strip()

    loc_clauses = [LocationInventory.warehouse_id == warehouse.id]
    txn_clauses = [StockTransaction.warehouse_id == warehouse.id]
    if wh_name:
        loc_clauses.append(db.and_(
            LocationInventory.warehouse_id.is_(None),
            LocationInventory.location == wh_name,
        ))
        txn_clauses.append(db.and_(
            StockTransaction.warehouse_id.is_(None),
            StockTransaction.location == wh_name,
        ))
    if wh_code and wh_code != wh_name:
        loc_clauses.append(db.and_(
            LocationInventory.warehouse_id.is_(None),
            LocationInventory.location == wh_code,
        ))
        txn_clauses.append(db.and_(
            StockTransaction.warehouse_id.is_(None),
            StockTransaction.location == wh_code,
        ))

    li_rows = (
        db.session.query(LocationInventory.material_id)
        .filter(db.or_(*loc_clauses))
        .distinct()
        .all()
    )
    scoped |= {row.material_id for row in li_rows}

    outflow_rows = (
        db.session.query(
            StockTransaction.material_id,
            StockTransaction.transaction_type,
            StockTransaction.quantity,
            StockTransaction.reference_type,
            StockTransaction.reference_id,
        )
        .filter(
            db.or_(*txn_clauses),
            StockTransaction.transaction_type.in_(_SCOPE_TXN_TYPES),
        )
        .all()
    )
    scoped |= net_warehouse_outflow_material_ids(outflow_rows, epsilon=STOCK_COMPARE_EPSILON)
    return scoped
