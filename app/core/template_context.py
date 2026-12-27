"""Request-local links and page decisions. Rendering must not write AI access audits."""
from datetime import datetime
from urllib.parse import urlencode, urlparse

from flask import request, url_for


def _bind_query_helpers(*, current, navigation, llm_configured, capability_allowed):
    def inject_query_helpers():
        from flask_login import current_user
        from core.request_hooks import _LOW_PRIV_FORBIDDEN_EXPORT_PATHS, _ROLE_FORBIDDEN_EXPORT_PREFIXES
        from utils import WRITE_RESTRICTED_ROLES, is_read_only_role
        from services.document_edit_guard import page_revision
        from services.document_detail import document_list_return

        def filtered_detail_url(endpoint, **values):
            source = document_list_return(request.full_path, (request.path,))
            if source and '?' in source:
                values['from_list'] = source
            return url_for(endpoint, **values)

        def filtered_list_return(default_url):
            allowed = (urlparse(default_url).path,)
            return document_list_return(request.args.get('from_list'), allowed) or default_url

        def url_with_query(**updates):
            args = request.args.to_dict(flat=True)
            for key, value in updates.items():
                if value is None or value == '':
                    args.pop(key, None)
                else:
                    args[key] = value
            query = urlencode(args)
            return f'{request.path}?{query}' if query else request.path

        def static_asset_url(filename):
            return f"{url_for('static', filename=filename)}?v={current()._compute_asset_version(filename)}"

        # Obtain the current app bindings for each render, including overrides on the legacy entry.
        policy = current()
        role = getattr(current_user, 'role', None)
        # 工具栏沿用请求钩子的禁止路径，具体页面的岗位限制仍由原有控件和服务端执行。
        restricted_exports = _ROLE_FORBIDDEN_EXPORT_PREFIXES.get(role, ())
        if role in WRITE_RESTRICTED_ROLES and not is_read_only_role(role):
            restricted_exports = _LOW_PRIV_FORBIDDEN_EXPORT_PATHS
        return {
            'restricted_list_exports': restricted_exports,
            'document_revision': page_revision(),
            'filtered_detail_url': filtered_detail_url,
            'filtered_list_return': filtered_list_return,
            'url_with_query': url_with_query,
            'static_asset_url': static_asset_url, 'static_asset_version': policy._compute_asset_version,
            'other_order_navigation': navigation(),
            'inventory_alert_enabled': policy.inventory_alert_enabled(),
            'location_management_enabled': policy.location_management_enabled(),
            'batch_management_enabled': policy.get_system_setting_bool('batch_management_enabled'),
            'price_dimension_enabled': policy.price_dimension_enabled(),
            'sales_source_required': policy.sales_outbound_requires_order(),
            'material_code_editable': policy.material_code_editable(),
            # WMS-AI-DEGRADE-001：AI 浮窗「本地规则模式」标识（大模型未配置/不可用时为 False）
            'ai_llm_active': llm_configured(),
            # AI-C01-FIX-ROLE-UI-001-F01: keep the existing page decision for menu visibility.
            # Menu visibility uses the page permission decision without writing access audits.
            'ai_menu_capabilities': {capability: capability_allowed(capability, source='page', audit=False)
                                     for capability in ('replenishment_planning', 'replenishment_smart', 'inventory_health', 'supplier_evaluation', 'location_recommendation', 'demand_forecast')},
            'now': datetime.now(),
            # BUG-2026-07-28-011 修复：登录页模板用得到
            'max_login_failures': policy.max_login_failures,
            'account_lock_minutes': policy.account_lock_minutes,
        }

    return inject_query_helpers
