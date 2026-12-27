"""移动端、业务初始化和主数据的原有兼容接口。"""

from dataclasses import dataclass
from typing import Any, Callable

from services.mobile_payloads import (
    MOBILE_API_PAGE_SIZE_MAX,
    MOBILE_API_PAGE_SIZE_DEFAULT,
    _mobile_paginate,
    _in_order_detail_payload, _in_order_payload, _out_order_detail_payload, _out_order_payload,
    api_json_success, api_material_payload, build_material_locations_map, parse_api_lines,
)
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
from services.stock_primitives import _material_alert_status_values
from services.web_document_idempotency import (
    web_document_command_idempotent,
    stage_document_response,
)
from core.auth import _bind_password_strength
from services.account_queries import (
    _audit_date_arg, _audit_datetime_bounds, _audit_iter_pages, _audit_risk_condition,
    _has_other_active_admin, _normalize_user_status, _user_status_label, DISABLED_USER_STATUSES,
    USER_STATUS_LABELS,
)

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
from services.material_copy import (
    _material_similarity_key, find_similar_materials, generate_material_copy_code,
    generate_material_copy_name, material_name_spec_exists,
)
from services.import_rows import (
    _build_col_map, _find_or_create_customer, _find_or_create_material, _find_or_create_supplier,
    _find_or_create_unit, _get_excel_cell, _get_excel_number, _import_result, _parse_excel_date,
    _parse_form_date, _read_import_sheet, _workbook_response, reuse_material_by_name_spec,
)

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
from services.master_filters import (
    build_category_tree_rows, build_category_parent_options, _status_from_master_keyword,
    _get_master_list_filters, _apply_simple_search, _apply_master_order,
    _apply_master_advanced_filters, _warehouse_query_from_args, _department_query_from_args,
)
from services.master_defaults import _bind_category_defaults


@dataclass(frozen=True)
class MasterInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    _bulk_delete_model_required: Any
    _clear_business_data: Any
    _is_private_or_loopback_host: Any
    _revert_completed_to_pending: Any
    _zero_all_material_stock: Any
    inventory_alert_enabled: Any
    startup_db_upgrade_disabled: Any


def _assemble_master(
    app, current: Callable[[], MasterInputs],
):
    """移动端、业务初始化和主数据的原有兼容接口。"""
    _material_normal_stock_filter = _bind_normal_stock_filter(lambda: current().inventory_alert_enabled())
    validate_password_strength = _bind_password_strength(app)
    _zero_all_material_stock, _bulk_delete_model = _bind_initialization_cleanup(app)

    def _init_business_data_keep_users_and_settings(include_master_data=False):
        return current()._clear_business_data(
            include_master_data, revert=current()._revert_completed_to_pending,
            zero_stock=current()._zero_all_material_stock, delete_required=current()._bulk_delete_model_required,
        )

    _save_material_image_from_url = _bind_image_download(
        app, _is_private_or_loopback_host=lambda host: current()._is_private_or_loopback_host(host),
    )
    ensure_material_category_tree_defaults = _bind_category_defaults(lambda: current().startup_db_upgrade_disabled())

    return (
        _material_normal_stock_filter, validate_password_strength, _zero_all_material_stock, _bulk_delete_model,
        _init_business_data_keep_users_and_settings, _save_material_image_from_url,
        ensure_material_category_tree_defaults,
    )
