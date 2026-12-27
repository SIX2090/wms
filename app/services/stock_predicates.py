"""库存预警与出入库流水筛选，不写库存。"""

from flask import g
from sqlalchemy import false, true

from core.settings import inventory_alert_enabled
from db import db
from models import Material, StockTransaction
from services.report_filters import _safe_float
from services.stock_consumption import NON_CONSUMPTION_REVERSAL_TYPES as _REVERSAL_TXN_TYPES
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
    """出库方向流水的 SQL 条件（与 _is_inbound_transaction 严格同源）。

    出库 = 显式出库类型；或未知/空类型且数量为负（_is_inbound_transaction 对
    未知类型按 quantity >= 0 判入库）；期初与反提交冲回类型既非真实入也非真实出，不参与。
    """
    return db.or_(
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
