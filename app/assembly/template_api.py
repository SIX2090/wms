"""AI-R12 至 R14、AI-R08-F01 状态导出与模板初始化依赖。"""

from dataclasses import dataclass
from typing import Any, Callable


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
from services.purchase_execution import _purchase_pending_draft_receipts_subquery
from services.purchase_execution import _purchase_pending_receipt_line_expr
from services.purchase_monitor import get_purchase_in_transit_by_material
from services.admin_bootstrap import _bind_admin_recovery, _bind_bootstrap_admin


@dataclass(frozen=True)
class TemplateInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    DEFAULT_IN_ORDER_HTML_TEMPLATE: Any
    DEFAULT_OUT_ORDER_HTML_TEMPLATE: Any
    _ensure_builtin_excel_template_file: Any
    _env_flag: Any
    _resolve_sqlite_db_path: Any
    _seed_print_templates: Any
    _sync_default_print_templates: Any
    app: Any


def _assemble_template(
    app, current: Callable[[], TemplateInputs],
):
    """AI-R12 至 R14、AI-R08-F01 状态导出与模板初始化依赖。"""
    _ensure_builtin_excel_template_file = _bind_builtin_excel(app)

    def ensure_default_print_templates():
        return current()._seed_print_templates(
            current().DEFAULT_IN_ORDER_HTML_TEMPLATE, current().DEFAULT_OUT_ORDER_HTML_TEMPLATE,
            ensure_excel=current()._ensure_builtin_excel_template_file,
        )


    def _ensure_default_print_templates_unconditional(db_path=None):
        return current()._sync_default_print_templates(
            db_path, logger=current().app.logger, resolve_path=current()._resolve_sqlite_db_path,
            inbound=current().DEFAULT_IN_ORDER_HTML_TEMPLATE, outbound=current().DEFAULT_OUT_ORDER_HTML_TEMPLATE,
            ensure_excel=current()._ensure_builtin_excel_template_file,
        )

    ensure_bootstrap_admin_user = _bind_bootstrap_admin(app)
    ensure_admin_user_exists = _bind_admin_recovery(app, lambda key: current()._env_flag(key))

    return (
        _ensure_builtin_excel_template_file, ensure_default_print_templates,
        _ensure_default_print_templates_unconditional, ensure_bootstrap_admin_user, ensure_admin_user_exists,
    )
