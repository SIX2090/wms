"""库存账表按原业务方向核算可追溯的出入库/领料更正，并统一期初流水判据。"""
from decimal import Decimal

OPENING_TRANSACTION_TYPES = frozenset({'opening', 'opening_stock'})


def is_opening_transaction(transaction):
    """判定流水是否属于期初建账或期初差额调整（三表共用唯一判据）。"""
    return (getattr(transaction, 'transaction_type', None) or '').strip().lower() in OPENING_TRANSACTION_TYPES


def stock_report_flow(transaction, *, original_document_known):
    """返回带符号的入库、出库发生额，二者之差等于库存变动。"""
    quantity = Decimal(str(transaction.quantity or 0))
    zero = Decimal(0)
    if original_document_known:
        kind = transaction.transaction_type
        if transaction.reference_type == 'in_order' and kind in (
                'revert_in', 'adjust_in_item', 'delete_in_item', 'add_in_item'):
            return quantity, zero
        if transaction.reference_type == 'out_order' and kind == 'revert_out':
            return zero, -quantity
        if transaction.reference_type == 'requisition' and kind == 'revert_requisition':
            return zero, -quantity
    return max(quantity, zero), max(-quantity, zero)
