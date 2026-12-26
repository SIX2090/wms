"""报表中心和助手共用目录可见性。请求入口仍需单独校验角色和价格开关。"""
from flask_login import current_user


_PURCHASE_ONLY_REPORTS = frozenset({
    'purchase_order_execution',
    'supplier_purchase_summary',
    'material_purchase_summary',
    'purchase_price_analysis',
    'purchase_in_detail',
})
_PURCHASE_REPORT_ALLOWED_ROLES = frozenset({'admin', 'warehouse', 'finance', 'purchase'})
_RESTRICTED_REPORT_ROLES = {
    'supplier_reconciliation': _PURCHASE_REPORT_ALLOWED_ROLES,
    'actual_purchase_in_by_supplier': _PURCHASE_REPORT_ALLOWED_ROLES,
    'actual_purchase_in_by_material': _PURCHASE_REPORT_ALLOWED_ROLES,
    'customer_reconciliation': frozenset({'admin', 'warehouse', 'finance', 'sales'}),
    'all_outbound_detail': frozenset({'admin', 'warehouse', 'finance'}),
    'subcontract_fee_reconciliation': _PURCHASE_REPORT_ALLOWED_ROLES,
    'requisition_variance': frozenset({'admin', 'warehouse', 'finance', 'production'}),
    'inventory_aging': frozenset({'admin', 'warehouse', 'finance', 'purchase', 'production'}),
    'return_quality_analysis': frozenset({'admin', 'warehouse', 'finance', 'purchase', 'sales'}),
}
# 报表中心卡片收口隐藏的次级视图（后端 URL 完整保留向后兼容，页内通过切换栏直达）
_REPORT_CENTER_CONSOLIDATED_HIDDEN = frozenset({
    'summary',
    'out_detail',
    'supplier_purchase_summary',
    'material_purchase_summary',
    'actual_purchase_in_by_material',
})


def _can_view_report(report_type):
    """报表中心卡片可见性：采购域报表与新增受限报表按角色过滤。"""
    allowed = _RESTRICTED_REPORT_ROLES.get(report_type)
    if allowed is None and report_type in _PURCHASE_ONLY_REPORTS:
        allowed = _PURCHASE_REPORT_ALLOWED_ROLES
    return allowed is None or getattr(current_user, 'role', None) in allowed
