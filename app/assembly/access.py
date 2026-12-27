"""认证、Android API 与出库扫码确认共用同一份 NativeApiBindings。"""
from routes.user_auth import register_user_auth_routes
from routes.native_api import register_native_api_routes


def mount_access(
    app, *,
    login_limit, login_log, validate_password_strength, ledger_row_limit,
    mobile_api_page_size_default, mobile_api_page_size_max, stock_compare_epsilon,
    ai_allowed_user_ids, models, ai_execute_intent, ai_feature_enabled, ai_global_enabled,
    ai_handle_warehouse_assistant_request, ai_high_risk_denied_response, ai_llm_headers,
    ai_llm_timeout_seconds, ai_material_alias_key, ai_material_match_one,
    ai_permission_denied_text, ai_rollout_mode, begin_report_read, collect_ledger_rows,
    ledger_out_order_labels, mobile_paginate, api_role_required, csrf, get_bearer_user,
    inventory_alert_enabled, mobile_api_idempotent, price_dimension_enabled,
    purchase_in_order_requires_order, web_or_api_required, web_or_api_role_required,
):
    """必须晚于角色装饰器和移动幂等服务。登录限制和审计在两端共用。"""
    register_user_auth_routes(
        app,
        login_ip_rate_limit_per_minute=login_limit,
        add_login_log=login_log,
        validate_password_strength=validate_password_strength,
    )
    # endpoint 名与 app.py 原实现一致。依赖 api_role_required / mobile_api_idempotent /
    # web_or_api_required 装饰器，须在其定义之后注册。
    from routes.outbound_qr_confirm import register_outbound_qr_confirm_routes
    from services.native_api_bindings import NativeApiBindings
    from services.outbound_qr_confirm import register_outbound_qr_system_settings

    bindings = NativeApiBindings(
        ledger_row_limit=ledger_row_limit,
        login_ip_rate_limit_per_minute=login_limit,
        mobile_api_page_size_default=mobile_api_page_size_default,
        mobile_api_page_size_max=mobile_api_page_size_max,
        stock_compare_epsilon=stock_compare_epsilon,
        ai_allowed_user_ids=ai_allowed_user_ids,
        ai_call_llm_intent=models.intent,
        ai_execute_intent=ai_execute_intent,
        ai_feature_enabled=ai_feature_enabled,
        ai_global_enabled=ai_global_enabled,
        ai_handle_warehouse_assistant_request=ai_handle_warehouse_assistant_request,
        ai_high_risk_denied_response=ai_high_risk_denied_response,
        ai_llm_configured=models.configured,
        ai_llm_endpoint=models.endpoint,
        ai_llm_headers=ai_llm_headers,
        ai_llm_model=lambda: models.model(purpose='text'),
        ai_llm_timeout_seconds=ai_llm_timeout_seconds,
        ai_material_alias_key=ai_material_alias_key,
        ai_material_match_one=ai_material_match_one,
        ai_permission_denied_text=ai_permission_denied_text,
        ai_rollout_mode=ai_rollout_mode,
        begin_report_read=begin_report_read,
        collect_ledger_rows=collect_ledger_rows,
        ledger_out_order_labels=ledger_out_order_labels,
        mobile_paginate=mobile_paginate,
        add_login_log=login_log,
        api_role_required=api_role_required,
        csrf=csrf,
        get_bearer_user=get_bearer_user,
        inventory_alert_enabled=inventory_alert_enabled,
        mobile_api_idempotent=mobile_api_idempotent,
        price_dimension_enabled=price_dimension_enabled,
        purchase_in_order_requires_order=purchase_in_order_requires_order,
        web_or_api_required=web_or_api_required,
        web_or_api_role_required=web_or_api_role_required,
    )
    register_native_api_routes(app, bindings=bindings)
    register_outbound_qr_system_settings()
    register_outbound_qr_confirm_routes(app, bindings=bindings)
    return bindings
