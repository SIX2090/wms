"""请求安全、配置读取和错误处理。顺序决定短路语义。"""

from dataclasses import dataclass
from typing import Any, Callable


# 备份与微信分享路由共用该展示函数，沿用启动时注册的延迟回调。
from utils import format_file_size
from core.request_hooks import (
    apply_security_headers, block_location_modules_when_disabled,
    refresh_session_lifetime, enforce_initial_password_change,
    limit_query_string_length, enforce_read_only_role, QUERY_STRING_MAX_LENGTH,
)
from core.setting_catalog import build_setting_groups

# 卡片 7：系统设置与开关读写已抽离至零 app 依赖底座 app/core/settings.py，
# 此处注册分组元数据并保留全部原位重导出别名，确保历史调用方零破坏。
from core.settings import (  # noqa: E402
    account_lock_minutes,
    allow_negative_location_stock,
    allow_negative_stock,
    ensure_default_system_settings,
    export_max_rows,
    get_grouped_system_settings,
    get_system_setting,
    get_system_setting_bool as _core_get_system_setting_bool,
    get_system_setting_float as _core_get_system_setting_float,
    get_system_setting_int as _core_get_system_setting_int,
    github_auto_update_enabled,
    price_dimension_enabled,
    import_max_rows,
    _inventory_alert_enabled,
    location_available_stock_control,
    location_management_enabled,
    location_required_on_save,
    material_code_editable,
    max_login_failures,
    purchase_in_order_requires_order,
    purchase_return_requires_order as _core_purchase_return_requires_order,
    resolve_document_batch_no as _core_resolve_document_batch_no,
    purchase_order_to_in_order_enabled,
    purchase_over_receive_control_mode,
    purchase_receipt_strict_order,
    register_system_setting_groups,
    sales_outbound_requires_order,
    set_system_setting,
)
from core.template_context import _bind_query_helpers
from core.auth import _resolve_bearer_user_silent
from core.responses import _db_safe_rollback
from core.error_handlers import (
    not_found, method_not_allowed, handle_csrf_error, internal_error, handle_exception,
    unauthorized,
)


@dataclass(frozen=True)
class PolicySetupInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    _ai_capability_allowed: Any
    _ai_llm_configured: Any
    _core_get_system_setting_bool: Any
    _core_get_system_setting_float: Any
    _core_get_system_setting_int: Any
    _core_purchase_return_requires_order: Any
    _core_resolve_document_batch_no: Any
    _inventory_alert_enabled: Any
    _other_order_navigation: Any
    app: Any
    get_system_setting: Any
    get_system_setting_bool: Any
    _compute_asset_version: Any
    account_lock_minutes: Any
    inventory_alert_enabled: Any
    location_management_enabled: Any
    material_code_editable: Any
    max_login_failures: Any
    price_dimension_enabled: Any
    sales_outbound_requires_order: Any


def _assemble_policy_setup(
    CSRFError, add_filter, app, currency_cn, format_quantity, from_json_filter,
    notification_manager, os, range_filter, sys, to_json_filter, current: Callable[[], PolicySetupInputs],
):
    """请求安全、配置读取和错误处理。顺序决定短路语义。"""
    MAX_LOGIN_FAILURES = 5
    ACCOUNT_LOCK_MINUTES = 30

    # F2.2 / S3：单 IP 每分钟登录失败上限（跨账号，进程内滑动窗口，见 app/rate_limit.py）。
    # 用于防单 IP 扫号；WMS_LOGIN_IP_RATE_LIMIT 可覆盖，<=0 关闭。
    LOGIN_IP_RATE_LIMIT_PER_MINUTE = int(os.environ.get('WMS_LOGIN_IP_RATE_LIMIT', '20') or 20)
    app.after_request(apply_security_headers)

    # Notifications
    notification_manager.init_app(app)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    # Register custom Jinja2 filters
    app.jinja_env.filters['currency_cn'] = currency_cn
    app.jinja_env.filters['from_json'] = from_json_filter
    app.jinja_env.filters['to_json'] = to_json_filter
    app.jinja_env.filters['range'] = range_filter
    app.jinja_env.filters.update({'add': add_filter, 'quantity': format_quantity})
    SYSTEM_SETTING_GROUPS = build_setting_groups(
        app.config, max_login_failures=MAX_LOGIN_FAILURES, account_lock_minutes=ACCOUNT_LOCK_MINUTES,
    )
    SYSTEM_SETTING_DEFINITIONS = register_system_setting_groups(SYSTEM_SETTING_GROUPS)

    # 以下薄转发把 app.get_system_setting 透传给 core.settings，兼容历史 monkeypatch app.get_system_setting 的单测。

    def get_system_setting_bool(key, default=False):
        return current()._core_get_system_setting_bool(key, default, _getter=current().get_system_setting)


    def get_system_setting_int(key, default=0):
        return current()._core_get_system_setting_int(key, default, _getter=current().get_system_setting)


    def get_system_setting_float(key, default=0.0):
        return current()._core_get_system_setting_float(key, default, _getter=current().get_system_setting)


    # 保留旧签名，调用时解析可替换的 app.get_system_setting_bool，规则归 core.settings。

    def resolve_document_batch_no(value, previous=None):
        return current()._core_resolve_document_batch_no(value, previous, _get_bool=current().get_system_setting_bool)


    def purchase_return_requires_order():
        return current()._core_purchase_return_requires_order(_get_bool=current().get_system_setting_bool)


    def inventory_alert_enabled():
        return current()._inventory_alert_enabled(current().app.config, current().get_system_setting)


    # Resolve downstream navigation and AI policy at render time, after business binding.
    inject_query_helpers = _bind_query_helpers(
        current=current,
        navigation=lambda: current()._other_order_navigation,
        llm_configured=lambda: current()._ai_llm_configured(),
        capability_allowed=lambda capability, **kwargs: current()._ai_capability_allowed(capability, **kwargs),
    )
    app.context_processor(inject_query_helpers)

    # Flask stops at the first non-None response. Keep these after timing, CSRF and route hooks.
    app.before_request(block_location_modules_when_disabled)
    app.before_request(refresh_session_lifetime)
    app.before_request(enforce_initial_password_change)
    app.before_request(limit_query_string_length)
    app.before_request(enforce_read_only_role)
    app.register_error_handler(404, not_found)
    app.register_error_handler(405, method_not_allowed)
    app.register_error_handler(CSRFError, handle_csrf_error)
    app.register_error_handler(500, internal_error)
    app.register_error_handler(Exception, handle_exception)

    return (
        MAX_LOGIN_FAILURES, ACCOUNT_LOCK_MINUTES, LOGIN_IP_RATE_LIMIT_PER_MINUTE, SYSTEM_SETTING_GROUPS,
        SYSTEM_SETTING_DEFINITIONS, get_system_setting_bool, get_system_setting_int, get_system_setting_float,
        resolve_document_batch_no, purchase_return_requires_order, inventory_alert_enabled, inject_query_helpers,
    )
