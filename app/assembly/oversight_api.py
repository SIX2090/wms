"""AI-R17-F01 发布核验及报表看板依赖。"""

from dataclasses import dataclass
from typing import Any, Callable


# 保留历史配置别名。运维路由每次请求重新读取时间和策略。
from routes.ai_ops_controls import _ai_data_retention_config
from assembly.governance import mount_controls

# 卡片 9B（第 1 批）：12 条灰度发布与上线验收管理路由及快照辅助已迁出至零 app 依赖模块
# app/routes/ai_rollout_acceptance.py；此处保留辅助别名与动态回调注册以 100% 兼容历史 monkeypatch。
from routes.ai_rollout_acceptance import (  # noqa: E402
    _ai_r17f01_apply_snapshot,
    _ai_r17f01_record_event,
    _ai_r17f01_take_snapshot as _route_ai_r17f01_take_snapshot,
)
from assembly.governance import mount_acceptance
from ai.ops.page_access import _ai_page_capability_denied_response
import sqlite3
import shutil
import glob
from pathlib import Path
from sqlite_startup import create_sqlite_online_backup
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

# 业务路由在公共服务初始化后统一装配，不再从路由模块反向导入 app。
from assembly.dashboard import mount_dashboard
from assembly.documents import mount_document_jobs, mount_sharing, mount_ocr
from assembly.workbenches import mount_workbenches


@dataclass(frozen=True)
class OversightInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    AIAcceptanceDailySnapshot: Any
    _ai_allowed_user_ids: Any
    _ai_bc_acquire_lock: Any
    _ai_bc_query_human_confirmation: Any
    _ai_bc_query_lock: Any
    _ai_bc_query_retry_records: Any
    _ai_bc_release_lock: Any
    _ai_bc_save_human_confirmation: Any
    _ai_bc_save_retry_record: Any
    _ai_bc_update_human_confirmation: Any
    _ai_call_llm_document_extract: Any
    _ai_capability_allowed: Any
    _ai_data_retention_config: Any
    _ai_dr_delete_records: Any
    _ai_dr_query_expired: Any
    _ai_dr_query_logs: Any
    _ai_dr_save_log: Any
    _ai_f02_query_daily_counts: Any
    _ai_f02_query_daily_quality: Any
    _ai_f02_query_rollback_events: Any
    _ai_f02_query_rollout_info: Any
    _ai_f02_query_sample_lists: Any
    _ai_force_fallback: Any
    _ai_global_enabled: Any
    _ai_r17f01_apply_snapshot: Any
    _ai_r17f01_record_event: Any
    _ai_r17f01_take_snapshot: Any
    _ai_rollout_mode: Any
    _build_order_share_image: Any
    _wechat_share_output_dir: Any
    api_error: Any
    build_purchase_order_todo_summary: Any
    datetime: Any
    generate_order_no: Any
    inventory_alert_enabled: Any
    price_dimension_enabled: Any


def _assemble_oversight(
    STOCK_COMPARE_EPSILON, _ai_analyze_out_order_anomalies, _ai_create_confirmed_document_draft,
    _ai_create_draft_from_extracted, _ai_document_confirm_allowed, _ai_draft_idempotency,
    _ai_inventory_health_report, _ai_record_document_attempt, _ai_record_document_job, _ai_replenishment_report,
    _ai_report_prices_visible, _build_order_share_pdf, _route_models, _wechat_helper_authorized, app, csrf,
    web_or_api_role_required, current: Callable[[], OversightInputs],
):
    """AI-R17-F01 发布核验及报表看板依赖。"""
    mount_controls(
        app,
        get_datetime=lambda: current().datetime,
        acquire_lock=lambda *a, **kw: current()._ai_bc_acquire_lock(*a, **kw),
        query_lock=lambda *a, **kw: current()._ai_bc_query_lock(*a, **kw),
        release_lock=lambda *a, **kw: current()._ai_bc_release_lock(*a, **kw),
        save_human_confirmation=lambda *a, **kw: current()._ai_bc_save_human_confirmation(*a, **kw),
        update_human_confirmation=lambda *a, **kw: current()._ai_bc_update_human_confirmation(*a, **kw),
        query_human_confirmation=lambda *a, **kw: current()._ai_bc_query_human_confirmation(*a, **kw),
        save_retry_record=lambda *a, **kw: current()._ai_bc_save_retry_record(*a, **kw),
        query_retry_records=lambda *a, **kw: current()._ai_bc_query_retry_records(*a, **kw),
        query_expired=lambda *a, **kw: current()._ai_dr_query_expired(*a, **kw),
        delete_records=lambda *a, **kw: current()._ai_dr_delete_records(*a, **kw),
        save_cleanup_log=lambda *a, **kw: current()._ai_dr_save_log(*a, **kw),
        query_cleanup_logs=lambda *a, **kw: current()._ai_dr_query_logs(*a, **kw),
        retention_config_fn=lambda dry_run=True: current()._ai_data_retention_config(dry_run=dry_run),
    )
    _ai_r17f01_take_snapshot = mount_acceptance(
        app,
        snapshot_source=_route_ai_r17f01_take_snapshot,
        get_datetime=lambda: current().datetime,
        get_daily_snapshot_model=lambda: current().AIAcceptanceDailySnapshot,
        get_rollout_mode=lambda: current()._ai_rollout_mode(),
        get_allowed_user_ids=lambda: current()._ai_allowed_user_ids(),
        get_global_enabled=lambda: current()._ai_global_enabled(),
        get_force_fallback=lambda: current()._ai_force_fallback(),
        take_snapshot=lambda: current()._ai_r17f01_take_snapshot(),
        apply_snapshot=lambda snap: current()._ai_r17f01_apply_snapshot(snap),
        record_event=lambda *a, **kw: current()._ai_r17f01_record_event(*a, **kw),
        query_daily_counts=lambda target_date: current()._ai_f02_query_daily_counts(target_date),
        query_daily_quality=lambda target_date: current()._ai_f02_query_daily_quality(target_date),
        query_rollout_info=lambda *a, **kw: current()._ai_f02_query_rollout_info(*a, **kw),
        query_sample_lists=lambda s, e: current()._ai_f02_query_sample_lists(s, e),
        query_rollback_events=lambda s, e: current()._ai_f02_query_rollback_events(s, e),
        api_error_fn=lambda msg, status=400: current().api_error(msg, status),
    )
    app.jinja_env.globals.update(document_terms=document_terms, line_terms=line_terms)
    app.jinja_env.globals['document_row_revision'] = _document_row_revision
    mount_dashboard(
        app,
        build_purchase_order_todo_summary=lambda *args, **kwargs: current().build_purchase_order_todo_summary(*args, **kwargs),
        inventory_alert_enabled=lambda *args, **kwargs: current().inventory_alert_enabled(*args, **kwargs),
        generate_order_no=lambda *args, **kwargs: current().generate_order_no(*args, **kwargs),
        models=_route_models,
        ai_capability_allowed=lambda *args, **kwargs: current()._ai_capability_allowed(*args, **kwargs),
        ai_inventory_health_report=_ai_inventory_health_report,
        ai_replenishment_report=_ai_replenishment_report,
        price_dimension_enabled=lambda *args, **kwargs: current().price_dimension_enabled(*args, **kwargs),
    )
    mount_document_jobs(
        app,
        ai_call_llm_document_extract=lambda *args, **kwargs: current()._ai_call_llm_document_extract(*args, **kwargs),
        ai_create_draft_from_extracted=_ai_create_draft_from_extracted,
        ai_document_confirm_allowed=_ai_document_confirm_allowed,
        models=_route_models,
        ai_record_document_attempt=_ai_record_document_attempt,
        ai_create_confirmed_document_draft=_ai_create_confirmed_document_draft,
        ai_draft_idempotency=_ai_draft_idempotency,
    )
    mount_sharing(
        app,
        build_order_share_image=lambda *args, **kwargs: current()._build_order_share_image(*args, **kwargs),
        build_order_share_pdf=_build_order_share_pdf,
        wechat_helper_authorized=_wechat_helper_authorized,
        wechat_share_output_dir=lambda *args, **kwargs: current()._wechat_share_output_dir(*args, **kwargs),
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
        build_purchase_order_todo_summary=lambda *args, **kwargs: current().build_purchase_order_todo_summary(*args, **kwargs),
        models=_route_models,
        ai_capability_allowed=lambda *args, **kwargs: current()._ai_capability_allowed(*args, **kwargs),
        price_dimension_enabled=lambda *args, **kwargs: current().price_dimension_enabled(*args, **kwargs),
        STOCK_COMPARE_EPSILON=STOCK_COMPARE_EPSILON,
        ai_analyze_out_order_anomalies=_ai_analyze_out_order_anomalies,
        ai_report_prices_visible=_ai_report_prices_visible,
    )

    return (
        _ai_r17f01_take_snapshot,
    )
