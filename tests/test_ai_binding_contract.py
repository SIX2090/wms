"""AI-C01、AI-R17-F01、AI-C01-FIX-PRICE-20261216-001 绑定与入口边界。"""
import ast
from pathlib import Path

import pytest
from flask import has_app_context
from flask_login import login_user

import app as w
from ai.legacy import business_access, report_prices_visible
from ai.read_answers import can_query
from ai.read_queries import read_query_response
from models.ai import AIRolloutAudit
from tests.test_ai_text_query_regressions import query_case


@pytest.mark.parametrize('role,expected', [
    ('admin', True), ('warehouse', True), ('purchase', True),
    ('sales', False), ('finance', False), ('production', False),
])
def test_purchase_insights_keeps_order_read_scope(query_case, role, expected):
    user = query_case[1]
    user.role = role
    w.set_system_setting('ai_feature_global_enabled', '1')
    w.set_system_setting('ai_feature_rollout_mode', 'allowlist')
    w.set_system_setting('ai_feature_allowed_user_ids', str(user.id))
    w.db.session.commit()
    with w.app.test_request_context('/api/ai/purchase_followup_workbench'):
        assert not business_access('purchase_insights')
        assert login_user(user)
        assert business_access('purchase_insights') is expected
        w.set_system_setting('ai_feature_global_enabled', '0')
        assert not business_access('purchase_insights')


def test_rollout_uses_request_identity_and_records_denial(query_case):
    user = query_case[1]
    user.role = 'warehouse'
    w.set_system_setting('ai_feature_global_enabled', '1')
    w.set_system_setting('ai_feature_rollout_mode', 'allowlist')
    w.set_system_setting('ai_feature_allowed_user_ids', str(user.id + 1))
    w.db.session.commit()
    with w.app.test_request_context('/api/ai/purchase_followup_workbench'):
        assert login_user(user)
        assert not business_access('purchase_insights')
        w.db.session.flush()
        denial = AIRolloutAudit.query.one()
        assert (denial.user_id, denial.role, denial.capability, denial.stage) == (
            user.id, 'warehouse', 'purchase_insights', 'allowlist',
        )
        w.set_system_setting('ai_feature_allowed_user_ids', str(user.id))
        assert business_access('purchase_insights')
        assert AIRolloutAudit.query.count() == 1


def test_price_binding_is_live_and_keeps_warehouse_scope(query_case):
    with w.app.test_request_context('/api/ai/warehouse_assistant'):
        assert not can_query('warehouse_insights')
        assert login_user(query_case[1])
        assert can_query('warehouse_insights')
        for enabled in (True, False, True):
            w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            assert report_prices_visible() is enabled
            for name, value in [('原料仓A', '140元'), ('成品仓B', '1000元')]:
                data = read_query_response(name + '库存金额多少').get_json()
                if enabled:
                    assert name in data['reply'] and value in data['reply']
                else:
                    assert '价格显示已关闭' in data['reply']
                    assert value not in str(data)


def test_price_defaults_to_hidden_outside_app_context():
    assert not has_app_context()
    assert report_prices_visible() is False


_APP_DIR = Path(__file__).resolve().parents[1] / 'app'


def _reverse_imports(tree, *, runtime_status=False):
    # 覆盖延迟导入和别名。仅部署自检通过变量加载 certifi / pypdf。
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(item.name in {'app', 'app.app', '__main__'} for item in node.names):
                yield node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.module in {'app', 'app.app', '__main__'}:
                yield node.lineno
            if node.module in {'sys', 'importlib', 'builtins'} and any(
                alias.name in {'modules', 'import_module', '__import__'} for alias in node.names
            ):
                yield node.lineno
        elif isinstance(node, ast.Name) and node.id == '__import__':
            yield node.lineno
        elif isinstance(node, ast.Attribute) and node.attr in {'import_module', 'modules', '__import__'}:
            if not (runtime_status and ast.unparse(node) == 'importlib.import_module'):
                yield node.lineno
        elif runtime_status and isinstance(node, ast.Call) and ast.unparse(node.func) == 'importlib.import_module':
            if ast.unparse(node) != 'importlib.import_module(name)':
                yield node.lineno


def test_business_modules_do_not_reimport_entry():
    problems = []
    for folder in ('ai', 'core', 'models', 'routes', 'services'):
        for path in (_APP_DIR / folder).rglob('*.py'):
            tree = ast.parse(path.read_bytes(), filename=str(path))
            relative = path.relative_to(_APP_DIR).as_posix()
            for line in _reverse_imports(tree, runtime_status=relative == 'services/runtime_status.py'):
                problems.append((relative, line))
    assert not problems


# 迁出时删去对应名称。单看函数数量无法拦截“迁走一项又塞入一项”。
MAX_ENTRY_FUNCTIONS = 363
MAX_ENTRY_LINES = 16554
_ENTRY_NAMES = frozenset("""
_ai_add_agent_step _ai_admin_insights_response _ai_agent_patrol_response _ai_agent_task_query
_ai_alias_management_response _ai_analysis_category_summary _ai_analysis_consumption_trend
_ai_analysis_inventory_turnover _ai_analysis_low_stock_report _ai_analysis_stock_value _ai_analysis_supplier
_ai_analyze_out_order_anomalies _ai_api_route_group _ai_append_history _ai_basic_conversation_response
_ai_benchmark_roadmap_response _ai_business_context_text _ai_call_llm_chat _ai_call_llm_document_extract
_ai_call_llm_document_vision_extract _ai_call_llm_intent _ai_call_llm_vision _ai_capability_allowed
_ai_capability_allowed_by_rollout _ai_chat_effort _ai_check_draft_creation_gate _ai_clock_response
_ai_commit_draft_with_idempotency _ai_confirmation_action _ai_confirmation_material_candidates
_ai_confirmation_payload _ai_context_purchase_order_id _ai_context_value _ai_create_adjustment_draft
_ai_create_agent_task _ai_create_check_draft _ai_create_confirmed_document_draft
_ai_create_draft_from_extracted _ai_create_in_order_draft _ai_create_out_order_draft
_ai_create_purchase_request_draft_response _ai_create_transfer_draft _ai_dc_query_existing_drafts
_ai_default_warehouse _ai_degrade_local_only _ai_delivery_note_inbound_response _ai_dispatch_registered_tool
_ai_document_confirm_allowed _ai_document_job_confirmation_payload _ai_document_job_url
_ai_dr_delete_records _ai_draft_business_key_from_items _ai_draft_execution_allowed _ai_draft_idempotency
_ai_draft_identity_extra _ai_draft_url_if_exists _ai_duplicate_group_count _ai_excel_table_document_response
_ai_exception_explain_response _ai_exception_workbench_response _ai_execute_intent
_ai_extract_transfer_locations _ai_f02_check_draft_adoption _ai_fail_agent_task _ai_fast_route_response
_ai_find_completed_draft_by_external_message_id _ai_find_entry_conversation _ai_find_same_content_draft
_ai_finish_agent_task _ai_flow_query_response _ai_force_fallback _ai_generated_document_ref _ai_get_history
_ai_handle_chat_clear_request _ai_handle_chat_stream_request _ai_handle_warehouse_assistant_request
_ai_identity_response _ai_inventory_discrepancy_response _ai_inventory_health_report _ai_is_api_route
_ai_is_purchase_order_receive_request _ai_knowledge_response _ai_llm_api_key _ai_llm_configured
_ai_llm_enabled _ai_llm_endpoint _ai_llm_error_message _ai_llm_headers _ai_llm_max_tokens _ai_llm_model
_ai_llm_model_for_purpose _ai_llm_parse_stock_intent _ai_llm_timeout_seconds _ai_llm_url_is_plaintext_remote
_ai_llm_vision_enabled _ai_mark_document_job_draft_created _ai_master_data_fix_list_response
_ai_master_data_health_response _ai_master_data_import_response _ai_master_data_insights_response
_ai_match_warehouse _ai_material_from_context _ai_material_master_issues _ai_material_not_found_response
_ai_model_status_text _ai_net_consumption_by_material _ai_note_usage _ai_operation_audit_response
_ai_ops_metrics _ai_override_value _ai_page_capability_denied_response _ai_page_navigation_catalog
_ai_page_navigation_response _ai_pending_document_cards _ai_pending_document_count
_ai_pending_request_qty_by_material _ai_percentile _ai_pf_query_multi_order_candidates
_ai_prelaunch_add_check _ai_prelaunch_checks _ai_product_suggestion_response _ai_purchase_followup_orders
_ai_purchase_insights_response _ai_purchase_order_from_context_or_message
_ai_purchase_order_receive_response _ai_purchase_price_risk_cards _ai_purchase_replenishment_candidates
_ai_purchase_replenishment_cards _ai_purchase_workbench_response _ai_question_history
_ai_r17f01_take_snapshot _ai_recent_inbound_material_ids _ai_record_capability_audit
_ai_record_document_attempt _ai_record_document_job _ai_registered_backup_files _ai_replenishment_open_qty
_ai_replenishment_out_qty_by_material _ai_replenishment_planning_response _ai_replenishment_report
_ai_report_mom_insights _ai_report_page _ai_report_prices_visible _ai_resolve_draft_warehouse _ai_role_label
_ai_rule_based_response _ai_run_purchase_followup_agent _ai_run_sales_followup_agent
_ai_run_warehouse_patrol_agent _ai_safe_url_for _ai_sales_committed_qty_by_material
_ai_sales_insights_response _ai_sales_workbench_response _ai_save_field_confirmations_from_form
_ai_should_try_business_chat _ai_should_try_general_chat _ai_should_try_llm_document
_ai_skill_catalog_response _ai_smart_replenishment_out_qty_by_material _ai_smart_replenishment_report
_ai_stage4_days_of_supply_report _ai_stage4_deep_analysis_response _ai_stage4_out_qty_by_material
_ai_stage4_shortage_report _ai_stage4_slow_moving_report _ai_stage4_stocktake_variance_report
_ai_stage4_supplier_performance_report _ai_stock_query_response _ai_stock_shortage_help_response
_ai_stock_transactions _ai_store_document_confirmation _ai_strip_general_chat_marker _ai_supplier_deliveries
_ai_supplier_followup_response _ai_supplier_from_message _ai_supplier_profile_response
_ai_system_api_catalog _ai_system_api_catalog_response _ai_system_fix_list_response
_ai_system_health_response _ai_task_list_response _ai_task_priority_label _ai_test_llm_vision
_ai_today_issued_materials _ai_today_received_materials _ai_today_summary _ai_tool_call_dispatch_response
_ai_top_supplier_by_recent_purchase _ai_try_create_in_order_from_context_purchase_order
_ai_try_create_in_order_from_purchase_order_matches _ai_try_llm_document_response _ai_try_local_skills
_ai_try_text_document_response _ai_understand_question _ai_update_document_job _ai_usage_help_response
_ai_user_permission_response _ai_vision_status_response _ai_vision_try_create_draft _ai_warehouse_error
_ai_warehouse_insights_response _ai_warehouse_txn_filter _analysis_warehouse _asr_call_tokenhub
_asr_tokenhub_endpoint _async_wechat_share_on_complete _backfill_opening_stock_docs
_build_actual_purchase_in_by_material_report _build_actual_purchase_in_by_supplier_report
_build_all_outbound_detail_report _build_check_report _build_customer_reconciliation_report
_build_in_detail_report _build_inventory_analysis_report _build_inventory_report _build_ledger_report
_build_material_purchase_report _build_order_share_image _build_order_share_pdf
_build_other_out_detail_report _build_out_detail_report _build_purchase_in_detail_report
_build_purchase_order_execution_report _build_purchase_price_report _build_report_excel_download
_build_report_filters _build_report_payload _build_requisition_detail_report
_build_return_quality_analysis_report _build_subcontract_fee_reconciliation_report
_build_supplier_purchase_report _build_supplier_reconciliation_report _build_warehouse_monthly_report
_bulk_delete_model _bulk_delete_model_required _collect_check_rows _collect_in_detail_rows
_collect_ledger_rows _collect_out_detail_rows _collect_purchase_order_execution_rows
_collect_report_export_rows _compute_asset_version _compute_static_version _create_opening_stock_doc_table
_customer_statement_rows _db_safe_rollback _ensure_builtin_excel_template_file
_ensure_default_print_templates_unconditional _env_flag _find_or_create_warehouse
_init_business_data_keep_users_and_settings _inventory_columns _is_private_or_loopback_host
_iter_report_export_batches _load_share_order _material_normal_stock_filter _materials_sharing_name
_mobile_paginate _next_opening_stock_doc_no _other_order_navigation _prepare_startup_files
_register_sqlite_pragma_listener _remove_backup_with_sidecars _report_export_truncation
_resolve_bearer_user_silent _resolve_optional_ai_warehouse _resolve_sqlite_db_path
_revert_completed_to_pending _run_explicit_startup_maintenance _run_startup_db_maintenance
_save_material_image_from_url _search_material_images_online _secret_decrypt _secret_encrypt
_set_sqlite_pragma _share_order_labels _sql_paged_check_report _sql_paged_in_detail_report
_sql_paged_inventory_analysis_report _sql_paged_other_out_detail_report _sql_paged_out_detail_report
_sql_paged_purchase_execution_report _sql_paged_purchase_in_detail_report
_sql_paged_requisition_detail_report _sqlite_table_has_print_job _startup_backup_interval_seconds
_stock_txn_backfill_ready _voice_llm_chat _wechat_helper_authorized _wechat_helper_task_payload
_wechat_share_cleanup_old_images _wechat_share_cleanup_old_images_daily _wechat_share_deliver
_wechat_share_get_helper_health _wechat_share_helper_health_url _wechat_share_helper_url_allowed
_wechat_share_order _wechat_share_output_dir _wechat_share_safe_filename _wechat_share_send_image
_wechat_share_send_wecom _wechat_share_wecom_image_bytes _zero_all_material_stock add_login_log
apply_security_headers backfill_empty_warehouse_documents backfill_stock_txn_warehouse_id
backup_sqlite_on_startup block_location_modules_when_disabled cleanup_dangling_opening_stock_transactions
create_sqlite_online_backup deduct_stock enforce_initial_password_change enforce_read_only_role
ensure_admin_user_exists ensure_bootstrap_admin_user ensure_default_print_templates
ensure_default_warehouses ensure_department_table ensure_excel_print_template_table
ensure_in_order_item_batch_columns ensure_inventory_check_columns ensure_material_category_tree_defaults
ensure_material_dedupe_unique_index ensure_material_status_column ensure_opening_stock_doc_columns
ensure_opening_stock_doc_table ensure_outbound_department_columns ensure_print_job_columns
ensure_purchase_return_source_columns ensure_sales_return_source_columns
ensure_stock_transaction_warehouse_id_column find_material_dedupe_conflicts get_database_file_path
get_system_setting_bool get_system_setting_float get_system_setting_int github_auto_update_enabled
guarded_drop_all handle_csrf_error handle_exception init_notification_scheduler initialize_database
inject_query_helpers internal_error inventory_alert_enabled limit_query_string_length load_user
merge_material_duplicates method_not_allowed mobile_api_idempotent not_found price_dimension_enabled
purchase_return_requires_order refresh_session_lifetime resolve_document_batch_no run_due_wechat_share_jobs
run_wechat_share_for_today startup_db_touch_disabled startup_db_upgrade_disabled unauthorized
validate_password_strength wants_json_error_response
""".split())


def test_entry_does_not_grow_new_functions():
    source = (_APP_DIR / 'app.py').read_text(encoding='utf-8-sig')
    functions = [
        node.name for node in ast.parse(source).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    assert len(functions) == len(set(functions))
    assert not set(functions) - _ENTRY_NAMES
    assert len(functions) <= MAX_ENTRY_FUNCTIONS
    assert len(source.splitlines()) <= MAX_ENTRY_LINES
