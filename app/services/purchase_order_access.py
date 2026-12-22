"""采购订单读取权限统一口径（routes/purchase_order、document_print、doc_print_excel 共用）。"""
from utils import require_role

PURCHASE_ORDER_READ_ROLES = frozenset({'admin', 'warehouse', 'purchase'})
purchase_order_read_required = require_role('warehouse', 'purchase')


def can_read_purchase_order(user):
    """判定当前用户是否具备采购订单读取/打印权限，与 require_role('warehouse', 'purchase') 同口径。"""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    return getattr(user, 'role', None) in PURCHASE_ORDER_READ_ROLES
