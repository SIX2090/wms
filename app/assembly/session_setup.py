"""用户、令牌、原生请求幂等及登录路由。"""

from dataclasses import dataclass
from typing import Any, Callable

from core.auth import load_user

# 卡片 9A（第 4 批）：请求 IP 解析与操作日志审计已抽离至零 app 依赖底座 app/core/audit.py；
# 此处保留原位薄重导出别名以兼容历史调用方与测试。
from core.audit import get_request_ip, log_operation  # noqa: E402

# 卡片 7：重定向安全校验、令牌哈希、Bearer 认证与通用角色装饰器已抽离至
# 零 app 依赖底座 app/core/auth.py；此处保留原位重导出，且通过 lambda 薄绑定
# get_bearer_user 以 100% 兼容历史 monkeypatch app.get_bearer_user 的测试。
from core.auth import (  # noqa: E402
    LAST_USED_FLUSH_SECONDS,
    RENEW_THRESHOLD_SECONDS,
    TOKEN_HASH_PREFIX,
    TOKEN_TTL_DAYS,
    get_bearer_user,
    get_next_target,
    hash_access_token,
    is_hashed_access_token,
    is_safe_redirect_target,
    make_api_required,
    make_api_role_required,
    make_web_or_api_required,
    make_web_or_api_role_required,
    resolve_redirect_target,
    role_required,
    wants_json_error_response,
)
from core.audit import _add_login_log
from routes import native_api as _native_api
from services.native_request_idempotency import _bind_mobile_idempotency


@dataclass(frozen=True)
class SessionSetupInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    LEDGER_ROW_LIMIT: Any
    LOGIN_IP_RATE_LIMIT_PER_MINUTE: Any
    MOBILE_API_PAGE_SIZE_DEFAULT: Any
    MOBILE_API_PAGE_SIZE_MAX: Any
    STOCK_COMPARE_EPSILON: Any
    _add_login_log: Any
    _ai_allowed_user_ids: Any
    _ai_execute_intent: Any
    _ai_feature_enabled: Any
    _ai_global_enabled: Any
    _ai_handle_warehouse_assistant_request: Any
    _ai_high_risk_denied_response: Any
    _ai_llm_headers: Any
    _ai_llm_timeout_seconds: Any
    _ai_material_alias_key: Any
    _ai_material_match_one: Any
    _ai_permission_denied_text: Any
    _ai_rollout_mode: Any
    _begin_report_read: Any
    _collect_ledger_rows: Any
    _ledger_out_order_labels: Any
    _mobile_paginate: Any
    _native_api: Any
    add_login_log: Any
    db: Any
    get_bearer_user: Any
    get_request_ip: Any
    inventory_alert_enabled: Any
    price_dimension_enabled: Any
    purchase_in_order_requires_order: Any
    validate_password_strength: Any


def _assemble_session_setup(
    _route_models, app, csrf, login_manager, mount_access, unauthorized,
    current: Callable[[], SessionSetupInputs],
):
    """用户、令牌、原生请求幂等及登录路由。"""
    login_manager.user_loader(load_user)

    def add_login_log(status, username, user=None, fail_reason=None):
        return current()._add_login_log(status, username, user, fail_reason, session=current().db.session, request_ip=current().get_request_ip)

    login_manager.unauthorized_handler(unauthorized)
    api_required = make_api_required(lambda: current().get_bearer_user())
    api_role_required = make_api_role_required(lambda: current().get_bearer_user())
    web_or_api_required = make_web_or_api_required(lambda: current().get_bearer_user())
    web_or_api_role_required = make_web_or_api_role_required(lambda: current().get_bearer_user())
    mobile_api_idempotent = _bind_mobile_idempotency(
        lambda user, capability, *, drafts: current()._native_api._mobile_capability_allowed(user, capability, drafts=drafts),
    )

    # 认证装饰器和移动端幂等服务就绪后注册。
    _native_bindings = mount_access(
        app,
        login_limit=lambda: current().LOGIN_IP_RATE_LIMIT_PER_MINUTE,
        login_log=lambda *a, **kw: current().add_login_log(*a, **kw),
        validate_password_strength=lambda *a, **kw: current().validate_password_strength(*a, **kw),
        ledger_row_limit=lambda: current().LEDGER_ROW_LIMIT,
        mobile_api_page_size_default=lambda: current().MOBILE_API_PAGE_SIZE_DEFAULT,
        mobile_api_page_size_max=lambda: current().MOBILE_API_PAGE_SIZE_MAX,
        stock_compare_epsilon=lambda: current().STOCK_COMPARE_EPSILON,
        ai_allowed_user_ids=lambda *a, **kw: current()._ai_allowed_user_ids(*a, **kw),
        models=_route_models,
        ai_execute_intent=lambda *a, **kw: current()._ai_execute_intent(*a, **kw),
        ai_feature_enabled=lambda *a, **kw: current()._ai_feature_enabled(*a, **kw),
        ai_global_enabled=lambda *a, **kw: current()._ai_global_enabled(*a, **kw),
        ai_handle_warehouse_assistant_request=lambda *a, **kw: current()._ai_handle_warehouse_assistant_request(*a, **kw),
        ai_high_risk_denied_response=lambda *a, **kw: current()._ai_high_risk_denied_response(*a, **kw),
        ai_llm_headers=lambda *a, **kw: current()._ai_llm_headers(*a, **kw),
        ai_llm_timeout_seconds=lambda *a, **kw: current()._ai_llm_timeout_seconds(*a, **kw),
        ai_material_alias_key=lambda *a, **kw: current()._ai_material_alias_key(*a, **kw),
        ai_material_match_one=lambda *a, **kw: current()._ai_material_match_one(*a, **kw),
        ai_permission_denied_text=lambda *a, **kw: current()._ai_permission_denied_text(*a, **kw),
        ai_rollout_mode=lambda *a, **kw: current()._ai_rollout_mode(*a, **kw),
        begin_report_read=lambda *a, **kw: current()._begin_report_read(*a, **kw),
        collect_ledger_rows=lambda *a, **kw: current()._collect_ledger_rows(*a, **kw),
        ledger_out_order_labels=lambda *a, **kw: current()._ledger_out_order_labels(*a, **kw),
        mobile_paginate=lambda *a, **kw: current()._mobile_paginate(*a, **kw),
        api_role_required=api_role_required,
        csrf=csrf,
        get_bearer_user=lambda *a, **kw: current().get_bearer_user(*a, **kw),
        inventory_alert_enabled=lambda *a, **kw: current().inventory_alert_enabled(*a, **kw),
        mobile_api_idempotent=mobile_api_idempotent,
        price_dimension_enabled=lambda *a, **kw: current().price_dimension_enabled(*a, **kw),
        purchase_in_order_requires_order=lambda *a, **kw: current().purchase_in_order_requires_order(*a, **kw),
        web_or_api_required=web_or_api_required,
        web_or_api_role_required=web_or_api_role_required,
    )

    return (
        add_login_log, api_required, api_role_required, web_or_api_required, web_or_api_role_required,
        mobile_api_idempotent, _native_bindings,
    )
