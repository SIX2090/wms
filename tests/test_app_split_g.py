"""入口拆分 G 组。核对同一对象、调用时读取和历史调用点。"""
from unittest.mock import Mock

import pytest
import app as w


def test_entry_default_owners():
    from core import settings, setting_secrets
    from services.outbound_qr_confirm import OUTBOUND_QR_SETTING_DEFINITIONS, OUTBOUND_QR_SETTING_GROUP_KEY
    from services import master_defaults, print_layout_defaults, print_template_defaults, report_paging
    from ai import knowledge_store
    from ai.analysis import replenishment_answers
    from ai.documents import recognition_jobs
    from ai.ops import agent_run_store, retention_store

    assert w.SYSTEM_SETTING_DEFINITIONS is settings.SYSTEM_SETTING_DEFINITIONS
    qr_keys = []
    for group in w.SYSTEM_SETTING_GROUPS:
        for item in group['settings']:
            if group['key'] == OUTBOUND_QR_SETTING_GROUP_KEY:
                # 扫码设置在基础字典之后独立注册，两个容器各持有一份副本。
                registered = w.SYSTEM_SETTING_DEFINITIONS[item['key']]
                assert registered == item and registered is not item
                qr_keys.append(item['key'])
            else:
                assert w.SYSTEM_SETTING_DEFINITIONS[item['key']] is item
    assert qr_keys == [setting['key'] for setting in OUTBOUND_QR_SETTING_DEFINITIONS]
    assert w.SecretEncryptionError is setting_secrets.SecretEncryptionError
    assert w.DEFAULT_WAREHOUSES is master_defaults.DEFAULT_WAREHOUSES
    assert [row['code'] for row in w.DEFAULT_WAREHOUSES] == ['WH001', 'WH002', 'WH003']
    assert w.DEFAULT_LABEL_CELLS is print_layout_defaults.DEFAULT_LABEL_CELLS
    assert w.DEFAULT_LABEL_LAYOUT is print_layout_defaults.DEFAULT_LABEL_LAYOUT
    for cell in w.DEFAULT_LABEL_CELLS:
        position = f"{cell['row']}-{cell['col']}"
        assert w.DEFAULT_LABEL_LAYOUT[position]['field'] == cell['field']
    assert w.DEFAULT_IN_ORDER_HTML_TEMPLATE is print_template_defaults.DEFAULT_IN_ORDER_HTML_TEMPLATE
    assert w.DEFAULT_OUT_ORDER_HTML_TEMPLATE is print_template_defaults.DEFAULT_OUT_ORDER_HTML_TEMPLATE
    assert w.AI_KNOWLEDGE_VERSION_STATUSES is knowledge_store.AI_KNOWLEDGE_VERSION_STATUSES
    assert w.AI_KNOWLEDGE_VERSION_STATUS_LABELS is knowledge_store.AI_KNOWLEDGE_VERSION_STATUS_LABELS
    assert w.AI_KNOWLEDGE_VERSION_SOURCES is knowledge_store.AI_KNOWLEDGE_VERSION_SOURCES
    assert w.AI_AGENT_LOCK_STATUSES is agent_run_store.AI_AGENT_LOCK_STATUSES
    assert w.AI_AGENT_HUMAN_CONFIRM_STATUSES is agent_run_store.AI_AGENT_HUMAN_CONFIRM_STATUSES
    assert w.AI_CLEANUP_LOG_CATEGORIES is retention_store.AI_CLEANUP_LOG_CATEGORIES
    assert w.AI_DOCUMENT_JOB_STATUSES is recognition_jobs.AI_DOCUMENT_JOB_STATUSES
    assert w.AI_DOCUMENT_JOB_STATUS_LABELS is recognition_jobs.AI_DOCUMENT_JOB_STATUS_LABELS
    assert set(w.AI_DOCUMENT_JOB_STATUSES) == set(w.AI_DOCUMENT_JOB_STATUS_LABELS)
    assert w.AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD == replenishment_answers.AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD == 0.6
    assert w.REPORT_EXPORT_BATCH_SIZE == report_paging.REPORT_EXPORT_BATCH_SIZE == 5000
    assert w.REPORT_ROW_LIMIT == report_paging.REPORT_ROW_LIMIT == 50000
    assert w.LEDGER_ROW_LIMIT == report_paging.LEDGER_ROW_LIMIT == 50000


def test_entry_seeds_keep_late_inputs(monkeypatch):
    custom = ({'code': 'SYN', 'name': '合成仓'},)
    warehouse = Mock(return_value=object())
    templates = Mock(side_effect=ValueError('synthetic failure'))
    excel = Mock()
    monkeypatch.setattr(w, 'DEFAULT_WAREHOUSES', custom)
    monkeypatch.setattr(w, 'DEFAULT_IN_ORDER_HTML_TEMPLATE', 'synthetic in')
    monkeypatch.setattr(w, 'DEFAULT_OUT_ORDER_HTML_TEMPLATE', 'synthetic out')
    monkeypatch.setattr(w, '_seed_warehouses', warehouse)
    monkeypatch.setattr(w, '_seed_print_templates', templates)
    monkeypatch.setattr(w, '_ensure_builtin_excel_template_file', excel)
    assert w.ensure_default_warehouses() is warehouse.return_value
    warehouse.assert_called_once_with(custom)
    with pytest.raises(ValueError, match='synthetic failure'):
        w.ensure_default_print_templates()
    templates.assert_called_once_with('synthetic in', 'synthetic out', ensure_excel=excel)
    excel.assert_not_called()


def test_entry_registries_keep_order_and_handler_identity():
    assert [(s["name"], s["handler"]) for s in w.AI_LOCAL_SKILLS] == [
        ('skill_catalog', w._ai_skill_catalog_response),
        ('system_api_catalog', w._ai_system_api_catalog_response),
        ('knowledge_base', w._ai_knowledge_response),
        ('stage4_deep_analysis', w._ai_stage4_deep_analysis_response),
        ('vision_status', w._ai_vision_status_response),
        ('stock_shortage_help', w._ai_stock_shortage_help_response),
        ('purchase_order_receive', w._ai_purchase_order_receive_response),
        ('usage_help', w._ai_usage_help_response),
        ('basic_conversation', w._ai_basic_conversation_response),
        ('exception_workbench', w._ai_exception_workbench_response),
        ('agent_patrol', w._ai_agent_patrol_response),
        ('sales_workbench', w._ai_sales_workbench_response),
        ('purchase_workbench', w._ai_purchase_workbench_response),
        ('purchase_replenishment_draft', w._ai_create_purchase_request_draft_response),
        ('supplier_profile', w._ai_supplier_profile_response),
        ('supplier_followup', w._ai_supplier_followup_response),
        ('master_data_health', w._ai_master_data_health_response),
        ('master_data_fix_list', w._ai_master_data_fix_list_response),
        ('system_health', w._ai_system_health_response),
        ('system_fix_list', w._ai_system_fix_list_response),
        ('master_data_import_assistant', w._ai_master_data_import_response),
        ('user_permission_assistant', w._ai_user_permission_response),
        ('operation_audit_assistant', w._ai_operation_audit_response),
        ('product_suggestion_assistant', w._ai_product_suggestion_response),
        ('ai_benchmark_roadmap', w._ai_benchmark_roadmap_response),
        ('ai_task_list', w._ai_task_list_response),
        ('page_navigator', w._ai_page_navigation_response),
        ('excel_table_document', w._ai_excel_table_document_response),
        ('delivery_note_inbound', w._ai_delivery_note_inbound_response),
    ]
    assert list(w.AI_TOOL_DISPATCHERS) == [
        'warehouse_insights',
        'purchase_insights',
        'sales_insights',
        'replenishment_planning',
        'master_data_insights',
        'admin_insights',
        'stock_query',
        'stock_flow_query',
    ]
    assert list(w.AI_TOOL_DISPATCHERS.values()) == [
        w._ai_warehouse_insights_response,
        w._ai_purchase_insights_response,
        w._ai_sales_insights_response,
        w._ai_replenishment_planning_response,
        w._ai_master_data_insights_response,
        w._ai_admin_insights_response,
        w._ai_stock_query_response,
        w._ai_flow_query_response,
    ]
    assert list(w.REPORT_BUILDERS) == [
        'inventory_turnover',
        'material_movement',
        'inventory',
        'inventory_analysis',
        'inventory_aging',
        'return_quality_analysis',
        'in_detail',
        'purchase_in_detail',
        'supplier_reconciliation',
        'customer_reconciliation',
        'all_outbound_detail',
        'actual_purchase_in_by_supplier',
        'actual_purchase_in_by_material',
        'out_detail',
        'requisition_detail',
        'other_out_detail',
        'summary',
        'check',
        'ledger',
        'warehouse_monthly',
        'purchase_order_execution',
        'supplier_purchase_summary',
        'material_purchase_summary',
        'purchase_price_analysis',
        'subcontract',
        'subcontract_fee_reconciliation',
        'requisition',
        'requisition_variance',
    ]
    assert list(w.REPORT_BUILDERS.values()) == [
        w.build_inventory_turnover_report,
        w._build_material_movement_report,
        w._build_inventory_report,
        w._build_inventory_analysis_report,
        w._build_inventory_aging_report,
        w._build_return_quality_analysis_report,
        w._build_in_detail_report,
        w._build_purchase_in_detail_report,
        w._build_supplier_reconciliation_report,
        w._build_customer_reconciliation_report,
        w._build_all_outbound_detail_report,
        w._build_actual_purchase_in_by_supplier_report,
        w._build_actual_purchase_in_by_material_report,
        w._build_out_detail_report,
        w._build_requisition_detail_report,
        w._build_other_out_detail_report,
        w._build_summary_report,
        w._build_check_report,
        w._build_ledger_report,
        w._build_warehouse_monthly_report,
        w._build_purchase_order_execution_report,
        w._build_supplier_purchase_report,
        w._build_material_purchase_report,
        w._build_purchase_price_report,
        w._build_subcontract_report,
        w._build_subcontract_fee_reconciliation_report,
        w._build_requisition_report,
        w._build_requisition_variance_report,
    ]
    assert list(w.SQL_PAGED_REPORT_BUILDERS) == [
        'material_movement',
        'in_detail',
        'purchase_in_detail',
        'out_detail',
        'requisition_detail',
        'other_out_detail',
        'check',
        'purchase_order_execution',
        'summary',
        'supplier_purchase_summary',
        'material_purchase_summary',
        'purchase_price_analysis',
        'requisition',
        'subcontract',
        'inventory_analysis',
    ]
    assert list(w.SQL_PAGED_REPORT_BUILDERS.values()) == [
        w._sql_paged_material_movement_report,
        w._sql_paged_in_detail_report,
        w._sql_paged_purchase_in_detail_report,
        w._sql_paged_out_detail_report,
        w._sql_paged_requisition_detail_report,
        w._sql_paged_other_out_detail_report,
        w._sql_paged_check_report,
        w._sql_paged_purchase_execution_report,
        w._sql_paged_summary_report,
        w._sql_paged_supplier_purchase_report,
        w._sql_paged_material_purchase_report,
        w._sql_paged_purchase_price_analysis_report,
        w._sql_paged_requisition_report,
        w._sql_paged_subcontract_report,
        w._sql_paged_inventory_analysis_report,
    ]


def test_ai_ops_constants_are_imported_after_session_setup():
    """AI-R13 / AI-R14 的存储模块会触发 ai.ops 初始化，不能提前到扫码设置之前。"""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / 'app'
    entry = ast.parse((root / 'app.py').read_bytes())
    session, = [n for n in entry.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                and ast.unparse(n.value.func) == '_assemble_session_setup']
    seen = set()
    for node in entry.body:
        if not isinstance(node, ast.ImportFrom) or not node.module.startswith('assembly.'):
            continue
        source = root / (node.module.replace('.', '/') + '.py')
        for item in ast.parse(source.read_bytes()).body:
            if isinstance(item, ast.ImportFrom) and item.module.startswith('ai.ops.'):
                assert node.lineno > session.lineno, (node.module, item.module)
                seen.update(a.name for a in item.names)
    assert {'AI_AGENT_LOCK_STATUSES', 'AI_AGENT_HUMAN_CONFIRM_STATUSES', 'AI_CLEANUP_LOG_CATEGORIES'} <= seen
