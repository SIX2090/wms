"""库存预警与出入库流水筛选，不写库存。"""

from flask import g
from sqlalchemy import false, true

from core.settings import inventory_alert_enabled
from db import db
from models import Material, StockTransaction
from services.report_filters import _safe_float
from services.stock_consumption import (
    NON_CONSUMPTION_REVERSAL_TYPES as _REVERSAL_TXN_TYPES,
    OUTFLOW_REVERSAL_TXN_TYPES,
)
from services.stock_primitives import resolve_request_warehouse


def _material_alert_enabled_filter():
    if not inventory_alert_enabled():
        return false()
    return db.or_(Material.min_stock > 0, Material.reorder_point > 0)


def _material_low_stock_filter():
    return db.and_(
        _material_alert_enabled_filter(),
        db.or_(
            Material.stock <= Material.min_stock,
            Material.stock <= Material.reorder_point,
        ),
    )


def _alert_filter_warehouse(raw_id):
    if raw_id is None or str(raw_id).strip() in ('', '0'):
        return None
    warehouse, error = resolve_request_warehouse({'warehouse_id': raw_id}, allow_default=False)
    if error:
        g.inventory_alert_scope_error = f'{error}。库存预警现按全部仓库统计。'
    return warehouse


_INBOUND_TXN_TYPES = ('in', 'transfer_in', 'adjustment_in', 'check_in')


_OUTBOUND_TXN_TYPES = ('out', 'transfer_out', 'adjustment_out', 'after_sale_out', 'check_out')


_OPENING_TXN_TYPES = ('opening', 'opening_stock')


def _is_inbound_transaction(transaction_type, quantity):
    if transaction_type in _OPENING_TXN_TYPES:
        return None
    if transaction_type in _INBOUND_TXN_TYPES:
        return True
    if transaction_type in _OUTBOUND_TXN_TYPES:
        return False
    return _safe_float(quantity) >= 0


def _outbound_txn_condition():
    """用于最后出库日及周转统计。保留旧方向判定，排除有完整冲回凭证的发出。"""
    txn = StockTransaction
    issued = db.or_(
        StockTransaction.transaction_type.in_(list(_OUTBOUND_TXN_TYPES)),
        db.and_(
            StockTransaction.quantity < 0,
            db.or_(
                StockTransaction.transaction_type.is_(None),
                StockTransaction.transaction_type.notin_(
                    list(_INBOUND_TXN_TYPES) + list(_OUTBOUND_TXN_TYPES)
                    + list(_OPENING_TXN_TYPES) + list(_REVERSAL_TXN_TYPES)),
            ),
        ),
    )

    def same_source(row):
        # 有仓库 ID 时不受更名影响。旧流水只能按双方相同的非空仓标识匹配。
        return db.and_(
            row.reference_type == txn.reference_type,
            row.reference_id == txn.reference_id,
            row.material_id == txn.material_id,
            db.or_(
                row.warehouse_id == txn.warehouse_id,
                db.and_(row.warehouse_id.is_(None), txn.warehouse_id.is_(None),
                        db.func.trim(txn.location) != '', row.location == txn.location),
            ),
        )

    undo = txn.__table__.alias('outflow_undo')
    part = txn.__table__.alias('outflow_part')
    # 同单同料可能拆成多行发出，再合并冲回。只在该次冲回时已平账才排除原行。
    balance = (db.select(db.func.sum(part.c.quantity))
               .where(same_source(part.c), part.c.id <= undo.c.id,
                      part.c.transaction_type.in_((txn.transaction_type, undo.c.transaction_type)))
               .correlate(txn, undo).scalar_subquery())
    reversed_issue = (db.select(1).select_from(undo)
                      .where(txn.reference_id > 0, db.func.trim(txn.reference_type) != '',
                             txn.quantity < 0, same_source(undo.c), undo.c.id > txn.id,
                             undo.c.quantity > 0, undo.c.transaction_type.in_(OUTFLOW_REVERSAL_TXN_TYPES),
                             undo.c.transaction_type == 'revert_' + txn.transaction_type,
                             db.func.abs(balance) <= 1e-9)
                      .correlate(txn).exists())
    # 先排除从未出现出库冲回的单号，避免逐行查找大量无关的原始单据。
    undo_ids = db.select(undo.c.reference_id).where(
        undo.c.transaction_type.in_(OUTFLOW_REVERSAL_TXN_TYPES), undo.c.reference_id > 0)
    return db.and_(issued, db.or_(txn.reference_id.notin_(undo_ids), ~reversed_issue))


def _bind_normal_stock_filter(inventory_alert_enabled):
    def _material_normal_stock_filter():
        if not inventory_alert_enabled():
            return true()
        return db.or_(
            db.and_(Material.min_stock <= 0, Material.reorder_point <= 0),
            db.and_(
                Material.stock > Material.min_stock,
                Material.stock > Material.reorder_point,
            ),
        )

    return _material_normal_stock_filter
