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
from assembly.entry_catalog import (
    AI_CAPABILITY_BUSINESS_ENDPOINTS, AI_CAPABILITY_ROLES, ai_capability_requires_manual_confirmation,
    detect_ai_high_risk_operation, is_ai_capability_allowed_for_role, AI_CHAT_HISTORY_MAX_TURNS, append_history,
    clear_history, get_history, configure_ai_draft_idempotency_service, get_ai_draft_idempotency_service,
    is_knowledge_question, search_knowledge_entries, _ai_is_ai_benchmark_roadmap_question,
    _ai_is_master_data_fix_list_question, _ai_is_master_data_health_question,
    _ai_is_master_data_import_question, _ai_is_operation_audit_question, _ai_is_page_navigation_question,
    _ai_is_product_suggestion_question, _ai_is_system_api_question, _ai_is_system_fix_list_question,
    _ai_is_system_health_question, _ai_is_task_list_question, _ai_is_user_permission_question,
    _ai_is_vision_status_question, _ai_is_agent_patrol_question, _ai_is_delivery_note_inbound_request,
    _ai_is_exception_workbench_question, _ai_is_purchase_followup_agent_question,
    _ai_is_purchase_request_draft_question, _ai_is_purchase_workbench_question,
    _ai_is_sales_followup_agent_question, _ai_is_sales_workbench_question, _ai_is_supplier_followup_question,
    _ai_is_supplier_profile_question, _ai_replenishment_triggered, _ai_is_flow_query_question,
    _ai_is_inventory_discrepancy_question, _ai_is_stage4_deep_analysis_question, _ai_is_stock_query_question,
    _ai_parse_flow_time_range, get_prompt_spec, ModelCalls, mount_blueprints, _ai_stream_messages, sse_event,
    stream_response_payload, mount_catalog, mount_mobile, mount_sales, mount_operations, bind_assistant,
    mount_reporting, mount_access, _out_order_party_label, _out_order_title, _in_order_print_title,
    purchase_order_read_required, _voice_llm_chat, get_ai_tool_spec, get_schema_meta, AI_QUERY_TOOLS,
    build_tool_call_prompt, validate_tool_call, SalesLineInfo, SalesOrderInfo, OutboundDraftInfo,
    build_sales_draft_evidence, validate_ai_only_draft, material_scan_code, WarehouseIdentityError,
    resolve_warehouse_text, warehouse_aliases, warehouse_id_or_legacy_text, bin_warehouse_condition,
    round_to_2_decimals, format_quantity, parse_float_value, parse_int_value, parse_date_value,
    normalize_stock_quantity, is_stock_sufficient, inventory_alert_status_label, serialize_unit,
    serialize_supplier, serialize_customer, serialize_material, serialize_material_legacy, serialize_bom_item,
    serialize_bom, check_stock_sufficient, recalculate_order_total, get_default_print_template,
    save_print_template_file, save_upload_image, migrate_legacy_material_images, require_role, READ_ONLY_ROLES,
    READ_ONLY_ALLOWED_POST_ENDPOINTS, READ_ONLY_DENY_MSG, READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS,
    WRITE_RESTRICTED_ROLES, WRITE_RESTRICTED_SELF_GATED_ENDPOINTS, is_read_only_role, read_only_path_denied,
    validate_excel_extension, validate_excel_size, MAX_EXCEL_IMPORT_BYTES, sanitize_print_html, currency_cn,
    from_json_filter, to_json_filter, range_filter, add_filter, round_money_product,
    _build_notification_scheduler, notification_manager, sanitize_text_input, api_error, api_json_error,
)
from ai.idempotency import configure_ai_idempotency_service
from ai.orchestrator import dispatch_registered_tool
from utils import STOCK_COMPARE_EPSILON
from services.mobile_lines import (
    MAX_TRANSACTION_QUANTITY, MAX_TRANSACTION_PRICE, MAX_REASONABLE_STOCK, MAX_REASONABLE_PRICE,
    parse_bounded_number,
)

# Auto-migrate database on startup
from startup_controls import (
    _env_flag, startup_db_touch_disabled, startup_db_upgrade_disabled, _run_startup_db_maintenance,
)
from assembly.storage_api import (
    _sqlite_table_has_print_job, _startup_backup_interval_seconds, _next_opening_stock_doc_no,
    _create_opening_stock_doc_table, _backfill_opening_stock_docs, _opening_stock_legacy_unique_index,
    _opening_stock_rebuild_table, _location_inventory_rebuild_table, _backfill_single_warehouse,
    _sync_default_print_templates, configure_sqlite_maintenance, ensure_print_job_columns,
    ensure_excel_print_template_table, ensure_department_table, ensure_outbound_department_columns,
    ensure_stock_transaction_warehouse_id_column, ensure_inventory_check_columns, ensure_material_status_column,
    ensure_material_dedupe_unique_index, ensure_sales_return_source_columns,
    ensure_purchase_return_source_columns, ensure_in_order_item_batch_columns, ensure_opening_stock_doc_table,
    cleanup_dangling_opening_stock_transactions, ensure_opening_stock_doc_columns,
)

# ARCH-LEGACY-MIGRATE-01（2026-12-15）：历史 1,332 行启动迁移函数已原样迁入
# app/legacy_migrate.py（冻结不再新增列，新结构统一走 scripts/upgrade_schema.py）。
# 原位保留薄重导出别名，确保历史调用方与既有导入零破坏。
from legacy_migrate import auto_migrate_database, configure_legacy_migration  # noqa: E402


def backfill_empty_warehouse_documents(db_path: str | None = None):
    """显式启动阶段调用，路径在维护函数的异常保护内解析。"""
    return _backfill_single_warehouse(db_path, logger=app.logger, resolve_path=_resolve_sqlite_db_path)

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
from assembly.route_setup import RouteSetupInputs, _assemble_route_setup

(
    _route_models,
) = _assemble_route_setup(
    MAX_REASONABLE_PRICE, MAX_REASONABLE_STOCK, ModelCalls, app, bind_assistant, csrf,
    ensure_material_dedupe_unique_index, mount_blueprints, mount_catalog, mount_mobile, mount_operations,
    mount_reporting, mount_sales,
    lambda: RouteSetupInputs(
        ANDROID_APK_PATHS, INIT_CONFIRM_PHRASE, MOBILE_SCAN_MODES, SYSTEM_SETTING_DEFINITIONS,
        SecretEncryptionError, _ai_analysis_consumption_trend, _ai_benchmark_roadmap_response,
        _ai_call_llm_chat, _ai_call_llm_intent, _ai_call_llm_vision, _ai_capability_allowed,
        _ai_capability_allowed_by_rollout, _ai_draft_check_response, _ai_exception_workbench_response,
        _ai_execute_intent, _ai_handle_chat_stream_request, _ai_handle_warehouse_assistant_request,
        _ai_knowledge_response, _ai_llm_configured, _ai_llm_endpoint, _ai_llm_model, _ai_llm_vision_enabled,
        _ai_page_navigation_response, _ai_report_prices_visible, _ai_sales_workbench_response,
        _ai_stage4_deep_analysis_response, _ai_system_health_response, _ai_task_list_response,
        _ai_test_llm_vision, _ai_today_summary, _asr_call_tokenhub, _async_wechat_share_on_complete,
        _build_report_excel_download, _build_report_filters, _build_report_payload, _collect_report_export_rows,
        _init_business_data_keep_users_and_settings, _save_material_image_from_url,
        _search_material_images_online, _secret_decrypt, _secret_encrypt, _serialize_excel_value,
        _share_image_font, _sql_paged_inventory_analysis_report, _wechat_share_default_config,
        _wechat_share_get_helper_health, _wechat_share_helper_url_allowed, _wechat_share_output_dir,
        _wechat_share_send_image, _wechat_share_send_wecom, build_report_dashboard_context,
        create_sqlite_online_backup, find_material_dedupe_conflicts, format_file_size, get_bearer_user,
        get_system_setting_int, merge_material_duplicates, run_wechat_share_for_today,
    ),
)

from assembly.policy_setup import (
    format_file_size, apply_security_headers, block_location_modules_when_disabled, refresh_session_lifetime,
    enforce_initial_password_change, limit_query_string_length, enforce_read_only_role, QUERY_STRING_MAX_LENGTH,
    build_setting_groups, account_lock_minutes, allow_negative_location_stock, allow_negative_stock,
    ensure_default_system_settings, export_max_rows, get_grouped_system_settings, get_system_setting,
    _core_get_system_setting_bool, _core_get_system_setting_float, _core_get_system_setting_int,
    github_auto_update_enabled, price_dimension_enabled, import_max_rows, _inventory_alert_enabled,
    location_available_stock_control, location_management_enabled, location_required_on_save,
    material_code_editable, max_login_failures, purchase_in_order_requires_order,
    _core_purchase_return_requires_order, _core_resolve_document_batch_no, purchase_order_to_in_order_enabled,
    purchase_over_receive_control_mode, purchase_receipt_strict_order, register_system_setting_groups,
    sales_outbound_requires_order, set_system_setting, _resolve_bearer_user_silent, _db_safe_rollback,
    not_found, method_not_allowed, handle_csrf_error, internal_error, handle_exception, unauthorized,
    PolicySetupInputs, _assemble_policy_setup,
)

(
    MAX_LOGIN_FAILURES, ACCOUNT_LOCK_MINUTES, LOGIN_IP_RATE_LIMIT_PER_MINUTE, SYSTEM_SETTING_GROUPS,
    SYSTEM_SETTING_DEFINITIONS, get_system_setting_bool, get_system_setting_int, get_system_setting_float,
    resolve_document_batch_no, purchase_return_requires_order, inventory_alert_enabled, inject_query_helpers,
) = _assemble_policy_setup(
    CSRFError, add_filter, app, currency_cn, format_quantity, from_json_filter,
    notification_manager, os, range_filter, sys, to_json_filter,
    lambda: PolicySetupInputs(
        _ai_capability_allowed, _ai_llm_configured, _core_get_system_setting_bool,
        _core_get_system_setting_float, _core_get_system_setting_int, _core_purchase_return_requires_order,
        _core_resolve_document_batch_no, _inventory_alert_enabled, _other_order_navigation, app,
        get_system_setting, get_system_setting_bool, _compute_asset_version, account_lock_minutes,
        inventory_alert_enabled, location_management_enabled, material_code_editable, max_login_failures,
        price_dimension_enabled, sales_outbound_requires_order,
    ),
)

from assembly.inventory_api import (
    _generate_order_no_locked, _numbering_existing_max, _order_no_from_row, generate_order_no,
    generate_sales_order_no, _bind_deduction, get_recent_operation_logs, log_audit, AIAcceptanceDailySnapshot,
    AIAcceptanceEvidencePackage, AIAgentHumanConfirmation, AIAgentRetryRecord, AIAgentRunLock, AIAgentStep,
    AIAgentTask, AICleanupLog, AIDocumentAttempt, AIDocumentFeedback, AIDocumentFieldConfirmation,
    AIDocumentItem, AIDocumentJob, AIDraftIdempotency, AIFieldFeedback, AIKnowledgeVersion,
    AIManualFallbackTask, AIMaterialAlias, AIPatrolAlert, AIPatrolRule, AIPatrolSchedule, AIRequestIdempotency,
    AIRollbackEvent, AIRolloutAudit, AIRun, AIToolCall, AdjustmentOrder, AdjustmentOrderItem, AfterSaleOutOrder,
    AfterSaleOutOrderItem, ApiToken, BOM, BOMItem, Contract, Customer, Department, DocumentPushLine, Employee,
    ExcelPrintTemplate, InOrder, InOrderItem, InOrderPrintTemplate, InventoryCheck, InventoryCheckItem,
    InventoryCheckScan, InventoryCheckScanItem, LabelTemplate, LocationInventory, LoginLog, Material,
    MaterialCategory, MaterialImage, MobileApiRequest, Notification, OpeningStock, OpeningStockDoc,
    OperationAudit, OperationLog, OutOrder, OutOrderItem, OutOrderPrintTemplate, PrintDevice, PrintJob,
    PrintRouteRule, PrintWorkstation, ProductionRequisition, ProductionRequisitionItem, PurchaseOrder,
    PurchaseOrderItem, PurchaseRequest, PurchaseRequestItem, SalesOrder, SalesOrderItem, StockTransaction,
    SubcontractIssue, SubcontractIssueItem, SubcontractItem, SubcontractOrder, SubcontractProgress,
    SubcontractReceive, SubcontractReceiveItem, Supplier, SystemSetting, TransferOrder, TransferOrderItem, Unit,
    User, UserFieldConfig, Warehouse, WechatShareConfig, WechatShareLog, WechatShareDispatch, WorkOrder,
    WorkOrderMaterial, MrpRun, MrpRunItem, ReportFilterError, _alert_status_for,
    _filter_txn_list_by_warehouse_scope, _ledger_source_warehouse_getters, _ledger_source_warehouse_map,
    _material_stock_unattributed, _opening_stock_line_transaction_ids, _stock_location_from_warehouse,
    _warehouse_ledger_quantities, _warehouse_location_filter_values, _wh_stock_guards,
    add_location_inventory_atomic, add_stock, add_stock_transaction, deduct_location_inventory_atomic,
    deduct_stock_atomic, get_active_warehouses, get_all_warehouses_stock_quantities, get_committed_quantities,
    get_warehouse_stock_quantities, get_warehouse_stock_quantities_for_materials, get_warehouse_txn_delta_map,
    resolve_inventory_warehouse_id, resolve_request_warehouse, update_location_inventory,
    _other_order_navigation, _purchase_returned_quantity_by_source_item, _release_document_push_lines,
    _sales_returned_quantity_by_source_item, find_pending_sales_outbound_by_source_line,
    MATERIAL_DEDUPE_KEY_SQL, MATERIAL_DEDUPE_UNIQUE_INDEX_DDL, MATERIAL_DEDUPE_CONFLICT_SQL,
    find_material_dedupe_conflicts, _material_dedupe_expr, _material_dedupe_key,
    find_material_by_name_spec_brand, material_selectable_filter, _opening_stock_compat_doc,
    _parse_opening_stock_date, _warehouse_document_match_clause, DEFAULT_WAREHOUSES,
    get_warehouse_query_options, resolve_active_inventory_warehouse, validate_inventory_warehouse,
    validate_sales_outbound_warehouse, validate_sales_warehouse, _acquire_order_write_lock,
    assert_warehouse_active, get_default_warehouse, is_warehouse_active, prefer_default_warehouse,
    _serialize_adjustment_item_for_form, serialize_material_with_stock, serialize_material_without_stock,
    resolve_active_sales_warehouse, _seed_warehouses,
)

deduct_stock = _bind_deduction(lambda *a, **kw: deduct_stock_atomic(*a, **kw))

# 库存读写与仓库解析原语已迁入 app/services/stock_primitives.py（卡片 8），在 models 导入后重导出。
def ensure_default_warehouses():
    return _seed_warehouses(DEFAULT_WAREHOUSES)

from assembly.template_api import (
    DocumentEvidence, AI_KNOWLEDGE_VERSION_STATUSES, AI_KNOWLEDGE_VERSION_STATUS_LABELS,
    AI_KNOWLEDGE_VERSION_SOURCES, _ai_kv_to_dataclass, _ai_kv_query_all_versions, _ai_kv_query_published,
    _ai_kv_query_published_by_key, _ai_kv_query_versions_by_key, _ai_kv_update_status,
    _ai_kv_next_version_number, AI_AGENT_LOCK_STATUSES, AI_AGENT_HUMAN_CONFIRM_STATUSES,
    AI_CLEANUP_LOG_CATEGORIES, AI_DOCUMENT_JOB_STATUSES, AI_DOCUMENT_JOB_STATUS_LABELS,
    DEFAULT_IN_ORDER_HTML_TEMPLATE, DEFAULT_OUT_ORDER_HTML_TEMPLATE, DEFAULT_LABEL_CELLS, DEFAULT_LABEL_LAYOUT,
    _normalize_label_template_layout, _seed_print_templates, is_purchase_in_order,
    purchase_request_item_data_has_material, purchase_request_item_has_material,
    purchase_return_remaining_check, validate_purchase_in_order_source, validate_purchase_receive_quantity,
    validate_purchase_return_quantity, update_purchase_order_status, should_block_purchase_over_receive,
    _purchase_reservation_error, _purchase_in_transit_line_expr, build_purchase_order_execution,
    build_purchase_order_todo_summary, get_purchase_in_transit, has_inbound_reference,
    purchase_order_overdue_filter, purchase_order_status_label, _clean_int, _material_from_payload,
    is_future_date, resolve_item_contract, build_purchase_request_execution,
    _purchase_pending_draft_receipts_subquery, _purchase_pending_receipt_line_expr,
    get_purchase_in_transit_by_material, TemplateInputs, _assemble_template,
)

(
    _ensure_builtin_excel_template_file, ensure_default_print_templates,
    _ensure_default_print_templates_unconditional, ensure_bootstrap_admin_user, ensure_admin_user_exists,
) = _assemble_template(
    app,
    lambda: TemplateInputs(
        DEFAULT_IN_ORDER_HTML_TEMPLATE, DEFAULT_OUT_ORDER_HTML_TEMPLATE, _ensure_builtin_excel_template_file,
        _env_flag, _resolve_sqlite_db_path, _seed_print_templates, _sync_default_print_templates, app,
    ),
)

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

from assembly.session_setup import (
    load_user, get_request_ip, log_operation, LAST_USED_FLUSH_SECONDS, RENEW_THRESHOLD_SECONDS,
    TOKEN_HASH_PREFIX, TOKEN_TTL_DAYS, get_bearer_user, get_next_target, hash_access_token,
    is_hashed_access_token, is_safe_redirect_target, make_api_required, make_api_role_required,
    make_web_or_api_required, make_web_or_api_role_required, resolve_redirect_target, role_required,
    wants_json_error_response, _add_login_log, _native_api, _bind_mobile_idempotency, SessionSetupInputs,
    _assemble_session_setup,
)

(
    add_login_log, api_required, api_role_required, web_or_api_required, web_or_api_role_required,
    mobile_api_idempotent, _native_bindings,
) = _assemble_session_setup(
    _route_models, app, csrf, login_manager, mount_access, unauthorized,
    lambda: SessionSetupInputs(
        LEDGER_ROW_LIMIT, LOGIN_IP_RATE_LIMIT_PER_MINUTE, MOBILE_API_PAGE_SIZE_DEFAULT,
        MOBILE_API_PAGE_SIZE_MAX, STOCK_COMPARE_EPSILON, _add_login_log, _ai_allowed_user_ids,
        _ai_execute_intent, _ai_feature_enabled, _ai_global_enabled, _ai_handle_warehouse_assistant_request,
        _ai_high_risk_denied_response, _ai_llm_headers, _ai_llm_timeout_seconds, _ai_material_alias_key,
        _ai_material_match_one, _ai_permission_denied_text, _ai_rollout_mode, _begin_report_read,
        _collect_ledger_rows, _ledger_out_order_labels, _mobile_paginate, _native_api, add_login_log, db,
        get_bearer_user, get_request_ip, inventory_alert_enabled, price_dimension_enabled,
        purchase_in_order_requires_order, validate_password_strength,
    ),
)

# log_operation 已抽离至零 app 依赖底座 app/core/audit.py 并在上方重导出。
from assembly.master_api import (
    MOBILE_API_PAGE_SIZE_MAX, MOBILE_API_PAGE_SIZE_DEFAULT, _mobile_paginate, _in_order_detail_payload,
    _in_order_payload, _out_order_detail_payload, _out_order_payload, api_json_success, api_material_payload,
    build_material_locations_map, parse_api_lines, _alert_filter_warehouse, _INBOUND_TXN_TYPES,
    _material_alert_enabled_filter, _material_low_stock_filter, _OPENING_TXN_TYPES, _outbound_txn_condition,
    _OUTBOUND_TXN_TYPES, _material_alert_status_values, web_document_command_idempotent,
    stage_document_response, _audit_date_arg, _audit_datetime_bounds, _audit_iter_pages, _audit_risk_condition,
    _has_other_active_admin, _normalize_user_status, _user_status_label, DISABLED_USER_STATUSES,
    USER_STATUS_LABELS, INIT_BUSINESS_TABLES, INIT_BUSINESS_ITEM_TABLES, INIT_INVENTORY_TABLES, INIT_LOG_TABLES,
    INIT_AI_TABLES, INIT_MASTER_TABLES, _init_business_data_preview_stats, _revert_completed_to_pending,
    _bulk_delete_model_required, _clear_business_data, _apply_opening_stock_balance,
    _opening_stock_negative_hint, _opening_stock_normalize_items, _opening_stock_payload_from_request,
    _opening_stock_preserve_validated_line, _opening_stock_progress_cells, _opening_stock_progress_matrix,
    _opening_stock_progress_unbuilt_clause, _opening_stock_reverse_all_lines, _opening_stock_saved_number,
    _reverse_opening_stock_line, _material_image_search_terms, _extract_bing_image_candidates,
    _extract_baidu_image_candidates, _search_material_images_online, _is_private_or_loopback_host,
    _material_similarity_key, find_similar_materials, generate_material_copy_code, generate_material_copy_name,
    material_name_spec_exists, _build_col_map, _find_or_create_customer, _find_or_create_material,
    _find_or_create_supplier, _find_or_create_unit, _get_excel_cell, _get_excel_number, _import_result,
    _parse_excel_date, _parse_form_date, _read_import_sheet, _workbook_response, reuse_material_by_name_spec,
    MATERIAL_MERGE_QUANTITY_TABLES, MATERIAL_MERGE_REF_TABLES, _material_merge_check_pair,
    _check_shared_inventory_documents, _merged_opening_values, material_merge_preview,
    merge_material_duplicates, _nonempty_reference_values, _format_delete_blockers, _warehouse_delete_blockers,
    _department_delete_blockers, _contract_delete_blockers, _CONTRACT_DOCUMENT_REFERENCES,
    sync_contract_project_name, build_category_tree_rows, build_category_parent_options,
    _status_from_master_keyword, _get_master_list_filters, _apply_simple_search, _apply_master_order,
    _apply_master_advanced_filters, _warehouse_query_from_args, _department_query_from_args, MasterInputs,
    _assemble_master,
)

(
    _material_normal_stock_filter, validate_password_strength, _zero_all_material_stock, _bulk_delete_model,
    _init_business_data_keep_users_and_settings, _save_material_image_from_url,
    ensure_material_category_tree_defaults,
) = _assemble_master(
    app,
    lambda: MasterInputs(
        _bulk_delete_model_required, _clear_business_data, _is_private_or_loopback_host,
        _revert_completed_to_pending, _zero_all_material_stock, inventory_alert_enabled,
        startup_db_upgrade_disabled,
    ),
)

from assembly.catalog import MOBILE_SCAN_MODES, ANDROID_APK_PATHS

# BUG-F02-06 修复：普通用户/管理员自助资料编辑入口
# - 任何登录用户都可以编辑自己的 email/phone/bio（不动用户名/角色/状态/密码）
# - 写入 log_operation 审计（before/after）
# - 与 /user/<id>/edit 的 admin 写权限分离，避免越权
# 业务初始化由 services.business_initialization 管理，调用方持有整体事务。
from services.initialization_tables import INIT_CONFIRM_PHRASE
from assembly.assistant_api import (
    _ai_record_rollout_denied_audit, _ai_record_capability_audit, _ai_draft_business_key_from_items,
    _ai_draft_identity_extra, _ai_material_query, _ai_query_materials_by_intent, _ai_order_payload,
    _ai_find_orders, _ai_pending_documents, _ai_analysis_category_summary, _ai_analysis_consumption_trend,
    _ai_analysis_inventory_turnover, _ai_analysis_low_stock_report, _ai_analysis_stock_value,
    _ai_analysis_supplier, _analysis_warehouse, _ai_report_mom_insights, _ai_report_page,
    _ai_stage4_shortage_report, _ai_stage4_supplier_performance_report, _resolve_optional_ai_warehouse,
    _service_analyze_out_order_anomalies, _service_inventory_health_report, _ai_stage4_out_qty_by_material,
    _ai_stage4_days_of_supply_report, _ai_stage4_stocktake_variance_report, _ai_pending_document_cards,
    _ai_pending_document_count, _ai_today_summary, _ai_today_received_materials, _ai_today_issued_materials,
    _ai_supplier_deliveries, _ai_stock_transactions, _ai_guess_keyword, _ai_extract_material_candidates,
    _ai_spec_matches, _ai_find_materials_from_message, _ai_intent_material_params, _ai_context_value,
    _ai_material_from_context, _ai_is_purchase_order_receive_request,
    _ai_purchase_order_from_context_or_message, _locked_purchase_push_items,
    _create_in_order_from_purchase_order_core, _ai_parse_material_lines, _ai_match_warehouse,
    _ai_extract_transfer_locations, _ai_default_warehouse, _ai_resolve_draft_warehouse, _ai_warehouse_error,
    _ai_extract_external_message_id, _ai_normalize_source_text, _ai_commit_draft_with_idempotency,
    _AI_DRAFT_MODELS, _ai_dc_query_existing_drafts, _ai_document_job_url, _ai_draft_url_if_exists,
    _ai_find_completed_draft_by_external_message_id, _ai_find_same_content_draft, _ai_generated_document_ref,
    _bind_receipt_issue_drafts, _bind_stock_drafts, _adjustment_kind, AI_ASSISTANT_INTENTS,
    _ai_normalize_intent, _ai_json_response, _ai_data_source_footer, _ai_append_data_source, _ai_card,
    _ai_material_payload, _ai_permission_denied_text, _ai_permission_denied_response,
    _ai_manual_confirmation_required_text, _ai_high_risk_denied_response, _ai_knowledge_response,
    AI_SYSTEM_API_GROUP_ORDER, _ai_system_api_catalog, _ai_system_api_catalog_response, _ai_is_api_route,
    _ai_api_route_group, _ai_clock_response, _ai_identity_response, _ai_question_history,
    _ai_material_not_found_response, _ai_stock_shortage_help_response, _ai_usage_help_response, AssistantInputs,
    _assemble_assistant,
)

(
    _ai_capability_allowed_by_rollout, _ai_capability_allowed, _ai_draft_execution_allowed,
    _ai_document_confirm_allowed, _ai_idempotency, _ai_idempotent_request, _ai_idempotency_error,
    _ai_idempotency_replay, _ai_finish_run, _ai_finish_idempotent_request, _ai_draft_idempotency,
    _ai_fail_idempotent_request, _ai_report_prices_visible, _ai_inventory_health_report,
    _ai_analyze_out_order_anomalies, _ai_stage4_slow_moving_report, _ai_stage4_deep_analysis_response,
    _ai_create_out_order_draft, _ai_create_in_order_draft, _ai_create_transfer_draft, _ai_create_check_draft,
    _ai_create_adjustment_draft, _ai_model_status_text, _ai_vision_status_response,
    _ai_basic_conversation_response, _ai_understand_question, _ai_purchase_order_receive_response,
    _ai_excel_table_document_response, _ai_try_text_document_response, _ai_try_llm_document_response,
    _ai_alias_management_response, _ai_skill_catalog_response, _ai_try_local_skills,
) = _assemble_assistant(
    AIDraftIdempotency, AIRequestIdempotency, AIRun, AIToolCall, configure_ai_draft_idempotency_service,
    configure_ai_idempotency_service, db, get_ai_draft_idempotency_service,
    lambda: AssistantInputs(
        AI_LOCAL_SKILLS, _ai_allowed_user_ids, _ai_call_llm_document_extract, _ai_call_llm_intent,
        _ai_capability_allowed, _ai_create_draft_from_extracted, _ai_feature_enabled, _ai_global_enabled,
        _ai_llm_api_key, _ai_llm_configured, _ai_llm_enabled, _ai_llm_endpoint, _ai_llm_model,
        _ai_llm_timeout_seconds, _ai_llm_vision_enabled, _ai_record_capability_audit,
        _ai_record_rollout_denied_audit, _ai_rollout_mode, price_dimension_enabled,
    ),
)

from assembly.model_api import (
    _ai_feature_enabled, _ai_global_enabled, _ai_allowed_user_ids, _ai_degrade_local_only, _ai_force_fallback,
    _ai_rollout_mode, _ai_override_value, _ai_business_context_text, _ai_chat_effort, SecretEncryptionError,
    _is_valid_document_extract, _ai_extract_json_object, _ai_material_alias_key,
    _ai_vision_extracted_fallback_reply, _ai_vision_parse_extracted, _ai_normalize_file_attachments,
    _ai_normalize_image_attachments, _ai_parse_excel_bytes, _ai_parse_pdf_bytes, _ai_prepare_vision_image,
    _ai_note_usage, _ai_llm_url_is_plaintext_remote, _AI_OUTPUT_LIMIT_NOTE, ModelInputs, _assemble_model,
)

(
    _ai_rule_based_response, _secret_encrypt, _secret_decrypt, _model_settings, _ai_llm_enabled,
    _ai_llm_api_key, _ai_llm_model_for_purpose, _ai_llm_vision_enabled, _ai_llm_model, _ai_llm_timeout_seconds,
    _ai_llm_max_tokens, _ai_llm_endpoint, _ai_llm_configured, _ai_llm_headers, _model_gateway,
    _ai_call_llm_intent, _ai_call_llm_chat, _ai_call_llm_vision, _ai_test_llm_vision, _asr_tokenhub_endpoint,
    _asr_call_tokenhub,
) = _assemble_model(
    _ai_idempotency, app,
    lambda: ModelInputs(
        _ai_capability_allowed, _ai_llm_api_key, _ai_llm_configured, _ai_llm_enabled, _ai_llm_endpoint,
        _ai_llm_headers, _ai_llm_max_tokens, _ai_llm_model, _ai_llm_timeout_seconds, _ai_llm_vision_enabled,
        _asr_tokenhub_endpoint, get_system_setting, get_system_setting_bool, get_system_setting_float,
        get_system_setting_int, safe_ai_post,
    ),
)

from assembly.recognition_api import (
    _ai_vision_try_create_draft, AI_DOC_TYPE_LABELS, _ai_confirmation_actions,
    _ai_confirmation_material_candidates, _ai_confirmation_key_items, _ai_learn_material_alias,
    _ai_material_match_one, _ai_match_extracted_items, _ai_match_cards, _ai_draft_message_from_matches,
    _ai_extract_document_from_text, _ai_try_wechat_document_from_vision_json, _ai_collect_vision_ocr_text,
    _ai_extract_customer_from_text, _ai_item_value, _ai_normalize_document_extraction, _ai_ocr_confidence,
    _ai_ocr_number, _ai_extract_document_table_from_text, _ai_is_excel_table_document_question,
    _ai_should_try_llm_document, _ai_should_try_general_chat, _ai_strip_general_chat_marker,
    _ai_document_summary_text, _ai_document_generated_type, _ai_low_confidence_field_names,
    _ai_vision_low_confidence_items, _bind_recognition_jobs, _ai_update_document_job, _ai_confirmation_action,
    _ai_mark_document_job_draft_created, _ai_store_document_confirmation, AI_MATCH_TYPE_LABELS,
    _ai_context_purchase_order_id, _ai_confirmation_payload, _ai_document_job_confirmation_payload,
    _ai_prepare_new_material_suggestions, _ai_check_draft_creation_gate, _ai_save_field_confirmations_from_form,
    _confirmed_material_rows, _bind_confirmed_draft, _ai_purchase_match_qty_map,
    _ai_find_purchase_order_candidates_for_matches, _ai_query_open_purchase_orders_for_delivery,
    _ai_query_purchase_order_by_no, _ai_mg_query_materials_by_codes, _ai_mg_query_materials_by_name,
    _ai_mg_query_aliases, _ai_ff_save_feedback_record, _ai_ff_query_feedback_records,
    _ai_ww_query_today_inbound_pending, _ai_ww_query_today_outbound_pending,
    _ai_ww_query_inventory_check_pending, _ai_ww_query_abnormal_stock,
    _ai_ww_query_documents_pending_confirmation, _ai_ww_query_failed_tasks, _ai_ww_query_unfinished_drafts,
    _ai_pf_query_multi_order_candidates, _ai_pf_arrival_queue, _ai_pf_query_pending_arrival,
    _ai_pf_query_delayed_arrival, _purchase_item_short_delivery_basis, _purchase_item_effective_received_map,
    _ai_pf_query_short_delivery, _ai_pf_query_over_receive, _ai_pf_query_unlinked_notices,
    _ai_pf_query_supplier_followup_list, _ai_sf_query_pending_shipment, _ai_sf_query_overdue_shipment,
    _ai_sf_query_partial_stalled, _ai_sf_query_short_stock, _ai_sf_query_customer_urgency,
    _ai_sf_query_merge_candidates, _ai_sf_query_customer_followup_list, _ai_bc_acquire_lock,
    _ai_bc_release_lock, _ai_bc_query_lock, _ai_bc_save_retry_record, _ai_bc_query_retry_records,
    _ai_bc_save_human_confirmation, _ai_bc_update_human_confirmation, _ai_bc_query_human_confirmation,
    _ai_dr_query_expired, _ai_dr_resolve_system_executor_id, _ai_dr_save_log, _ai_dr_query_logs,
    _ai_dr_delete_records, _parse_iso_cutoff, _ai_bq_query_samples, _ai_f02_query_daily_quality,
    _ai_r17_acceptance_counts, _ai_f02_query_daily_counts, _ai_f02_query_rollout_info,
    _ai_f02_query_sample_lists, _ai_f02_query_rollback_events, _ai_f02_check_draft_adoption,
    _ai_try_create_in_order_from_purchase_order_matches, _ai_try_create_in_order_from_context_purchase_order,
    _document_draft_capability, _recognition_review_response, _bind_extracted_draft, RecognitionInputs,
    _assemble_recognition,
)

(
    _ai_call_llm_document_extract, _ai_call_llm_document_vision_extract, _ai_record_document_job,
    _ai_record_document_attempt, _ai_create_confirmed_document_draft, _ai_create_draft_from_extracted,
) = _assemble_recognition(
    _ai_create_adjustment_draft, _ai_create_check_draft, _ai_create_in_order_draft, _ai_create_out_order_draft,
    _ai_create_transfer_draft, _model_gateway, app,
    lambda: RecognitionInputs(
        _ai_capability_allowed, _ai_llm_configured, _ai_llm_model,
    ),
)

from assembly.query_api import (
    _ai_context_order_from_url, _ai_check_draft, _ai_draft_check_response, _ai_handle_draft_check_request,
    _ai_exception_explain_response, _ai_inventory_discrepancy_response, _materials_sharing_name,
    _build_stock_query_llm_prompt, movement_reply, stock_reply, _ai_exception_workbench_response,
    _ai_agent_patrol_response, _ai_purchase_price_risk_cards, _ai_top_supplier_by_recent_purchase,
    _ai_pending_request_qty_by_material, _ai_purchase_replenishment_candidates,
    _ai_purchase_replenishment_cards, _ai_replenishment_open_qty, _ai_create_purchase_request_draft_response,
    _ai_warehouse_txn_filter, _ai_net_consumption_by_material, _ai_recent_inbound_material_ids,
    _ai_sales_committed_qty_by_material, _ai_replenishment_out_qty_by_material,
    AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD, _ai_smart_replenishment_report,
    _ai_replenishment_planning_response, _ai_supplier_from_message, _ai_purchase_followup_orders,
    _ai_supplier_followup_response, _ai_supplier_profile_response, _ai_duplicate_group_count,
    _ai_master_data_health_response, _ai_material_master_issues, _ai_master_data_fix_list_response,
    _ai_master_data_import_response, _ai_system_health_response, _ai_system_fix_list_response, _ai_role_label,
    _ai_user_permission_response, _ai_operation_audit_response, _ai_product_suggestion_response,
    _ai_benchmark_roadmap_response, _ai_task_priority_label, _build_task_list, _ai_task_list_response,
    _ai_safe_url_for, _ai_page_navigation_catalog, _ai_page_navigation_response,
    _ai_purchase_workbench_response, _ai_sales_workbench_response, _ai_delivery_note_inbound_response,
    _ai_warehouse_insights_response, _ai_purchase_insights_response, _ai_sales_insights_response,
    _ai_master_data_insights_response, _ai_admin_insights_response, _bind_registered_tools, QueryInputs,
    _assemble_query,
)

(
    _inventory_answers, _ai_flow_query_response, _ai_llm_parse_stock_intent, _ai_stock_query_response,
    _ai_replenishment_report, _ai_smart_replenishment_out_qty_by_material, AI_LOCAL_SKILLS, _query_router,
    _ai_fast_route_response, _ai_tool_call_dispatch_response, AI_TOOL_DISPATCHERS, _ai_dispatch_registered_tool,
) = _assemble_query(
    _ai_basic_conversation_response, _ai_create_draft_from_extracted, _ai_excel_table_document_response,
    _ai_purchase_order_receive_response, _ai_skill_catalog_response, _ai_stage4_deep_analysis_response,
    _ai_vision_status_response, _model_gateway, _route_models, app,
    lambda: QueryInputs(
        AI_LOCAL_SKILLS, AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD, _ai_capability_allowed,
        _ai_degrade_local_only, _ai_fast_route_response, _ai_find_materials_from_message,
        _ai_flow_query_response, _ai_is_flow_query_question, _ai_is_stock_query_question, _ai_llm_model,
        _ai_llm_parse_stock_intent, _ai_registered_backup_files, _ai_replenishment_out_qty_by_material,
        _ai_smart_replenishment_report, _ai_stage4_deep_analysis_response, _ai_stock_query_response,
        _ai_tool_call_dispatch_response, _build_stock_query_llm_prompt, _voice_llm_chat, get_default_warehouse,
        get_warehouse_stock_quantities, price_dimension_enabled,
    ),
)

from assembly.conversation_api import (
    _ai_percentile, _ai_ops_metrics, _ai_prelaunch_add_check, _launch_check_results, _ai_prelaunch_checks,
    _ai_agent_label_zh, _ai_agent_text_zh, _ai_doc_label_zh, AI_FEEDBACK_ERROR_TYPE_LABELS,
    AI_FEEDBACK_RATING_LABELS, _ai_add_agent_step, _ai_agent_task_query, _ai_create_agent_task,
    _ai_fail_agent_task, _ai_finish_agent_task, _ai_run_warehouse_patrol_agent, _ai_run_purchase_followup_agent,
    _ai_run_sales_followup_agent, _ai_llm_error_message, _draft_intent_response, _bind_business_advice,
    _attachment_question, _vision_document_reply, AssistantActions, _assistant_images,
    _ai_find_entry_conversation, _ai_get_history, _ai_append_history, _stream_model_tokens,
    _ai_handle_chat_clear_request, ConversationInputs, _assemble_conversation,
)

(
    _ai_registered_backup_files, _ai_execute_intent, _ai_should_try_business_chat, _assistant_actions,
    _ai_handle_warehouse_assistant_request, _ai_handle_chat_stream_request,
) = _assemble_conversation(
    _ai_agent_patrol_response, _ai_basic_conversation_response, _ai_create_draft_from_extracted,
    _ai_delivery_note_inbound_response, _ai_model_status_text, _ai_try_llm_document_response,
    _ai_try_text_document_response, _ai_understand_question, _ai_vision_try_create_draft, _model_gateway, app,
    partial,
    lambda: ConversationInputs(
        _ai_alias_management_response, _ai_analysis_stock_value, _ai_append_history,
        _ai_basic_conversation_response, _ai_benchmark_roadmap_response, _ai_call_llm_chat,
        _ai_call_llm_document_vision_extract, _ai_call_llm_intent, _ai_call_llm_vision, _ai_capability_allowed,
        _ai_create_adjustment_draft, _ai_create_check_draft, _ai_create_in_order_draft,
        _ai_create_out_order_draft, _ai_create_purchase_request_draft_response, _ai_create_transfer_draft,
        _ai_delivery_note_inbound_response, _ai_dispatch_registered_tool, _ai_draft_check_response,
        _ai_excel_table_document_response, _ai_execute_intent, _ai_feature_enabled, _ai_global_enabled,
        _ai_high_risk_denied_response, _ai_intent_material_params, _ai_llm_configured,
        _ai_normalize_image_attachments, _ai_product_suggestion_response, _ai_should_try_business_chat,
        _ai_should_try_general_chat, _ai_should_try_llm_document, _ai_supplier_deliveries, _ai_try_local_skills,
        _ai_try_text_document_response, _ai_vision_status_response, inventory_alert_enabled,
    ),
)

# AI-FEEDBACK-LOOP-001：/ai/feedback_review（AI 反馈待修清单）已迁至
# routes/ai_feedback.py（A10：新路由不再进 app.py），注册见上方 ai_feedback_bp。
from assembly.document_api import (
    _build_pending_document_rows, _document_nav_matches, _document_nav_material_terms, _document_nav_related,
    _document_nav_value, _format_document_nav_date, _pending_action_label, _pending_document_search_text,
    _pending_status_label, _serialize_document_nav_item, DOCUMENT_NAVIGATION_MODULES, PENDING_DOCUMENT_MODULES,
    MrpRun, SalesQuotation, SalesShipment, WorkOrder, _apply_header_or_item_contract_filters,
    _apply_in_order_search, _apply_order_partner_text_filter, _apply_out_order_search,
    _apply_purchase_request_search, _apply_status_date_filters, _apply_subcontract_issue_search,
    _apply_subcontract_receive_search, _apply_subcontract_search, _document_status_terms,
    _get_order_list_filters, _status_from_search_keyword, _fmt_date, _material_row_common, _material_unit_name,
    _normalize_html_template_content, _operator_name, _print_status_label, _render_generic_document_print,
    _render_html_print_content, _subcontract_issue_status_label, _subcontract_receive_status_label,
    _subcontract_status_label, _render_order_image, _render_order_pdf, _share_pdf_text, _share_image_font,
    _wechat_share_default_config, _wechat_share_log_message_summary, _wechat_share_log_status_label,
    _wechat_share_log_trigger_label, _wechat_share_master_enabled, _wechat_share_time_is_valid,
    _wechat_share_today_in_orders, _WECOM_WEBHOOK_HOST, _WECOM_WEBHOOK_PATH, _wechat_share_wecom_webhook,
    _wechat_share_wecom_webhook_allowed, _WECHAT_SHARE_IMAGE_RETENTION_DAYS, _WECHAT_SHARE_IMAGE_NAME_RE,
    _WECHAT_SHARE_CLEANUP_STATE, _wechat_share_output_dir, _wechat_share_safe_filename, _LOOPBACK_NO_PROXY,
    _WECOM_IMAGE_MAX_BYTES, _WECHAT_SHARE_HEALTH_CACHE, _WECHAT_SHARE_HEALTH_CACHE_TTL_SECONDS,
    _wechat_share_wecom_image_bytes, _wechat_share_helper_url_allowed, _wechat_share_helper_health_url,
    _wechat_helper_task_payload, _share_order_labels, _load_share_order, DocumentInputs, _assemble_document,
)

(
    _wechat_share_cleanup_old_images, _wechat_share_cleanup_old_images_daily, _wechat_share_send_image,
    _wechat_share_send_wecom, _wechat_share_deliver, _wechat_share_get_helper_health,
    _async_wechat_share_on_complete, _wechat_share_order, run_wechat_share_for_today, run_due_wechat_share_jobs,
    _build_order_share_pdf, _build_order_share_image, _wechat_helper_authorized,
) = _assemble_document(
    app,
    lambda: DocumentInputs(
        _build_order_share_image, _render_order_image, _render_order_pdf, _share_image_font,
        _share_order_labels, _wechat_share_cleanup_old_images, _wechat_share_cleanup_old_images_daily,
        _wechat_share_default_config, _wechat_share_deliver, _wechat_share_master_enabled, _wechat_share_order,
        _wechat_share_output_dir, _wechat_share_send_image, _wechat_share_send_wecom,
        _wechat_share_today_in_orders, _wechat_share_wecom_webhook, price_dimension_enabled,
        run_wechat_share_for_today,
    ),
)

from assembly.operations_api import (
    _bom_query_from_args, calculate_bom_cost_value, _print_template_query_from_args, create_print_template,
    delete_print_template, set_default_print_template, _in_order_push_history, _in_order_push_quantities,
    _in_order_push_source_type, _push_target_url, INBOUND_PUSH_TARGETS, _active_in_order_push_lines,
    _source_has_active_push, _check_in_order_anomalies, _check_out_order_anomalies, MATERIAL_SEARCH_API_LIMIT,
    mount_material_lookup, _find_or_create_warehouse, _build_check_batch_meta, _document_materials_json,
    _document_units_json, _material_line_data, _render_bom_form, _render_check_form, _render_requisition_form,
    _render_transfer_form, _apply_scan_to_batch, _create_adjustment_drafts_from_check,
    _create_adjustment_drafts_from_check_scan, _find_active_check_batch, _list_pending_check_orders,
    _void_check_scan, mount_procurement, _build_inventory_aging_report, _in_detail_columns, _out_detail_columns,
    _summary_columns, _check_columns, _ledger_columns, _purchase_order_execution_columns,
    _supplier_purchase_summary_columns, _material_purchase_summary_columns, _purchase_price_analysis_columns,
    _subcontract_columns, _requisition_columns, _get_report_definition, _serialize_excel_value, _status_label,
    REFERENCE_TYPE_LABELS, REPORT_DEFINITIONS, REPORT_TYPE_ORDER, STATUS_LABELS, TRANSACTION_TYPE_LABELS,
    REPORT_REFERENCE_LINKS, _report_detail_url, _report_reference_info, ledger_reference_label,
    _shift_month_start, _warehouse_monthly_columns, build_report_dashboard_context, _hide_report_prices,
    _parse_positive_int, _safe_float, _statement_scope_ready, _apply_mixed_unit_summary,
    OUT_LEGACY_SCAN_BUSINESS_TYPE, REPORT_BUSINESS_TYPE_WHITELIST, _NEW_REPORT_TYPES, _OUT_DETAIL_REPORT_TYPES,
    _begin_report_read, _service_build_report_filters, _parse_date_arg, mount_navigation,
)

# Inbound detail operations
# _acquire_order_write_lock 已迁入 app/services/stock_primitives.py 并在上方重导出。
mount_material_lookup(
    app,
    web_or_api_required=web_or_api_required,
)

# check_legacy_page（/inventory_check/add、/inventory_check、/check/add GET）
# 已迁入 app/routes/check.py（register_check_routes），原位保留薄重导出别名。
check_legacy_page = app.view_functions['check_legacy_page']
mount_procurement(app)
mount_navigation(app)

from assembly.report_api import (
    OUT_NON_REQUISITION_BUSINESS_TYPES, _OUT_DETAIL_SORT_MAP, _service_build_other_out_detail_report,
    _service_build_out_detail_report, _service_build_requisition_detail_report,
    _service_collect_out_detail_rows, _filtered_out_detail_query, _out_detail_party_expression, _out_detail_row,
    _service_sql_paged_other_out_detail_report, _service_sql_paged_out_detail_report,
    _service_sql_paged_requisition_detail_report, _customer_like_clause, _document_warehouse_scope,
    _keyword_tokens, _material_filter_clause, _material_matches, _scope_statement_query,
    _supplier_filter_clause, _supplier_matches, _within_date_range, _bind_export_batches,
    _collect_report_export_rows_service, _iter_report_export_batches_service, _report_export_truncation_service,
    _build_report_excel_download_service, _paginate_rows, _sort_rows, sort_report_rows,
    _service_build_inventory_report, _collect_inventory_rows, _service_inventory_columns, _REVERSAL_TXN_TYPES,
    INVENTORY_ANALYSIS_IDLE_DAYS_DEFAULT, _abc_classes, _inventory_analysis_page, _inventory_stock_status,
    _last_outbound_dates, _IN_DETAIL_SORT_MAP, _service_build_in_detail_report, _service_collect_in_detail_rows,
    _filtered_in_detail_query, _in_detail_row, _service_sql_paged_in_detail_report, _CHECK_SORT_MAP,
    _adjustment_status_label, _service_build_check_report, _check_adjustment_lookup, _check_row,
    _service_collect_check_rows, _filtered_check_query, _independent_check_scan_rows,
    _service_sql_paged_check_report, _ledger_contract_no_map, _ledger_document_date_getters,
    _ledger_document_date_map, _ledger_out_order_labels, backfill_stock_txn_warehouse_id,
    _warehouse_scoped_txn_condition, LEDGER_ROW_LIMIT, REPORT_ROW_LIMIT, REPORT_EXPORT_BATCH_SIZE,
    _report_check_row_limit, _warn_report_row_limit, _sql_order_by, _service_build_ledger_report,
    _service_collect_ledger_rows, _purchase_order_item_query, _purchase_completed_receipts_subquery,
    _PURCHASE_EXECUTION_SORT_MAP, _service_build_material_purchase_report,
    _service_build_purchase_order_execution_report, _service_build_purchase_price_report,
    _build_purchase_summary_row, _service_build_supplier_purchase_report,
    _service_collect_purchase_order_execution_rows, _purchase_commitment_posted, _purchase_execution_row,
    _service_sql_paged_purchase_execution_report, _build_actual_purchase_in_by_material_report_service,
    _build_actual_purchase_in_by_supplier_report_service, _build_supplier_reconciliation_report_service,
    _append_customer_statement_row, _build_customer_reconciliation_report_service,
    _customer_statement_rows_service, _append_all_outbound_row, _build_all_outbound_detail_report_service,
    _build_summary_report, _sql_paged_summary_report, _month_start, _is_inbound_transaction,
    WAREHOUSE_MONTHLY_PRICED_REFERENCE_TYPES, _iter_month_starts, _month_end, _monthly_txn_price_map,
    _build_warehouse_monthly_report, _build_subcontract_report, _sql_paged_subcontract_report,
    _service_build_subcontract_fee_reconciliation_report, _build_requisition_variance_report,
    _build_requisition_report, _sql_paged_requisition_report, _service_build_return_quality_analysis_report,
    CATEGORY_FILTER_REPORTS, parse_report_category, report_category_clause, _TURNOVER_DEFINITION,
    build_inventory_turnover_report, turnover_filters, _MATERIAL_MOVEMENT_DEFINITION,
    _build_material_movement_report, _sql_paged_material_movement_report, _detail_unit_summary,
    _service_build_purchase_in_detail_report, _filtered_purchase_in_detail_query, _purchase_in_detail_columns,
    _purchase_in_detail_returned_subquery, _purchase_in_detail_row,
    _service_sql_paged_purchase_in_detail_report, _sql_paged_supplier_purchase_report,
    _sql_paged_material_purchase_report, _sql_paged_purchase_price_analysis_report, _report_payload,
    ReportInputs, _assemble_report,
)

(
    _ordinary_requisition_clause, _build_report_filters, _iter_report_export_batches, _report_export_truncation,
    _collect_report_export_rows, _build_report_excel_download, _inventory_columns,
    _sql_paged_inventory_analysis_report, _build_inventory_analysis_report, _collect_in_detail_rows,
    _collect_out_detail_rows, _collect_check_rows, _stock_txn_backfill_ready, _collect_ledger_rows,
    _collect_purchase_order_execution_rows, _build_inventory_report, _build_in_detail_report,
    _build_purchase_in_detail_report, _build_supplier_reconciliation_report,
    _build_actual_purchase_in_by_supplier_report, _build_actual_purchase_in_by_material_report,
    _customer_statement_rows, _build_customer_reconciliation_report, _build_all_outbound_detail_report,
    _build_out_detail_report, _build_requisition_detail_report, _build_other_out_detail_report,
    _build_check_report, _build_ledger_report, _build_purchase_order_execution_report,
    _build_supplier_purchase_report, _build_material_purchase_report, _build_purchase_price_report,
    _build_subcontract_fee_reconciliation_report, _build_return_quality_analysis_report, REPORT_BUILDERS,
    _sql_paged_in_detail_report, _sql_paged_purchase_in_detail_report, _sql_paged_out_detail_report,
    _sql_paged_check_report, _sql_paged_purchase_execution_report, _sql_paged_requisition_detail_report,
    _sql_paged_other_out_detail_report, SQL_PAGED_REPORT_BUILDERS, _build_report_payload,
) = _assemble_report(
    OutOrder, app,
    lambda: ReportInputs(
        LEDGER_ROW_LIMIT, REPORT_BUILDERS, REPORT_EXPORT_BATCH_SIZE, REPORT_ROW_LIMIT,
        SQL_PAGED_REPORT_BUILDERS, _OUT_DETAIL_REPORT_TYPES,
        _build_actual_purchase_in_by_material_report_service,
        _build_actual_purchase_in_by_supplier_report_service, _build_all_outbound_detail_report_service,
        _build_customer_reconciliation_report_service, _build_report_excel_download_service,
        _build_supplier_reconciliation_report_service, _collect_inventory_rows, _collect_ledger_rows,
        _collect_report_export_rows_service, _customer_statement_rows_service, _get_report_definition,
        _inventory_analysis_page, _inventory_columns, _iter_report_export_batches, _report_export_truncation,
        _report_export_truncation_service, _report_payload, _serialize_excel_value, _service_build_check_report,
        _service_build_in_detail_report, _service_build_inventory_report, _service_build_ledger_report,
        _service_build_material_purchase_report, _service_build_other_out_detail_report,
        _service_build_out_detail_report, _service_build_purchase_in_detail_report,
        _service_build_purchase_order_execution_report, _service_build_purchase_price_report,
        _service_build_report_filters, _service_build_requisition_detail_report,
        _service_build_return_quality_analysis_report, _service_build_subcontract_fee_reconciliation_report,
        _service_build_supplier_purchase_report, _service_collect_check_rows, _service_collect_in_detail_rows,
        _service_collect_ledger_rows, _service_collect_out_detail_rows,
        _service_collect_purchase_order_execution_rows, _service_inventory_columns,
        _service_sql_paged_check_report, _service_sql_paged_in_detail_report,
        _service_sql_paged_other_out_detail_report, _service_sql_paged_out_detail_report,
        _service_sql_paged_purchase_execution_report, _service_sql_paged_purchase_in_detail_report,
        _service_sql_paged_requisition_detail_report, _sql_paged_inventory_analysis_report,
        get_default_warehouse, get_system_setting_int, inventory_alert_enabled, price_dimension_enabled,
        sort_report_rows,
    ),
)


def _run_explicit_startup_maintenance():
    """显式服务启动专用。强禁用跳过所有维护，单独跳过升级仍执行兼容补建。"""
    # 各补建步骤的历史依据见 startup_controls.py。强禁用优先于单独跳过升级。
    _run_startup_db_maintenance(backfill_empty_warehouse_documents)
    _run_startup_db_maintenance(ensure_print_job_columns)
    _run_startup_db_maintenance(ensure_stock_transaction_warehouse_id_column)
    _run_startup_db_maintenance(ensure_inventory_check_columns)
    _run_startup_db_maintenance(ensure_sales_return_source_columns)
    _run_startup_db_maintenance(ensure_purchase_return_source_columns)
    _run_startup_db_maintenance(ensure_in_order_item_batch_columns)
    _run_startup_db_maintenance(ensure_opening_stock_doc_columns)
    _run_startup_db_maintenance(ensure_opening_stock_doc_table)
    _run_startup_db_maintenance(cleanup_dangling_opening_stock_transactions)
    _run_startup_db_maintenance(ensure_department_table)
    _run_startup_db_maintenance(ensure_outbound_department_columns)
    _run_startup_db_maintenance(ensure_material_status_column)
    _run_startup_db_maintenance(ensure_material_dedupe_unique_index)
    _run_startup_db_maintenance(ensure_excel_print_template_table)
    _run_startup_db_maintenance(ensure_builtin_excel_doc_templates)
    _run_startup_db_maintenance(ensure_builtin_print_workstation)
    _run_startup_db_maintenance(_ensure_default_print_templates_unconditional)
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

# 行与汇总口径统一收口在 services/reconciliation_reports.py，网页、导出、打印共用本组 builder。
from assembly.oversight_api import (
    _ai_data_retention_config, _ai_r17f01_apply_snapshot, _ai_r17f01_record_event,
    _route_ai_r17f01_take_snapshot, _ai_page_capability_denied_response, sqlite3, shutil, glob, Path,
    create_sqlite_online_backup, sales_status_label, sales_shipment_status_label, recalculate_sales_order,
    _has_active_product_sales_source, build_sales_outbound_draft, sales_outbound_remaining_check,
    sales_return_remaining_check, sync_sales_order_shipment, validate_sales_return_quantity,
    _require_report_warehouse, _sales_report_orders, _sales_report_filters_context, _document_row_revision,
    document_terms, line_terms, OversightInputs, _assemble_oversight,
)

(
    _ai_r17f01_take_snapshot,
) = _assemble_oversight(
    STOCK_COMPARE_EPSILON, _ai_analyze_out_order_anomalies, _ai_create_confirmed_document_draft,
    _ai_create_draft_from_extracted, _ai_document_confirm_allowed, _ai_draft_idempotency,
    _ai_inventory_health_report, _ai_record_document_attempt, _ai_record_document_job, _ai_replenishment_report,
    _ai_report_prices_visible, _build_order_share_pdf, _route_models, _wechat_helper_authorized, app, csrf,
    web_or_api_role_required,
    lambda: OversightInputs(
        AIAcceptanceDailySnapshot, _ai_allowed_user_ids, _ai_bc_acquire_lock, _ai_bc_query_human_confirmation,
        _ai_bc_query_lock, _ai_bc_query_retry_records, _ai_bc_release_lock, _ai_bc_save_human_confirmation,
        _ai_bc_save_retry_record, _ai_bc_update_human_confirmation, _ai_call_llm_document_extract,
        _ai_capability_allowed, _ai_data_retention_config, _ai_dr_delete_records, _ai_dr_query_expired,
        _ai_dr_query_logs, _ai_dr_save_log, _ai_f02_query_daily_counts, _ai_f02_query_daily_quality,
        _ai_f02_query_rollback_events, _ai_f02_query_rollout_info, _ai_f02_query_sample_lists,
        _ai_force_fallback, _ai_global_enabled, _ai_r17f01_apply_snapshot, _ai_r17f01_record_event,
        _ai_r17f01_take_snapshot, _ai_rollout_mode, _build_order_share_image, _wechat_share_output_dir,
        api_error, build_purchase_order_todo_summary, datetime, generate_order_no, inventory_alert_enabled,
        price_dimension_enabled,
    ),
)

# _normalize_html_template_content 与 _render_html_print_content 已迁入 services/document_print_context.py 并在上方重导出。
BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'backups')

# AI-CI-GREEN-004：同 UPLOAD_FOLDER，统一 exist_ok=True 消除并发导入竞态。
def _prepare_startup_files():
    """服务入口准备持久化文件，普通导入和只读预检不创建文件。"""
    _startup_files.prepare(app, BACKUP_DIR, UPLOAD_FOLDER, migrate_legacy_material_images)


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
