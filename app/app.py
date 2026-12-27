from flask import Flask, current_app, render_template, render_template_string, request, redirect, url_for, flash, jsonify, send_file, session, g, has_app_context, has_request_context, abort, Response, stream_with_context
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from flask_wtf.csrf import CSRFProtect, CSRFError, generate_csrf
from werkzeug.exceptions import HTTPException
from markupsafe import escape
from functools import partial, wraps
from datetime import datetime, date, time, timedelta
from urllib.parse import urlparse, urlencode
from sqlalchemy import case, func, false, literal, tuple_ as sa_tuple, update as sa_update, or_, select, union_all
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import joinedload, selectinload
import csv
import logging
import os
import secrets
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
from ai.routes import ai_bp
from ai.streaming import _ai_stream_messages, sse_event, stream_response_payload
# 业务域 Blueprint（试点：单位域）。模块内部对 app 级依赖采用延迟导入，避免循环依赖。
from routes.unit import unit_bp
# 供应商域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.supplier import register_supplier_routes
# 物料分类域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.category import register_category_routes
# 员工域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.employee import register_employee_routes
# 物料域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.material import register_material_routes
# 客户域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.customer import register_customer_routes
# 仓库域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.warehouse import register_warehouse_routes
# 部门域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.department import register_department_routes
# 合同域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.contract import register_contract_routes
# 备份域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.backup import register_backup_routes
# 审批中心域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.approval import register_approval_routes
# 手机端扫码域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.mobile import register_mobile_routes
# 微信分享域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.wechat_share import register_wechat_share_routes
# 期初库存域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.opening_stock import register_opening_stock_routes
# 标签模板/条码/二维码域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.label_barcode import register_label_barcode_routes
# 售后出库域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.after_sale_out import register_after_sale_out_routes
from routes.transfer import register_transfer_routes
# 销售（sales）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.sales import register_sales_routes
from routes.sales_quote import register_sales_quote_routes
from routes.sales_return import register_sales_return_routes
# 领料出库（requisition）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.requisition import register_requisition_routes
# 销售出库（out_order）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.out_order import _out_order_party_label, _out_order_title, register_out_order_routes
# 采购入库（in_order）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.in_order import _in_order_print_title, register_in_order_routes
# AI-WMS-FILTER-001: universal keyword-match option source for all filter inputs
from routes.options_api import register_options_routes
# 委外（subcontract）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.subcontract import register_subcontract_routes
# 物料清单（bom）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.bom import register_bom_routes
# 生产工单（work_order）域路由注册函数（register-on-app 模式）。
from routes.work_order import register_work_order_routes
# 轻 MRP（mrp）算料域路由注册函数（register-on-app 模式）。
from routes.mrp import register_mrp_routes
# 盘点（check）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.check import register_check_routes
# 采购订单（purchase_order）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.project_bom_operations import register_project_bom_operations
from routes.purchase_order import purchase_order_read_required, register_purchase_order_routes
from routes.purchase_order_lookup import register_purchase_order_lookup_routes
# 采购申请（purchase_request）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.purchase_request import register_purchase_request_routes
# 库存调整（adjustment）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.adjustment import register_adjustment_routes
# 全模块单据 Excel 模板打印路由（PRINT-TEMPLATE-F03 A2，统一 /{prefix}/<id>/print_excel）。
from routes.doc_print_excel import register_doc_print_excel_routes
# 系统设置（system_settings）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.system_settings import SystemSettingsActions, register_system_settings_routes
# 进程级健康检查（healthz）路由注册函数（register-on-app 模式，免认证、不查库）。
from routes.health import register_health_routes
# 用户/认证/管理员控制台/操作审计（user_auth）域路由注册函数（register-on-app 模式，endpoint 名不变）。
from routes.user_auth import register_user_auth_routes
# 报表（report）域路由注册函数（register-on-app 模式，endpoint 名不变，避免 url_for 改动）。
from routes.report import register_report_routes
# 原生/移动端 API + 通用数据查询（native_api）域路由注册函数（register-on-app 模式，endpoint 名不变）。
from routes.native_api import register_native_api_routes
# FIX-2026-10-10：_ai_stock_query_response / _ai_llm_parse_stock_intent 调用
# _voice_llm_chat，但该函数定义在 routes/native_api.py，app.py 此前未导入，
# 运行时 NameError → 查库存 500。94aa806 起 LLM 注入链路一直是坏的。
from routes.native_api import _voice_llm_chat


# 导出（export）域路由注册函数（register-on-app 模式，endpoint 名不变）。
from routes.export import register_export_routes
# 批量导入（batch_import）域路由注册函数（register-on-app 模式，endpoint 名不变）。
from routes.batch_import import register_batch_import_routes
# 库存查询（stock_query）域路由注册函数（register-on-app 模式，endpoint 名不变）。
from routes.stock_query import register_stock_query_routes
# 库存预警（inventory_alert）域路由注册函数（register-on-app 模式，endpoint 名不变）。
from routes.inventory_alert import register_inventory_alert_routes
# 标签打印（label）域路由注册函数（register-on-app 模式，endpoint 名不变）。
from routes.label import register_label_routes
from routes.print_queue import register_print_queue_routes
from routes.print_routing import register_print_routing_routes
# 打印告警（print_alerts）域路由注册函数（register-on-app 模式，endpoint 名不变）。
from routes.print_alerts import PrintAlertActions, register_print_alert_routes
from routes.print_template_editor import register_print_template_editor_routes
from routes.print_template_center import register_print_template_center_routes
# 待办单据（pending_documents）域路由注册函数（register-on-app 模式，endpoint 名不变）。
from routes.pending_documents import register_pending_documents_routes
# 单位/供应商导入导出（unit_supplier_import）域路由注册函数（register-on-app 模式，endpoint 名不变）。
from routes.unit_supplier_import import register_unit_supplier_import_routes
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
def _env_flag(name):
    return os.environ.get(name, '').strip().lower() in ('1', 'true', 'yes', 'on')

def startup_db_touch_disabled():
    """Disable startup database maintenance, including legacy repair hooks."""
    base_dir = os.path.dirname(__file__)
    no_touch_markers = (
        os.path.join(base_dir, 'WMS_NO_DB_TOUCH.flag'),
        os.path.join(base_dir, 'instance', 'WMS_NO_DB_TOUCH.flag'),
    )
    return (
        _env_flag('WMS_NO_DB_TOUCH')
        or any(os.path.exists(path) for path in no_touch_markers)
    )

def startup_db_upgrade_disabled():
    """Skip the main upgrade/bootstrap while retaining upgrade-only semantics."""
    return _env_flag('WMS_SKIP_STARTUP_DB_UPGRADE') or startup_db_touch_disabled()


def _run_startup_db_maintenance(callback):
    """Gate startup dispatch only; explicit maintenance calls remain usable."""
    if startup_db_touch_disabled():
        return None
    return callback()


def _resolve_sqlite_db_path(uri=None, instance_path=None):
    """解析SQLite文件路径（Repair task: AUDIT-FULL-20261016-001-F02）。

    返回None表示非SQLite或内存库；调用者必须跳过维护，不得回落默认生产库。
    """
    try:
        if uri is None:
            uri = app.config.get('SQLALCHEMY_DATABASE_URI') or ''
        if not uri.startswith('sqlite:///') or uri == 'sqlite:///:memory:':
            return None
        db_path = uri[len('sqlite:///'):]
        if not os.path.isabs(db_path):
            base = instance_path or app.instance_path
            db_path = os.path.normpath(os.path.join(base, db_path))
        return db_path.replace('\\', '/')
    except Exception:
        return None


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
_pending_secret_key = False
_pending_helper_token = False
_wh_token_file = None
if not app.config.get('SECRET_KEY'):
    # 未显式配置 SECRET_KEY 时，尝试从 instance/secret_key 文件读取持久化密钥；
    # 文件不存在则随机生成并写入，避免每次重启 session 失效，同时不依赖硬编码默认值。
    _secret_key_file = os.path.join(os.path.dirname(__file__), 'instance', 'secret_key')
    _persisted_key = None
    try:
        with open(_secret_key_file, 'r', encoding='utf-8') as _sk_f:
            _persisted_key = _sk_f.read().strip()
    except OSError:
        _persisted_key = None
    if _persisted_key and len(_persisted_key) >= 32:
        app.config['SECRET_KEY'] = _persisted_key
        app.logger.info('SECRET_KEY loaded from persistent storage')
    else:
        _new_key = secrets.token_hex(32)
        app.config['SECRET_KEY'] = _new_key
        _pending_secret_key = True

# WECHAT_HELPER_TOKEN 未显式配置时，同样从 instance/wechat_helper_token 读取或随机生成并持久化，
# 避免使用公开默认值导致微信助手接口可被任意访问
if not app.config.get('WECHAT_HELPER_TOKEN'):
    _wh_token_file = os.path.join(os.path.dirname(__file__), 'instance', 'wechat_helper_token')
    _persisted_wh_token = None
    try:
        with open(_wh_token_file, 'r', encoding='utf-8') as _wh_f:
            _persisted_wh_token = _wh_f.read().strip()
    except OSError:
        _persisted_wh_token = None
    if _persisted_wh_token and len(_persisted_wh_token) >= 16:
        app.config['WECHAT_HELPER_TOKEN'] = _persisted_wh_token
    else:
        _new_wh_token = secrets.token_hex(16)
        app.config['WECHAT_HELPER_TOKEN'] = _new_wh_token
        _pending_helper_token = True

log_level_name = str(app.config.get('LOG_LEVEL', 'INFO')).upper()
log_level = getattr(logging, log_level_name, logging.INFO)
log_formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(name)s - %(message)s')
log_folder = app.config.get('LOG_FOLDER')
log_file = app.config.get('LOG_FILE')
for handler in list(app.logger.handlers):
    if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
        app.logger.removeHandler(handler)

console_handler = logging.StreamHandler(sys.stdout)
console_handler.setFormatter(log_formatter)
console_handler.setLevel(log_level)
app.logger.addHandler(console_handler)

app.logger.setLevel(log_level)
app.logger.propagate = False

# AI_TASK: AI-R05
# 挂载日志安全过滤器：自动脱敏 API Key / Bearer token / base64 图片 / 完整敏感原文
# 验收硬性要求：日志不得泄露密钥或完整敏感原文
try:
    from ai.security import SafeLogFilter
    _safe_log_filter = SafeLogFilter()
    app.logger.addFilter(_safe_log_filter)
    for _h in app.logger.handlers:
        _h.addFilter(_safe_log_filter)
except Exception as _safe_filter_exc:  # noqa: BLE001 - 脱敏过滤器加载失败不阻塞启动
    app.logger.warning(f'SafeLogFilter 加载失败，日志脱敏未启用: {_safe_filter_exc}')

# Log active configuration
app.logger.info("Flask config loaded: env=%s, DEBUG=%s", env, app.config.get('DEBUG'))

from request_timing import init_request_timing
init_request_timing(app)

from doc_print_excel import ensure_builtin_excel_doc_templates  # noqa: E402
from local_print_agent import ensure_builtin_print_workstation  # noqa: E402

if env == 'production':
    if not app.config.get('SESSION_COOKIE_SECURE'):
        # 能走到这里说明已通过 validate_production_security_config 的显式放行
        # （WMS_ALLOW_INSECURE_COOKIE=1），升级为高危告警并点名放行依据。
        app.logger.critical(
            '[SECURITY] SESSION_COOKIE_SECURE=False in production with explicit '
            'WMS_ALLOW_INSECURE_COOKIE=1 opt-in: session cookies transmitted over '
            'HTTP in plaintext (high risk, trusted intranet only). '
            'Set SESSION_COOKIE_SECURE=true and deploy behind HTTPS to remove this alert '
            '(AUDIT-2026-09-13-003 / BUG-2026-09-19-003).'
        )
    if not app.config.get('WTF_CSRF_ENABLED', True):
        app.logger.error(
            '[SECURITY] CSRF protection is DISABLED in production (WMS_DISABLE_CSRF is set). '
            'This exposes all state-changing endpoints to CSRF attacks. '
            'Unset WMS_DISABLE_CSRF immediately.'
        )

# CSRF
csrf = CSRFProtect(app)

# Uploads
UPLOAD_FOLDER = app.config.get('UPLOAD_FOLDER', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'uploads'))
# AI-CI-GREEN-004：必须用 exist_ok=True，不能写成 `if not exists: makedirs()`。
# 后者是典型的 TOCTOU 竞态：CI 里 verify_*.py 以 4 路并发各起一个进程导入本模块，
# 两个进程可能**同时**通过 os.path.exists 检查，随后一个建成、另一个抛
# FileExistsError 直接把 conftest 导入打断（实测报错：
#   app/app.py:2873 os.makedirs(UPLOAD_FOLDER) -> FileExistsError: File exists）。
# 本地跑不出来是因为工作区目录早已存在，竞态窗口不存在——所以这是**只在 CI 复现**的缺陷。
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
# 静态资源缓存破坏：业务 JS/CSS 的 mtime 拼成版本号，
# 文件一旦修改，base.html 引用的 ?v= 即变化，浏览器立即获取新版本
# （Flask 静态文件默认缓存 12 小时，固定版本号会导致修复无法及时到达用户）
#
# AI-WMS-FILTER-004：原清单只有 app.js / api.js / custom.css，
# quick-select.js 的修复改完、服务器文件也更新了，?v= 版本号却纹丝不动，
# 浏览器一直拿缓存里的旧 JS，用户侧表现就是「改了但完全没生效」。
# 遍历业务 JS/CSS（包括按页拆分的子目录，排除第三方压缩库）。
_STATIC_VERSION_EXCLUDE = ('xlsx.full.min.js',)


def _compute_static_version():
    static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
    watch = ['js/app.js', 'js/api.js', 'js/quick-select.js', 'css/custom.css']
    for folder, suffix in (('js', '.js'), ('css', '.css')):
        for directory, subdirs, names in os.walk(os.path.join(static_dir, folder)):
            subdirs.sort()
            for name in sorted(names):
                if not name.endswith(suffix) or name in _STATIC_VERSION_EXCLUDE:
                    continue
                rel = os.path.relpath(os.path.join(directory, name), static_dir).replace(os.sep, '/')
                if rel not in watch:
                    watch.append(rel)
    mtimes = []
    max_mtime = 0
    for rel in watch:
        try:
            mt = int(os.path.getmtime(os.path.join(static_dir, rel)))
            mtimes.append(f'{rel}:{mt}')
            if mt > max_mtime:
                max_mtime = mt
        except OSError:
            continue
    if not mtimes:
        return '1.0.0'
    import hashlib as _hashlib
    digest = _hashlib.sha256('|'.join(mtimes).encode('utf-8')).hexdigest()[:12]
    return f'{max_mtime}-{digest}'

_ASSET_VERSION_CACHE = {}


def _compute_asset_version(filename):
    """按单个静态文件 mtime+size 生成 10 位独立短哈希（避免改单文件导致全站缓存失效）。"""
    rel = (filename or '').lstrip('/').replace('\\', '/')
    if not rel:
        return app.config.get('STATIC_VERSION', '1.0.0')
    static_root = app.static_folder or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
    target = os.path.join(static_root, rel)
    try:
        st = os.stat(target)
        sig = (int(st.st_mtime), int(st.st_size))
    except OSError:
        return app.config.get('STATIC_VERSION', '1.0.0')
    cached = _ASSET_VERSION_CACHE.get(rel)
    if cached and cached[0] == sig:
        return cached[1]
    import hashlib as _hashlib
    digest = _hashlib.sha256(f'{rel}:{sig[0]}:{sig[1]}'.encode('utf-8')).hexdigest()[:10]
    _ASSET_VERSION_CACHE[rel] = (sig, digest)
    return digest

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

_original_drop_all = getattr(db.drop_all, "_wms_original_drop_all", db.drop_all)

def guarded_drop_all(*args, _orig=_original_drop_all, **kwargs):
    if not app.config.get('TESTING') or app.config.get('SQLALCHEMY_DATABASE_URI') != 'sqlite:///:memory:':
        raise RuntimeError('Refusing db.drop_all outside testing in-memory database')
    # 重建测试 schema 前释放旧 ORM 对象及登录缓存，避免跨用例复用已删除行。
    g.pop('_login_user', None)
    db.session.remove()
    return _orig(*args, **kwargs)
db.drop_all = guarded_drop_all
guarded_drop_all._wms_original_drop_all = _original_drop_all

# 在 db.init_app 之后导入 AI 模型,确保 db 已初始化
from ai.models import AIConversation, AIMessage, AIFeedback, AIConfirmation

from sqlite_startup import _remove_backup_with_sidecars


def backup_sqlite_on_startup():
    if app.config.get('TESTING'):
        return
    if (os.environ.get('WMS_SKIP_STARTUP_BACKUP') or '').strip().lower() in ('1', 'true', 'yes'):
        return
    resolved = _resolve_sqlite_db_path()
    if not resolved:
        return
    db_path = Path(resolved).resolve()
    if runtime_guard.server_database_lease_active() and not runtime_guard.server_database_lease_active(db_path):
        raise RuntimeError('启动备份目标与当前数据库租约不一致')
    if not db_path.exists() or db_path.stat().st_size == 0:
        return
    backup_dir = Path(app.config.get('BACKUP_FOLDER') or Path(__file__).resolve().parent / 'backups')
    backup_dir.mkdir(parents=True, exist_ok=True)
    # BUG-2026-10-17-012-F05：启动备份必须防抖。2026-10-17 实测 37 秒内
    # 启动了 10 次、每次都全库复制，把此前正常快照全部挤出保留窗口。
    interval = _startup_backup_interval_seconds()
    existing = sorted(backup_dir.glob('auto_startup_*.db'),
                      key=lambda path: path.stat().st_mtime, reverse=True)
    if existing and interval:
        age = datetime.now().timestamp() - existing[0].stat().st_mtime
        if age < interval:
            app.logger.info('Startup database backup skipped: latest is %.0fs old (< %ss)',
                            age, interval)
            return
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    backup_path = backup_dir / f'auto_startup_{timestamp}.db'
    try:
        from sqlite_snapshot import create_snapshot
        create_snapshot(db_path, backup_path)
        try:
            keep = max(1, int(os.environ.get('WMS_STARTUP_BACKUP_KEEP', '10')))
        except (TypeError, ValueError):
            keep = 10
        backups = sorted(backup_dir.glob('auto_startup_*.db'),
                         key=lambda path: path.stat().st_mtime, reverse=True)
        for old_backup in backups[keep:]:
            _remove_backup_with_sidecars(old_backup)
        app.logger.info('Startup database backup created: %s', backup_path.name)
    except Exception:
        app.logger.exception('Startup database backup failed; earlier backups preserved')

# 启动期防抖备份已下沉至显式启动入口（run_server.py:main / app.py __main__），
# 避免纯 `import app` 读库写盘产生副作用。

# Login management
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message = '请先登录后再继续'
login_manager.login_message_category = 'warning'
login_manager.session_protection = 'basic'
app.register_blueprint(ai_bp)

# 阶段1：AI v2 兼容层（使用新 Provider + 工具模块）
from ai.v2_routes import register_ai_v2_routes
register_ai_v2_routes(app, decrypt_setting=lambda stored: _secret_decrypt(stored))

# 业务域 Blueprint（试点）：单位域。url_prefix='' 保持原 URL 路径不变。
app.register_blueprint(unit_bp)
# AI 反馈域路由：AI-FEEDBACK-LOOP-001 待修清单页（admin 只读，无 LLM）。
from routes.ai_feedback import ai_feedback_bp
app.register_blueprint(ai_feedback_bp)
# 单据 OCR 导出 Excel：FEATURE-2026-10-08-EXCEL（拍照→提取→xlsx 下载）。
from routes.ai_excel import ai_excel_bp, configure_ocr_excel_actions, OcrExcelActions
configure_ocr_excel_actions(
    app,
    OcrExcelActions(
        bearer_user=lambda: get_bearer_user(),
        llm_configured=lambda: _ai_llm_configured(),
        vision_enabled=lambda: _ai_llm_vision_enabled(),
        call_vision=lambda *a, **kw: _ai_call_llm_vision(*a, **kw),
    ),
)
app.register_blueprint(ai_excel_bp)
# FEATURE-2026-10-08-EXCEL：App 原生端走 Bearer Token（无 CSRF token），
# 豁免导出接口的 CSRF 检查；权限由 _web_or_api_role_required 独立校验。
csrf.exempt(app.view_functions['ai_excel.api_document_ocr_excel'])
# 供应商域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_supplier_routes(app)
# 进程级健康检查：/healthz 免认证探活端点（F1.4），注册于最前，业务路由加载失败不影响其语义。
register_health_routes(app)
# 物料分类域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_category_routes(app)
# 员工域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_employee_routes(app)
# 物料域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_material_routes(
    app,
    MAX_REASONABLE_PRICE=MAX_REASONABLE_PRICE,
    MAX_REASONABLE_STOCK=MAX_REASONABLE_STOCK,
    _save_material_image_from_url=lambda *a, **kw: _save_material_image_from_url(*a, **kw),
    _search_material_images_online=lambda *a, **kw: _search_material_images_online(*a, **kw),
    # Route registration takes an operation reference; index work belongs to confirmed merge.
    ensure_material_dedupe_unique_index=ensure_material_dedupe_unique_index,
    find_material_dedupe_conflicts=lambda *a, **kw: find_material_dedupe_conflicts(*a, **kw),
    merge_material_duplicates=lambda *a, **kw: merge_material_duplicates(*a, **kw),
)
# 客户域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_customer_routes(app)
# 仓库域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_warehouse_routes(app)
# 部门域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_department_routes(app)
# 合同域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_contract_routes(app)
# 备份域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_backup_routes(
    app,
    format_file_size=lambda size: format_file_size(size),
    create_sqlite_online_backup=lambda source, dest: create_sqlite_online_backup(source, dest),
)
# 审批中心域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_approval_routes(app)
# 手机端扫码域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_mobile_routes(
    app,
    _ai_call_llm_vision=lambda *a, **kw: _ai_call_llm_vision(*a, **kw),
    _ai_llm_configured=lambda *a, **kw: _ai_llm_configured(*a, **kw),
    _ai_llm_vision_enabled=lambda *a, **kw: _ai_llm_vision_enabled(*a, **kw),
    _asr_call_tokenhub=lambda *a, **kw: _asr_call_tokenhub(*a, **kw),
    get_android_apk_paths=lambda: ANDROID_APK_PATHS,
    get_mobile_scan_modes=lambda: MOBILE_SCAN_MODES,
)

# 这些端点接受不携带 CSRF 的 Bearer 请求，双通道鉴权会另行验证网页会话的 CSRF。
for _endpoint in (
    'mobile_scan_submit', 'mobile_check_scan_void', 'mobile_scan_batch_draft',
    'mobile_scan_draft_confirm', 'mobile_recognize_material', 'mobile_asr',
    'mobile_material_archive_upload', 'mobile_material_archive_delete_image',
):
    csrf.exempt(app.view_functions[_endpoint])
# 微信分享域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_wechat_share_routes(
    app,
    _wechat_share_helper_url_allowed=lambda url: _wechat_share_helper_url_allowed(url),
    _wechat_share_get_helper_health=lambda *a, **kw: _wechat_share_get_helper_health(*a, **kw),
    _wechat_share_output_dir=lambda *a, **kw: _wechat_share_output_dir(*a, **kw),
    _wechat_share_send_image=lambda *a, **kw: _wechat_share_send_image(*a, **kw),
    _wechat_share_send_wecom=lambda *a, **kw: _wechat_share_send_wecom(*a, **kw),
    format_file_size=lambda *a, **kw: format_file_size(*a, **kw),
    run_wechat_share_for_today=lambda *a, **kw: run_wechat_share_for_today(*a, **kw),
)
# 期初库存域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_opening_stock_routes(app)
# 标签模板/条码/二维码域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_label_barcode_routes(app)
# 售后出库域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_after_sale_out_routes(app)
# 调拨（transfer）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_transfer_routes(app)
# 销售（sales）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_sales_routes(app)
register_sales_quote_routes(app)
register_sales_return_routes(app)
# 领料出库（requisition）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_requisition_routes(app)
# 销售出库（out_order）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
from ai.legacy import AssistantEndpoints

# AI-C01 绑定操作而非策略结果，保留每次请求的实时价格、灰度与身份检查。
app.extensions['wms_assistant'] = AssistantEndpoints(
    check_draft=lambda message, context: _ai_draft_check_response(message, context),
    assistant=lambda payload: _ai_handle_warehouse_assistant_request(payload),
    stream=lambda payload: _ai_handle_chat_stream_request(payload),
)
app.extensions['wms_ai_prices_visible'] = lambda: _ai_report_prices_visible()
app.extensions['wms_ai_rollout_allowed'] = lambda capability, role, uid: _ai_capability_allowed_by_rollout(
    capability, role, uid,
)
from ai.read_answers import ReadAnswers

app.extensions['wms_ai_can_query'] = lambda capability: _ai_capability_allowed(capability)
app.extensions['wms_ai_inventory_page'] = lambda *args, **kw: _sql_paged_inventory_analysis_report(*args, **kw)
app.extensions['wms_ai_consumption'] = lambda *args, **kw: _ai_analysis_consumption_trend(*args, **kw)
app.extensions['wms_ai_setting_int'] = lambda key, default: get_system_setting_int(key, default)
app.extensions['wms_read_answers'] = ReadAnswers(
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
app.extensions['wms_order_ai_configured'] = lambda: _ai_llm_configured()
app.extensions['wms_order_ai_chat'] = lambda prompt: _ai_call_llm_chat(prompt)
register_out_order_routes(app)
# 采购入库（in_order）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
app.extensions['wms_share_completed_receipt'] = lambda *a, **kw: _async_wechat_share_on_complete(*a, **kw)
register_in_order_routes(
    app,
    _ai_call_llm_chat=lambda *a, **kw: _ai_call_llm_chat(*a, **kw),
    _ai_llm_configured=lambda *a, **kw: _ai_llm_configured(*a, **kw),
)
# AI-WMS-FILTER-001: universal keyword-match option source
register_options_routes(app)
# 委外（subcontract）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_subcontract_routes(app)
# 物料清单（bom）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_bom_routes(app)
# 生产工单（work_order）域路由：register-on-app 模式，在此注册。
register_work_order_routes(app)
# 轻 MRP（mrp）域路由：register-on-app 模式，在此注册。
register_mrp_routes(app)
# 盘点（check）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_check_routes(app)
# 采购订单（purchase_order）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_purchase_order_routes(app)
# 采购申请（purchase_request）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_purchase_request_routes(app)
# 库存调整（adjustment）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_adjustment_routes(app)
# 全模块单据 Excel 模板打印路由：/check|transfer|requisition|purchase_order|sales|
# adjustment|subcontract(_issue|_receive)|after_sale_out/<id>/print_excel + 模板列表 JSON。
register_doc_print_excel_routes(app)
# 系统设置（system_settings）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_system_settings_routes(
    app,
    actions=SystemSettingsActions(
        definitions=lambda: SYSTEM_SETTING_DEFINITIONS,
        encrypt=lambda value: _secret_encrypt(value),
        encryption_error=lambda: SecretEncryptionError,
        llm_configured=lambda *a, **kw: _ai_llm_configured(*a, **kw),
        llm_endpoint=lambda *a, **kw: _ai_llm_endpoint(*a, **kw),
        llm_model=lambda *a, **kw: _ai_llm_model(*a, **kw),
        llm_test_vision=lambda *a, **kw: _ai_test_llm_vision(*a, **kw),
        llm_call_intent=lambda *a, **kw: _ai_call_llm_intent(*a, **kw),
        init_confirm_phrase=lambda: INIT_CONFIRM_PHRASE,
        init_business_data=lambda *a, **kw: _init_business_data_keep_users_and_settings(*a, **kw),
    ),
)
# 报表（report）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_report_routes(
    app,
    _ai_call_llm_chat=lambda *a, **kw: _ai_call_llm_chat(*a, **kw),
    _ai_llm_configured=lambda *a, **kw: _ai_llm_configured(*a, **kw),
    _build_report_excel_download=lambda *a, **kw: _build_report_excel_download(*a, **kw),
    _build_report_filters=lambda *a, **kw: _build_report_filters(*a, **kw),
    _build_report_payload=lambda *a, **kw: _build_report_payload(*a, **kw),
    _collect_report_export_rows=lambda *a, **kw: _collect_report_export_rows(*a, **kw),
    _serialize_excel_value=lambda *a, **kw: _serialize_excel_value(*a, **kw),
    build_report_dashboard_context=lambda *a, **kw: build_report_dashboard_context(*a, **kw),
)
# 导出（export）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_export_routes(app)
# 批量导入（batch_import）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_batch_import_routes(app)
# 库存查询（stock_query）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_stock_query_routes(app)
# 库存预警（inventory_alert）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_inventory_alert_routes(app)
# 标签打印（label）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_label_routes(app)
register_print_queue_routes(app)
register_print_routing_routes(app)
# 打印告警（print_alerts）域路由：PRINT-ROUTING-F01-P7，失败/滞留/离线告警与列表页。
register_print_alert_routes(
    app,
    actions=PrintAlertActions(
        share_config=lambda: _wechat_share_default_config(),
        share_image=lambda *a, **kw: _wechat_share_send_image(*a, **kw),
        share_font=lambda *a, **kw: _share_image_font(*a, **kw),
        share_output_dir=lambda: _wechat_share_output_dir(),
    ),
)
register_print_template_editor_routes(
    app,
    build_report_payload=lambda *a, **kw: _build_report_payload(*a, **kw),
)
register_print_template_center_routes(
    app,
    build_report_payload=lambda *a, **kw: _build_report_payload(*a, **kw),
)
# 待办单据（pending_documents）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_pending_documents_routes(app)
# 单位/供应商导入导出（unit_supplier_import）域路由：register-on-app 模式，在此注册，endpoint 名与 app.py 原实现一致。
register_unit_supplier_import_routes(app)


# 备份与微信分享路由共用该展示函数，沿用启动时注册的延迟回调。
from utils import format_file_size


MAX_LOGIN_FAILURES = 5
ACCOUNT_LOCK_MINUTES = 30
# F2.2 / S3：单 IP 每分钟登录失败上限（跨账号，进程内滑动窗口，见 app/rate_limit.py）。
# 用于防单 IP 扫号；WMS_LOGIN_IP_RATE_LIMIT 可覆盖，<=0 关闭。
LOGIN_IP_RATE_LIMIT_PER_MINUTE = int(os.environ.get('WMS_LOGIN_IP_RATE_LIMIT', '20') or 20)

@app.after_request
def apply_security_headers(response):
    for header, value in app.config.get('SECURITY_HEADERS', {}).items():
        response.headers.setdefault(header, value)
    from services.material_form_policy import apply_material_script_policy
    apply_material_script_policy(response)

    if request.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'public, max-age=31536000'
        response.headers.pop('Pragma', None)
        response.headers.pop('Expires', None)
        return response

    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response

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

SYSTEM_SETTING_DEFINITIONS = {
    setting['key']: setting
    for group in SYSTEM_SETTING_GROUPS
    for setting in group['settings']
}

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

register_system_setting_groups(SYSTEM_SETTING_GROUPS, SYSTEM_SETTING_DEFINITIONS)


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


@app.context_processor
def inject_query_helpers():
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
        return f"{url_for('static', filename=filename)}?v={_compute_asset_version(filename)}"

    return {
        'document_revision': page_revision(),
        'filtered_detail_url': filtered_detail_url,
        'filtered_list_return': filtered_list_return,
        'url_with_query': url_with_query,
        'static_asset_url': static_asset_url, 'static_asset_version': _compute_asset_version,
        'other_order_navigation': _other_order_navigation,
        'inventory_alert_enabled': inventory_alert_enabled(),
        'location_management_enabled': location_management_enabled(),
        'batch_management_enabled': get_system_setting_bool('batch_management_enabled'),
        'price_dimension_enabled': price_dimension_enabled(),
        'sales_source_required': sales_outbound_requires_order(),
        'material_code_editable': material_code_editable(),
        # WMS-AI-DEGRADE-001：AI 浮窗「本地规则模式」标识（大模型未配置/不可用时为 False）
        'ai_llm_active': _ai_llm_configured(),
        # AI-C01-FIX-ROLE-UI-001-F01: keep the existing page decision for menu visibility.
        # Menu visibility uses the page permission decision without writing access audits.
        'ai_menu_capabilities': {capability: _ai_capability_allowed(capability, source='page', audit=False)
                                 for capability in ('replenishment_planning', 'replenishment_smart', 'inventory_health', 'supplier_evaluation', 'location_recommendation', 'demand_forecast')},
        'now': datetime.now(),
        # BUG-2026-07-28-011 修复：登录页模板用得到
        'max_login_failures': max_login_failures,
        'account_lock_minutes': account_lock_minutes,
    }

@app.before_request
def block_location_modules_when_disabled():
    """Keep core transfer/adjustment available when location control is off.

    Location management controls location-level validation only; it must not
    disable warehouse-level transfer or inventory adjustment workflows.
    """
    return None

@app.before_request
def refresh_session_lifetime():
    """滑动会话过期时间：每次业务请求刷新会话，公开静态资源跳过避免触发数据库 load_user。"""
    if request.endpoint == 'static' and not (request.path or '').startswith('/static/uploads/print_templates/'):
        return None
    if current_user.is_authenticated and session.permanent:
        session.permanent = True  # 触发 Flask 重新计算过期时间

@app.before_request
def enforce_initial_password_change():
    # AUD-022：收窄强制改密豁免名单，移除 17 个业务打印路由，
    # 仅保留登录/退出/改密/CSRF 刷新/静态资源，避免未改初始弱口令时泄露单据与单价。
    EXEMPT_ENDPOINTS = {
        'static', 'login', 'change_own_password', 'logout', 'api_csrf_refresh',
    }
    if request.endpoint in EXEMPT_ENDPOINTS:
        return None
    if current_user.is_authenticated and getattr(current_user, 'must_change_password', False):
        if request.path.startswith('/api/') or request.is_json:
            return jsonify({'status': 'error', 'msg': '请先修改初始密码', 'redirect': url_for('change_own_password')}), 403
        return redirect(url_for('change_own_password'))
    return None

# BUG-2026-07-29-007: URL 查询参数长度限制
# 防止超长查询串（>2KB）被静默接受。Werkzeug 默认 8KB 限制太宽松，
# 业务侧 2KB 已经足够任何合理条件组合。返回 414 URI Too Long。
QUERY_STRING_MAX_LENGTH = 2048

@app.before_request
def limit_query_string_length():
    if len(request.query_string) > QUERY_STRING_MAX_LENGTH:
        return api_error(f'查询参数过长（{len(request.query_string)} > {QUERY_STRING_MAX_LENGTH} 字节）', code=414)
    return None


from core.auth import _resolve_bearer_user_silent


# AUD-010：低权限（user/viewer）允许访问的公共/非商业只读路径前缀与端点（其余商业单据/报表/导出/打印/录入页统一拒绝）
_LOW_PRIV_ALLOWED_ENDPOINTS = frozenset({
    'static', 'login', 'logout', 'change_own_password', 'edit_my_profile',
    'api_csrf_refresh', 'index', 'favicon', 'health', 'health_check',
    'print_templates', 'download_builtin_print_template', 'create_blank_print_template',
    'upload_print_template', 'download_print_template', 'print_template_name_action',
    'in_order_print_template_list', 'add_in_order_print_template',
    'out_order_print_template_list', 'add_out_order_print_template',
    'global_print_template_editor_page', 'global_print_template_grid_read',
    'global_print_template_grid_write', 'global_print_template_preview_data',
    'in_order_print_template_editor_page', 'in_order_print_template_grid_read',
    'in_order_print_template_grid_write', 'in_order_print_template_preview_data',
    'out_order_print_template_editor_page', 'out_order_print_template_grid_read',
    'out_order_print_template_grid_write', 'out_order_print_template_preview_data',
    'doc_print_templates_json',
})

# AUD-010：低权限（user/viewer）严禁访问的商业数据批量导出与移动端商业单据拉库接口
_LOW_PRIV_FORBIDDEN_EXPORT_PATHS = (
    '/customer/export', '/supplier/export', '/employee/export',
    '/sales/export', '/purchase_order/export', '/in_order/export',
    '/out_order/export', '/subcontract/export', '/material/export',
    '/api/share_pdf/', '/api/share_image/',
    '/api/mobile/in_order/', '/api/mobile/out_order/',
    '/api/mobile/purchase_order/', '/api/mobile/sales/', '/api/mobile/subcontract/',
)

# user（普通最低权限）额外禁访商业单价/月结财务成本报表
_USER_FORBIDDEN_REPORT_PREFIXES = (
    '/sales/price_analysis', '/report/view/warehouse_monthly',
    '/report/api/warehouse_monthly', '/report/view/purchase_',
    '/report/api/purchase_',
)

# 跨岗商业导出与采购/销售合同主路径隔离（不误伤既有只读追踪视图与下拉联想 API）
_ROLE_FORBIDDEN_EXPORT_PREFIXES = {
    'sales': ('/purchase_order/export', '/supplier/export', '/purchase_order'),
    'purchase': ('/sales/export', '/customer/export'),
    'production': ('/sales/export', '/customer/export', '/purchase_order/export', '/supplier/export'),
}


@app.before_request
def enforce_read_only_role():
    """AI-WMS-FINANCE-ROLE / AUD-010 / AUD-022：只读角色写总闸 + Bearer 只读总闸 + 商业敏感域读隔离。"""
    if request.endpoint == 'static' and not (request.path or '').startswith('/static/uploads/print_templates/'):
        return None
    from flask import g
    _bearer_resolver = globals().get('_resolve_bearer_user_silent')
    try:
        is_web_auth = bool(current_user and current_user.is_authenticated)
        actor = current_user if is_web_auth else (_bearer_resolver() if callable(_bearer_resolver) else None)
    except Exception:
        # 兼容测试环境中 db.session.remove() 后残留的脱管 _login_user
        if hasattr(g, '_login_user'):
            delattr(g, '_login_user')
        actor = _bearer_resolver() if callable(_bearer_resolver) else None
    if actor is None:
        return None
    try:
        if not getattr(actor, 'is_authenticated', True):
            return None
        role = getattr(actor, 'role', None)
    except Exception:
        role = getattr(actor, '__dict__', {}).get('role')
    if role == 'admin':
        return None
    endpoint = request.endpoint or ''
    path = request.path or ''

    # 1. 登录/退出/改密/模板在线编辑等公共端点放行（注意：模板设默认与删除已移出此白名单）
    if endpoint in READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS:
        return None

    # 2. AUD-010：商业导出、敏感报表、分享与移动端商业单据隔离
    def _deny_response(msg):
        if wants_json_error_response() or path.startswith(('/api/', '/mobile/api/', '/report/api/')):
            return jsonify({'status': 'error', 'msg': msg}), 403
        flash(msg, 'danger')
        return redirect(url_for('index'))

    is_ro = is_read_only_role(role)
    is_write_restricted = role in WRITE_RESTRICTED_ROLES

    _low_allowed = globals().get('_LOW_PRIV_ALLOWED_ENDPOINTS', ())
    _low_forbidden_exports = globals().get('_LOW_PRIV_FORBIDDEN_EXPORT_PATHS', ())
    _user_forbidden_reports = globals().get('_USER_FORBIDDEN_REPORT_PREFIXES', ())
    _role_forbidden_exports = globals().get('_ROLE_FORBIDDEN_EXPORT_PREFIXES', {})

    if is_write_restricted and not is_ro and request.method in ('GET', 'HEAD', 'OPTIONS'):
        # 普通业务请求按原角色和端点授权，不得因附带 ptoken 查询参数放宽读/导出隔离；
        # 匿名合法打印代理在上方 actor is None 处交由 utils.print_token_or_login_required 专用验签绑定。
        if endpoint not in _low_allowed:
            if any(
                path == p or path.startswith(p if p.endswith('/') else p + '/') or path.startswith(p + '_')
                for p in _low_forbidden_exports
            ):
                return _deny_response('当前账号没有权限访问该业务数据')
            if role == 'user' and any(path == p or path.startswith(p) for p in _user_forbidden_reports):
                return _deny_response('当前账号没有权限查看商业财务报表')

    if role in _role_forbidden_exports and request.method in ('GET', 'HEAD', 'OPTIONS'):
        if not path.startswith('/api/'):
            for forbidden in _role_forbidden_exports[role]:
                if path == forbidden or path.startswith(forbidden + '/') or path.startswith(forbidden + '_'):
                    if not path.endswith('/api/search'):
                        return _deny_response('当前岗位没有权限访问该业务模块')

    if not is_ro and not is_write_restricted:
        return None

    # 财务只读角色的管理类页面拒绝
    if is_ro and read_only_path_denied():
        return _deny_response('当前账号没有权限访问该页面')
    # GET/HEAD/OPTIONS 不改数据，放行
    if request.method in ('GET', 'HEAD', 'OPTIONS'):
        return None
    # 改自己的密码、退出登录，以及"查询/导出"这类不落库的 POST 仍然放通
    if endpoint in READ_ONLY_ALLOWED_POST_ENDPOINTS:
        return None
    # viewer/user 在自带角色/能力/灰度审计门禁或非计费辅助的 AI/媒体端点交由路由自身校验与审计
    if is_write_restricted and not is_ro and endpoint in WRITE_RESTRICTED_SELF_GATED_ENDPOINTS:
        return None
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': READ_ONLY_DENY_MSG}), 403
    flash(READ_ONLY_DENY_MSG, 'danger')
    return redirect(request.referrer or url_for('index'))

# Error handlers
from core.responses import _db_safe_rollback

@app.errorhandler(404)
def not_found(e):
    """404错误处理"""
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': '请求的资源不存在'}), 404
    return render_template('404.html'), 404

@app.errorhandler(405)
def method_not_allowed(e):
    """405错误处理"""
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': '请求方式不被允许'}), 405
    return render_template('405.html'), 405

@app.errorhandler(CSRFError)
def handle_csrf_error(e):
    """CSRF 错误处理

    WMS-BUG-2026-07-30-003：用户停留超过 30 分钟后点登录或提交表单，
    旧版本直接渲染 csrf_error.html 并显示"5 秒后自动刷新"，但 5 秒倒计时结束后
    浏览器会携带**同一个已过期的 csrftoken cookie**重新发起请求，循环失败，
    用户无法继续操作。
    修复：根据请求路径和 referrer 智能重定向，让浏览器拿到新 csrftoken 再操作。
    """
    _db_safe_rollback()
    msg = '请求已过期或缺少安全令牌，请刷新页面后重试'
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': msg}), 400

    # 业务路径智能跳转
    try:
        target = None
        if request.method == 'POST':
            path = (request.path or '').rstrip('/')
            # 1) 登录页 POST 失败：直接重定向到 GET /login，让浏览器重新拿到 csrftoken
            if path == '/login' or path.endswith('/login'):
                target = url_for('login')
            # 2) 修改密码页 POST 失败：跳到 change_own_password（保持 next）
            elif path.endswith('/user/change_password'):
                target = url_for('change_own_password')
            # 3) 其他业务 POST：回首页（清掉旧 token，让下一个 GET 拿新 token）
            else:
                target = url_for('index')
        if target:
            # 用 redirect 而不是 render，避免浏览器在原 POST URL 上再次提交
            resp = redirect(target)
            # 强制覆盖 csrftoken cookie，使下一次 GET 拿到新 token
            resp.set_cookie('csrf_token', '', expires=0, path='/')
            return resp, 302
    except Exception:
        app.logger.exception('handle_csrf_error 智能重定向失败，回退到错误页')

    try:
        return render_template('csrf_error.html'), 400
    except Exception:
        return msg, 400

@app.errorhandler(500)
def internal_error(e):
    """500错误处理"""
    app.logger.error(f"500 Error: {str(e)}")
    # BUG-2026-08-05-005: 连接已损坏时 rollback 可能再次抛错，异常会逃出 Flask，
    # waitress 直接返回纯文本 "Internal Server Error"，前端 r.json() 解析失败。
    _db_safe_rollback()
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': '服务器内部错误'}), 500
    return '服务器内部错误，请稍后重试', 500

@app.errorhandler(Exception)
def handle_exception(e):
    """全局异常处理"""
    if isinstance(e, WarehouseIdentityError):
        _db_safe_rollback()
        return api_error(str(e))
    if isinstance(e, HTTPException):
        if wants_json_error_response():
            return jsonify({'status': 'error', 'msg': e.description or e.name}), e.code
        return e

    import traceback
    error_trace = traceback.format_exc()
    app.logger.error(f"Exception: {str(e)}\n{error_trace}")
    # BUG-2026-08-05-005: rollback 失败不得逃出错误处理器，否则 waitress 兜底
    # 返回英文纯文本，前端完全看不到真实错误。
    _db_safe_rollback()
    if wants_json_error_response():
        resp = {'status': 'error', 'msg': '服务器内部错误，请稍后重试'}
        if app.config.get('DEBUG'):
            resp['trace'] = error_trace
        return jsonify(resp), 500
    # BUG-2026-08-05-005: 原先 DEBUG/非 DEBUG 两个分支都返回英文
    # "Internal Server Error" 纯文本，AJAX 调用方 r.json() 直接解析失败。
    # 与 internal_error 对齐，非 JSON 场景返回可读的中文提示。
    if app.config.get('DEBUG'):
        return f"服务器内部错误，请稍后重试\n{error_trace}", 500
    return '服务器内部错误，请稍后重试', 500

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

DEFAULT_WAREHOUSES = (
    {'code': 'WH001', 'name': '材料仓', 'type': '原料仓'},
    {'code': 'WH002', 'name': '成品仓', 'type': '成品仓'},
    {'code': 'WH003', 'name': '半成品仓', 'type': '半成品仓'},
)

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
# AI-R12: 知识库版本生命周期状态机
# draft -> in_review -> published -> deprecated -> archived
AI_KNOWLEDGE_VERSION_STATUSES = ('draft', 'in_review', 'published', 'deprecated', 'archived')
AI_KNOWLEDGE_VERSION_STATUS_LABELS = {
    'draft': '草稿',
    'in_review': '待审核',
    'published': '已发布',
    'deprecated': '已失效',
    'archived': '已归档',
}
AI_KNOWLEDGE_VERSION_SOURCES = ('manual', 'system', 'imported', 'ai_generated')
from ai.knowledge_store import (
    _ai_kv_to_dataclass,
    _ai_kv_query_all_versions,
    _ai_kv_query_published,
    _ai_kv_query_published_by_key,
    _ai_kv_query_versions_by_key,
    _ai_kv_update_status,
    _ai_kv_next_version_number,
)

# AI-R13: Agent 预算、取消、熔断和并发控制
AI_AGENT_LOCK_STATUSES = ('held', 'released', 'expired')
AI_AGENT_HUMAN_CONFIRM_STATUSES = ('waiting_human', 'confirmed', 'rejected')
# AI-R14: AI 数据保留、脱敏和清理任务
AI_CLEANUP_LOG_CATEGORIES = ('conversations', 'images', 'tasks', 'feedback', 'audit')
# AI document job status flow: uploading -> recognizing -> recognized -> pending_confirmation -> draft_created / failed
AI_DOCUMENT_JOB_STATUSES = ('uploading', 'recognizing', 'recognized', 'pending_confirmation', 'draft_created', 'failed', 'cancelled')
AI_DOCUMENT_JOB_STATUS_LABELS = {
    'uploading': '上传中',
    'recognizing': '识别中',
    'recognized': '已识别',
    'pending_confirmation': '待确认',
    'draft_created': '已生成草稿',
    'failed': '失败',
    'cancelled': '已取消',
}
# BUG-2026-08-20-003：按用户提供的样式图重写默认入库单模板——
# 标题"采购入库单"（无副标题），表头仅供应商/采购单号/日期三栏，
# 表格列为 物料编码|品牌|物料名称|规格|单位|数量|单价|金额|合同编号，
# 底部仅留"收货："签名位，整体干净简洁。
DEFAULT_IN_ORDER_HTML_TEMPLATE = """<div class="print-document">
    <style>
        .print-document { font-family: "Microsoft YaHei", SimSun, serif; color: #111; }
        .print-title { text-align: center; font-size: 26px; font-weight: 700; margin-bottom: 16px; }
        .print-header { display: flex; justify-content: space-between; margin-bottom: 10px; font-size: 13px; }
        .print-header span { flex: 1; }
        .print-table { width: 100%; border-collapse: collapse; font-size: 12px; }
        .print-table th, .print-table td { border: 1px solid #333; padding: 6px 8px; text-align: center; }
        .print-table th { background: #fff; font-weight: bold; }
        .text-right { text-align: right; }
        .signature-row { text-align: right; margin-top: 50px; font-size: 13px; padding-right: 40px; }
    </style>
    <div class="print-title">采购入库单</div>
    <div class="print-header">
        <span>供应商：{{ order.supplier.name if order.supplier else '' }}</span>
        <span>采购单号：{{ order.order_no }}</span>
        <span>日期：{{ order.date.strftime('%Y-%m-%d') if order.date else '' }}</span>
    </div>
    <table class="print-table">
        <thead>
            <tr>
                <th>物料编码</th>
                <th>品牌</th>
                <th>物料名称</th>
                <th>规格</th>
                <th>单位</th>
                <th>数量</th>
                <th>单价</th>
                <th>金额</th>
                <th>合同编号</th>
            </tr>
        </thead>
        <tbody>
            {% for item in order.items %}
            <tr>
                <td>{{ item.material.code if item.material else '' }}</td>
                <td>{{ item.material.brand if item.material else '' }}</td>
                <td>{{ item.material.name if item.material else '' }}</td>
                <td>{{ item.material.spec if item.material else '' }}</td>
                <td>{{ item.material.unit.name if item.material and item.material.unit else '' }}</td>
                <td>{{ '%.2f'|format(item.quantity or 0) }}</td>
                <td>{{ '%.2f'|format(item.price or 0) }}</td>
                <td>{{ '%.2f'|format(item.amount or 0) }}</td>
                <td>{{ item.contract_no or order.contract_no or '' }}</td>
            </tr>
            {% endfor %}
        </tbody>
    </table>
    <div class="signature-row">收货：</div>
</div>"""

# BUG-2026-08-20-004：按用户提供的样式图重写默认领料单模板——
# 标题"领料单"（无副标题），表头仅领料部门/日期两栏，
# 表格列为 物料编码|品牌|物料名称|规格|单位|数量|单价|金额|合同编号，
# 底部仅留"领料："签名位，与采购入库单模板风格统一。
DEFAULT_OUT_ORDER_HTML_TEMPLATE = """<div class="print-document">
    <style>
        .print-document { font-family: "Microsoft YaHei", SimSun, serif; color: #111; }
        .print-title { text-align: center; font-size: 26px; font-weight: 700; margin-bottom: 16px; }
        .print-header { display: flex; justify-content: space-between; margin-bottom: 10px; font-size: 13px; }
        .print-header span { flex: 1; }
        .print-table { width: 100%; border-collapse: collapse; font-size: 12px; }
        .print-table th, .print-table td { border: 1px solid #333; padding: 6px 8px; text-align: center; }
        .print-table th { background: #fff; font-weight: bold; }
        .text-right { text-align: right; }
        .signature-row { text-align: right; margin-top: 50px; font-size: 13px; padding-right: 40px; }
    </style>
    <div class="print-title">领料单</div>
    <div class="print-header">
        <span>领料部门：{{ order.department.name if order.department else (order.customer or '') }}</span>
        <span>日期：{{ order.date.strftime('%Y-%m-%d') if order.date else '' }}</span>
    </div>
    <table class="print-table">
        <thead>
            <tr>
                <th>物料编码</th>
                <th>品牌</th>
                <th>物料名称</th>
                <th>规格</th>
                <th>单位</th>
                <th>数量</th>
                <th>单价</th>
                <th>金额</th>
                <th>合同编号</th>
            </tr>
        </thead>
        <tbody>
            {% for item in order.items %}
            <tr>
                <td>{{ item.material.code if item.material else '' }}</td>
                <td>{{ item.material.brand if item.material else '' }}</td>
                <td>{{ item.material.name if item.material else '' }}</td>
                <td>{{ item.material.spec if item.material else '' }}</td>
                <td>{{ item.material.unit.name if item.material and item.material.unit else '' }}</td>
                <td>{{ '%.2f'|format(item.quantity or 0) }}</td>
                <td>{{ '%.2f'|format(item.price or 0) }}</td>
                <td>{{ '%.2f'|format(item.amount or 0) }}</td>
                <td>{{ item.contract_no or order.contract_no or '' }}</td>
            </tr>
            {% endfor %}
        </tbody>
    </table>
    <div class="signature-row">领料：</div>
</div>"""

DEFAULT_LABEL_CELLS = [
    {'row': 0, 'col': 0, 'field': 'name', 'style': {'fontSize': 13, 'fontWeight': 'bold', 'textAlign': 'center', 'color': '#111827'}},
    {'row': 1, 'col': 0, 'field': 'barcode', 'barcodeWidth': 55, 'barcodeHeight': 14, 'style': {'fontSize': 10, 'textAlign': 'center', 'color': '#111827'}},
    {'row': 2, 'col': 0, 'field': 'code', 'style': {'fontSize': 10, 'textAlign': 'center', 'color': '#111827'}},
    {'row': 3, 'col': 0, 'field': 'spec', 'style': {'fontSize': 10, 'textAlign': 'left', 'color': '#374151'}},
    {'row': 4, 'col': 0, 'field': 'unit', 'style': {'fontSize': 10, 'textAlign': 'left', 'color': '#374151'}},
]

DEFAULT_LABEL_LAYOUT = {
    'cells': DEFAULT_LABEL_CELLS,
    'rowHeights': [24, 36, 22, 22, 22],
}
for cell in DEFAULT_LABEL_CELLS:
    DEFAULT_LABEL_LAYOUT[f"{cell['row']}-{cell['col']}"] = {
        'field': cell['field'],
        'label': {
            'name': '物料名称',
            'barcode': '条码',
            'code': '物料编码',
            'spec': '规格',
            'unit': '单位',
        }.get(cell['field'], cell['field']),
        'style': cell.get('style', {}),
    }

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
    # 修复已有物料的空分类/单位
    try:
        default_unit = Unit.query.filter_by(name='个').first()
        default_cat = MaterialCategory.query.filter_by(name='默认分类').first()
        if default_unit:
            cnt = Material.query.filter(db.or_(Material.unit_id.is_(None), Material.unit_id == 0)).update(
                {Material.unit_id: default_unit.id}, synchronize_session=False)
            if cnt:
                app.logger.info(f'修复物料单位: {cnt} 条 → "{default_unit.name}"')
        if default_cat:
            cnt = Material.query.filter(db.or_(Material.category_id.is_(None), Material.category_id == 0)).update(
                {Material.category_id: default_cat.id}, synchronize_session=False)
            if cnt:
                app.logger.info(f'修复物料分类: {cnt} 条 → "{default_cat.name}"')
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f'修复物料字段跳过: {e}')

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


@login_manager.unauthorized_handler
def unauthorized():
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': '未登录或登录已过期'}), 401
    # 首页是正常登录入口，多余的警告会让桌面登录页跳过开场动画。
    if request.path != '/':
        flash('请先登录后再继续', 'warning')
    next_target = get_next_target()
    return redirect(url_for('login', next=next_target))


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

# 用户/认证/管理员控制台/操作审计（user_auth）域路由：register-on-app 模式，在此注册，
# endpoint 名与 app.py 原实现一致。依赖 role_required 装饰器，须在其定义之后注册。
register_user_auth_routes(
    app,
    login_ip_rate_limit_per_minute=lambda: LOGIN_IP_RATE_LIMIT_PER_MINUTE,
    add_login_log=lambda *a, **kw: add_login_log(*a, **kw),
    validate_password_strength=lambda *a, **kw: validate_password_strength(*a, **kw),
)
# 原生/移动端 API + 通用数据查询（native_api）域路由：register-on-app 模式，在此注册，
# endpoint 名与 app.py 原实现一致。依赖 api_role_required / mobile_api_idempotent /
# web_or_api_required 装饰器，须在其定义之后注册。
from routes.outbound_qr_confirm import register_outbound_qr_confirm_routes
from services.native_api_bindings import NativeApiBindings
from services.outbound_qr_confirm import register_outbound_qr_system_settings

_native_bindings = NativeApiBindings(
    ledger_row_limit=lambda: LEDGER_ROW_LIMIT,
    login_ip_rate_limit_per_minute=lambda: LOGIN_IP_RATE_LIMIT_PER_MINUTE,
    mobile_api_page_size_default=lambda: MOBILE_API_PAGE_SIZE_DEFAULT,
    mobile_api_page_size_max=lambda: MOBILE_API_PAGE_SIZE_MAX,
    stock_compare_epsilon=lambda: STOCK_COMPARE_EPSILON,
    ai_allowed_user_ids=lambda *a, **kw: _ai_allowed_user_ids(*a, **kw),
    ai_call_llm_intent=lambda *a, **kw: _ai_call_llm_intent(*a, **kw),
    ai_execute_intent=lambda *a, **kw: _ai_execute_intent(*a, **kw),
    ai_feature_enabled=lambda *a, **kw: _ai_feature_enabled(*a, **kw),
    ai_global_enabled=lambda *a, **kw: _ai_global_enabled(*a, **kw),
    ai_handle_warehouse_assistant_request=lambda *a, **kw: _ai_handle_warehouse_assistant_request(*a, **kw),
    ai_high_risk_denied_response=lambda *a, **kw: _ai_high_risk_denied_response(*a, **kw),
    ai_llm_configured=lambda *a, **kw: _ai_llm_configured(*a, **kw),
    ai_llm_endpoint=lambda *a, **kw: _ai_llm_endpoint(*a, **kw),
    ai_llm_headers=lambda *a, **kw: _ai_llm_headers(*a, **kw),
    ai_llm_model=lambda: _ai_llm_model(purpose='text'),
    ai_llm_timeout_seconds=lambda *a, **kw: _ai_llm_timeout_seconds(*a, **kw),
    ai_material_alias_key=lambda *a, **kw: _ai_material_alias_key(*a, **kw),
    ai_material_match_one=lambda *a, **kw: _ai_material_match_one(*a, **kw),
    ai_permission_denied_text=lambda *a, **kw: _ai_permission_denied_text(*a, **kw),
    ai_rollout_mode=lambda *a, **kw: _ai_rollout_mode(*a, **kw),
    begin_report_read=lambda *a, **kw: _begin_report_read(*a, **kw),
    collect_ledger_rows=lambda *a, **kw: _collect_ledger_rows(*a, **kw),
    ledger_out_order_labels=lambda *a, **kw: _ledger_out_order_labels(*a, **kw),
    mobile_paginate=lambda *a, **kw: _mobile_paginate(*a, **kw),
    add_login_log=lambda *a, **kw: add_login_log(*a, **kw),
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
register_native_api_routes(app, bindings=_native_bindings)
register_outbound_qr_system_settings()
register_outbound_qr_confirm_routes(app, bindings=_native_bindings)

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

AI_LOCAL_SKILLS = [
    {
        'name': 'skill_catalog',
        'title': 'AI技能清单',
        'handler': _ai_skill_catalog_response,
        'description': '说明当前 AI助手已接入哪些本地技能。',
    },
    {
        'name': 'system_api_catalog',
        'title': '当前系统API清单',
        'handler': _ai_system_api_catalog_response,
        'description': '回答当前 WMS 系统 API、接口、路由、endpoint 问题。',
    },
    {
        'name': 'knowledge_base',
        'title': 'WMS知识库和SOP',
        'handler': _ai_knowledge_response,
        'description': '解释采购入库、领料出库、盘点、基础资料、单据状态和库存报表口径，并定位页面入口。',
    },
    {
        'name': 'stage4_deep_analysis',
        'title': '阶段4深度分析',
        'handler': _ai_stage4_deep_analysis_response,
        'description': '分析预计可用天数、滞销/呆滞、缺料补货缺口、供应商履约和盘点差异。',
    },
    {
        'name': 'vision_status',
        'title': '识字识图能力自检',
        'handler': _ai_vision_status_response,
        'description': '检查送货单图片识别、大模型视觉配置、上传规范和测试入口。',
    },
    {
        'name': 'stock_shortage_help',
        'title': '库存短缺处理',
        'handler': _ai_stock_shortage_help_response,
        'description': '处理库存不足、低库存、负库存、缺料、缺货等问题。',
    },
    {
        'name': 'purchase_order_receive',
        'title': '采购单生成入库单',
        'handler': _ai_purchase_order_receive_response,
        'description': '在采购单详情页或指定采购单号时，生成采购入库单草稿。',
    },
    {
        'name': 'usage_help',
        'title': '业务操作导航',
        'handler': _ai_usage_help_response,
        'description': '回答入库、出库、采购、扫码、盘点、基础资料等怎么操作的问题。',
    },
    {
        'name': 'basic_conversation',
        'title': '基础对话和模型状态',
        'handler': _ai_basic_conversation_response,
        'description': '回答问候、模型状态、是否接入大模型等问题。',
    },
]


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


class SecretEncryptionError(RuntimeError):
    """Sensitive settings must not be saved when encryption is unavailable."""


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
from ai.speech_recognition import _bind_asr, _bind_asr_endpoint

_ai_call_llm_intent, _ai_call_llm_chat = _bind_text_models(
    _model_gateway, logger=app.logger,
    _ai_capability_allowed=lambda *a, **kw: _ai_capability_allowed(*a, **kw),
    record_chat_run=_ai_idempotency.record_chat_run,
)
_ai_call_llm_vision, _ai_test_llm_vision = _bind_vision_models(_model_gateway, logger=app.logger)
_asr_tokenhub_endpoint = _bind_asr_endpoint(
    config=app.config,
    get_system_setting=lambda *a, **kw: get_system_setting(*a, **kw),
)
_asr_call_tokenhub = _bind_asr(
    _model_gateway, logger=app.logger, _asr_tokenhub_endpoint=lambda: _asr_tokenhub_endpoint(),
)
app.extensions['wms_asr_endpoint'] = _asr_tokenhub_endpoint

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

AI_LOCAL_SKILLS.append({
    'name': 'exception_workbench',
    'title': '仓库异常工作台',
    'handler': _ai_exception_workbench_response,
    'description': '汇总负库存、低库存、90天未出库和待处理单据，给仓库主管优先处理清单。',
})

from ai.analysis.workbench_answers import _ai_agent_patrol_response

AI_LOCAL_SKILLS.append({
    'name': 'agent_patrol',
    'title': 'Agent仓库巡检',
    'handler': _ai_agent_patrol_response,
    'description': '自动读取库存风险、待处理单据、采购到货和草稿阻塞，输出巡检步骤和下一步入口。',
})

from ai.purchase_workbench_queries import (
    _ai_purchase_price_risk_cards, _ai_top_supplier_by_recent_purchase,
)

from ai.analysis.replenishment import (
    _ai_pending_request_qty_by_material, _ai_purchase_replenishment_candidates,
    _ai_purchase_replenishment_cards, _ai_replenishment_open_qty,
)

from ai.documents.purchase_prompts import _ai_create_purchase_request_draft_response

app.extensions['wms_extracted_draft'] = _ai_create_draft_from_extracted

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

# AI-SUGG-CONF-001（P0-3）：规则型建议的可解释置信度复核阈值。
# 置信度 < 该阈值 → needs_review=True（前端标黄"待复核"）。
# 注意：第一版置信度只用于标黄提示，不用于自动阻断（AGENTS.md R5 低置信回落人工）。
AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD = 0.6


from ai.analysis.replenishment_answers import _ai_smart_replenishment_report

app.extensions['wms_replenishment_threshold'] = lambda: AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD
app.extensions['wms_replenishment_prices'] = lambda: price_dimension_enabled()
app.extensions['wms_replenishment_out'] = lambda days: _ai_replenishment_out_qty_by_material(days)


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
from ai.ops.assistant_status import AssistantStatus

app.extensions['wms_assistant_status'] = AssistantStatus(
    configured=lambda: _ai_llm_configured(),
    vision_enabled=lambda: _ai_llm_vision_enabled(),
    model=lambda **kw: _ai_llm_model(**kw),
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

AI_LOCAL_SKILLS.append({
    'name': 'sales_workbench',
    'title': '销售工作台',
    'handler': _ai_sales_workbench_response,
    'description': '汇总待发货、逾期、部分停滞、缺货、客户催发货话术、合并发货候选和客户跟进清单，给销售优先处理清单。',
})

AI_LOCAL_SKILLS.append({
    'name': 'purchase_workbench',
    'title': '采购工作台',
    'handler': _ai_purchase_workbench_response,
    'description': '汇总逾期采购、即将到货、待处理请购、低库存补货和采购价异常，给采购优先处理清单。',
})

AI_LOCAL_SKILLS.append({
    'name': 'purchase_replenishment_draft',
    'title': '低库存补货请购草稿',
    'handler': _ai_create_purchase_request_draft_response,
    'description': '按低库存预警生成待审批采购申请草稿，扣减未完成采购待到货并跳过已有待处理请购。',
})

AI_LOCAL_SKILLS.append({
    'name': 'supplier_profile',
    'title': '供应商采购画像',
    'handler': _ai_supplier_profile_response,
    'description': '按供应商汇总采购订单、未到货、逾期、最近到货、常购物料和跟进建议。',
})

AI_LOCAL_SKILLS.append({
    'name': 'supplier_followup',
    'title': '采购催交话术',
    'handler': _ai_supplier_followup_response,
    'description': '按逾期和即将到货采购订单生成分供应商催交话术，不自动发送。',
})

AI_LOCAL_SKILLS.append({
    'name': 'master_data_health',
    'title': '基础资料AI体检',
    'handler': _ai_master_data_health_response,
    'description': '检查物料、供应商、客户、仓库、单位、分类的完整性、重复线索和库存预警基础。',
})

AI_LOCAL_SKILLS.append({
    'name': 'master_data_fix_list',
    'title': '基础资料修复清单',
    'handler': _ai_master_data_fix_list_response,
    'description': '列出需要优先补全的物料、供应商、客户和重复物料线索，只定位不自动修改。',
})

AI_LOCAL_SKILLS.append({
    'name': 'system_health',
    'title': '系统管理AI体检',
    'handler': _ai_system_health_response,
    'description': '检查AI配置、图片识别、登录安全、数据库备份、关键业务控制参数和近期操作风险。',
})

AI_LOCAL_SKILLS.append({
    'name': 'system_fix_list',
    'title': '系统管理修复清单',
    'handler': _ai_system_fix_list_response,
    'description': '列出AI配置、备份、登录安全、危险业务参数等系统管理待处理项，只定位不自动修改。',
})

AI_LOCAL_SKILLS.append({
    'name': 'master_data_import_assistant',
    'title': '基础资料导入助手',
    'handler': _ai_master_data_import_response,
    'description': '给出基础资料Excel导入顺序、清洗规则、模板入口和导入后体检建议，不自动写库。',
})

AI_LOCAL_SKILLS.append({
    'name': 'user_permission_assistant',
    'title': '权限账号助手',
    'handler': _ai_user_permission_response,
    'description': '汇总用户角色、登录失败、锁定/停用账号并解释权限边界，不自动改账号。',
})

AI_LOCAL_SKILLS.append({
    'name': 'operation_audit_assistant',
    'title': '操作日志审计助手',
    'handler': _ai_operation_audit_response,
    'description': '汇总近7天操作日志、删除/审核/备份类动作、活跃用户和风险样本，只读审计不处理日志。',
})

AI_LOCAL_SKILLS.append({
    'name': 'product_suggestion_assistant',
    'title': '软件改进建议助手',
    'handler': _ai_product_suggestion_response,
    'description': '基于当前WMS模块、数据状态、待办、报表和AI配置提出软件功能改进建议。',
})

AI_LOCAL_SKILLS.append({
    'name': 'ai_benchmark_roadmap',
    'title': 'AI能力对标路线图',
    'handler': _ai_benchmark_roadmap_response,
    'description': '对标Microsoft Copilot、SAP Joule、Oracle AI Agent和金蝶用友，输出AI能力差距和开发路线图。',
})

AI_LOCAL_SKILLS.append({
    'name': 'ai_task_list',
    'title': 'AI任务清单',
    'handler': _ai_task_list_response,
    'description': '把库存、采购、单据、基础资料、系统管理和审计风险整理成可人工确认的执行清单。',
})

AI_LOCAL_SKILLS.append({
    'name': 'page_navigator',
    'title': '自然语言打开功能',
    'handler': _ai_page_navigation_response,
    'description': '按“打开采购订单、进入操作审计、去物料管理”等自然语言返回系统页面入口，不执行写操作。',
})

AI_LOCAL_SKILLS.append({
    'name': 'excel_table_document',
    'title': 'Excel表格转单据',
    'handler': _ai_excel_table_document_response,
    'description': '识别从Excel复制出来的表格明细，按单据类型生成草稿或提示补充单据类型。',
})

from ai.documents.purchase_prompts import _ai_delivery_note_inbound_response

AI_LOCAL_SKILLS.append({
    'name': 'delivery_note_inbound',
    'title': '送货单入库Agent',
    'handler': _ai_delivery_note_inbound_response,
    'description': '引导用户上传送货单图片，并走图片识别、采购订单匹配、采购入库草稿生成流程。',
})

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


from ai.insights import InsightHandlers, _ai_warehouse_insights_response

app.extensions['wms_insight_handlers'] = InsightHandlers(
    fast_route=lambda message, context: _ai_fast_route_response(message, context),
    tool_call=lambda message, context: _ai_tool_call_dispatch_response(message, context),
    flow=_query_router.flow,
    stock=_query_router.stock,
)

from ai.insights import _ai_purchase_insights_response

from ai.insights import _ai_sales_insights_response

from ai.analysis.master_data_answers import _ai_master_data_insights_response

from ai.insights import _ai_admin_insights_response

AI_TOOL_DISPATCHERS = {
    'warehouse_insights': _ai_warehouse_insights_response,
    'purchase_insights': _ai_purchase_insights_response,
    'sales_insights': _ai_sales_insights_response,
    'replenishment_planning': _ai_replenishment_planning_response,
    'master_data_insights': _ai_master_data_insights_response,
    'admin_insights': _ai_admin_insights_response,
    'stock_query': _ai_stock_query_response,  # 独立查库存工具
    'stock_flow_query': _ai_flow_query_response,  # 独立流水查询工具（FIX-2026-10-10-F2）
}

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



from routes.material_lookup import MATERIAL_SEARCH_API_LIMIT, register_material_lookup_routes
register_material_lookup_routes(
    app, web_or_api_required=web_or_api_required, build_material_locations_map=build_material_locations_map,
    api_material_payload=api_material_payload, validate_inventory_warehouse=validate_inventory_warehouse,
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



















register_project_bom_operations(
    app,
    generate_order_no=generate_order_no,
    validate_inventory_warehouse=validate_inventory_warehouse,
)
register_purchase_order_lookup_routes(
    app,
    purchase_order_read_required=purchase_order_read_required,
    build_purchase_order_todo_summary=build_purchase_order_todo_summary,
    purchase_order_status_label=purchase_order_status_label,
)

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


from routes.document_navigation import register_document_navigation_routes
register_document_navigation_routes(
    app, modules=DOCUMENT_NAVIGATION_MODULES, serialize_item=_serialize_document_nav_item,
    matches=_document_nav_matches, legacy_scan_type=OUT_LEGACY_SCAN_BUSINESS_TYPE,
)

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


LEDGER_ROW_LIMIT = 50000
# WMS-AUDIT-2026-08-29 (2): 台账明细单次加载上限。原实现写死 .limit(5000)
# 且按 material_id 升序截断——流水超过上限后，物料 ID 较大的流水会整段丢失，
# 结存静默归零且无任何提示。此处提高上限，并在真正超限时显式告警。

# BUG-2026-08-30-003：入库/出库/盘点明细报表同样存在 .limit(5000) 静默截断——
# 数据超过 5000 行时第 5001 行起被静默丢弃，分页 total 失真、导出缺行。
# 统一提高上限并在超限时显式告警，便于事后排查。
REPORT_ROW_LIMIT = 50000

# BUG-2026-09-07-020：分批全量导出的批大小。SQL 分页报表导出循环按此批取回，
# 突破 REPORT_ROW_LIMIT 单次上限；批过大抬高内存峰值，过小则批次数与
# count/聚合重复开销增多，5000 在 5–10 万行筛选下批次数 ≤ 20、内存可控。
REPORT_EXPORT_BATCH_SIZE = 5000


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

REPORT_DEFINITIONS['inventory_turnover'] = _TURNOVER_DEFINITION
REPORT_DEFINITIONS['material_movement'] = _MATERIAL_MOVEMENT_DEFINITION

REPORT_BUILDERS = {
    'inventory_turnover': build_inventory_turnover_report,
    'material_movement': _build_material_movement_report,
    'inventory': _build_inventory_report,
    'inventory_analysis': _build_inventory_analysis_report,
    'inventory_aging': _build_inventory_aging_report,
    'return_quality_analysis': _build_return_quality_analysis_report,
    'in_detail': _build_in_detail_report,
    'purchase_in_detail': _build_purchase_in_detail_report,
    'supplier_reconciliation': _build_supplier_reconciliation_report,
    'customer_reconciliation': _build_customer_reconciliation_report,
    'all_outbound_detail': _build_all_outbound_detail_report,
    'actual_purchase_in_by_supplier': _build_actual_purchase_in_by_supplier_report,
    'actual_purchase_in_by_material': _build_actual_purchase_in_by_material_report,
    'out_detail': _build_out_detail_report,
    'requisition_detail': _build_requisition_detail_report,
    'other_out_detail': _build_other_out_detail_report,
    'summary': _build_summary_report,
    'check': _build_check_report,
    'ledger': _build_ledger_report,
    'warehouse_monthly': _build_warehouse_monthly_report,
    'purchase_order_execution': _build_purchase_order_execution_report,
    'supplier_purchase_summary': _build_supplier_purchase_report,
    'material_purchase_summary': _build_material_purchase_report,
    'purchase_price_analysis': _build_purchase_price_report,
    'subcontract': _build_subcontract_report,
    'subcontract_fee_reconciliation': _build_subcontract_fee_reconciliation_report,
    'requisition': _build_requisition_report,
    'requisition_variance': _build_requisition_variance_report,
}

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


SQL_PAGED_REPORT_BUILDERS = {
    'material_movement': _sql_paged_material_movement_report,
    'in_detail': _sql_paged_in_detail_report,
    'purchase_in_detail': _sql_paged_purchase_in_detail_report,
    'out_detail': _sql_paged_out_detail_report,
    'requisition_detail': _sql_paged_requisition_detail_report,
    'other_out_detail': _sql_paged_other_out_detail_report,
    'check': _sql_paged_check_report,
    'purchase_order_execution': _sql_paged_purchase_execution_report,
    'summary': _sql_paged_summary_report,
    'supplier_purchase_summary': _sql_paged_supplier_purchase_report,
    'material_purchase_summary': _sql_paged_material_purchase_report,
    'purchase_price_analysis': _sql_paged_purchase_price_analysis_report,
    'requisition': _sql_paged_requisition_report,
    'subcontract': _sql_paged_subcontract_report,
    'inventory_analysis': _sql_paged_inventory_analysis_report,
}


from services.report_payload import _build_report_payload as _report_payload


def _build_report_payload(report_type, filters):
    return _report_payload(report_type, filters, report_builders=REPORT_BUILDERS,
                           sql_builders=SQL_PAGED_REPORT_BUILDERS)





# ===== AI-R13 Agent 预算/并发/熔断/确认/重试 与 AI-R14 数据保留清理 API 端点 =====
# 卡片 9B（第 2 批）：12 条 AI 安全护栏与数据保留管理路由及 _ai_data_retention_config 已迁出至
# 零 app 依赖模块 app/routes/ai_ops_controls.py；此处保留辅助别名与动态回调注册。
from routes.ai_ops_controls import (  # noqa: E402
    _ai_data_retention_config,
    register_ai_ops_control_routes,
)

register_ai_ops_control_routes(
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

# ===== AI-R15 业务质量指标和版本对比 API 端点 =====

from routes.ai_quality import register_ai_quality_routes

register_ai_quality_routes(app, query_samples=_ai_bq_query_samples,
                           acceptance_counts=_ai_r17_acceptance_counts)



# ===== AI-R17-F01 真实仅指定用户与一键回滚闭环 & AI-R17-F02 上线验收证据包 端点 =====
# 卡片 9B（第 1 批）：12 条灰度发布与上线验收管理路由及快照辅助已迁出至零 app 依赖模块
# app/routes/ai_rollout_acceptance.py；此处保留辅助别名与动态回调注册以 100% 兼容历史 monkeypatch。
from routes.ai_rollout_acceptance import (  # noqa: E402
    _ai_r17f01_apply_snapshot,
    _ai_r17f01_record_event,
    _ai_r17f01_take_snapshot as _route_ai_r17f01_take_snapshot,
    register_ai_rollout_acceptance_routes,
)


from ai.ops.page_access import _bind_rollout_snapshot

_ai_r17f01_take_snapshot = _bind_rollout_snapshot(
    _route_ai_r17f01_take_snapshot,
    mode=lambda: _ai_rollout_mode(),
    allowed_users=lambda: _ai_allowed_user_ids(),
    enabled=lambda: _ai_global_enabled(),
    fallback=lambda: _ai_force_fallback(),
)


register_ai_rollout_acceptance_routes(
    app,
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
    global _pending_secret_key, _pending_helper_token
    if _pending_secret_key:
        _instance_dir = os.path.dirname(_secret_key_file)
        _persisted_ok = False
        try:
            os.makedirs(_instance_dir, exist_ok=True)
            if os.access(_instance_dir, os.W_OK):
                with open(_secret_key_file, 'w', encoding='utf-8') as _sk_f:
                    _sk_f.write(_new_key)
                try:
                    os.chmod(_secret_key_file, 0o600)
                except OSError:
                    pass
                _persisted_ok = True
                _pending_secret_key = False
                app.logger.warning('SECRET_KEY not set. A random key was generated and persisted to instance/secret_key. Set the SECRET_KEY environment variable for explicit control.')
            else:
                app.logger.error(f'Instance directory {_instance_dir} is not writable. SECRET_KEY will not persist across restarts.')
        except OSError as _sk_err:
            app.logger.error(f'无法持久化 SECRET_KEY: {_sk_err}')
        if env == 'production' and not _persisted_ok and not _env_flag('WMS_ALLOW_AUTO_SECRET_KEY'):
            raise RuntimeError(
                'SECRET_KEY is required in production. Set the SECRET_KEY environment variable, '
                'or ensure the instance/ directory is writable for auto-persistence, '
                'or set WMS_ALLOW_AUTO_SECRET_KEY=1 only for a controlled local/offline deployment.'
            )
    if _pending_helper_token:
        try:
            os.makedirs(os.path.dirname(_wh_token_file), exist_ok=True)
            with open(_wh_token_file, 'w', encoding='utf-8') as _wh_f:
                _wh_f.write(_new_wh_token)
            try:
                os.chmod(_wh_token_file, 0o600)
            except OSError:
                pass
        except OSError as _wh_err:
            app.logger.error(f'无法持久化 WECHAT_HELPER_TOKEN: {_wh_err}')
        else:
            _pending_helper_token = False
            app.logger.warning('WECHAT_HELPER_TOKEN not set. A random token was generated and persisted to instance/wechat_helper_token.')

# Log directory and file
    elif _wh_token_file:
        # BUG-2026-08-16-019：存量/历史 token 文件若由旧版本创建未设权限，读取时补 chmod 600
        try:
            os.chmod(_wh_token_file, 0o600)
        except OSError:
            pass

    # 优先用显式 LOG_FOLDER；否则用 LOG_FILE 的父目录；保证 CI 等无 logs/ 环境能自愈
    if log_folder:
        os.makedirs(log_folder, exist_ok=True)
    elif log_file:
        _log_parent = os.path.dirname(log_file)
        if _log_parent:
            os.makedirs(_log_parent, exist_ok=True)
    if log_file and not any(
        isinstance(handler, logging.FileHandler)
        and os.path.abspath(getattr(handler, 'baseFilename', '')) == os.path.abspath(log_file)
        for handler in app.logger.handlers
    ):
        # Use RotatingFileHandler so logs don't grow without bound (max 10MB x 5 backups).
        from logging.handlers import RotatingFileHandler
        handler = RotatingFileHandler(
            log_file,
            maxBytes=app.config.get('LOG_MAX_BYTES', 10 * 1024 * 1024),
            backupCount=app.config.get('LOG_BACKUP_COUNT', 5),
            encoding='utf-8',
        )
        handler.setFormatter(log_formatter)
        handler.setLevel(log_level)
        for log_filter in app.logger.filters:
            handler.addFilter(log_filter)
        app.logger.addHandler(handler)

    os.makedirs(BACKUP_DIR, exist_ok=True)
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    migrated_legacy_material_images = migrate_legacy_material_images(UPLOAD_FOLDER)
    if migrated_legacy_material_images:
        app.logger.info('Migrated %s legacy material images to static uploads', migrated_legacy_material_images)


def get_database_file_path():
    uri = app.config.get('SQLALCHEMY_DATABASE_URI', '')
    if not uri.startswith('sqlite:///') or uri == 'sqlite:///:memory:':
        raise RuntimeError('仅支持 SQLite 文件数据库备份')
    path = uri.replace('sqlite:///', '', 1)
    # Flask-SQLAlchemy 将相对 sqlite:/// 路径解析到 app.instance_path 目录，
    # 直接用 CWD 相对路径会指向错误位置导致备份失败（数据库文件不存在）。
    if not os.path.isabs(path):
        path = os.path.join(app.instance_path, path)
    return path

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
from routes.home_dashboard import register_home_dashboard_routes
register_home_dashboard_routes(
    app,
    _alert_filter_warehouse=_alert_filter_warehouse,
    _material_low_stock_filter=_material_low_stock_filter,
    build_purchase_order_todo_summary=lambda *args, **kwargs: build_purchase_order_todo_summary(*args, **kwargs),
    inventory_alert_enabled=lambda *args, **kwargs: inventory_alert_enabled(*args, **kwargs),
)

from routes.subcontract_quick import register_subcontract_quick_routes
register_subcontract_quick_routes(
    app,
    generate_order_no=lambda *args, **kwargs: generate_order_no(*args, **kwargs),
    validate_inventory_warehouse=validate_inventory_warehouse,
)

from routes.ai_overview import register_ai_overview_routes
register_ai_overview_routes(
    app,
    _ai_ops_metrics=_ai_ops_metrics,
    _ai_prelaunch_checks=_ai_prelaunch_checks,
)

from routes.ai_inventory_reports import register_ai_inventory_reports_routes
register_ai_inventory_reports_routes(
    app,
    _ai_call_llm_chat=lambda *args, **kwargs: _ai_call_llm_chat(*args, **kwargs),
    _ai_capability_allowed=lambda *args, **kwargs: _ai_capability_allowed(*args, **kwargs),
    _ai_inventory_health_report=_ai_inventory_health_report,
    _ai_permission_denied_text=_ai_permission_denied_text,
    _ai_replenishment_report=_ai_replenishment_report,
    _ai_report_page=_ai_report_page,
    _ai_smart_replenishment_report=_ai_smart_replenishment_report,
    _resolve_optional_ai_warehouse=_resolve_optional_ai_warehouse,
    price_dimension_enabled=lambda *args, **kwargs: price_dimension_enabled(*args, **kwargs),
)

from routes.ai_agent_tasks import register_ai_agent_tasks_routes
register_ai_agent_tasks_routes(
    app,
    _ai_agent_task_query=_ai_agent_task_query,
    _ai_capability_allowed=lambda *args, **kwargs: _ai_capability_allowed(*args, **kwargs),
    _ai_run_purchase_followup_agent=_ai_run_purchase_followup_agent,
    _ai_run_sales_followup_agent=_ai_run_sales_followup_agent,
    _ai_run_warehouse_patrol_agent=_ai_run_warehouse_patrol_agent,
)

from routes.ai_document_jobs import register_ai_document_jobs_routes
register_ai_document_jobs_routes(
    app,
    _ai_call_llm_document_extract=lambda *args, **kwargs: _ai_call_llm_document_extract(*args, **kwargs),
    _ai_create_draft_from_extracted=_ai_create_draft_from_extracted,
    _ai_document_confirm_allowed=_ai_document_confirm_allowed,
    _ai_document_job_confirmation_payload=_ai_document_job_confirmation_payload,
    _ai_document_job_url=_ai_document_job_url,
    _ai_extract_document_from_text=_ai_extract_document_from_text,
    _ai_llm_configured=lambda *args, **kwargs: _ai_llm_configured(*args, **kwargs),
    _ai_match_extracted_items=_ai_match_extracted_items,
    _ai_record_document_attempt=_ai_record_document_attempt,
    _ai_update_document_job=_ai_update_document_job,
)

from routes.ai_material_aliases import register_ai_material_aliases_routes
register_ai_material_aliases_routes(
    app,
    _ai_learn_material_alias=_ai_learn_material_alias,
    _clean_int=_clean_int,
)

from routes.ai_document_confirmation import register_ai_document_confirmation_routes
register_ai_document_confirmation_routes(
    app,
    _ai_confirmation_material_candidates=_ai_confirmation_material_candidates,
    _ai_create_confirmed_document_draft=_ai_create_confirmed_document_draft,
    _ai_document_confirm_allowed=_ai_document_confirm_allowed,
    _ai_draft_idempotency=_ai_draft_idempotency,
    _ai_draft_url_if_exists=_ai_draft_url_if_exists,
    _ai_find_same_content_draft=_ai_find_same_content_draft,
    _ai_mark_document_job_draft_created=_ai_mark_document_job_draft_created,
    _ai_prepare_new_material_suggestions=_ai_prepare_new_material_suggestions,
    _ai_save_field_confirmations_from_form=_ai_save_field_confirmations_from_form,
    _ai_update_document_job=_ai_update_document_job,
    _clean_int=_clean_int,
)

from routes.document_share import register_document_share_routes
register_document_share_routes(
    app,
    _build_order_share_image=lambda *args, **kwargs: _build_order_share_image(*args, **kwargs),
    _build_order_share_pdf=_build_order_share_pdf,
    _load_share_order=_load_share_order,
)

from routes.wechat_helper_api import register_wechat_helper_api_routes
register_wechat_helper_api_routes(
    app,
    _wechat_helper_authorized=_wechat_helper_authorized,
    _wechat_helper_task_payload=_wechat_helper_task_payload,
    _wechat_share_output_dir=lambda *args, **kwargs: _wechat_share_output_dir(*args, **kwargs),
    csrf=csrf,
)

from routes.ai_document_ocr import register_ai_document_ocr_routes
register_ai_document_ocr_routes(
    app,
    _ai_call_llm_vision=lambda *args, **kwargs: _ai_call_llm_vision(*args, **kwargs),
    _ai_confirmation_action=_ai_confirmation_action,
    _ai_dc_query_existing_drafts=_ai_dc_query_existing_drafts,
    _ai_force_fallback=_ai_force_fallback,
    _ai_llm_configured=lambda *args, **kwargs: _ai_llm_configured(*args, **kwargs),
    _ai_llm_model=lambda *args, **kwargs: _ai_llm_model(*args, **kwargs),
    _ai_llm_vision_enabled=lambda *args, **kwargs: _ai_llm_vision_enabled(*args, **kwargs),
    _ai_match_extracted_items=_ai_match_extracted_items,
    _ai_material_query=_ai_material_query,
    _ai_mg_query_aliases=_ai_mg_query_aliases,
    _ai_mg_query_materials_by_codes=_ai_mg_query_materials_by_codes,
    _ai_mg_query_materials_by_name=_ai_mg_query_materials_by_name,
    _ai_query_open_purchase_orders_for_delivery=_ai_query_open_purchase_orders_for_delivery,
    _ai_query_purchase_order_by_no=_ai_query_purchase_order_by_no,
    _ai_record_document_job=_ai_record_document_job,
    csrf=csrf,
    web_or_api_role_required=web_or_api_role_required,
)

from routes.ai_field_feedback import register_ai_field_feedback_routes
register_ai_field_feedback_routes(
    app,
    _ai_ff_query_feedback_records=_ai_ff_query_feedback_records,
    _ai_ff_save_feedback_record=_ai_ff_save_feedback_record,
    _ai_llm_configured=lambda *args, **kwargs: _ai_llm_configured(*args, **kwargs),
    _ai_llm_model=lambda *args, **kwargs: _ai_llm_model(*args, **kwargs),
    _clean_int=_clean_int,
)

from routes.ai_workbenches import register_ai_workbenches_routes
register_ai_workbenches_routes(
    app,
    _ai_pf_query_delayed_arrival=_ai_pf_query_delayed_arrival,
    _ai_pf_query_multi_order_candidates=_ai_pf_query_multi_order_candidates,
    _ai_pf_query_over_receive=_ai_pf_query_over_receive,
    _ai_pf_query_pending_arrival=_ai_pf_query_pending_arrival,
    _ai_pf_query_short_delivery=_ai_pf_query_short_delivery,
    _ai_pf_query_supplier_followup_list=_ai_pf_query_supplier_followup_list,
    _ai_pf_query_unlinked_notices=_ai_pf_query_unlinked_notices,
    _ai_sf_query_customer_followup_list=_ai_sf_query_customer_followup_list,
    _ai_sf_query_customer_urgency=_ai_sf_query_customer_urgency,
    _ai_sf_query_merge_candidates=_ai_sf_query_merge_candidates,
    _ai_sf_query_overdue_shipment=_ai_sf_query_overdue_shipment,
    _ai_sf_query_partial_stalled=_ai_sf_query_partial_stalled,
    _ai_sf_query_pending_shipment=_ai_sf_query_pending_shipment,
    _ai_sf_query_short_stock=_ai_sf_query_short_stock,
    _ai_ww_query_abnormal_stock=_ai_ww_query_abnormal_stock,
    _ai_ww_query_documents_pending_confirmation=_ai_ww_query_documents_pending_confirmation,
    _ai_ww_query_failed_tasks=_ai_ww_query_failed_tasks,
    _ai_ww_query_inventory_check_pending=_ai_ww_query_inventory_check_pending,
    _ai_ww_query_today_inbound_pending=_ai_ww_query_today_inbound_pending,
    _ai_ww_query_today_outbound_pending=_ai_ww_query_today_outbound_pending,
    _ai_ww_query_unfinished_drafts=_ai_ww_query_unfinished_drafts,
    build_purchase_order_todo_summary=lambda *args, **kwargs: build_purchase_order_todo_summary(*args, **kwargs),
)

from routes.ai_advice import register_ai_advice_routes
register_ai_advice_routes(
    app,
    _ai_call_llm_chat=lambda *args, **kwargs: _ai_call_llm_chat(*args, **kwargs),
    _ai_capability_allowed=lambda *args, **kwargs: _ai_capability_allowed(*args, **kwargs),
    _ai_page_capability_denied_response=_ai_page_capability_denied_response,
    _ai_sales_committed_qty_by_material=_ai_sales_committed_qty_by_material,
    _clean_int=_clean_int,
    _resolve_optional_ai_warehouse=_resolve_optional_ai_warehouse,
    get_purchase_in_transit_by_material=get_purchase_in_transit_by_material,
    price_dimension_enabled=lambda *args, **kwargs: price_dimension_enabled(*args, **kwargs),
)

from routes.sales_order_lookup import register_sales_order_lookup_routes
register_sales_order_lookup_routes(
    app,
    STOCK_COMPARE_EPSILON=STOCK_COMPARE_EPSILON,
    price_dimension_enabled=lambda *args, **kwargs: price_dimension_enabled(*args, **kwargs),
)

from routes.ai_sales_checks import register_ai_sales_checks_routes
register_ai_sales_checks_routes(
    app,
    _ai_analyze_out_order_anomalies=_ai_analyze_out_order_anomalies,
    _ai_report_prices_visible=_ai_report_prices_visible,
    price_dimension_enabled=lambda *args, **kwargs: price_dimension_enabled(*args, **kwargs),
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
        # F1.2：每日自动备份（AUTO_BACKUP_* 配置接入，失败 logger.exception 可见）
        from backup_scheduler import register_backup_jobs
        register_backup_jobs(scheduler, app)
        scheduler.add_job(
            lambda: run_due_wechat_share_jobs(),
            'interval',
            minutes=1,
            id='wechat_share_due_check',
            replace_existing=True,
            max_instances=1,
        )
        # AUD-010：备用直启入口与 run_server.py 同步注册打印链路健康巡检。
        def _print_health_check():
            with app.app_context():
                try:
                    from routes.print_alerts import check_print_health
                    check_print_health()
                except Exception:
                    app.logger.exception("Print health check failed")

        scheduler.add_job(
            _print_health_check,
            'interval',
            minutes=1,
            id='print_health_check',
            replace_existing=True,
            max_instances=1,
        )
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
