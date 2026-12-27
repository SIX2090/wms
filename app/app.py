from flask import Flask, current_app, render_template, render_template_string, request, redirect, url_for, flash, jsonify, send_file, session, g, has_app_context, has_request_context, abort, Response, stream_with_context
from flask_login import UserMixin, login_user, login_required, logout_user, current_user
from flask_wtf.csrf import CSRFError, generate_csrf
from markupsafe import escape
from functools import partial, wraps
from datetime import datetime, date, time, timedelta
from urllib.parse import urlparse
from sqlalchemy import case, func, false, literal, tuple_ as sa_tuple, update as sa_update, or_, select, union_all
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import joinedload, selectinload
import csv
import os
import sys
import uuid
import io
import math
import shutil
import re
import sqlite3
import requests
from ai.safe_http import post as safe_ai_post, UnsafeRedirect
from services.import_validation import InactiveMaterialImportError
import ipaddress
import socket
import base64
import json
import threading
from pathlib import Path

# The direct server entry must guard the database before any startup maintenance.
if __name__ == '__main__':
    from runtime_guard import hold_server_database_lease
    from services.runtime_status import preflight_runtime_identity

    preflight_runtime_identity(Path(__file__).resolve().parent)
    hold_server_database_lease(os.environ)

# Initialize Flask application
from config import config_dict, validate_production_security_config
from ai.policies import (
    AI_CAPABILITY_BUSINESS_ENDPOINTS,
    AI_CAPABILITY_ROLES,
    ai_capability_requires_manual_confirmation,
    detect_ai_high_risk_operation,
    is_ai_capability_allowed_for_role,
)
from ai.history import AI_CHAT_HISTORY_MAX_TURNS, append_history, clear_history, get_history
from ai.idempotency import configure_ai_idempotency_service
from ai.draft_idempotency import (
    configure_ai_draft_idempotency_service,
    get_ai_draft_idempotency_service,
)
from ai.knowledge import is_knowledge_question, search_knowledge_entries
from ai.help_intents import (
    _ai_is_ai_benchmark_roadmap_question,
    _ai_is_master_data_fix_list_question,
    _ai_is_master_data_health_question,
    _ai_is_master_data_import_question,
    _ai_is_operation_audit_question,
    _ai_is_page_navigation_question,
    _ai_is_product_suggestion_question,
    _ai_is_system_api_question,
    _ai_is_system_fix_list_question,
    _ai_is_system_health_question,
    _ai_is_task_list_question,
    _ai_is_user_permission_question,
    _ai_is_vision_status_question,
)
from ai.workbench_intents import (
    _ai_is_agent_patrol_question,
    _ai_is_delivery_note_inbound_request,
    _ai_is_exception_workbench_question,
    _ai_is_purchase_followup_agent_question,
    _ai_is_purchase_request_draft_question,
    _ai_is_purchase_workbench_question,
    _ai_is_sales_followup_agent_question,
    _ai_is_sales_workbench_question,
    _ai_is_supplier_followup_question,
    _ai_is_supplier_profile_question,
    _ai_replenishment_triggered,
)
from ai.inventory_intents import (
    _ai_is_flow_query_question,
    _ai_is_inventory_discrepancy_question,
    _ai_is_stage4_deep_analysis_question,
    _ai_is_stock_query_question,
    _ai_parse_flow_time_range,
)
from ai.orchestrator import dispatch_registered_tool
from ai.prompts import get_prompt_spec
from assembly.blueprints import ModelCalls, mount_blueprints
from ai.streaming import _ai_stream_messages, sse_event, stream_response_payload
from assembly.catalog import mount_catalog, mount_mobile
from assembly.orders import mount_sales, mount_operations
from assembly.assistant import bind_assistant
from assembly.reporting import mount_reporting
from assembly.access import mount_access
from routes.out_order import _out_order_party_label, _out_order_title
from routes.in_order import _in_order_print_title
from routes.purchase_order import purchase_order_read_required
# FIX-2026-10-10：_ai_stock_query_response / _ai_llm_parse_stock_intent 调用
# _voice_llm_chat，但该函数定义在 routes/native_api.py，app.py 此前未导入，
# 运行时 NameError → 查库存 500。94aa806 起 LLM 注入链路一直是坏的。
from routes.native_api import _voice_llm_chat

from ai.tools.registry import get_ai_tool_spec
from ai.schema_meta import get_schema_meta
from ai.query_tools import AI_QUERY_TOOLS, build_tool_call_prompt, validate_tool_call
from ai.documents.sales_draft_validation import (
    SalesLineInfo,
    SalesOrderInfo,
    OutboundDraftInfo,
    build_sales_draft_evidence,
    validate_ai_only_draft,
)
from services.material_label import material_scan_code
from services.warehouse_identity import (WarehouseIdentityError, resolve_warehouse_text,
                                         warehouse_aliases, warehouse_id_or_legacy_text, bin_warehouse_condition)
# Import utility functions
from utils import (
    round_to_2_decimals, format_quantity, parse_float_value, parse_int_value, parse_date_value,
    normalize_stock_quantity, is_stock_sufficient, inventory_alert_status_label,
    serialize_unit, serialize_supplier, serialize_customer, serialize_material, serialize_material_legacy,
    serialize_bom_item, serialize_bom,
    check_stock_sufficient,
    recalculate_order_total,
    get_default_print_template, save_print_template_file, save_upload_image, migrate_legacy_material_images,
    require_role,
    # AI-WMS-FINANCE-ROLE：只读角色（财务）与 PC-P0-03 禁写低权角色（viewer/user）判定
    READ_ONLY_ROLES, READ_ONLY_ALLOWED_POST_ENDPOINTS, READ_ONLY_DENY_MSG,
    READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS,
    WRITE_RESTRICTED_ROLES, WRITE_RESTRICTED_SELF_GATED_ENDPOINTS,
    is_read_only_role, read_only_path_denied,
    validate_excel_extension,
    validate_excel_size,
    MAX_EXCEL_IMPORT_BYTES,
    sanitize_print_html,
    currency_cn, from_json_filter, to_json_filter, range_filter, add_filter
)
from utils import round_money_product
from notifications import init_notification_scheduler as _build_notification_scheduler, notification_manager

STOCK_COMPARE_EPSILON = 1e-6
# BUG-2026-07-29-005: 收紧物料主数据（库存/价格）业务上限到 99999999.99，
# 防止 12 位以上无效值进入下游库存/价格计算。原 1 万亿（1_000_000_000_000）太宽松。
MAX_REASONABLE_STOCK = 99_999_999.99
MAX_REASONABLE_PRICE = 99_999_999.99
from services.mobile_lines import MAX_TRANSACTION_QUANTITY, parse_bounded_number
MAX_TRANSACTION_PRICE = 1_000_000_000_000


# BUG-2026-07-29-002/009: 净化用户输入文本已迁入 app/utils.py（卡片 9A），原位重导出保持兼容。
from utils import sanitize_text_input

# BUG-2026-07-29-003: 统一 API 错误响应（HTTP 400），避免业务校验错误返回 200。
from core.responses import api_error, api_json_error

# Auto-migrate database on startup
from startup_controls import (
    _env_flag, startup_db_touch_disabled, startup_db_upgrade_disabled, _run_startup_db_maintenance,
)
from sqlite_startup import _sqlite_table_has_print_job, _startup_backup_interval_seconds
from legacy_stock_tables import (
    _next_opening_stock_doc_no,
    _create_opening_stock_doc_table,
    _backfill_opening_stock_docs,
    _opening_stock_legacy_unique_index,
    _opening_stock_rebuild_table,
    _location_inventory_rebuild_table,
)

# ARCH-LEGACY-MIGRATE-01（2026-12-15）：历史 1,332 行启动迁移函数已原样迁入
# app/legacy_migrate.py（冻结不再新增列，新结构统一走 scripts/upgrade_schema.py）。
# 原位保留薄重导出别名，确保历史调用方与既有导入零破坏。
from legacy_migrate import auto_migrate_database, configure_legacy_migration  # noqa: E402


from sqlite_startup import _backfill_single_warehouse, _sync_default_print_templates


def backfill_empty_warehouse_documents(db_path: str | None = None):
    """显式启动阶段调用，路径在维护函数的异常保护内解析。"""
    return _backfill_single_warehouse(db_path, logger=app.logger, resolve_path=_resolve_sqlite_db_path)


from sqlite_startup import configure_sqlite_maintenance
from sqlite_printing_schema import (
    ensure_print_job_columns,
    ensure_excel_print_template_table,
    ensure_department_table,
    ensure_outbound_department_columns,
)
from sqlite_inventory_schema import (
    ensure_stock_transaction_warehouse_id_column,
    ensure_inventory_check_columns,
    ensure_material_status_column,
    ensure_material_dedupe_unique_index,
)
from sqlite_order_schema import (
    ensure_sales_return_source_columns,
    ensure_purchase_return_source_columns,
    ensure_in_order_item_batch_columns,
)
from sqlite_opening_schema import (
    ensure_opening_stock_doc_table,
    cleanup_dangling_opening_stock_transactions,
    ensure_opening_stock_doc_columns,
)


app = Flask(__name__)
from services.maintenance_paths import MaintenancePaths
from startup_database import StartupDatabase, _repair_material_defaults

_startup_db = StartupDatabase(app)
_resolve_sqlite_db_path = _startup_db._resolve_sqlite_db_path
get_database_file_path = _startup_db.get_database_file_path
# Keep late path lookup for maintenance outside requests, including explicit overrides.
app.extensions['wms_maintenance_paths'] = MaintenancePaths(
    sqlite_path=lambda: _resolve_sqlite_db_path(),
    backup_source=lambda: get_database_file_path(),
    backup_directory=lambda: BACKUP_DIR,
)
configure_sqlite_maintenance(app.extensions['wms_maintenance_paths'].sqlite_path, logger=lambda: app.logger)
configure_legacy_migration(
    resolve_path=app.extensions['wms_maintenance_paths'].sqlite_path,
    warn=lambda message: app.logger.warning(message),
)
# Use config.py settings uniformly
env = os.environ.get('FLASK_ENV', 'production')
validate_production_security_config(env)
app.config.from_object(config_dict.get(env, config_dict['default']))

# 历史兼容迁移（auto_migrate_database）已下沉至显式启动入口 initialize_database()，
# 避免纯 `import app` 触发数据库 DDL/写盘。
# 导入只读已有配置，启动进程取得租约后再持久化新生成的值。
from startup_files import StartupFiles
from startup_extensions import _init_csrf_and_uploads, _guard_schema_reset, _init_login

_startup_files = StartupFiles(app, env)
_safe_log_filter = _startup_files.configure_console(app)

from request_timing import init_request_timing
init_request_timing(app)

from doc_print_excel import ensure_builtin_excel_doc_templates  # noqa: E402
from local_print_agent import ensure_builtin_print_workstation  # noqa: E402

csrf, UPLOAD_FOLDER = _init_csrf_and_uploads(app, env)

from static_assets import _STATIC_VERSION_EXCLUDE, _compute_static_version, _asset_version

_ASSET_VERSION_CACHE = {}


def _compute_asset_version(filename):
    return _asset_version(app, _ASSET_VERSION_CACHE, filename)


app.config['STATIC_VERSION'] = _compute_static_version()

# Database
import runtime_guard
from db import db, register_request_foreign_keys
db.init_app(app)

# BUG-2026-08-24-003 + 架构治理（卡片 6）：
# connect 期 PRAGMA（WAL/synchronous/busy_timeout/foreign_keys）只关乎 SQLite 连接行为，
# 与 schema 迁移无关；前移至引擎初始化处按 dialect.name == 'sqlite' 方言分流注册（幂等），
# 避免非 SQLite 连接串误发 SQLite PRAGMA，同时保证 WMS_NO_DB_TOUCH=1 时也始终生效。
_SQLITE_PRAGMA_REGISTERED = False


def _set_sqlite_pragma(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute('PRAGMA busy_timeout=30000')
        try:
            cursor.execute('PRAGMA journal_mode=WAL')
        except Exception:
            pass  # 只读库或只读文件系统无法切换 WAL，仍继续启用外键与超时保护
        cursor.execute('PRAGMA synchronous=NORMAL')
        cursor.execute('PRAGMA foreign_keys=ON')
    finally:
        cursor.close()


def _register_sqlite_pragma_listener(engine=None):
    """为 SQLite ORM 引擎注册 connect 期 PRAGMA（幂等，按方言分流，与 schema 迁移开关解耦）。

    SQLite 并发优化：WAL 允许读写并发，busy_timeout 避免短暂写锁直接失败；
    PERF-2026-08-23-001：WAL 搭配 synchronous=NORMAL 避免每次 commit 强制 fsync。
    """
    global _SQLITE_PRAGMA_REGISTERED
    use_default_engine = engine is None
    target_engine = db.engine if use_default_engine else engine
    dialect_name = getattr(getattr(target_engine, 'dialect', None), 'name', None)
    if dialect_name != 'sqlite':
        return False
    from sqlalchemy import event as sa_event

    # A different application context may select another default engine.
    if (not use_default_engine or _SQLITE_PRAGMA_REGISTERED) and sa_event.contains(
            target_engine, 'connect', _set_sqlite_pragma):
        return True

    sa_event.listens_for(target_engine, 'connect')(_set_sqlite_pragma)

    if use_default_engine:
        _SQLITE_PRAGMA_REGISTERED = True
    return True


with app.app_context():
    register_request_foreign_keys(db.engine)
    # 与 register_request_foreign_keys 保持一致边界：仅对文件型 SQLite 库在引擎绑定时
    # 立即注册 connect 期 PRAGMA；内存测试库（:memory:）不在导入期擅自开启 foreign_keys=ON，
    # 避免破坏历史内存库测试的夹具清理顺序（显式调用 initialize_database 仍幂等注册）。
    if (
        getattr(getattr(db.engine, 'dialect', None), 'name', None) == 'sqlite'
        and getattr(getattr(db.engine, 'url', None), 'database', None) not in (None, '', ':memory:')
    ):
        _register_sqlite_pragma_listener()

guarded_drop_all = _guard_schema_reset(app, db)

# 在 db.init_app 之后导入 AI 模型,确保 db 已初始化
from ai.models import AIConversation, AIMessage, AIFeedback, AIConfirmation

from sqlite_startup import _remove_backup_with_sidecars

backup_sqlite_on_startup = _startup_db.backup_sqlite_on_startup

# 启动期防抖备份已下沉至显式启动入口（run_server.py:main / app.py __main__），
# 避免纯 `import app` 读库写盘产生副作用。

# 登录管理器必须先于蓝图和登录回调。蓝图由 mount_blueprints 按原序注册。
login_manager = _init_login(app)

# 操作保留入口的晚绑定语义。模型、角色和开关在请求期间解析。
_route_models = ModelCalls(
    configured=lambda *a, **kw: _ai_llm_configured(*a, **kw),
    chat=lambda *a, **kw: _ai_call_llm_chat(*a, **kw),
    vision_enabled=lambda *a, **kw: _ai_llm_vision_enabled(*a, **kw),
    call_vision=lambda *a, **kw: _ai_call_llm_vision(*a, **kw),
    intent=lambda *a, **kw: _ai_call_llm_intent(*a, **kw),
    model=lambda *a, **kw: _ai_llm_model(*a, **kw),
    endpoint=lambda *a, **kw: _ai_llm_endpoint(*a, **kw),
)
mount_blueprints(
    app,
    csrf=csrf,
    decrypt_setting=lambda stored: _secret_decrypt(stored),
    bearer_user=lambda: get_bearer_user(),
    models=_route_models,
)
mount_catalog(
    app,
    MAX_REASONABLE_PRICE=MAX_REASONABLE_PRICE,
    MAX_REASONABLE_STOCK=MAX_REASONABLE_STOCK,
    ensure_material_dedupe_unique_index=ensure_material_dedupe_unique_index,
    save_material_image_from_url=lambda *a, **kw: _save_material_image_from_url(*a, **kw),
    search_material_images_online=lambda *a, **kw: _search_material_images_online(*a, **kw),
    find_material_dedupe_conflicts=lambda *a, **kw: find_material_dedupe_conflicts(*a, **kw),
    merge_material_duplicates=lambda *a, **kw: merge_material_duplicates(*a, **kw),
    format_file_size=lambda size: format_file_size(size),
    create_sqlite_online_backup=lambda source, dest: create_sqlite_online_backup(source, dest),
)
mount_mobile(
    app,
    csrf=csrf,
    models=_route_models,
    asr_call_tokenhub=lambda *a, **kw: _asr_call_tokenhub(*a, **kw),
    get_android_apk_paths=lambda: ANDROID_APK_PATHS,
    get_mobile_scan_modes=lambda: MOBILE_SCAN_MODES,
    wechat_share_helper_url_allowed=lambda url: _wechat_share_helper_url_allowed(url),
    wechat_share_get_helper_health=lambda *a, **kw: _wechat_share_get_helper_health(*a, **kw),
    wechat_share_output_dir=lambda *a, **kw: _wechat_share_output_dir(*a, **kw),
    wechat_share_send_image=lambda *a, **kw: _wechat_share_send_image(*a, **kw),
    wechat_share_send_wecom=lambda *a, **kw: _wechat_share_send_wecom(*a, **kw),
    format_file_size=lambda *a, **kw: format_file_size(*a, **kw),
    run_wechat_share_for_today=lambda *a, **kw: run_wechat_share_for_today(*a, **kw),
)
mount_sales(app)
bind_assistant(
    app,
    ai_prices_visible=lambda: _ai_report_prices_visible(),
    ai_rollout_allowed=lambda capability, role, uid: _ai_capability_allowed_by_rollout(capability, role, uid),
    ai_can_query=lambda capability: _ai_capability_allowed(capability),
    ai_inventory_page=lambda *args, **kw: _sql_paged_inventory_analysis_report(*args, **kw),
    ai_consumption=lambda *args, **kw: _ai_analysis_consumption_trend(*args, **kw),
    ai_setting_int=lambda key, default: get_system_setting_int(key, default),
    check_draft=lambda message, context: _ai_draft_check_response(message, context),
    assistant=lambda payload: _ai_handle_warehouse_assistant_request(payload),
    stream=lambda payload: _ai_handle_chat_stream_request(payload),
    knowledge=lambda message, context: _ai_knowledge_response(message, context),
    intent=lambda message, payload, context: _ai_execute_intent(message, payload, context),
    today=lambda: _ai_today_summary(),
    exceptions=lambda message, context, force: _ai_exception_workbench_response(message, context, force=force),
    sales=lambda message, context, force: _ai_sales_workbench_response(message, context, force=force),
    health=lambda message, context, force: _ai_system_health_response(message, context, force=force),
    tasks=lambda message, context, force: _ai_task_list_response(message, context, force=force),
    roadmap=lambda message, context, force: _ai_benchmark_roadmap_response(message, context, force=force),
    navigation=lambda message, context: _ai_page_navigation_response(message, context),
    analysis=lambda message, context: _ai_stage4_deep_analysis_response(message, context),
)
mount_operations(
    app,
    models=_route_models,
    share_completed_receipt=lambda *a, **kw: _async_wechat_share_on_complete(*a, **kw),
)
mount_reporting(
    app,
    models=_route_models,
    build_report_excel_download=lambda *a, **kw: _build_report_excel_download(*a, **kw),
    build_report_filters=lambda *a, **kw: _build_report_filters(*a, **kw),
    build_report_payload=lambda *a, **kw: _build_report_payload(*a, **kw),
    collect_report_export_rows=lambda *a, **kw: _collect_report_export_rows(*a, **kw),
    serialize_excel_value=lambda *a, **kw: _serialize_excel_value(*a, **kw),
    build_report_dashboard_context=lambda *a, **kw: build_report_dashboard_context(*a, **kw),
    definitions=lambda: SYSTEM_SETTING_DEFINITIONS,
    encrypt=lambda value: _secret_encrypt(value),
    encryption_error=lambda: SecretEncryptionError,
    llm_test_vision=lambda *a, **kw: _ai_test_llm_vision(*a, **kw),
    init_confirm_phrase=lambda: INIT_CONFIRM_PHRASE,
    init_business_data=lambda *a, **kw: _init_business_data_keep_users_and_settings(*a, **kw),
    share_config=lambda: _wechat_share_default_config(),
    share_image=lambda *a, **kw: _wechat_share_send_image(*a, **kw),
    share_font=lambda *a, **kw: _share_image_font(*a, **kw),
    share_output_dir=lambda: _wechat_share_output_dir(),
)


# 备份与微信分享路由共用该展示函数，沿用启动时注册的延迟回调。
from utils import format_file_size


MAX_LOGIN_FAILURES = 5
ACCOUNT_LOCK_MINUTES = 30
# F2.2 / S3：单 IP 每分钟登录失败上限（跨账号，进程内滑动窗口，见 app/rate_limit.py）。
# 用于防单 IP 扫号；WMS_LOGIN_IP_RATE_LIMIT 可覆盖，<=0 关闭。
LOGIN_IP_RATE_LIMIT_PER_MINUTE = int(os.environ.get('WMS_LOGIN_IP_RATE_LIMIT', '20') or 20)

from core.request_hooks import (
    apply_security_headers, block_location_modules_when_disabled,
    refresh_session_lifetime, enforce_initial_password_change,
    limit_query_string_length, enforce_read_only_role, QUERY_STRING_MAX_LENGTH,
)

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

from core.setting_catalog import build_setting_groups

SYSTEM_SETTING_GROUPS = build_setting_groups(
    app.config, max_login_failures=MAX_LOGIN_FAILURES, account_lock_minutes=ACCOUNT_LOCK_MINUTES,
)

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

SYSTEM_SETTING_DEFINITIONS = register_system_setting_groups(SYSTEM_SETTING_GROUPS)


# 以下薄转发把 app.get_system_setting 透传给 core.settings，兼容历史 monkeypatch app.get_system_setting 的单测。
def get_system_setting_bool(key, default=False):
    return _core_get_system_setting_bool(key, default, _getter=get_system_setting)


def get_system_setting_int(key, default=0):
    return _core_get_system_setting_int(key, default, _getter=get_system_setting)


def get_system_setting_float(key, default=0.0):
    return _core_get_system_setting_float(key, default, _getter=get_system_setting)


# 保留旧签名，调用时解析可替换的 app.get_system_setting_bool，规则归 core.settings。
def resolve_document_batch_no(value, previous=None):
    return _core_resolve_document_batch_no(value, previous, _get_bool=get_system_setting_bool)


def purchase_return_requires_order():
    return _core_purchase_return_requires_order(_get_bool=get_system_setting_bool)


def inventory_alert_enabled():
    return _inventory_alert_enabled(app.config, get_system_setting)


from core.template_context import _bind_query_helpers
from core.auth import _resolve_bearer_user_silent
from core.responses import _db_safe_rollback
from core.error_handlers import (
    not_found, method_not_allowed, handle_csrf_error, internal_error, handle_exception,
    unauthorized,
)

# Resolve downstream navigation and AI policy at render time, after business binding.
inject_query_helpers = _bind_query_helpers(
    asset_version=_compute_asset_version,
    navigation=lambda: _other_order_navigation,
    inventory_alert_enabled=inventory_alert_enabled,
    get_system_setting_bool=get_system_setting_bool,
    llm_configured=lambda: _ai_llm_configured(),
    capability_allowed=lambda capability, **kwargs: _ai_capability_allowed(capability, **kwargs),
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

# ==================== 权限检查装饰器 ====================
# ==================== Document number ====================
from services.order_numbering import (
    _generate_order_no_locked, _numbering_existing_max, _order_no_from_row, generate_order_no,
    generate_sales_order_no,
)





from services.stock_deduction import _bind_deduction

deduct_stock = _bind_deduction(lambda *a, **kw: deduct_stock_atomic(*a, **kw))

# 库存读写与仓库解析原语已迁入 app/services/stock_primitives.py（卡片 8），在 models 导入后重导出。

# ==================== Operation ====================
from services.operation_history import get_recent_operation_logs, log_audit

# ==================== Models ====================
# ARCH-MODELS-02（2026-09-15）：AI 相关 26 个模型迁至 app/models/ai.py，
# 与 core 等域模块同走 app/models/ 包门面。
from models.ai import (
    AIAcceptanceDailySnapshot,
    AIAcceptanceEvidencePackage,
    AIAgentHumanConfirmation,
    AIAgentRetryRecord,
    AIAgentRunLock,
    AIAgentStep,
    AIAgentTask,
    AICleanupLog,
    AIDocumentAttempt,
    AIDocumentFeedback,
    AIDocumentFieldConfirmation,
    AIDocumentItem,
    AIDocumentJob,
    AIDraftIdempotency,
    AIFieldFeedback,
    AIKnowledgeVersion,
    AIManualFallbackTask,
    AIMaterialAlias,
    AIPatrolAlert,
    AIPatrolRule,
    AIPatrolSchedule,
    AIRequestIdempotency,
    AIRollbackEvent,
    AIRolloutAudit,
    AIRun,
    AIToolCall,
)

# ARCH-MODELS-01（2026-09-15）：64 个核心业务模型已迁至 app/models/ 包（按域分模块）。
# 此处门面导入保持全部 ``from app import <模型名>`` 既有调用点（约 1450 处）零改动。
# 关联历史任务：SYS-AUDIT-010（曾评估 SystemSetting 迁 models.py 后暂缓）；
# AI-REFACTOR-APP-SPLIT（路由拆分先例）。AI 相关 26 个模型仍留守本文件，待 ARCH-MODELS-02。
from models import (
    AdjustmentOrder,
    AdjustmentOrderItem,
    AfterSaleOutOrder,
    AfterSaleOutOrderItem,
    ApiToken,
    BOM,
    BOMItem,
    Contract,
    Customer,
    Department,
    DocumentPushLine,
    Employee,
    ExcelPrintTemplate,
    InOrder,
    InOrderItem,
    InOrderPrintTemplate,
    InventoryCheck,
    InventoryCheckItem,
    InventoryCheckScan,
    InventoryCheckScanItem,
    LabelTemplate,
    LocationInventory,
    LoginLog,
    Material,
    MaterialCategory,
    MaterialImage,
    MobileApiRequest,
    Notification,
    OpeningStock,
    OpeningStockDoc,
    OperationAudit,
    OperationLog,
    OutOrder,
    OutOrderItem,
    OutOrderPrintTemplate,
    PrintDevice,
    PrintJob,
    PrintRouteRule,
    PrintWorkstation,
    ProductionRequisition,
    ProductionRequisitionItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseRequest,
    PurchaseRequestItem,
    SalesOrder,
    SalesOrderItem,
    StockTransaction,
    SubcontractIssue,
    SubcontractIssueItem,
    SubcontractItem,
    SubcontractOrder,
    SubcontractProgress,
    SubcontractReceive,
    SubcontractReceiveItem,
    Supplier,
    SystemSetting,
    TransferOrder,
    TransferOrderItem,
    Unit,
    User,
    UserFieldConfig,
    Warehouse,
    WechatShareConfig,
    WechatShareLog,
    WechatShareDispatch,
    WorkOrder,
    WorkOrderMaterial,
    MrpRun,
    MrpRunItem,
)
from services.stock_primitives import (
    ReportFilterError,
    _alert_status_for,
    _filter_txn_list_by_warehouse_scope,
    _ledger_source_warehouse_getters,
    _ledger_source_warehouse_map,
    _material_stock_unattributed,
    _opening_stock_line_transaction_ids,
    _stock_location_from_warehouse,
    _warehouse_ledger_quantities,
    _warehouse_location_filter_values,
    _wh_stock_guards,
    add_location_inventory_atomic,
    add_stock,
    add_stock_transaction,
    deduct_location_inventory_atomic,
    deduct_stock_atomic,
    get_active_warehouses,
    get_all_warehouses_stock_quantities,
    get_committed_quantities,
    get_warehouse_stock_quantities,
    get_warehouse_stock_quantities_for_materials,
    get_warehouse_txn_delta_map,
    resolve_inventory_warehouse_id,
    resolve_request_warehouse,
    update_location_inventory,
)
from services.document_detail import (
    _other_order_navigation,
    _purchase_returned_quantity_by_source_item,
    _release_document_push_lines,
    _sales_returned_quantity_by_source_item,
    find_pending_sales_outbound_by_source_line,
)
from services.material_lookup import (
    MATERIAL_DEDUPE_KEY_SQL,
    MATERIAL_DEDUPE_UNIQUE_INDEX_DDL,
    MATERIAL_DEDUPE_CONFLICT_SQL,
    find_material_dedupe_conflicts,
    _material_dedupe_expr,
    _material_dedupe_key,
    find_material_by_name_spec_brand,
    material_selectable_filter,
)
from services.opening_stock_legacy import (
    _opening_stock_compat_doc,
    _parse_opening_stock_date,
)
from services.warehouse_scope import _warehouse_document_match_clause

from services.master_defaults import DEFAULT_WAREHOUSES

from services.warehouse_validation import (
    get_warehouse_query_options, resolve_active_inventory_warehouse, validate_inventory_warehouse,
    validate_sales_outbound_warehouse, validate_sales_warehouse,
)

# 卡片 9A（第 4 批）：仓库启用状态校验、默认仓库解析与单据写锁已迁入零 app 依赖底座
# app/services/stock_primitives.py；此处保留原位薄重导出别名以兼容历史调用方与测试。
from services.stock_primitives import (  # noqa: E402
    _acquire_order_write_lock,
    assert_warehouse_active,
    get_default_warehouse,
    is_warehouse_active,
    prefer_default_warehouse,
)


from services.material_payloads import (
    _serialize_adjustment_item_for_form, serialize_material_with_stock,
    serialize_material_without_stock,
)



from services.stock_primitives import resolve_active_sales_warehouse








from services.master_defaults import ensure_default_warehouses as _seed_warehouses


def ensure_default_warehouses():
    return _seed_warehouses(DEFAULT_WAREHOUSES)

# ensure_default_system_settings 已迁入 app/core/settings.py 并由上方重导出。
from document_evidence import DocumentEvidence
from ai.knowledge_store import (
    AI_KNOWLEDGE_VERSION_STATUSES,
    AI_KNOWLEDGE_VERSION_STATUS_LABELS,
    AI_KNOWLEDGE_VERSION_SOURCES,
)
from ai.knowledge_store import (
    _ai_kv_to_dataclass,
    _ai_kv_query_all_versions,
    _ai_kv_query_published,
    _ai_kv_query_published_by_key,
    _ai_kv_query_versions_by_key,
    _ai_kv_update_status,
    _ai_kv_next_version_number,
)

from ai.ops.agent_run_store import AI_AGENT_LOCK_STATUSES, AI_AGENT_HUMAN_CONFIRM_STATUSES
from ai.ops.retention_store import AI_CLEANUP_LOG_CATEGORIES
from ai.documents.recognition_jobs import AI_DOCUMENT_JOB_STATUSES, AI_DOCUMENT_JOB_STATUS_LABELS
from services.print_template_defaults import (
    DEFAULT_IN_ORDER_HTML_TEMPLATE,
    DEFAULT_OUT_ORDER_HTML_TEMPLATE,
)

from services.print_layout_defaults import DEFAULT_LABEL_CELLS, DEFAULT_LABEL_LAYOUT

from services.print_layout_defaults import _normalize_label_template_layout

from services.print_template_defaults import (
    _bind_builtin_excel, ensure_default_print_templates as _seed_print_templates,
)

_ensure_builtin_excel_template_file = _bind_builtin_excel(app)


def ensure_default_print_templates():
    return _seed_print_templates(
        DEFAULT_IN_ORDER_HTML_TEMPLATE, DEFAULT_OUT_ORDER_HTML_TEMPLATE,
        ensure_excel=_ensure_builtin_excel_template_file,
    )


def _ensure_default_print_templates_unconditional(db_path=None):
    return _sync_default_print_templates(
        db_path, logger=app.logger, resolve_path=_resolve_sqlite_db_path,
        inbound=DEFAULT_IN_ORDER_HTML_TEMPLATE, outbound=DEFAULT_OUT_ORDER_HTML_TEMPLATE,
        ensure_excel=_ensure_builtin_excel_template_file,
    )


from services.purchase_line_checks import (
    is_purchase_in_order, purchase_request_item_data_has_material,
    purchase_request_item_has_material, purchase_return_remaining_check,
    validate_purchase_in_order_source, validate_purchase_receive_quantity,
    validate_purchase_return_quantity,
)


from services.purchase_fulfillment import update_purchase_order_status



from services.purchase_fulfillment import should_block_purchase_over_receive

from services.purchase_fulfillment import _purchase_reservation_error



from services.purchase_monitor import (
    _purchase_in_transit_line_expr, build_purchase_order_execution,
    build_purchase_order_todo_summary, get_purchase_in_transit, has_inbound_reference,
    purchase_order_overdue_filter, purchase_order_status_label,
)

from services.document_line_values import (
    _clean_int, _material_from_payload, is_future_date, resolve_item_contract,
)



from services.purchase_execution import build_purchase_request_execution




# ==========================================================================
# P2-9 采购在途唯一口径（收口）
# --------------------------------------------------------------------------
# 在途定义：Σ 行级 max(quantity − coalesce(received_quantity, 0), 0)，
# 默认仅统计 PurchaseOrder.status in ('pending', 'partial')。
# 收口原因：历史上至少 6 处消费点各自内联"quantity - received_quantity"
# 聚合，且截断层次不一致——有的行级截断（供应商履约）、有的聚合后截断
# （补货候选/缺料分析：一行超收 -5 + 一行未收 +10 被错误算成 5）、
# 有的完全不截断（采购待办 remaining_qty：负数直接进汇总）。
# 要点：
# 1. 行级 max(0)——超收行不得以负数抵消其他行的在途；
# 2. case 表达式实现跨库 max——MySQL 无标量 MAX(a,b)（需 GREATEST），
#    SQLite 两者皆有，case 两端通用；
# 3. received_quantity 可能为 NULL（历史数据/直写 SQL），coalesce 防御；
# 4. 新消费点一律经由本组函数取数，禁止再内联在途聚合
#    （与 INVENTORY_TRUTH.md"口径唯一"哲学一致）。
# ==========================================================================



from services.purchase_execution import _purchase_pending_draft_receipts_subquery


from services.purchase_execution import _purchase_pending_receipt_line_expr




from services.purchase_monitor import get_purchase_in_transit_by_material




from services.admin_bootstrap import _bind_admin_recovery, _bind_bootstrap_admin

ensure_bootstrap_admin_user = _bind_bootstrap_admin(app)
ensure_admin_user_exists = _bind_admin_recovery(app, lambda key: _env_flag(key))


# no-test:reason=存量函数非新增；BUG-2026-08-24-003 与卡片 6 改动行为由专项测试覆盖
def initialize_database():
    """Create missing tables and ensure the bootstrap admin account exists."""
    # BUG-2026-08-24-003：PRAGMA 注册与 schema 迁移解耦，WMS_NO_DB_TOUCH=1 跳过
    # 迁移时也必须生效（此处保持幂等兜底，实际引擎绑定时已前移注册）。
    _register_sqlite_pragma_listener()

    if startup_db_upgrade_disabled():
        app.logger.warning('Startup database initialization skipped by environment.')
        return

    # 卡片 6：历史兼容迁移由显式启动初始化触发，避免纯 import app 写库。
    auto_migrate_database()
    db.create_all()
    ensure_bootstrap_admin_user()
    ensure_admin_user_exists()
    ensure_default_warehouses()
    ensure_default_system_settings()
    ensure_default_print_templates()
    # PRINT-TEMPLATE-F03：全新部署时模块级无条件同步早于 create_all 执行，
    # 彼时 excel_print_template 表还不存在会被跳过；此处表已建好，再跑一次
    # raw sqlite 幂等同步（函数自身容忍表/库缺失，重复执行无变化）。
    ensure_builtin_excel_doc_templates()
    ensure_material_category_tree_defaults()
    _wechat_share_default_config()
    # 各初始化步骤自行管理事务，只有末段物料修复的失败可以回滚后继续。
    _repair_material_defaults(app, db, Unit, MaterialCategory, Material)

# ==================== Login management ====================

from core.auth import load_user

login_manager.user_loader(load_user)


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


def add_login_log(status, username, user=None, fail_reason=None):
    return _add_login_log(status, username, user, fail_reason, session=db.session, request_ip=get_request_ip)


login_manager.unauthorized_handler(unauthorized)


# ==================== Permission ====================
api_required = make_api_required(lambda: get_bearer_user())
api_role_required = make_api_role_required(lambda: get_bearer_user())
web_or_api_required = make_web_or_api_required(lambda: get_bearer_user())
web_or_api_role_required = make_web_or_api_role_required(lambda: get_bearer_user())


from routes import native_api as _native_api
from services.native_request_idempotency import _bind_mobile_idempotency

mobile_api_idempotent = _bind_mobile_idempotency(
    lambda user, capability, *, drafts: _native_api._mobile_capability_allowed(user, capability, drafts=drafts),
)

# 认证装饰器和移动端幂等服务就绪后注册。
_native_bindings = mount_access(
    app,
    login_limit=lambda: LOGIN_IP_RATE_LIMIT_PER_MINUTE,
    login_log=lambda *a, **kw: add_login_log(*a, **kw),
    validate_password_strength=lambda *a, **kw: validate_password_strength(*a, **kw),
    ledger_row_limit=lambda: LEDGER_ROW_LIMIT,
    mobile_api_page_size_default=lambda: MOBILE_API_PAGE_SIZE_DEFAULT,
    mobile_api_page_size_max=lambda: MOBILE_API_PAGE_SIZE_MAX,
    stock_compare_epsilon=lambda: STOCK_COMPARE_EPSILON,
    ai_allowed_user_ids=lambda *a, **kw: _ai_allowed_user_ids(*a, **kw),
    models=_route_models,
    ai_execute_intent=lambda *a, **kw: _ai_execute_intent(*a, **kw),
    ai_feature_enabled=lambda *a, **kw: _ai_feature_enabled(*a, **kw),
    ai_global_enabled=lambda *a, **kw: _ai_global_enabled(*a, **kw),
    ai_handle_warehouse_assistant_request=lambda *a, **kw: _ai_handle_warehouse_assistant_request(*a, **kw),
    ai_high_risk_denied_response=lambda *a, **kw: _ai_high_risk_denied_response(*a, **kw),
    ai_llm_headers=lambda *a, **kw: _ai_llm_headers(*a, **kw),
    ai_llm_timeout_seconds=lambda *a, **kw: _ai_llm_timeout_seconds(*a, **kw),
    ai_material_alias_key=lambda *a, **kw: _ai_material_alias_key(*a, **kw),
    ai_material_match_one=lambda *a, **kw: _ai_material_match_one(*a, **kw),
    ai_permission_denied_text=lambda *a, **kw: _ai_permission_denied_text(*a, **kw),
    ai_rollout_mode=lambda *a, **kw: _ai_rollout_mode(*a, **kw),
    begin_report_read=lambda *a, **kw: _begin_report_read(*a, **kw),
    collect_ledger_rows=lambda *a, **kw: _collect_ledger_rows(*a, **kw),
    ledger_out_order_labels=lambda *a, **kw: _ledger_out_order_labels(*a, **kw),
    mobile_paginate=lambda *a, **kw: _mobile_paginate(*a, **kw),
    api_role_required=api_role_required,
    csrf=csrf,
    get_bearer_user=lambda *a, **kw: get_bearer_user(*a, **kw),
    inventory_alert_enabled=lambda *a, **kw: inventory_alert_enabled(*a, **kw),
    mobile_api_idempotent=mobile_api_idempotent,
    price_dimension_enabled=lambda *a, **kw: price_dimension_enabled(*a, **kw),
    purchase_in_order_requires_order=lambda *a, **kw: purchase_in_order_requires_order(*a, **kw),
    web_or_api_required=web_or_api_required,
    web_or_api_role_required=web_or_api_role_required,
)

# ==================== Operation ====================
# log_operation 已抽离至零 app 依赖底座 app/core/audit.py 并在上方重导出。


from services.mobile_payloads import (
    MOBILE_API_PAGE_SIZE_MAX,
    MOBILE_API_PAGE_SIZE_DEFAULT,
    _mobile_paginate,
    _in_order_detail_payload, _in_order_payload, _out_order_detail_payload, _out_order_payload,
    api_json_success, api_material_payload, build_material_locations_map, parse_api_lines,
)










MOBILE_SCAN_MODES = {
    'in': {'title': '手机入库', 'icon': 'bi-box-arrow-in-down'},
    'out': {'title': '手机出库', 'icon': 'bi-box-arrow-up'},
    'query': {'title': '手机查询', 'icon': 'bi-search'},
    'check': {'title': '手机盘点', 'icon': 'bi-clipboard-check'},
    'confirm': {'title': '待确认', 'icon': 'bi-inbox'},
}

ANDROID_APK_PATHS = (
    # Packaged APK shipped beside the repository entrypoints.
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app-release.apk'),
    # Backward-compatible Android project build output.
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        'android-native-wms', 'app', 'build', 'outputs', 'apk', 'release', 'app-release.apk'
    ),
)

# ==================== 移动端仓库管理 API ====================

# ---------- Dashboard ----------


# ---------- Stock Query ----------


# ---------- Stock Alert List ----------


# ---------- Inbound Order List ----------


# ---------- Inbound Order Detail ----------


# ---------- Outbound Order List ----------


# ---------- Outbound Order Detail ----------


# ---------- Profile ----------


from services.stock_predicates import (
    _alert_filter_warehouse, _INBOUND_TXN_TYPES, _material_alert_enabled_filter,
    _material_low_stock_filter, _OPENING_TXN_TYPES, _outbound_txn_condition, _OUTBOUND_TXN_TYPES,
)

# AI-CI-GREEN-005-F04：预警判定统一为「两级」——
#   low    = stock <= min_stock              （已破红线：低于最低库存）
#   danger = stock <= safety_stock           （已到预警线：低于安全库存）
#   safety_stock = max(reorder_point, min_stock)
# 两者合起来就是 stock <= max(min_stock, reorder_point)，即「需要预警」。
#
# 改之前本函数只判 `stock <= min_stock`（即只有 low 档），而 /alert 页面用的
# _material_alert_status_values() 是两级。同一套数据因此出现两套答案：
# 首页/列表/手机端看到 N 条，/alert 页看到 N+danger 条。现在两者对齐。
from services.stock_predicates import _bind_normal_stock_filter

_material_normal_stock_filter = _bind_normal_stock_filter(lambda: inventory_alert_enabled())


from services.stock_primitives import _material_alert_status_values


# ==================== Dashboard ====================

from services.web_document_idempotency import (
    web_document_command_idempotent,
    stage_document_response,
)

from core.auth import _bind_password_strength

validate_password_strength = _bind_password_strength(app)




# ==================== User management ====================





from services.account_queries import (
    _audit_date_arg, _audit_datetime_bounds, _audit_iter_pages, _audit_risk_condition,
    _has_other_active_admin, _normalize_user_status, _user_status_label, DISABLED_USER_STATUSES,
    USER_STATUS_LABELS,
)











# BUG-F02-06 修复：普通用户/管理员自助资料编辑入口
# - 任何登录用户都可以编辑自己的 email/phone/bio（不动用户名/角色/状态/密码）
# - 写入 log_operation 审计（before/after）
# - 与 /user/<id>/edit 的 admin 写权限分离，避免越权







# 业务初始化由 services.business_initialization 管理，调用方持有整体事务。

INIT_CONFIRM_PHRASE = '初始化业务数据'
# 列级清单：(label, model_cls, optional_filter) — 可选 filter 用于主数据开关
from services.initialization_tables import (
    INIT_BUSINESS_TABLES, INIT_BUSINESS_ITEM_TABLES, INIT_INVENTORY_TABLES,
    INIT_LOG_TABLES, INIT_AI_TABLES, INIT_MASTER_TABLES,
)

from services.business_initialization import (
    _init_business_data_preview_stats, _revert_completed_to_pending, _bind_initialization_cleanup,
    _bulk_delete_model_required,
    _init_business_data_keep_users_and_settings as _clear_business_data,
)

_zero_all_material_stock, _bulk_delete_model = _bind_initialization_cleanup(app)


def _init_business_data_keep_users_and_settings(include_master_data=False):
    return _clear_business_data(
        include_master_data, revert=_revert_completed_to_pending,
        zero_stock=_zero_all_material_stock, delete_required=_bulk_delete_model_required,
    )



from services.opening_lines import (
    _apply_opening_stock_balance, _opening_stock_negative_hint, _opening_stock_normalize_items,
    _opening_stock_payload_from_request, _opening_stock_preserve_validated_line,
    _opening_stock_progress_cells, _opening_stock_progress_matrix,
    _opening_stock_progress_unbuilt_clause, _opening_stock_reverse_all_lines,
    _opening_stock_saved_number, _reverse_opening_stock_line,
)






















from services.material_image_candidates import (
    _material_image_search_terms,
    _extract_bing_image_candidates,
    _extract_baidu_image_candidates,
)


from services.material_image_download import _bind_image_download, _search_material_images_online

from services.material_image_host import _is_private_or_loopback_host

_save_material_image_from_url = _bind_image_download(
    app, _is_private_or_loopback_host=lambda host: _is_private_or_loopback_host(host),
)

from services.material_copy import (
    _material_similarity_key, find_similar_materials, generate_material_copy_code,
    generate_material_copy_name, material_name_spec_exists,
)



from services.import_rows import (
    _build_col_map, _find_or_create_customer, _find_or_create_material, _find_or_create_supplier,
    _find_or_create_unit, _get_excel_cell, _get_excel_number, _import_result, _parse_excel_date,
    _parse_form_date, _read_import_sheet, _workbook_response, reuse_material_by_name_spec,
)


# ---------------------------------------------------------------- 物料合并
# 一个物料只允许存在一个物料编号。重复的两个编码必须**合并成一个**，而不是
# 「停用其中一个」—— 停用后档案与编号仍在库里，仍是一物两码（2026-09-25 业务口径）。
#
# 卡片 9A（第 4 批）：物料合并引用表清单、合并对校验与影响面预览已收口至
# 零 app 依赖模块 app/services/material_merge_preview.py；此处保留原位薄重导出别名。
from services.material_merge_preview import (  # noqa: E402
    MATERIAL_MERGE_QUANTITY_TABLES,
    MATERIAL_MERGE_REF_TABLES,
    _material_merge_check_pair,
    _check_shared_inventory_documents,
    _merged_opening_values,
    material_merge_preview,
)

from services.material_merge import merge_material_duplicates









from services.master_references import (
    _nonempty_reference_values, _format_delete_blockers, _warehouse_delete_blockers,
    _department_delete_blockers,
)

from services.contract_references import (
    _contract_delete_blockers, _CONTRACT_DOCUMENT_REFERENCES, sync_contract_project_name,
)




# ==================== Category management ====================

from services.master_filters import (
    build_category_tree_rows, build_category_parent_options, _status_from_master_keyword,
    _get_master_list_filters, _apply_simple_search, _apply_master_order,
    _apply_master_advanced_filters, _warehouse_query_from_args, _department_query_from_args,
)

from services.master_defaults import _bind_category_defaults

ensure_material_category_tree_defaults = _bind_category_defaults(lambda: startup_db_upgrade_disabled())

# ==================== Unit ====================





from ai.ops.rollout_runtime import _ai_record_rollout_denied_audit
from ai.capabilities import _ai_record_capability_audit, _bind_access, _bind_draft_access

_ai_capability_allowed_by_rollout, _ai_capability_allowed = _bind_access(
    _ai_global_enabled=lambda: _ai_global_enabled(),
    _ai_feature_enabled=lambda *a, **kw: _ai_feature_enabled(*a, **kw),
    _ai_rollout_mode=lambda: _ai_rollout_mode(),
    _ai_allowed_user_ids=lambda: _ai_allowed_user_ids(),
    _ai_record_rollout_denied_audit=lambda *a, **kw: _ai_record_rollout_denied_audit(*a, **kw),
    _ai_record_capability_audit=lambda *a, **kw: _ai_record_capability_audit(*a, **kw),
)
_ai_draft_execution_allowed, _ai_document_confirm_allowed = _bind_draft_access(
    lambda capability: _ai_capability_allowed(capability),
)

_ai_idempotency = configure_ai_idempotency_service(
    db=db,
    run_model=AIRun,
    request_model=AIRequestIdempotency,
    model_name_getter=lambda: _ai_llm_model(),
    tool_call_model=AIToolCall,
    global_enabled=lambda: _ai_global_enabled(),
    capability_allowed=lambda capability, **kwargs: _ai_capability_allowed(capability, **kwargs),
)
_ai_idempotent_request = _ai_idempotency.idempotent_request
_ai_idempotency_error = _ai_idempotency.error
_ai_idempotency_replay = _ai_idempotency.replay
_ai_finish_run = _ai_idempotency.finish_run
_ai_finish_idempotent_request = _ai_idempotency.finish_request

# AI-R01: 统一草稿幂等与审计闭环服务
configure_ai_draft_idempotency_service(
    db=db,
    draft_model=AIDraftIdempotency,
    run_model=AIRun,
    tool_call_model=AIToolCall,
)

_ai_draft_idempotency = get_ai_draft_idempotency_service

from ai.documents.draft_keys import _ai_draft_business_key_from_items, _ai_draft_identity_extra
_ai_fail_idempotent_request = _ai_idempotency.fail_request

# 助手、视觉识别和物料候选工具仍通过原有名称调用。
from ai.material_lookup import _ai_material_query, _ai_query_materials_by_intent

from ai.order_lookup import _ai_order_payload, _ai_find_orders, _ai_pending_documents

# ==================== AI 数据分析能力 ====================

from ai.analysis.inventory_answers import (
    _ai_analysis_category_summary, _ai_analysis_consumption_trend, _ai_analysis_inventory_turnover,
    _ai_analysis_low_stock_report, _ai_analysis_stock_value, _ai_analysis_supplier,
    _analysis_warehouse,
)

# AI_TASK: AI-C01
# 关价输出子修复 AI-C01-FIX-PRICE-20261216-001，验收见开发台账。
from ai.analysis.report_replies import _bind_reports

(
    _ai_report_prices_visible, _ai_inventory_health_report, _ai_analyze_out_order_anomalies,
    _ai_stage4_slow_moving_report, _ai_stage4_deep_analysis_response,
) = _bind_reports(
    price_dimension_enabled=lambda: price_dimension_enabled(),
    _ai_capability_allowed=lambda capability: _ai_capability_allowed(capability),
)


from ai.analysis.stock_reports import (
    _ai_report_mom_insights, _ai_report_page, _ai_stage4_shortage_report,
    _ai_stage4_supplier_performance_report, _resolve_optional_ai_warehouse,
)

from ai.analysis.inventory_health import (
    _ai_analyze_out_order_anomalies as _service_analyze_out_order_anomalies,
    _ai_inventory_health_report as _service_inventory_health_report,
)


from ai.analysis.stock_reports import (
    _ai_stage4_out_qty_by_material,
    _ai_stage4_days_of_supply_report,
    _ai_stage4_stocktake_variance_report,
)


from ai.analysis.task_list import _ai_pending_document_cards, _ai_pending_document_count, _ai_today_summary

from ai.daily_movements import (
    _ai_today_received_materials,
    _ai_today_issued_materials,
    _ai_supplier_deliveries,
    _ai_stock_transactions,
)

from ai.material_terms import (
    _ai_guess_keyword,
    _ai_extract_material_candidates,
    _ai_spec_matches,
)


from ai.material_lookup import _ai_find_materials_from_message, _ai_intent_material_params

from ai.documents.purchase_context import (
    _ai_context_value,
    _ai_material_from_context,
    _ai_is_purchase_order_receive_request,
    _ai_purchase_order_from_context_or_message,
)

from services.purchase_fulfillment import _locked_purchase_push_items


from services.purchase_receipt_draft import _create_in_order_from_purchase_order_core

from ai.documents.message_extraction import _ai_parse_material_lines

from ai.documents.warehouse_match import _ai_match_warehouse, _ai_extract_transfer_locations


from ai.documents.warehouse_match import _ai_default_warehouse, _ai_resolve_draft_warehouse, _ai_warehouse_error


from ai.contracts import _ai_extract_external_message_id, _ai_normalize_source_text


from ai.documents.draft_commit import _ai_commit_draft_with_idempotency


# AI-R01-FIX-20261220-001 任务回写和原单查找使用同一套模型、业务单号和详情入口。
from ai.documents.draft_references import (
    _AI_DRAFT_MODELS, _ai_dc_query_existing_drafts, _ai_document_job_url, _ai_draft_url_if_exists,
    _ai_find_completed_draft_by_external_message_id, _ai_find_same_content_draft,
    _ai_generated_document_ref,
)

from ai.documents.receipt_issue_drafts import _bind_receipt_issue_drafts

_ai_create_out_order_draft, _ai_create_in_order_draft = _bind_receipt_issue_drafts(
    _ai_draft_execution_allowed=_ai_draft_execution_allowed,
)


from ai.documents.stock_drafts import _bind_stock_drafts

_ai_create_transfer_draft, _ai_create_check_draft, _ai_create_adjustment_draft = _bind_stock_drafts(
    _ai_draft_execution_allowed=_ai_draft_execution_allowed,
)


from ai.documents.draft_review import _adjustment_kind



from ai.contracts import AI_ASSISTANT_INTENTS, _ai_normalize_intent


from ai.reply_cards import (
    _ai_json_response,
    _ai_data_source_footer,
    _ai_append_data_source,
    _ai_card,
    _ai_material_payload,
    _ai_permission_denied_text,
    _ai_permission_denied_response,
    _ai_manual_confirmation_required_text,
    _ai_high_risk_denied_response,
)

from ai.analysis.usage_help import _ai_knowledge_response

from ai.model_status import _bind_model_status

_ai_model_status_text, _ai_vision_status_response = _bind_model_status(
    _ai_llm_configured=lambda: _ai_llm_configured(),
    _ai_llm_model=lambda: _ai_llm_model(),
    _ai_llm_api_key=lambda: _ai_llm_api_key(),
    _ai_llm_enabled=lambda: _ai_llm_enabled(),
    _ai_llm_endpoint=lambda: _ai_llm_endpoint(),
    _ai_llm_timeout_seconds=lambda: _ai_llm_timeout_seconds(),
    _ai_llm_vision_enabled=lambda: _ai_llm_vision_enabled(),
)

from ai.api_catalog import (
    AI_SYSTEM_API_GROUP_ORDER, _ai_system_api_catalog, _ai_system_api_catalog_response,
)

from ai.api_catalog import _ai_is_api_route, _ai_api_route_group

from ai.local_replies import _ai_clock_response, _ai_identity_response


from ai.history import _ai_question_history


from ai.question import _bind_question

_ai_basic_conversation_response, _ai_understand_question = _bind_question(
    _ai_call_llm_intent=lambda message: _ai_call_llm_intent(message),
    _ai_llm_configured=lambda: _ai_llm_configured(),
    _ai_model_status_text=_ai_model_status_text,
)

from ai.analysis.usage_help import (
    _ai_material_not_found_response, _ai_stock_shortage_help_response, _ai_usage_help_response,
)

from ai.documents.assistant_inputs import _bind_document_inputs

(
    _ai_purchase_order_receive_response, _ai_excel_table_document_response,
    _ai_try_text_document_response, _ai_try_llm_document_response, _ai_alias_management_response,
) = _bind_document_inputs(
    _ai_capability_allowed=lambda capability: _ai_capability_allowed(capability),
    _ai_create_draft_from_extracted=lambda *a, **kw: _ai_create_draft_from_extracted(*a, **kw),
    _ai_call_llm_document_extract=lambda message: _ai_call_llm_document_extract(message),
)

from ai.local_skills import _bind_local_skills

_ai_skill_catalog_response, _ai_try_local_skills = _bind_local_skills(lambda: AI_LOCAL_SKILLS)



def _ai_rule_based_response(message):
    # 旧的收发明细内部调用保持兼容。对话入口不再调用规则问答或自动建单。
    from ai.read_queries import _period_query
    return _period_query(message)


from ai.ops.rollout_runtime import _ai_feature_enabled

from ai.ops.rollout_runtime import _ai_global_enabled

from ai.ops.rollout_runtime import (
    _ai_allowed_user_ids, _ai_degrade_local_only, _ai_force_fallback, _ai_rollout_mode,
)


from ai.model_requests import _ai_override_value, _ai_business_context_text, _ai_chat_effort
from ai.model_settings import ModelGateway, ModelSettings, _bind_model_access
from core.setting_secrets import _bind_setting_secrets


from core.setting_secrets import SecretEncryptionError


_secret_encrypt, _secret_decrypt = _bind_setting_secrets(app, SecretEncryptionError)
_model_settings = ModelSettings(
    config=app.config, logger=app.logger,
    setting=lambda *a, **kw: get_system_setting(*a, **kw),
    boolean=lambda *a, **kw: get_system_setting_bool(*a, **kw),
    integer=lambda *a, **kw: get_system_setting_int(*a, **kw),
    number=lambda *a, **kw: get_system_setting_float(*a, **kw),
    decrypt=_secret_decrypt,
)
_ai_llm_enabled = _model_settings._ai_llm_enabled
_ai_llm_api_key = _model_settings._ai_llm_api_key
_ai_llm_model_for_purpose = _model_settings._ai_llm_model_for_purpose
_ai_llm_vision_enabled = _model_settings._ai_llm_vision_enabled
_ai_llm_model = _model_settings._ai_llm_model
_ai_llm_timeout_seconds = _model_settings._ai_llm_timeout_seconds
_ai_llm_max_tokens = _model_settings._ai_llm_max_tokens
_ai_llm_endpoint = _model_settings._ai_llm_endpoint
_ai_llm_configured, _ai_llm_headers = _bind_model_access(
    _ai_llm_enabled=lambda overrides=None: _ai_llm_enabled(overrides),
    _ai_llm_api_key=lambda overrides=None: _ai_llm_api_key(overrides),
)
_model_gateway = ModelGateway(
    configured=lambda *args, **kwargs: _ai_llm_configured(*args, **kwargs),
    endpoint=lambda *args, **kwargs: _ai_llm_endpoint(*args, **kwargs),
    headers=lambda *args, **kwargs: _ai_llm_headers(*args, **kwargs),
    model=lambda *args, **kwargs: _ai_llm_model(*args, **kwargs),
    max_tokens=lambda *args, **kwargs: _ai_llm_max_tokens(*args, **kwargs),
    timeout=lambda *args, **kwargs: _ai_llm_timeout_seconds(*args, **kwargs),
    vision_enabled=lambda *args, **kwargs: _ai_llm_vision_enabled(*args, **kwargs),
    post=lambda *a, **kw: safe_ai_post(*a, **kw),
)

from ai.documents.vision_parsing import (
    _is_valid_document_extract,
    _ai_extract_json_object,
    _ai_material_alias_key,
    _ai_vision_extracted_fallback_reply,
    _ai_vision_parse_extracted,
)

# PC、原生端及旧调用方直接复用相同的附件解析器。
from ai.documents.attachments import (
    _ai_normalize_file_attachments, _ai_normalize_image_attachments,
    _ai_parse_excel_bytes, _ai_parse_pdf_bytes, _ai_prepare_vision_image,
)


from ai.model_usage import _ai_note_usage, _ai_llm_url_is_plaintext_remote


from ai.text_models import _AI_OUTPUT_LIMIT_NOTE, _bind_text_models
from ai.vision_models import _bind_vision_models
from assembly.assistant import bind_speech

_ai_call_llm_intent, _ai_call_llm_chat = _bind_text_models(
    _model_gateway, logger=app.logger,
    _ai_capability_allowed=lambda *a, **kw: _ai_capability_allowed(*a, **kw),
    record_chat_run=_ai_idempotency.record_chat_run,
)
_ai_call_llm_vision, _ai_test_llm_vision = _bind_vision_models(_model_gateway, logger=app.logger)
_asr_tokenhub_endpoint, _asr_call_tokenhub = bind_speech(
    app,
    gateway=_model_gateway,
    get_setting=lambda *a, **kw: get_system_setting(*a, **kw),
    current_endpoint=lambda: _asr_tokenhub_endpoint(),
)

from ai.documents.assistant_images import _ai_vision_try_create_draft

from ai.documents.constants import AI_DOC_TYPE_LABELS

from ai.documents.review_evidence import _ai_confirmation_actions
from ai.documents.matching import (
    _ai_confirmation_material_candidates,
    _ai_confirmation_key_items,
    _ai_learn_material_alias,
    _ai_material_match_one,
    _ai_match_extracted_items,
    _ai_match_cards,
    _ai_draft_message_from_matches,
)

from ai.documents.message_extraction import (
    _ai_extract_document_from_text,
    _ai_try_wechat_document_from_vision_json,
)


from ai.documents.ocr_fields import (
    _ai_collect_vision_ocr_text,
    _ai_extract_customer_from_text,
    _ai_item_value,
    _ai_normalize_document_extraction,
    _ai_ocr_confidence,
    _ai_ocr_number,
)


from ai.documents.pasted_table import (
    _ai_extract_document_table_from_text,
    _ai_is_excel_table_document_question,
)


from ai.documents.model_extraction import _bind_document_models

_ai_call_llm_document_extract, _ai_call_llm_document_vision_extract = _bind_document_models(
    _model_gateway, logger=app.logger,
)


from ai.message_routing import (
    _ai_should_try_llm_document,
    _ai_should_try_general_chat,
    _ai_strip_general_chat_marker,
)


from ai.documents.review_evidence import (
    _ai_document_summary_text,
    _ai_document_generated_type,
    _ai_low_confidence_field_names,
    _ai_vision_low_confidence_items,
)

from ai.documents.recognition_jobs import _bind_recognition_jobs

_ai_record_document_job, _ai_record_document_attempt = _bind_recognition_jobs(
    _ai_llm_configured=lambda *args, **kwargs: _ai_llm_configured(*args, **kwargs),
    _ai_llm_model=lambda *args, **kwargs: _ai_llm_model(*args, **kwargs),
)


from ai.documents.field_confirmations import _ai_update_document_job

from ai.documents.confirmation_session import (
    _ai_confirmation_action, _ai_mark_document_job_draft_created, _ai_store_document_confirmation,
)

from ai.documents.confirmation_payloads import (
    AI_MATCH_TYPE_LABELS,
    _ai_context_purchase_order_id,
    _ai_confirmation_payload,
    _ai_document_job_confirmation_payload,
)


from ai.documents.material_suggestions import _ai_prepare_new_material_suggestions


from ai.documents.field_confirmations import (
    _ai_check_draft_creation_gate, _ai_save_field_confirmations_from_form,
)

# AI_TASK: AI-R08-F02 确认台人工确认后生成入库/出库等单据草稿；
# inbound_business_type 承载确认台入库类型选择（其他入库/采购入库等）
from ai.documents.matching import _confirmed_material_rows


from ai.documents.confirmed_draft import _bind_confirmed_draft

_ai_create_confirmed_document_draft = _bind_confirmed_draft(
    _ai_create_out_order_draft=_ai_create_out_order_draft,
    _ai_create_in_order_draft=_ai_create_in_order_draft,
    _ai_create_transfer_draft=_ai_create_transfer_draft,
    _ai_create_check_draft=_ai_create_check_draft,
    _ai_create_adjustment_draft=_ai_create_adjustment_draft,
)

from ai.documents.delivery_queries import (
    _ai_purchase_match_qty_map,
    _ai_find_purchase_order_candidates_for_matches,
    _ai_query_open_purchase_orders_for_delivery,
    _ai_query_purchase_order_by_no,
)

from ai.documents.governance_queries import (
    _ai_mg_query_materials_by_codes,
    _ai_mg_query_materials_by_name,
    _ai_mg_query_aliases,
)

from ai.documents.feedback_store import _ai_ff_save_feedback_record, _ai_ff_query_feedback_records

from ai.warehouse_workbench_queries import (
    _ai_ww_query_today_inbound_pending,
    _ai_ww_query_today_outbound_pending,
    _ai_ww_query_inventory_check_pending,
    _ai_ww_query_abnormal_stock,
    _ai_ww_query_documents_pending_confirmation,
    _ai_ww_query_failed_tasks,
    _ai_ww_query_unfinished_drafts,
)

from ai.purchase_workbench_queries import (
    _ai_pf_query_multi_order_candidates,
    _ai_pf_arrival_queue,
    _ai_pf_query_pending_arrival,
    _ai_pf_query_delayed_arrival,
    _purchase_item_short_delivery_basis,
    _purchase_item_effective_received_map,
    _ai_pf_query_short_delivery,
    _ai_pf_query_over_receive,
    _ai_pf_query_unlinked_notices,
    _ai_pf_query_supplier_followup_list,
)


from ai.sales_workbench_queries import (
    _ai_sf_query_pending_shipment,
    _ai_sf_query_overdue_shipment,
    _ai_sf_query_partial_stalled,
    _ai_sf_query_short_stock,
    _ai_sf_query_customer_urgency,
    _ai_sf_query_merge_candidates,
    _ai_sf_query_customer_followup_list,
)


# ===== AI-R13 Agent 预算、取消、熔断和并发控制 ORM adapter =====

from ai.ops.agent_run_store import (
    _ai_bc_acquire_lock,
    _ai_bc_release_lock,
    _ai_bc_query_lock,
    _ai_bc_save_retry_record,
    _ai_bc_query_retry_records,
    _ai_bc_save_human_confirmation,
    _ai_bc_update_human_confirmation,
    _ai_bc_query_human_confirmation,
)

# ===== AI-R14 AI 数据保留、脱敏和清理任务 ORM adapter =====

from ai.ops.retention_store import (
    _ai_dr_query_expired,
    _ai_dr_resolve_system_executor_id,
    _ai_dr_save_log,
    _ai_dr_query_logs,
)

from ai.ops.retention_store import _ai_dr_delete_records

from ai.ops.quality_queries import (
    _parse_iso_cutoff,
    _ai_bq_query_samples,
    _ai_f02_query_daily_quality,
)

from ai.ops.acceptance_queries import (
    _ai_r17_acceptance_counts,
    _ai_f02_query_daily_counts,
    _ai_f02_query_rollout_info,
    _ai_f02_query_sample_lists,
    _ai_f02_query_rollback_events,
)

from ai.ops.acceptance_queries import _ai_f02_check_draft_adoption

from ai.documents.purchase_match_drafts import _ai_try_create_in_order_from_purchase_order_matches, _ai_try_create_in_order_from_context_purchase_order


from ai.documents.constants import _document_draft_capability
from ai.documents.review_evidence import _recognition_review_response


from ai.documents.extracted_draft import _bind_extracted_draft

_ai_create_draft_from_extracted = _bind_extracted_draft(
    _ai_capability_allowed=lambda *args, **kwargs: _ai_capability_allowed(*args, **kwargs),
    _ai_record_document_job=_ai_record_document_job,
    _ai_confirmation_action=_ai_confirmation_action,
)


from ai.documents.draft_review import (
    _ai_context_order_from_url,
    _ai_check_draft,
    _ai_draft_check_response,
    _ai_handle_draft_check_request,
)


from ai.analysis.discrepancy_answers import (
    _ai_exception_explain_response,
    _ai_inventory_discrepancy_response,
)

from ai.material_lookup import _materials_sharing_name

# 沿用旧提示词入口，模型与权限仍由请求侧选择。
from ai.inventory_replies import _build_stock_query_llm_prompt, movement_reply, stock_reply


from ai.inventory_answers import InventoryAnswers

_inventory_answers = InventoryAnswers(
    parse_intent=lambda message: _ai_llm_parse_stock_intent(message),
    complete=lambda prompt: _voice_llm_chat(prompt, force_model=_ai_llm_model(purpose='text')),
    find_materials=lambda message, limit: _ai_find_materials_from_message(message, limit=limit),
    default_warehouse=lambda: get_default_warehouse(),
    quantities=lambda warehouse: get_warehouse_stock_quantities(warehouse),
    build_prompt=lambda *args, **kwargs: _build_stock_query_llm_prompt(*args, **kwargs),
)
_ai_flow_query_response = _inventory_answers._ai_flow_query_response


from ai.stock_intent import _bind_stock_intent

_ai_llm_parse_stock_intent = _bind_stock_intent(
    _voice_llm_chat=lambda *a, **kw: _voice_llm_chat(*a, **kw),
    _ai_llm_model=_model_gateway.model, logger=app.logger,
)




_ai_stock_query_response = _inventory_answers._ai_stock_query_response


from ai.analysis.task_list import _ai_exception_workbench_response


from ai.analysis.workbench_answers import _ai_agent_patrol_response


from ai.purchase_workbench_queries import (
    _ai_purchase_price_risk_cards, _ai_top_supplier_by_recent_purchase,
)

from ai.analysis.replenishment import (
    _ai_pending_request_qty_by_material, _ai_purchase_replenishment_candidates,
    _ai_purchase_replenishment_cards, _ai_replenishment_open_qty,
)

from ai.documents.purchase_prompts import _ai_create_purchase_request_draft_response

from ai.analysis.consumption import (
    _ai_warehouse_txn_filter,
    _ai_net_consumption_by_material,
    _ai_recent_inbound_material_ids,
    _ai_sales_committed_qty_by_material,
)


from ai.analysis.consumption import _ai_replenishment_out_qty_by_material

def _ai_replenishment_report(days=30, coverage_days=30, limit=100, only_action=False, warehouse=None):
    """兼容适配层：老页面 /ai/replenishment 与 insights 卡片共用。

    AI-DEDUP-REPLENISH-001：补货报告的唯一实现在
    _ai_smart_replenishment_report（ai.analysis.replenishment，超集：多趋势/优先级/系统建议），
    此处只做委托转发，禁止再复制业务逻辑。
    """
    return _ai_smart_replenishment_report(
        days=days,
        coverage_days=coverage_days,
        limit=limit,
        only_action=only_action,
        warehouse=warehouse,
    )


_ai_smart_replenishment_out_qty_by_material = _ai_net_consumption_by_material

from ai.analysis.replenishment_answers import AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD


from ai.analysis.replenishment_answers import _ai_smart_replenishment_report

from assembly.assistant import bind_replenishment
bind_replenishment(
    app,
    create_draft=_ai_create_draft_from_extracted,
    replenishment_threshold=lambda: AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD,
    replenishment_prices=lambda: price_dimension_enabled(),
    replenishment_out=lambda days: _ai_replenishment_out_qty_by_material(days),
)


from ai.analysis.replenishment_answers import _ai_replenishment_planning_response

from ai.analysis.supplier_followup import (
    _ai_supplier_from_message,
    _ai_purchase_followup_orders,
    _ai_supplier_followup_response,
)

from ai.analysis.supplier_followup import _ai_supplier_profile_response

from ai.analysis.master_data_answers import (
    _ai_duplicate_group_count,
    _ai_master_data_health_response,
    _ai_material_master_issues,
    _ai_master_data_fix_list_response,
    _ai_master_data_import_response,
)

from ai.ops.health_answers import _ai_system_health_response

from ai.ops.health_answers import _ai_system_fix_list_response

from ai.analysis.admin_answers import (
    _ai_role_label,
    _ai_user_permission_response,
    _ai_operation_audit_response,
)

from ai.analysis.suggestions import _ai_product_suggestion_response
from assembly.assistant import bind_status

bind_status(
    app,
    models=_route_models,
    local_only=lambda: _ai_degrade_local_only(),
    backups=lambda: _ai_registered_backup_files(),
    skills=lambda: AI_LOCAL_SKILLS,
)

from ai.analysis.suggestions import _ai_benchmark_roadmap_response

from ai.task_labels import _ai_task_priority_label

from ai.analysis.task_list import _build_task_list


from ai.analysis.suggestions import _ai_task_list_response

from ai.navigation import _ai_safe_url_for, _ai_page_navigation_catalog, _ai_page_navigation_response



from ai.analysis.workbench_answers import _ai_purchase_workbench_response

from ai.analysis.workbench_answers import _ai_sales_workbench_response

from ai.documents.purchase_prompts import _ai_delivery_note_inbound_response

from ai.local_skills import _build_local_skills

AI_LOCAL_SKILLS = _build_local_skills(
    skill_catalog_response=_ai_skill_catalog_response,
    stage4_deep_analysis_response=_ai_stage4_deep_analysis_response,
    vision_status_response=_ai_vision_status_response,
    purchase_order_receive_response=_ai_purchase_order_receive_response,
    basic_conversation_response=_ai_basic_conversation_response,
    excel_table_document_response=_ai_excel_table_document_response,
)

from ai.tools.query_dispatch import QueryRouter

_query_router = QueryRouter(
    allowed=lambda capability: _ai_capability_allowed(capability),
    is_flow=lambda message: _ai_is_flow_query_question(message),
    is_stock=lambda message: _ai_is_stock_query_question(message),
    flow=lambda message, context: _ai_flow_query_response(message, context),
    stock=lambda message, context: _ai_stock_query_response(message, context),
    analysis=lambda message, context: _ai_stage4_deep_analysis_response(message, context),
    complete=lambda prompt: _voice_llm_chat(prompt, force_model=_ai_llm_model(purpose='text')),
    logger=app.logger,
)
_ai_fast_route_response = _query_router._ai_fast_route_response


_ai_tool_call_dispatch_response = _query_router._ai_tool_call_dispatch_response


from ai.insights import _ai_warehouse_insights_response
from assembly.assistant import bind_insights

bind_insights(
    app,
    fast_route=lambda message, context: _ai_fast_route_response(message, context),
    tool_call=lambda message, context: _ai_tool_call_dispatch_response(message, context),
    router=_query_router,
)

from ai.insights import _ai_purchase_insights_response

from ai.insights import _ai_sales_insights_response

from ai.analysis.master_data_answers import _ai_master_data_insights_response

from ai.insights import _ai_admin_insights_response

from ai.orchestrator import _build_tool_dispatchers

AI_TOOL_DISPATCHERS = _build_tool_dispatchers(
    stock_query_response=_ai_stock_query_response,
    flow_query_response=_ai_flow_query_response,
)

from ai.orchestrator import _bind_registered_tools

_ai_dispatch_registered_tool = _bind_registered_tools(AI_TOOL_DISPATCHERS, app.logger)

from ai.ops.monitor import _ai_percentile

from ai.ops.dashboard_queries import _ai_ops_metrics

from ai.ops.launch_acceptance import _ai_prelaunch_add_check

from ai.ops.dashboard_queries import _bind_backup_listing

_ai_registered_backup_files = _bind_backup_listing(app.extensions['wms_maintenance_paths'])


from ai.ops.acceptance_queries import _launch_check_results


from ai.ops.dashboard_queries import _ai_prelaunch_checks

from ai.task_labels import _ai_agent_label_zh, _ai_agent_text_zh, _ai_doc_label_zh
# 保留反馈页校验使用的入口名称，与过滤器共用同一份标签。
from services.ai_feedback_labels import AI_FEEDBACK_ERROR_TYPE_LABELS, AI_FEEDBACK_RATING_LABELS

app.jinja_env.filters['ai_agent_text'] = _ai_agent_text_zh
app.jinja_env.filters['ai_agent_label'] = _ai_agent_label_zh
app.jinja_env.filters['ai_doc_label'] = _ai_doc_label_zh


from ai.ops.agent_tasks import (
    _ai_add_agent_step, _ai_agent_task_query, _ai_create_agent_task, _ai_fail_agent_task,
    _ai_finish_agent_task,
)

from ai.agents.followup_tasks import (
    _ai_run_warehouse_patrol_agent, _ai_run_purchase_followup_agent, _ai_run_sales_followup_agent,
)

# AI-FEEDBACK-LOOP-001：/ai/feedback_review（AI 反馈待修清单）已迁至
# routes/ai_feedback.py（A10：新路由不再进 app.py），注册见上方 ai_feedback_bp。


from ai.model_errors import public_failure as _ai_llm_error_message


from ai.documents.draft_review import _draft_intent_response


from ai.intent_dispatch import _bind_intent_dispatch

_ai_execute_intent = _bind_intent_dispatch(
    _ai_capability_allowed=lambda capability: _ai_capability_allowed(capability),
    _ai_intent_material_params=lambda *a: _ai_intent_material_params(*a),
    _ai_supplier_deliveries=lambda *a: _ai_supplier_deliveries(*a),
    _ai_analysis_stock_value=lambda **kw: _ai_analysis_stock_value(**kw),
    _ai_model_status_text=_ai_model_status_text,
    inventory_alert_enabled=lambda: inventory_alert_enabled(),
    _ai_create_in_order_draft=lambda message: _ai_create_in_order_draft(message),
    _ai_create_out_order_draft=lambda message: _ai_create_out_order_draft(message),
    _ai_create_check_draft=lambda message: _ai_create_check_draft(message),
    _ai_create_adjustment_draft=lambda message: _ai_create_adjustment_draft(message),
    _ai_create_transfer_draft=lambda message: _ai_create_transfer_draft(message),
    _ai_agent_patrol_response=_ai_agent_patrol_response,
    _ai_delivery_note_inbound_response=_ai_delivery_note_inbound_response,
)

from ai.business_advice import _bind_business_advice

_ai_should_try_business_chat = _bind_business_advice(
    _ai_llm_configured=lambda *args, **kwargs: _ai_llm_configured(*args, **kwargs),
)

from ai.documents.attachments import _attachment_question
from ai.documents.vision_parsing import _vision_document_reply


from ai.assistant_actions import AssistantActions
from ai.warehouse_assistant import _bind_warehouse_assistant
from ai.documents.assistant_images import _assistant_images

_assistant_actions = AssistantActions(
    check_draft=lambda *a: _ai_draft_check_response(*a),
    vision_status=lambda *a: _ai_vision_status_response(*a),
    delivery_note=lambda *a: _ai_delivery_note_inbound_response(*a),
    excel=lambda *a: _ai_excel_table_document_response(*a),
    purchase_draft=lambda *a: _ai_create_purchase_request_draft_response(*a),
    suggestion=lambda *a: _ai_product_suggestion_response(*a),
    roadmap=lambda *a: _ai_benchmark_roadmap_response(*a),
    dispatch=lambda *a: _ai_dispatch_registered_tool(*a),
    aliases=lambda message: _ai_alias_management_response(message),
)
_ai_handle_warehouse_assistant_request = _bind_warehouse_assistant(
    _assistant_actions,
    _ai_global_enabled=lambda: _ai_global_enabled(),
    _assistant_images=partial(
        _assistant_images,
        _ai_feature_enabled=lambda *a: _ai_feature_enabled(*a),
        _ai_call_llm_document_vision_extract=lambda *a: _ai_call_llm_document_vision_extract(*a),
        _ai_create_draft_from_extracted=_ai_create_draft_from_extracted,
        _ai_append_history=lambda *a: _ai_append_history(*a),
        _ai_call_llm_vision=lambda *a, **kw: _ai_call_llm_vision(*a, **kw),
        _ai_llm_timeout_seconds=_model_gateway.timeout,
        _ai_vision_try_create_draft=_ai_vision_try_create_draft,
        _ai_llm_vision_enabled=_model_gateway.vision_enabled,
    ),
    _ai_understand_question=_ai_understand_question,
    _ai_append_history=lambda *a: _ai_append_history(*a),
    _ai_execute_intent=lambda *a: _ai_execute_intent(*a),
    _ai_basic_conversation_response=_ai_basic_conversation_response,
    _ai_should_try_business_chat=_ai_should_try_business_chat,
    _ai_try_text_document_response=_ai_try_text_document_response,
    _ai_try_llm_document_response=_ai_try_llm_document_response,
    _ai_call_llm_intent=lambda *a: _ai_call_llm_intent(*a),
    _ai_call_llm_chat=lambda *a: _ai_call_llm_chat(*a),
    _ai_normalize_image_attachments=lambda raw: _ai_normalize_image_attachments(raw),
)

# ==================== AI 流式响应 + 多轮对话 ====================

from ai.history import find_entry_conversation as _ai_find_entry_conversation


from ai.history import _ai_get_history


from ai.history import record_turn as _ai_append_history


from ai.streaming import _stream_model_tokens


from ai.chat_stream import _bind_chat_stream

_ai_handle_chat_stream_request = _bind_chat_stream(
    _assistant_actions, _model_gateway,
    _ai_global_enabled=lambda: _ai_global_enabled(),
    _ai_high_risk_denied_response=lambda message: _ai_high_risk_denied_response(message),
    _ai_understand_question=_ai_understand_question,
    _ai_execute_intent=lambda *a: _ai_execute_intent(*a),
    _ai_append_history=lambda *a: _ai_append_history(*a),
    _ai_basic_conversation_response=lambda message: _ai_basic_conversation_response(message),
    _ai_try_text_document_response=lambda *a: _ai_try_text_document_response(*a),
    _ai_try_llm_document_response=_ai_try_llm_document_response,
    _ai_try_local_skills=lambda *a: _ai_try_local_skills(*a),
    _ai_should_try_llm_document=lambda message: _ai_should_try_llm_document(message),
    _ai_should_try_general_chat=lambda message: _ai_should_try_general_chat(message),
    _ai_should_try_business_chat=lambda message: _ai_should_try_business_chat(message),
)

from ai.conversation_actions import _ai_handle_chat_clear_request

from services.document_watch import (
    _build_pending_document_rows, _document_nav_matches, _document_nav_material_terms,
    _document_nav_related, _document_nav_value, _format_document_nav_date,
    _pending_action_label, _pending_document_search_text, _pending_status_label,
    _serialize_document_nav_item, DOCUMENT_NAVIGATION_MODULES, PENDING_DOCUMENT_MODULES,
)

from models import MrpRun, SalesQuotation, SalesShipment, WorkOrder









from services.document_filters import (
    _apply_header_or_item_contract_filters, _apply_in_order_search, _apply_order_partner_text_filter,
    _apply_out_order_search, _apply_purchase_request_search, _apply_status_date_filters,
    _apply_subcontract_issue_search, _apply_subcontract_receive_search, _apply_subcontract_search,
    _document_status_terms, _get_order_list_filters, _status_from_search_keyword,
)

from services.document_print_context import (
    _fmt_date, _material_row_common, _material_unit_name,
    _normalize_html_template_content, _operator_name, _print_status_label,
    _render_generic_document_print, _render_html_print_content,
    _subcontract_issue_status_label,
    _subcontract_receive_status_label, _subcontract_status_label,
)

from services.document_share_render import _render_order_image, _render_order_pdf, _share_pdf_text
from services.wechat_config import (
    _share_image_font, _wechat_share_default_config,
    _wechat_share_log_message_summary, _wechat_share_log_status_label,
    _wechat_share_log_trigger_label, _wechat_share_master_enabled, _wechat_share_time_is_valid,
    _wechat_share_today_in_orders,
)




from core.wecom import (
    _WECOM_WEBHOOK_HOST, _WECOM_WEBHOOK_PATH,
    _wechat_share_wecom_webhook, _wechat_share_wecom_webhook_allowed,
)
from services.wechat_share_images import (
    _WECHAT_SHARE_IMAGE_RETENTION_DAYS, _WECHAT_SHARE_IMAGE_NAME_RE, _WECHAT_SHARE_CLEANUP_STATE,
    _wechat_share_output_dir, _wechat_share_safe_filename, _bind_image_cleanup, _bind_daily_cleanup,
)
from services.wechat_transport import (
    _LOOPBACK_NO_PROXY, _WECOM_IMAGE_MAX_BYTES, _WECHAT_SHARE_HEALTH_CACHE,
    _WECHAT_SHARE_HEALTH_CACHE_TTL_SECONDS, _wechat_share_wecom_image_bytes,
    _wechat_share_helper_url_allowed, _wechat_share_helper_health_url,
    _bind_helper_sender, _bind_wecom_sender, _bind_delivery, _bind_helper_health,
    _bind_helper_auth, _wechat_helper_task_payload,
)
from services.wechat_share_jobs import (
    _bind_completion_share, _bind_order_share, _bind_daily_share, _bind_scheduled_share,
)

_wechat_share_cleanup_old_images = _bind_image_cleanup(
    app, _wechat_share_output_dir=lambda: _wechat_share_output_dir(),
)
_wechat_share_cleanup_old_images_daily = _bind_daily_cleanup(
    app, _wechat_share_cleanup_old_images=lambda: _wechat_share_cleanup_old_images(),
)
_wechat_share_send_image = _bind_helper_sender(app)
_wechat_share_send_wecom = _bind_wecom_sender(app)
_wechat_share_deliver = _bind_delivery(
    lambda: _wechat_share_wecom_webhook(),
    lambda *a, **kw: _wechat_share_send_wecom(*a, **kw),
    lambda *a, **kw: _wechat_share_send_image(*a, **kw),
)
_wechat_share_get_helper_health = _bind_helper_health(app)
_async_wechat_share_on_complete = _bind_completion_share(
    _wechat_share_master_enabled=lambda: _wechat_share_master_enabled(),
    _wechat_share_order=lambda *a, **kw: _wechat_share_order(*a, **kw),
)
_wechat_share_order = _bind_order_share(
    _build_order_share_image=lambda *a: _build_order_share_image(*a),
    _wechat_share_output_dir=lambda: _wechat_share_output_dir(),
    _wechat_share_deliver=lambda *a, **kw: _wechat_share_deliver(*a, **kw),
)
run_wechat_share_for_today = _bind_daily_share(
    app, _wechat_share_master_enabled=lambda: _wechat_share_master_enabled(),
    _wechat_share_default_config=lambda: _wechat_share_default_config(),
    _wechat_share_today_in_orders=lambda: _wechat_share_today_in_orders(),
    _wechat_share_wecom_webhook=lambda: _wechat_share_wecom_webhook(),
    _wechat_share_order=lambda *a, **kw: _wechat_share_order(*a, **kw),
)
run_due_wechat_share_jobs = _bind_scheduled_share(
    app, _wechat_share_cleanup_old_images_daily=lambda: _wechat_share_cleanup_old_images_daily(),
    _wechat_share_master_enabled=lambda: _wechat_share_master_enabled(),
    run_wechat_share_for_today=lambda **kw: run_wechat_share_for_today(**kw),
)


from services.document_share_queries import _share_order_labels, _load_share_order


def _build_order_share_pdf(order, module_key):
    return _render_order_pdf(order, module_key, order_labels=_share_order_labels,
                             price_dimension_enabled=price_dimension_enabled)


def _build_order_share_image(order, module_key):
    return _render_order_image(order, module_key, order_labels=_share_order_labels,
                               price_dimension_enabled=price_dimension_enabled, _share_image_font=_share_image_font)


_wechat_helper_authorized = _bind_helper_auth(app)


from services.bom_values import _bom_query_from_args, calculate_bom_cost_value

from services.template_actions import (
    _print_template_query_from_args, create_print_template, delete_print_template,
    set_default_print_template,
)

# ==================== In order management ====================

from services.incoming_links import (
    _in_order_push_history, _in_order_push_quantities, _in_order_push_source_type, _push_target_url,
    INBOUND_PUSH_TARGETS,
)


from services.in_order_completion import _active_in_order_push_lines




from services.in_order_completion import _source_has_active_push








# Inbound detail operations








from services.order_anomalies import _check_in_order_anomalies, _check_out_order_anomalies


# _acquire_order_write_lock 已迁入 app/services/stock_primitives.py 并在上方重导出。



from routes.material_lookup import MATERIAL_SEARCH_API_LIMIT
from assembly.lookups import mount_material_lookup
mount_material_lookup(
    app,
    web_or_api_required=web_or_api_required,
)



from services.warehouse_identity import _find_or_create_warehouse



from services.document_forms import (
    _build_check_batch_meta, _document_materials_json, _document_units_json, _material_line_data,
    _render_bom_form, _render_check_form, _render_requisition_form, _render_transfer_form,
)












# ==================== Production requisition ====================

















# ==================== Subcontract ====================























# ==================== Subcontract Issue ====================














# ==================== Subcontract Receive ====================











# ==================== Inventory adjustment management ====================














# ==================== Inventory check management ====================


# check_legacy_page（/inventory_check/add、/inventory_check、/check/add GET）
# 已迁入 app/routes/check.py（register_check_routes），原位保留薄重导出别名。
check_legacy_page = app.view_functions['check_legacy_page']




from services.inventory_checks import (
    _apply_scan_to_batch, _create_adjustment_drafts_from_check,
    _create_adjustment_drafts_from_check_scan, _find_active_check_batch, _list_pending_check_orders,
    _void_check_scan,
)























# ==================== Outbound order management ====================


















# ==================== Purchase ====================



















from assembly.lookups import mount_procurement
mount_procurement(app)

# ==================== Report ====================

from services.inventory_aging_report import _build_inventory_aging_report
from services.report_columns import (
    _in_detail_columns,
    _out_detail_columns,
    _summary_columns,
    _check_columns,
    _ledger_columns,
    _purchase_order_execution_columns,
    _supplier_purchase_summary_columns,
    _material_purchase_summary_columns,
    _purchase_price_analysis_columns,
    _subcontract_columns,
    _requisition_columns,
)
from services.report_catalog import (
    _get_report_definition, _serialize_excel_value, _status_label,
    REFERENCE_TYPE_LABELS, REPORT_DEFINITIONS,
    REPORT_TYPE_ORDER, STATUS_LABELS, TRANSACTION_TYPE_LABELS,
)

from services.ledger_references import (
    REPORT_REFERENCE_LINKS, _report_detail_url, _report_reference_info, ledger_reference_label,
)


from services.warehouse_monthly_report import _shift_month_start, _warehouse_monthly_columns

# 注册报表路由和旧脚本共用同一实现。
from services.report_dashboard import build_report_dashboard_context

from services.report_filters import _hide_report_prices, _parse_positive_int, _safe_float, _statement_scope_ready
from services.report_quantity_units import _apply_mixed_unit_summary

from services.report_request import (
    OUT_LEGACY_SCAN_BUSINESS_TYPE, REPORT_BUSINESS_TYPE_WHITELIST,
    _NEW_REPORT_TYPES, _OUT_DETAIL_REPORT_TYPES, _begin_report_read,
    _build_report_filters as _service_build_report_filters, _parse_date_arg,
)


from assembly.lookups import mount_navigation
mount_navigation(app)

from services.out_detail_report import (
    OUT_NON_REQUISITION_BUSINESS_TYPES,
    _OUT_DETAIL_SORT_MAP,
    _build_other_out_detail_report as _service_build_other_out_detail_report,
    _build_out_detail_report as _service_build_out_detail_report,
    _build_requisition_detail_report as _service_build_requisition_detail_report,
    _collect_out_detail_rows as _service_collect_out_detail_rows,
    _filtered_out_detail_query,
    _out_detail_party_expression,
    _out_detail_row,
    _sql_paged_other_out_detail_report as _service_sql_paged_other_out_detail_report,
    _sql_paged_out_detail_report as _service_sql_paged_out_detail_report,
    _sql_paged_requisition_detail_report as _service_sql_paged_requisition_detail_report,
)


# 看板、AI 环比与单据列表共用模型的历史类型判定。
_ordinary_requisition_clause = OutOrder.requisition_filter


def _build_report_filters(require_existing_warehouse=True, report_type=None):
    # 查询、导出、打印共用入口。请求期读取开关，保留调用方对价格策略的替换。
    return _service_build_report_filters(
        require_existing_warehouse, report_type, price_dimension_enabled=price_dimension_enabled,
        get_default_warehouse=get_default_warehouse,
    )


from services.report_filters import (
    _customer_like_clause, _document_warehouse_scope, _keyword_tokens,
    _material_filter_clause, _material_matches, _scope_statement_query,
    _supplier_filter_clause, _supplier_matches, _within_date_range,
)


from services.report_export_batches import (
    _bind_export_batches,
    _collect_report_export_rows as _collect_report_export_rows_service,
    _iter_report_export_batches as _iter_report_export_batches_service,
    _report_export_truncation as _report_export_truncation_service,
)


_iter_report_export_batches = _bind_export_batches(
    _iter_report_export_batches_service, sql_builders=lambda: SQL_PAGED_REPORT_BUILDERS,
    builders=lambda: REPORT_BUILDERS, batch_size=lambda: REPORT_EXPORT_BATCH_SIZE,
    sort_rows=lambda *a: sort_report_rows(*a),
)


def _report_export_truncation(report_type, written):
    return _report_export_truncation_service(
        report_type,
        written,
        sql_paged_builders=SQL_PAGED_REPORT_BUILDERS,
    )


def _collect_report_export_rows(report_type, filters):
    return _collect_report_export_rows_service(
        report_type,
        filters,
        iter_batches_fn=_iter_report_export_batches,
        truncation_fn=_report_export_truncation,
    )


from services.report_excel_download import (
    _build_report_excel_download as _build_report_excel_download_service,
)


def _build_report_excel_download(report_type, filters):
    return _build_report_excel_download_service(
        report_type,
        filters,
        iter_batches_fn=_iter_report_export_batches,
        truncation_fn=_report_export_truncation,
        serialize_value_fn=_serialize_excel_value,
        get_definition_fn=_get_report_definition,
        out_detail_report_types=_OUT_DETAIL_REPORT_TYPES,
    )

from services.report_filters import _paginate_rows, _sort_rows, sort_report_rows


from services.inventory_report_rows import (
    _build_inventory_report as _service_build_inventory_report,
    _collect_inventory_rows,
    _inventory_columns as _service_inventory_columns,
)


def _inventory_columns():
    return _service_inventory_columns(alert_enabled_fn=inventory_alert_enabled)


# 出库方向类型口径（与 _is_inbound_transaction 同源，SQL 侧复刻）
from services.stock_consumption import NON_CONSUMPTION_REVERSAL_TYPES as _REVERSAL_TXN_TYPES
from services.inventory_analysis_report import (
    INVENTORY_ANALYSIS_IDLE_DAYS_DEFAULT,
    _abc_classes,
    _inventory_analysis_page,
    _inventory_stock_status,
    _last_outbound_dates,
)


def _sql_paged_inventory_analysis_report(filters, *, idle_only=False, idle_threshold=None,
                                         material_ids=None, aggregate=False):
    """保留报表注册和 AI 查询签名，在调用时传入应用设置读取器。"""
    return _inventory_analysis_page(
        filters, get_system_setting_int=get_system_setting_int, idle_only=idle_only,
        idle_threshold=idle_threshold, material_ids=material_ids, aggregate=aggregate,
    )


from services.inventory_analysis_report import _bind_analysis_builder

_build_inventory_analysis_report = _bind_analysis_builder(
    lambda filters: _sql_paged_inventory_analysis_report(filters),
)


from services.in_detail_report import (
    _IN_DETAIL_SORT_MAP,
    _build_in_detail_report as _service_build_in_detail_report,
    _collect_in_detail_rows as _service_collect_in_detail_rows,
    _filtered_in_detail_query,
    _in_detail_row,
    _sql_paged_in_detail_report as _service_sql_paged_in_detail_report,
)


def _collect_in_detail_rows(filters):
    return _service_collect_in_detail_rows(filters, row_limit=REPORT_ROW_LIMIT)

def _collect_out_detail_rows(filters):
    return _service_collect_out_detail_rows(filters, row_limit=REPORT_ROW_LIMIT)

from services.stocktake_report_rows import (
    _CHECK_SORT_MAP,
    _adjustment_status_label,
    _build_check_report as _service_build_check_report,
    _check_adjustment_lookup,
    _check_row,
    _collect_check_rows as _service_collect_check_rows,
    _filtered_check_query,
    _independent_check_scan_rows,
    _sql_paged_check_report as _service_sql_paged_check_report,
)


def _collect_check_rows(filters):
    return _service_collect_check_rows(filters, row_limit=REPORT_ROW_LIMIT)


from services.ledger_references import (
    _ledger_contract_no_map, _ledger_document_date_getters, _ledger_document_date_map,
    _ledger_out_order_labels,
)


from services.stock_warehouse_backfill import _bind_backfill_probe, backfill_stock_txn_warehouse_id

_stock_txn_backfill_ready = _bind_backfill_probe(app)


def _run_explicit_startup_maintenance():
    """显式服务启动专用。强禁用跳过所有维护，单独跳过升级仍执行兼容补建。"""
    # 2026-11-02：以下保留历史修复背景；当前所有启动维护受强禁用开关统一控制。
    # WMS_NO_DB_TOUCH/标记文件不派发；仅WMS_SKIP_STARTUP_DB_UPGRADE仍沿用兼容自愈。
    # BUG-2026-08-18-005：启动期自动把历史无仓库采购入库单/领料单回填到默认仓库。
    # 独立于 schema 迁移开关执行：start_wms_offline.bat 默认设置 WMS_NO_DB_TOUCH=1
    # 会跳过 auto_migrate_database，若回填也放进同一分支，生产重启时永远不会生效。
    # 必须放在日志配置之后调用，回填结果才能在控制台/日志文件可见（否则日志行丢失）。
    _run_startup_db_maintenance(backfill_empty_warehouse_documents)

    # BUG-2026-08-20-001：start_wms_*.bat 默认 WMS_NO_DB_TOUCH=1 会跳过
    # auto_migrate_database，且 fix_db_columns.py 不含 print_job 补列，导致
    # 线上 print_job 缺 printing_started_at 等迁移列重启也补不上。与回填一样
    # 独立于迁移开关无条件执行，幂等补列。
    _run_startup_db_maintenance(ensure_print_job_columns)

    # BUG-2026-08-28-004：同理，BUG-2026-08-27-005 加入的 stock_transaction.warehouse_id
    # 列只在 auto_migrate_database 里 ADD，WMS_NO_DB_TOUCH=1 时存量库重启也补不上，
    # 库存台账/仓库月报/库存汇总按仓库查询即 500（no such column: stock_transaction.warehouse_id）。
    # 独立于迁移开关无条件执行，幂等补列 + 索引。
    _run_startup_db_maintenance(ensure_stock_transaction_warehouse_id_column)

    # BUG-2026-09-05-001：同理，INV-BATCH-001-A/002 的盘点域迁移列
    # （inventory_check.frozen_at、inventory_check_item.counted_by / counted_at /
    # area、inventory_check_scan.check_id、inventory_check_scan_item.area）
    # 只在 auto_migrate_database 里 ADD，WMS_NO_DB_TOUCH=1 时存量库重启补不上，
    # 物料编辑保存的级联统计查询即报 no such column: inventory_check_item.counted_by。
    # 独立于迁移开关无条件执行，幂等补列。
    _run_startup_db_maintenance(ensure_inventory_check_columns)

    # BUG-2026-09-12（R6 第 5 次复发）：P1-5 销售退货入库的
    # in_order.source_sales_order_id / source_sales_order_no 与
    # in_order_item.source_sales_order_item_id 只在 auto_migrate_database 里 ADD，
    # WMS_NO_DB_TOUCH=1 时存量库重启补不上，首页 index() 一查 in_order 即
    # 500（no such column: in_order.source_sales_order_id）。
    # 与上面同理，独立于迁移开关无条件执行、幂等补列。这是存量库唯一自愈路径
    # （start_wms_auto.bat 根本不调用 fix_db_columns.py）。
    _run_startup_db_maintenance(ensure_sales_return_source_columns)

    # P1-7 采购退货出库：out_order.source_in_order_id / source_in_order_no 与
    # out_order_item.source_in_order_item_id 同理——只在 auto_migrate_database 里 ADD，
    # WMS_NO_DB_TOUCH=1 的存量库重启补不上，访问出库单即 500。独立于迁移开关无条件
    # 执行、幂等补列（存量库唯一自愈路径，start_wms_auto.bat 不调用 fix_db_columns.py）。
    _run_startup_db_maintenance(ensure_purchase_return_source_columns)

    # P0 批次/有效期捕获：in_order_item.batch_no / expiry_date 同理，
    # WMS_NO_DB_TOUCH=1 的存量库重启补不上，入库单详情页渲染 item.batch_no
    # 即 500。独立于迁移开关无条件执行、幂等补列（存量库唯一自愈路径，
    # start_wms_auto.bat 不调用 fix_db_columns.py）。
    _run_startup_db_maintenance(ensure_in_order_item_batch_columns)

    # ARCH-OS-DOC-01：期初库存多单据化给 opening_stock 加了 doc_id，只在
    # auto_migrate_database 里 ADD；WMS_NO_DB_TOUCH=1 时存量库重启补不上，
    # 一打开期初库存页/导航即 500（no such column: opening_stock.doc_id）。
    # 同上，独立于迁移开关无条件执行、幂等补列。
    _run_startup_db_maintenance(ensure_opening_stock_doc_columns)

    # BUG-2026-09-16-006：同理，opening_stock_doc 单据头表只在 create_all /
    # auto_migrate_database 里建，WMS_NO_DB_TOUCH=1 的存量库重启建不出表，
    # 期初库存单据列表/导航/新增/编辑/删除所有消费点即 500
    # （no such table: opening_stock_doc）。上一行只补了 doc_id 列；这里
    # 无条件幂等建表 + 按 (建账日期, 仓库) 回填历史单据（与迁移同一实现，
    # 缺 doc_id 列也顺带兜底）。放在补列之后注册，先列后表再回填。
    _run_startup_db_maintenance(ensure_opening_stock_doc_table)

    # BUG-2026-09-16-007：删除了就没有流水——历史"追加 -N 回冲流水"遗留的
    # 悬挂流水（明细行已物理删除、台账仍显示 opening_stock-<id>）启动期统一
    # 清理；「新增物料初始库存」流水（reference_id=material.id）按 remark 排除
    # 不误删。无条件执行、幂等，清完后每次启动 0 条。
    _run_startup_db_maintenance(cleanup_dangling_opening_stock_transactions)

    # BUG-2026-09-12：移动端「领料部门/领料人」整套依赖 department 表 +
    # out_order.department_id/picker + employee.department_id，四者都只在
    # create_all / auto_migrate_database 里，WMS_NO_DB_TOUCH=1 时存量库
    # 重启一样补不上（no such table: department / no such column:
    # out_order.department_id）。同上，无条件执行、幂等。
    _run_startup_db_maintenance(ensure_department_table)
    _run_startup_db_maintenance(ensure_outbound_department_columns)

    # 物料停用功能（2026-09-25）：material.status 列同样只在 auto_migrate_database()
    # 里 ADD，WMS_NO_DB_TOUCH=1 时存量库重启补不上，物料列表一查状态即 500。
    # 独立于迁移开关无条件执行，幂等补列（R6 同根因，别再踩第 6 次）。
    _run_startup_db_maintenance(ensure_material_status_column)

    # 「一个物料只允许一个物料编号」的数据库级唯一索引（2026-09-25）。
    # 存量还有一物两码时建不上（只告警，不阻断启动）—— 合并完那几组，下次启动
    # 会自动补建；也允许在合并操作当场补建（见 /material/<id>/merge）。
    _run_startup_db_maintenance(ensure_material_dedupe_unique_index)

    # BUG-2026-08-22-001：同理，WMS_NO_DB_TOUCH=1 跳过 db.create_all() 时，
    # 存量库永远建不出 excel_print_template 表，「Excel打印模板中心」打开即 500。
    # 独立于迁移开关无条件执行，幂等建表（已有表不动）。
    _run_startup_db_maintenance(ensure_excel_print_template_table)

    # PRINT-TEMPLATE-F03：所有单据/列表/报表打印模块支持在线 Excel 模板编辑。
    # excel_print_template 表刚由上一行无条件建好，紧接着用 raw sqlite 幂等
    # 同步各模块内置默认模板（缺行补行、内置副本丢失补文件）；ORM 版同步会
    # 被 WMS_NO_DB_TOUCH=1 跳过，故此处无条件执行。失败仅记日志不阻断启动。
    _run_startup_db_maintenance(ensure_builtin_excel_doc_templates)

    # SERVER-AUTOPRINT-01：内置本机打印代理的配套兜底——无条件确保内置工作站
    # （LOCAL-SERVER）与 print 系列表存在。独立于迁移开关、幂等（已存在不动，
    # 含 auth_token 不重新生成），start_wms_*.bat（WMS_NO_DB_TOUCH=1）同样生效。
    _run_startup_db_maintenance(ensure_builtin_print_workstation)
    _run_startup_db_maintenance(_ensure_default_print_templates_unconditional)

    # BUG-2026-08-27-004 治本 B1：启动幂等回填历史流水仓库归属。
    # 测试/空库导入期表可能未建，失败仅记日志不阻断启动（下次启动重试）。
    # BUG-2026-08-28-004：此前与 WMS_NO_DB_TOUCH 保持一致跳过，导致现场启动时
    # 列（被 ensure_stock_transaction_warehouse_id_column 补上）始终存在 NULL，
    # _warehouse_scoped_txn_condition 只能走 location 兜底，治本打折。
    # 列由 ensure_stock_transaction_warehouse_id_column 在前面无条件补好后，
    # 此处改为无条件执行（仍然幂等、仅处理 NULL 行），让治本生效。
    # BUG-2026-09-20-005：导入期早于 initialize_database()，空库/CI 场景下表尚未
    # 建好，先探测前置表；未建好则降级 INFO 静默跳过（下次启动重试），不再刷
    # ERROR traceback。
    try:
        if not startup_db_touch_disabled():
            with app.app_context():
                if not _stock_txn_backfill_ready():
                    app.logger.info(
                        '[DB] stock_transaction.warehouse_id 启动回填跳过：'
                        '前置表尚未建好（空库/首启导入期），下次启动重试')
                else:
                    _backfilled = backfill_stock_txn_warehouse_id()
                    if _backfilled:
                        app.logger.info(
                            f'[DB] stock_transaction.warehouse_id 启动回填 {_backfilled} 条')

    except Exception:
        app.logger.exception(
            'stock_transaction.warehouse_id 启动回填失败（下次启动重试）')


from services.report_filters import _warehouse_scoped_txn_condition


from services.report_paging import LEDGER_ROW_LIMIT, REPORT_ROW_LIMIT, REPORT_EXPORT_BATCH_SIZE


from services.report_paging import (
    _report_check_row_limit,
    _warn_report_row_limit,
    _sql_order_by,
)


from services.ledger_report import (
    _build_ledger_report as _service_build_ledger_report,
    _collect_ledger_rows as _service_collect_ledger_rows,
)


def _collect_ledger_rows(filters):
    # 移动端、网页和导出共用调用时的上限，允许测试切换小样本阈值。
    return _service_collect_ledger_rows(filters, row_limit=LEDGER_ROW_LIMIT)

from services.purchase_execution import _purchase_order_item_query

from services.purchase_execution import _purchase_completed_receipts_subquery


from services.purchase_order_execution_report import (
    _PURCHASE_EXECUTION_SORT_MAP,
    _build_material_purchase_report as _service_build_material_purchase_report,
    _build_purchase_order_execution_report as _service_build_purchase_order_execution_report,
    _build_purchase_price_report as _service_build_purchase_price_report,
    _build_purchase_summary_row,
    _build_supplier_purchase_report as _service_build_supplier_purchase_report,
    _collect_purchase_order_execution_rows as _service_collect_purchase_order_execution_rows,
    _purchase_commitment_posted,
    _purchase_execution_row,
    _sql_paged_purchase_execution_report as _service_sql_paged_purchase_execution_report,
)


def _collect_purchase_order_execution_rows(filters):
    return _service_collect_purchase_order_execution_rows(filters, row_limit=REPORT_ROW_LIMIT)


def _build_inventory_report(filters):
    return _service_build_inventory_report(
        filters,
        columns_fn=_inventory_columns,
        collect_rows_fn=_collect_inventory_rows,
    )

def _build_in_detail_report(filters):
    return _service_build_in_detail_report(filters, row_limit=REPORT_ROW_LIMIT)


def _build_purchase_in_detail_report(filters):
    return _service_build_purchase_in_detail_report(filters, row_limit=REPORT_ROW_LIMIT)


# ===== 子批 2（BUG-2026-12-09-007）：往来对账 / 全口径出库 / 实际采购入库汇总 =====
# 行与汇总口径统一收口在 services/reconciliation_reports.py，网页、导出、打印共用本组 builder。

from services.supplier_reconciliation_report import (
    _build_actual_purchase_in_by_material_report as _build_actual_purchase_in_by_material_report_service,
    _build_actual_purchase_in_by_supplier_report as _build_actual_purchase_in_by_supplier_report_service,
    _build_supplier_reconciliation_report as _build_supplier_reconciliation_report_service,
)


def _build_supplier_reconciliation_report(filters):
    return _build_supplier_reconciliation_report_service(filters, row_limit=REPORT_ROW_LIMIT)


def _build_actual_purchase_in_by_supplier_report(filters):
    return _build_actual_purchase_in_by_supplier_report_service(filters, row_limit=REPORT_ROW_LIMIT)


def _build_actual_purchase_in_by_material_report(filters):
    return _build_actual_purchase_in_by_material_report_service(filters, row_limit=REPORT_ROW_LIMIT)


from services.customer_reconciliation_report import (
    _append_customer_statement_row,
    _build_customer_reconciliation_report as _build_customer_reconciliation_report_service,
    _customer_statement_rows as _customer_statement_rows_service,
)


def _customer_statement_rows(filters):
    return _customer_statement_rows_service(filters, row_limit=REPORT_ROW_LIMIT)


def _build_customer_reconciliation_report(filters):
    return _build_customer_reconciliation_report_service(filters, row_limit=REPORT_ROW_LIMIT)


from services.all_outbound_report import (
    _append_all_outbound_row,
    _build_all_outbound_detail_report as _build_all_outbound_detail_report_service,
)


def _build_all_outbound_detail_report(filters):
    return _build_all_outbound_detail_report_service(filters, row_limit=REPORT_ROW_LIMIT)

def _build_out_detail_report(filters, report_type='out_detail'):
    return _service_build_out_detail_report(
        filters, report_type=report_type, row_limit=REPORT_ROW_LIMIT
    )


def _build_requisition_detail_report(filters):
    return _service_build_requisition_detail_report(filters, row_limit=REPORT_ROW_LIMIT)


def _build_other_out_detail_report(filters):
    return _service_build_other_out_detail_report(filters, row_limit=REPORT_ROW_LIMIT)

from services.in_out_summary_report import (
    _build_summary_report,
    _sql_paged_summary_report,
)


def _build_check_report(filters):
    return _service_build_check_report(filters, row_limit=REPORT_ROW_LIMIT)

def _build_ledger_report(filters):
    # 报表注册表保留单参数协议，运行时解析与原生端相同的流水读取入口。
    return _service_build_ledger_report(filters, collect_rows=_collect_ledger_rows)

from services.warehouse_monthly_report import _month_start

# 保留原模块级名称，兼容按月迭代和历史流水方向判断入口。
from services.stock_predicates import _is_inbound_transaction
from services.warehouse_monthly_report import (
    WAREHOUSE_MONTHLY_PRICED_REFERENCE_TYPES, _iter_month_starts, _month_end, _monthly_txn_price_map,
)


from services.warehouse_monthly_report import _build_warehouse_monthly_report


def _build_purchase_order_execution_report(filters):
    return _service_build_purchase_order_execution_report(filters, row_limit=REPORT_ROW_LIMIT)


def _build_supplier_purchase_report(filters):
    return _service_build_supplier_purchase_report(filters, row_limit=REPORT_ROW_LIMIT)


def _build_material_purchase_report(filters):
    return _service_build_material_purchase_report(filters, row_limit=REPORT_ROW_LIMIT)


def _build_purchase_price_report(filters):
    return _service_build_purchase_price_report(filters, row_limit=REPORT_ROW_LIMIT)

from services.subcontract_report import (
    _build_subcontract_report,
    _sql_paged_subcontract_report,
)


from services.subcontract_fee_report import (
    _build_subcontract_fee_reconciliation_report as _service_build_subcontract_fee_reconciliation_report,
)


def _build_subcontract_fee_reconciliation_report(filters):
    return _service_build_subcontract_fee_reconciliation_report(filters, row_limit=REPORT_ROW_LIMIT)


from services.requisition_variance_report import _build_requisition_variance_report


from services.requisition_report import (
    _build_requisition_report,
    _sql_paged_requisition_report,
)


from services.return_quality_report import (
    _build_return_quality_analysis_report as _service_build_return_quality_analysis_report,
)


def _build_return_quality_analysis_report(filters):
    return _service_build_return_quality_analysis_report(filters, row_limit=REPORT_ROW_LIMIT)

from services.report_material_category import CATEGORY_FILTER_REPORTS, parse_report_category, report_category_clause
from services.inventory_turnover_report import (DEFINITION as _TURNOVER_DEFINITION,
                                                build_inventory_turnover_report, turnover_filters)
from services.material_movement_report import (DEFINITION as _MATERIAL_MOVEMENT_DEFINITION,
                                               _build_material_movement_report,
                                               _sql_paged_material_movement_report)


from services.report_registry import _build_report_registry

REPORT_BUILDERS = _build_report_registry(
    inventory=_build_inventory_report,
    inventory_analysis=_build_inventory_analysis_report,
    return_quality_analysis=_build_return_quality_analysis_report,
    in_detail=_build_in_detail_report,
    purchase_in_detail=_build_purchase_in_detail_report,
    supplier_reconciliation=_build_supplier_reconciliation_report,
    customer_reconciliation=_build_customer_reconciliation_report,
    all_outbound_detail=_build_all_outbound_detail_report,
    actual_purchase_in_by_supplier=_build_actual_purchase_in_by_supplier_report,
    actual_purchase_in_by_material=_build_actual_purchase_in_by_material_report,
    out_detail=_build_out_detail_report,
    requisition_detail=_build_requisition_detail_report,
    other_out_detail=_build_other_out_detail_report,
    check=_build_check_report,
    ledger=_build_ledger_report,
    purchase_order_execution=_build_purchase_order_execution_report,
    supplier_purchase=_build_supplier_purchase_report,
    material_purchase=_build_material_purchase_report,
    purchase_price=_build_purchase_price_report,
    subcontract_fee_reconciliation=_build_subcontract_fee_reconciliation_report,
)

# BUG-2026-09-07-004：明细类报表 SQL 分页下沉。
# 原路径每次查询/翻页/排序都全量物化（最多 REPORT_ROW_LIMIT 行）再内存切片，
# 数据量大时每次翻页都重算全量；且汇总卡片与列表共享同一份截断数据（超限时失真）。
# SQL 路径：count/聚合/排序/分页全部在数据库层完成——翻页只取当页数据，
# 汇总基于筛选后全集（R2：汇总 = 明细全集），total 为真实总数不再截断；
# 导出仍受 REPORT_ROW_LIMIT 保护并沿用 BUG-2026-09-07-003 截断提示。
from services.report_detail_summary import _detail_unit_summary


def _sql_paged_in_detail_report(filters):
    return _service_sql_paged_in_detail_report(filters, row_limit=REPORT_ROW_LIMIT)


from services.purchase_in_detail_query import (
    _build_purchase_in_detail_report as _service_build_purchase_in_detail_report,
    _filtered_purchase_in_detail_query,
    _purchase_in_detail_columns,
    _purchase_in_detail_returned_subquery,
    _purchase_in_detail_row,
    _sql_paged_purchase_in_detail_report as _service_sql_paged_purchase_in_detail_report,
)


def _sql_paged_purchase_in_detail_report(filters):
    return _service_sql_paged_purchase_in_detail_report(filters, row_limit=REPORT_ROW_LIMIT)


def _sql_paged_out_detail_report(filters, report_type='out_detail'):
    return _service_sql_paged_out_detail_report(
        filters, report_type=report_type, row_limit=REPORT_ROW_LIMIT
    )


def _sql_paged_check_report(filters):
    return _service_sql_paged_check_report(filters, row_limit=REPORT_ROW_LIMIT)


def _sql_paged_purchase_execution_report(filters):
    return _service_sql_paged_purchase_execution_report(filters, row_limit=REPORT_ROW_LIMIT)


from services.supplier_purchase_report import _sql_paged_supplier_purchase_report


from services.material_purchase_report import _sql_paged_material_purchase_report


from services.purchase_price_analysis_report import _sql_paged_purchase_price_analysis_report


def _sql_paged_requisition_detail_report(filters):
    return _service_sql_paged_requisition_detail_report(filters, row_limit=REPORT_ROW_LIMIT)


def _sql_paged_other_out_detail_report(filters):
    return _service_sql_paged_other_out_detail_report(filters, row_limit=REPORT_ROW_LIMIT)


from services.report_registry import _build_sql_report_registry

SQL_PAGED_REPORT_BUILDERS = _build_sql_report_registry(
    in_detail=_sql_paged_in_detail_report,
    purchase_in_detail=_sql_paged_purchase_in_detail_report,
    out_detail=_sql_paged_out_detail_report,
    requisition_detail=_sql_paged_requisition_detail_report,
    other_out_detail=_sql_paged_other_out_detail_report,
    check=_sql_paged_check_report,
    purchase_execution=_sql_paged_purchase_execution_report,
    inventory_analysis=_sql_paged_inventory_analysis_report,
)


from services.report_payload import _build_report_payload as _report_payload


def _build_report_payload(report_type, filters):
    return _report_payload(report_type, filters, report_builders=REPORT_BUILDERS,
                           sql_builders=SQL_PAGED_REPORT_BUILDERS)





# ===== AI-R13 Agent 预算/并发/熔断/确认/重试 与 AI-R14 数据保留清理 API 端点 =====
# 保留历史配置别名。运维路由每次请求重新读取时间和策略。
from routes.ai_ops_controls import _ai_data_retention_config
from assembly.governance import mount_controls

mount_controls(
    app,
    get_datetime=lambda: datetime,
    acquire_lock=lambda *a, **kw: _ai_bc_acquire_lock(*a, **kw),
    query_lock=lambda *a, **kw: _ai_bc_query_lock(*a, **kw),
    release_lock=lambda *a, **kw: _ai_bc_release_lock(*a, **kw),
    save_human_confirmation=lambda *a, **kw: _ai_bc_save_human_confirmation(*a, **kw),
    update_human_confirmation=lambda *a, **kw: _ai_bc_update_human_confirmation(*a, **kw),
    query_human_confirmation=lambda *a, **kw: _ai_bc_query_human_confirmation(*a, **kw),
    save_retry_record=lambda *a, **kw: _ai_bc_save_retry_record(*a, **kw),
    query_retry_records=lambda *a, **kw: _ai_bc_query_retry_records(*a, **kw),
    query_expired=lambda *a, **kw: _ai_dr_query_expired(*a, **kw),
    delete_records=lambda *a, **kw: _ai_dr_delete_records(*a, **kw),
    save_cleanup_log=lambda *a, **kw: _ai_dr_save_log(*a, **kw),
    query_cleanup_logs=lambda *a, **kw: _ai_dr_query_logs(*a, **kw),
    retention_config_fn=lambda dry_run=True: _ai_data_retention_config(dry_run=dry_run),
)



# ===== AI-R17-F01 真实仅指定用户与一键回滚闭环 & AI-R17-F02 上线验收证据包 端点 =====
# 卡片 9B（第 1 批）：12 条灰度发布与上线验收管理路由及快照辅助已迁出至零 app 依赖模块
# app/routes/ai_rollout_acceptance.py；此处保留辅助别名与动态回调注册以 100% 兼容历史 monkeypatch。
from routes.ai_rollout_acceptance import (  # noqa: E402
    _ai_r17f01_apply_snapshot,
    _ai_r17f01_record_event,
    _ai_r17f01_take_snapshot as _route_ai_r17f01_take_snapshot,
)


from assembly.governance import mount_acceptance

_ai_r17f01_take_snapshot = mount_acceptance(
    app,
    snapshot_source=_route_ai_r17f01_take_snapshot,
    get_datetime=lambda: datetime,
    get_daily_snapshot_model=lambda: AIAcceptanceDailySnapshot,
    get_rollout_mode=lambda: _ai_rollout_mode(),
    get_allowed_user_ids=lambda: _ai_allowed_user_ids(),
    get_global_enabled=lambda: _ai_global_enabled(),
    get_force_fallback=lambda: _ai_force_fallback(),
    take_snapshot=lambda: _ai_r17f01_take_snapshot(),
    apply_snapshot=lambda snap: _ai_r17f01_apply_snapshot(snap),
    record_event=lambda *a, **kw: _ai_r17f01_record_event(*a, **kw),
    query_daily_counts=lambda target_date: _ai_f02_query_daily_counts(target_date),
    query_daily_quality=lambda target_date: _ai_f02_query_daily_quality(target_date),
    query_rollout_info=lambda *a, **kw: _ai_f02_query_rollout_info(*a, **kw),
    query_sample_lists=lambda s, e: _ai_f02_query_sample_lists(s, e),
    query_rollback_events=lambda s, e: _ai_f02_query_rollback_events(s, e),
    api_error_fn=lambda msg, status=400: api_error(msg, status),
)

from ai.ops.page_access import _ai_page_capability_denied_response




# ==================== Print template ====================
# _normalize_html_template_content 与 _render_html_print_content 已迁入 services/document_print_context.py 并在上方重导出。





# ==================== Data backup ====================

import sqlite3
import shutil
import glob
from pathlib import Path

BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'backups')
# AI-CI-GREEN-004：同 UPLOAD_FOLDER，统一 exist_ok=True 消除并发导入竞态。

def _prepare_startup_files():
    """服务入口准备持久化文件，普通导入和只读预检不创建文件。"""
    _startup_files.prepare(app, BACKUP_DIR, UPLOAD_FOLDER, migrate_legacy_material_images)


from sqlite_startup import create_sqlite_online_backup

# ==================== Export routes ====================






# ==================== Template export routes ====================

# ==================== Single document export routes ====================







# ==================== Sales management ====================

from services.sales_report_print import sales_status_label

from services.sales_report_print import sales_shipment_status_label

from services.sales_fulfillment import recalculate_sales_order

from services.sales_dispatch import (
    _has_active_product_sales_source, build_sales_outbound_draft, sales_outbound_remaining_check,
    sales_return_remaining_check, sync_sales_order_shipment, validate_sales_return_quantity,
)











































from services.sales_report_print import _require_report_warehouse

from services.sales_report_print import _sales_report_orders

from services.sales_report_print import _sales_report_filters_context


from services.document_edit_guard import document_row_revision as _document_row_revision
from services.document_contracts import document_terms, line_terms
app.jinja_env.globals.update(document_terms=document_terms, line_terms=line_terms)
app.jinja_env.globals['document_row_revision'] = _document_row_revision

# 业务路由在公共服务初始化后统一装配，不再从路由模块反向导入 app。
from assembly.dashboard import mount_dashboard
from assembly.documents import mount_document_jobs, mount_sharing, mount_ocr
from assembly.workbenches import mount_workbenches

mount_dashboard(
    app,
    build_purchase_order_todo_summary=lambda *args, **kwargs: build_purchase_order_todo_summary(*args, **kwargs),
    inventory_alert_enabled=lambda *args, **kwargs: inventory_alert_enabled(*args, **kwargs),
    generate_order_no=lambda *args, **kwargs: generate_order_no(*args, **kwargs),
    models=_route_models,
    ai_capability_allowed=lambda *args, **kwargs: _ai_capability_allowed(*args, **kwargs),
    ai_inventory_health_report=_ai_inventory_health_report,
    ai_replenishment_report=_ai_replenishment_report,
    price_dimension_enabled=lambda *args, **kwargs: price_dimension_enabled(*args, **kwargs),
)
mount_document_jobs(
    app,
    ai_call_llm_document_extract=lambda *args, **kwargs: _ai_call_llm_document_extract(*args, **kwargs),
    ai_create_draft_from_extracted=_ai_create_draft_from_extracted,
    ai_document_confirm_allowed=_ai_document_confirm_allowed,
    models=_route_models,
    ai_record_document_attempt=_ai_record_document_attempt,
    ai_create_confirmed_document_draft=_ai_create_confirmed_document_draft,
    ai_draft_idempotency=_ai_draft_idempotency,
)
mount_sharing(
    app,
    build_order_share_image=lambda *args, **kwargs: _build_order_share_image(*args, **kwargs),
    build_order_share_pdf=_build_order_share_pdf,
    wechat_helper_authorized=_wechat_helper_authorized,
    wechat_share_output_dir=lambda *args, **kwargs: _wechat_share_output_dir(*args, **kwargs),
    csrf=csrf,
)
mount_ocr(
    app,
    models=_route_models,
    ai_record_document_job=_ai_record_document_job,
    csrf=csrf,
    web_or_api_role_required=web_or_api_role_required,
)
mount_workbenches(
    app,
    build_purchase_order_todo_summary=lambda *args, **kwargs: build_purchase_order_todo_summary(*args, **kwargs),
    models=_route_models,
    ai_capability_allowed=lambda *args, **kwargs: _ai_capability_allowed(*args, **kwargs),
    price_dimension_enabled=lambda *args, **kwargs: price_dimension_enabled(*args, **kwargs),
    STOCK_COMPARE_EPSILON=STOCK_COMPARE_EPSILON,
    ai_analyze_out_order_anomalies=_ai_analyze_out_order_anomalies,
    ai_report_prices_visible=_ai_report_prices_visible,
)


# ==================== Application entrypoint ====================


def init_notification_scheduler(application, database, material_model, user_model):
    return _build_notification_scheduler(
        application, database, material_model, user_model,
        retention_query=_ai_dr_query_expired,
        retention_executor_id=lambda: _ai_dr_resolve_system_executor_id(),
        retention_save_log=lambda entry: _ai_dr_save_log(entry),
        ai_enabled=lambda: _ai_global_enabled(),
        execute_warehouse_patrol=lambda: _ai_run_warehouse_patrol_agent(),
    )


if __name__ == '__main__':
    print("=" * 50)
    print("Starting WMS server")
    print("URL: http://localhost:8080")
    print("Press Ctrl+C to stop")
    print("=" * 50)

    try:
        _prepare_startup_files()
        with app.app_context():
            if runtime_guard.server_database_lease_active():
                backup_sqlite_on_startup()
            _run_explicit_startup_maintenance()
            initialize_database()
        from startup_check import verify_schema_or_raise
        app.logger.info(verify_schema_or_raise(app, db))
        print("[OK] database initialized")
    except Exception:
        app.logger.exception("Database initialization failed")
        raise

    # Start notification scheduler
    # BUG-2026-09-28-002：本块曾因 app.py 顶部只导入 notification_manager、
    # 未导入 init_notification_scheduler 而抛 NameError，被下方裸 except 吞成
    # 一行 "[WARN] scheduler failed"（无堆栈），导致 python app.py 直启时
    # 微信分享定时任务静默不运行。已补导入并改为 logger.exception 保留堆栈，
    # 满足 A12（失败可见）。生产入口 app/run_server.py 不受影响（其导入正确）。
    try:
        scheduler = init_notification_scheduler(app, db, Material, User)
        from startup_jobs import _register_server_jobs
        _register_server_jobs(scheduler, app, lambda: run_due_wechat_share_jobs())
        print("[OK] scheduler started")
    except Exception:
        app.logger.exception("[WARN] scheduler failed")

    # SERVER-AUTOPRINT-01：内置本机打印代理（与 run_server.py 入口行为一致）；
    # 失败不阻断主服务。WMS_LOCAL_PRINT_AGENT=0 可关闭。
    try:
        from local_print_agent import start_local_print_agent
        start_local_print_agent(app, base_url="http://127.0.0.1:8080")
    except Exception:
        app.logger.exception("Local print agent failed to start")

    # Use Waitress in production to avoid Flask development server issues.
    from waitress import serve

    # Nginx can terminate HTTPS and proxy HTTP to this service.
    serve(app, host='0.0.0.0', port=8080, threads=8)
