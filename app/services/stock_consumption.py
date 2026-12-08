# -*- coding: utf-8 -*-
# 全系统统一的库存消耗与冲回口径（真消耗 / 仓内真实发出 / 非消耗冲回）。
# 供呆滞料分析、仓库预警本仓范围及后续报表共用，避免各处硬编码零散类型集造成口径漂移。
from __future__ import annotations

# 真实业务消耗出库类型（用于判断物料是否被真实领用/发货）
REAL_CONSUMPTION_TXN_TYPES = (
    'out',
    'requisition',
    'subcontract_issue',
    'after_sale_out',
)

# 仓内真实发出类型（在真实消耗基础上含调出/盘亏，用于判定单仓业务物料是否曾发生真发出用光）
WAREHOUSE_ACTIVITY_OUT_TXN_TYPES = (
    'out',
    'requisition',
    'subcontract_issue',
    'after_sale_out',
    'transfer_out',
    'adjustment_out',
)

# 与上述发出对应的反提交冲回类型（按同来源单据抵消误录出库）
OUTFLOW_REVERSAL_TXN_TYPES = (
    'revert_out',
    'revert_requisition',
    'revert_subcontract_issue',
    'revert_after_sale_out',
    'revert_transfer_out',
    'revert_adjustment_out',
)

# 全部冲回/错单更正类型（不代表真实出库，禁止计入最后出库日期以防洗白呆滞料）
NON_CONSUMPTION_REVERSAL_TYPES = (
    'revert_in',
    'revert_out',
    'revert_adjustment_in',
    'revert_adjustment_out',
    'revert_after_sale_out',
    'revert_requisition',
    'revert_subcontract_issue',
    'revert_subcontract_receive',
    'revert_transfer_in',
    'revert_transfer_out',
    'delete_in_item',
    'adjust_in_item',
    'add_in_item',
)

_ACTIVITY_OUT_SET = frozenset(WAREHOUSE_ACTIVITY_OUT_TXN_TYPES)
_OUTFLOW_REVERSAL_SET = frozenset(OUTFLOW_REVERSAL_TXN_TYPES)
_NON_CONSUMPTION_REVERSAL_SET = frozenset(NON_CONSUMPTION_REVERSAL_TYPES)


def is_non_consumption_reversal(transaction_type):
    """判断流水类型是否属于反提交冲回或单据行更正（非真实业务消耗）。"""
    return (transaction_type or '').strip() in _NON_CONSUMPTION_REVERSAL_SET


def net_warehouse_outflow_material_ids(transactions, epsilon=1e-9):
    """基于仓内发出与对应冲回流水，识别存在净发出的物料 ID 集合。

    按 (material_id, reference_type, reference_id) 归集净发出：
    - 真实发出（out / requisition / subcontract_issue / after_sale_out / transfer_out / adjustment_out）累加 abs(qty)；
    - 对应来源单的反提交冲回（revert_out / revert_requisition 等）扣减 abs(qty)；
    - 无来源单号的历史直写发出流水归入 (material_id, None, None) 保留识别；
    - 任一桶净发出 > epsilon 即视为本仓存在真实发出记录（区分真用光与误录已完全冲回）。
    """
    buckets = {}
    for txn in transactions or ():
        if isinstance(txn, tuple):
            material_id, txn_type, quantity, ref_type, ref_id = txn
        else:
            material_id = getattr(txn, 'material_id', None)
            txn_type = getattr(txn, 'transaction_type', None)
            quantity = getattr(txn, 'quantity', 0)
            ref_type = getattr(txn, 'reference_type', None)
            ref_id = getattr(txn, 'reference_id', None)
        if not material_id:
            continue
        norm_type = (txn_type or '').strip()
        amount = abs(float(quantity or 0))
        if amount <= epsilon:
            continue
        has_ref = bool(ref_type) and ref_id is not None
        key = (material_id, str(ref_type), ref_id) if has_ref else (material_id, None, None)
        if norm_type in _ACTIVITY_OUT_SET:
            buckets[key] = buckets.get(key, 0.0) + amount
        elif norm_type in _OUTFLOW_REVERSAL_SET and has_ref:
            buckets[key] = buckets.get(key, 0.0) - amount
    return {
        material_id
        for (material_id, _ref_type, _ref_id), net_qty in buckets.items()
        if net_qty > epsilon
    }
