"""主程序路由拆分：与 .357 快照逐项核对 URL、方法、端点名、装饰器及注册归属。"""
import ast
import inspect
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = {
    'home_dashboard': [
        ('index', '/', ('GET',), ('login_required',)),
    ],
    'subcontract_quick': [
        ('api_subcontract_quick_issue', '/api/subcontract/quick_issue', ('POST',), ("require_role('production')", 'login_required')),
        ('api_subcontract_quick_receive', '/api/subcontract/quick_receive', ('POST',), ("require_role('production')", 'login_required', 'web_document_command_idempotent')),
    ],
    'ai_overview': [
        ('ai_ops_dashboard', '/ai/ops', ('GET',), ('login_required', "require_role('admin')")),
        ('ai_data_retention_page', '/ai/data-retention', ('GET',), ('login_required', "require_role('admin')")),
        ('ai_prelaunch_page', '/ai/prelaunch', ('GET',), ('login_required', "require_role('admin')")),
        ('ai_acceptance_page', '/ai/acceptance', ('GET',), ('login_required', "require_role('admin')")),
        ('ai_business_quality_page', '/ai/business_quality', ('GET',), ('login_required', "require_role('admin')")),
    ],
    'ai_inventory_reports': [
        ('ai_replenishment_page', '/ai/replenishment', ('GET',), ('login_required', "require_role('warehouse', 'purchase')")),
        ('ai_replenishment_live_page', '/ai/replenishment_live', ('GET',), ('login_required', "require_role('warehouse', 'purchase')")),
        ('ai_inventory_health_live_page', '/ai/inventory_health_live', ('GET',), ('login_required', "require_role('warehouse')")),
        ('ai_inventory_health_page', '/ai/inventory_health', ('GET',), ('login_required', "require_role('warehouse', 'purchase')")),
        ('ai_replenishment_smart_page', '/ai/replenishment_smart', ('GET',), ('login_required', "require_role('warehouse', 'purchase')")),
        ('ai_replenishment_suggestions', '/api/ai/replenishment_suggestions', ('POST',), ('login_required',)),
        ('ai_inventory_health', '/api/ai/inventory_health', ('POST',), ('login_required',)),
    ],
    'ai_agent_tasks': [
        ('ai_agent_task_list', '/ai/agent_tasks', ('GET',), ('login_required',)),
        ('ai_agent_task_detail', '/ai/agent_tasks/<int:id>', ('GET',), ('login_required',)),
        ('ai_agent_run_warehouse_patrol', '/ai/agent_tasks/run/warehouse_patrol', ('POST',), ("require_role('warehouse')", 'login_required')),
        ('ai_agent_run_purchase_followup', '/ai/agent_tasks/run/purchase_followup', ('POST',), ("require_role('purchase')", 'login_required')),
        ('ai_agent_run_sales_followup', '/ai/agent_tasks/run/sales_followup', ('POST',), ("require_role('sales')", 'login_required')),
    ],
    'ai_document_jobs': [
        ('ai_document_job_list', '/ai/document_jobs', ('GET',), ('login_required',)),
        ('ai_document_job_detail', '/ai/document_jobs/<int:id>', ('GET',), ('login_required',)),
        ('ai_document_job_reopen_confirmation', '/ai/document_jobs/<int:id>/confirm', ('POST',), ('login_required',)),
        ('ai_document_job_retry', '/ai/document_jobs/<int:id>/retry', ('POST',), ('login_required',)),
        ('ai_document_job_feedback', '/ai/document_jobs/<int:id>/feedback', ('POST',), ('login_required',)),
    ],
    'ai_material_aliases': [
        ('ai_material_alias_list', '/ai/material_alias', ('GET',), ("require_role('warehouse', 'purchase')", 'login_required')),
        ('ai_material_alias_add', '/ai/material_alias/add', ('POST',), ("require_role('warehouse', 'purchase')", 'login_required')),
        ('ai_material_alias_delete', '/ai/material_alias/<int:id>/delete', ('POST',), ("require_role('warehouse', 'purchase')", 'login_required')),
    ],
    'ai_document_confirmation': [
        ('ai_document_confirm', '/ai/document_confirm/<token>', ('GET', 'POST'), ("require_role('warehouse', 'purchase', 'production')", 'login_required')),
    ],
    'document_share': [
        ('share_order_pdf', '/api/share_pdf/<module_key>/<int:id>', ('GET',), ('login_required', "require_role('warehouse', 'finance', 'purchase', 'production', 'sales')")),
        ('share_order_image', '/api/share_image/<module_key>/<int:id>', ('GET',), ('login_required', "require_role('warehouse', 'finance', 'purchase', 'production', 'sales')")),
    ],
    'wechat_helper_api': [
        ('wechat_helper_tasks', '/api/wechat_helper/tasks', ('POST',), ('csrf.exempt',)),
        ('wechat_helper_task_image', '/api/wechat_helper/task/<int:log_id>/image', ('POST',), ('csrf.exempt',)),
        ('wechat_helper_report_task', '/api/wechat_helper/task/<int:log_id>/report', ('POST',), ('csrf.exempt',)),
    ],
    'ai_document_ocr': [
        ('document_ocr_page', '/ai/document_ocr', ('GET',), ('login_required', "require_role('warehouse', 'purchase')")),
        ('api_document_ocr', '/api/ai/document_ocr', ('POST',), ('csrf.exempt', "web_or_api_role_required('warehouse', 'purchase')")),
    ],
    'ai_field_feedback': [
        ('api_ai_document_feedback', '/api/ai/document_feedback', ('POST',), ('login_required',)),
        ('api_ai_document_quality', '/api/ai/document_quality', ('GET',), ('login_required',)),
    ],
    'ai_workbenches': [
        ('ai_warehouse_workbench_page', '/ai/warehouse_workbench', ('GET',), ('login_required', "require_role('warehouse')")),
        ('api_ai_warehouse_workbench', '/api/ai/warehouse_workbench', ('GET',), ('login_required',)),
        ('ai_purchase_workbench_page', '/ai/purchase_workbench', ('GET',), ('login_required', "require_role('purchase', 'warehouse')")),
        ('api_ai_purchase_followup_workbench', '/api/ai/purchase_followup_workbench', ('GET',), ('login_required',)),
        ('ai_sales_workbench_page', '/ai/sales_workbench', ('GET',), ('login_required', "require_role('sales', 'warehouse')")),
        ('api_ai_sales_followup_workbench', '/api/ai/sales_followup_workbench', ('GET',), ('login_required',)),
    ],
    'ai_advice': [
        ('ai_supplier_evaluation_page', '/ai/supplier_evaluation', ('GET',), ('login_required', "require_role('warehouse', 'purchase')")),
        ('api_supplier_evaluation', '/api/ai/supplier_evaluation', ('POST',), ('login_required',)),
        ('ai_location_recommendation', '/ai/location_recommendation', ('GET',), ('login_required', "require_role('warehouse')")),
        ('api_recommend_location', '/api/ai/recommend_location', ('POST',), ('login_required',)),
        ('ai_demand_forecast', '/ai/demand_forecast', ('GET',), ('login_required', "require_role('warehouse', 'purchase')")),
        ('api_demand_forecast', '/api/ai/demand_forecast', ('POST',), ('login_required',)),
    ],
    'sales_order_lookup': [
        ('api_sales_order_selectable', '/api/sales_order/selectable', ('GET',), ("require_role('warehouse', 'purchase', 'sales')", 'login_required')),
    ],
    'ai_sales_checks': [
        ('api_ai_out_order_anomaly_analysis', '/api/ai/out_order/<int:id>/anomaly_analysis', ('GET',), ("require_role('warehouse', 'purchase', 'production', 'sales')", 'login_required')),
        ('api_ai_sales_order_anomaly_analysis', '/api/ai/sales_order/<int:id>/anomaly_analysis', ('GET',), ('login_required', "require_role('sales', 'warehouse', 'finance')")),
        ('api_ai_sales_draft_check', '/api/ai/sales/<int:id>/draft_check', ('POST',), ("require_role('admin', 'warehouse', 'sales')", 'login_required')),
    ],
}


def test_main_is_composition_root_only():
    tree = ast.parse((ROOT / 'app/app.py').read_bytes())
    raw = [node for node in ast.walk(tree)
           if isinstance(node, ast.Call) and ast.unparse(node.func) == 'app.route']
    assert not raw, len(raw)
    for module, specs in CONTRACTS.items():
        tree = ast.parse((ROOT / f'app/routes/{module}.py').read_bytes())
        functions = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        for endpoint, path, methods, decorators in specs:
            route, *wrapped = functions[endpoint].decorator_list
            assert ast.unparse(route.func) == 'app.route'
            assert ast.literal_eval(route.args[0]) == path
            assert tuple(ast.unparse(n) for n in wrapped) == decorators
            assert next((tuple(ast.literal_eval(k.value)) for k in route.keywords
                         if k.arg == 'methods'), ('GET',)) == methods
        assert not any((isinstance(n, ast.ImportFrom) and n.module == 'app')
                       or (isinstance(n, ast.Import) and any(a.name == 'app' for a in n.names))
                       for n in ast.walk(tree))


def _assert_registered(module):
    from app import app
    for name, path, methods, _ in CONTRACTS[module]:
        rule, = app.url_map.iter_rules(name)
        assert rule.rule == path
        assert rule.methods == set(methods) | {'OPTIONS'} | ({'HEAD'} if 'GET' in methods else set())
        assert inspect.unwrap(app.view_functions[name]).__module__ == f'routes.{module}'


def test_register_home_dashboard_routes():
    _assert_registered('home_dashboard')


def test_register_subcontract_quick_routes():
    _assert_registered('subcontract_quick')


def test_register_ai_overview_routes():
    _assert_registered('ai_overview')


def test_register_ai_inventory_reports_routes():
    _assert_registered('ai_inventory_reports')


def test_register_ai_agent_tasks_routes():
    _assert_registered('ai_agent_tasks')


def test_register_ai_document_jobs_routes():
    _assert_registered('ai_document_jobs')


def test_register_ai_material_aliases_routes():
    _assert_registered('ai_material_aliases')


def test_register_ai_document_confirmation_routes():
    _assert_registered('ai_document_confirmation')


def test_register_document_share_routes():
    _assert_registered('document_share')


def test_register_wechat_helper_api_routes():
    _assert_registered('wechat_helper_api')


def test_register_ai_document_ocr_routes():
    _assert_registered('ai_document_ocr')


def test_register_ai_field_feedback_routes():
    _assert_registered('ai_field_feedback')


def test_register_ai_workbenches_routes():
    _assert_registered('ai_workbenches')


def test_register_ai_advice_routes():
    _assert_registered('ai_advice')


def test_register_sales_order_lookup_routes():
    _assert_registered('sales_order_lookup')


def test_register_ai_sales_checks_routes():
    _assert_registered('ai_sales_checks')
