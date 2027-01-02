"""AI-C01 / AI-R17-F01 业务装配顺序、晚绑定和跨端入口契约。"""
import ast
from pathlib import Path

import app as w


def _ordered(*names):
    endpoints = [rule.endpoint for rule in w.app.url_map.iter_rules()]
    positions = [endpoints.index(name) for name in names]
    assert positions == sorted(positions)
    for name in names:
        rules = [r for r in w.app.url_map.iter_rules(name)]
        assert len({(r.rule, tuple(sorted(r.methods))) for r in rules}) == len(rules)


def test_mount_blueprints(monkeypatch):
    assert list(w.app.blueprints) == ['ai', 'ai_v2', 'unit', 'ai_feedback', 'ai_excel']
    _ordered('ai.tools', 'ai_excel.api_document_ocr_excel', 'supplier_list')
    actions = w.app.extensions['wms.ocr_excel.actions']
    for value in (True, False):
        monkeypatch.setattr(w, '_ai_llm_configured', lambda: value)
        assert actions.llm_configured() is value


def test_mount_catalog():
    _ordered('supplier_list', 'category_list', 'material_list', 'warehouse_list',
             'contract_list', 'backup_page', 'approval_list')


def test_mount_mobile():
    _ordered('mobile_home', 'mobile_scan_submit', 'wechat_share_page')
    for endpoint in ('ai_excel.api_document_ocr_excel', 'mobile_scan_submit', 'mobile_asr'):
        view = w.app.view_functions[endpoint]
        assert f'{view.__module__}.{view.__name__}' in w.csrf._exempt_views


def test_mount_sales():
    _ordered('opening_stock_list', 'transfer_list', 'sales_quote_list', 'requisition_list')


def test_bind_assistant(monkeypatch):
    extensions = w.app.extensions
    for allowed in ('sales', 'purchase'):
        monkeypatch.setattr(w, '_ai_capability_allowed_by_rollout',
                            lambda capability, role, uid: role == allowed and uid == 3)
        check = extensions['wms_ai_rollout_allowed']
        assert check('read', allowed, 3)
        assert not check('read', allowed, 2)
        assert not check('read', 'finance', 3)
        monkeypatch.setattr(w, '_ai_handle_warehouse_assistant_request', lambda payload: (allowed, payload))
        assert extensions['wms_assistant'].assistant({'id': 3}) == (allowed, {'id': 3})


def test_mount_operations(monkeypatch):
    _ordered('copy_out_order', 'debug_in_order', 'bom_list', 'work_order_list',
             'mrp_workbench', 'mrp_work_demand', 'api_work_order_demand', 'check_list',
             'purchase_request_list', 'adjustment_list')
    receipts = []
    monkeypatch.setattr(w, '_async_wechat_share_on_complete', receipts.append)
    w.app.extensions['wms_share_completed_receipt'](73)
    assert receipts == [73]


def test_mount_reporting():
    _ordered('document_bom_print_options', 'system_runtime_status', 'report',
             'export_bom_template', 'alert_list', 'print_queue_create_job', 'print_templates')
    hooks = [hook.__name__ for hook in w.app.before_request_funcs[None]]
    guards = ['_enforce_legacy_html_print_roles', 'runtime_pause_guard',
              '_block_anonymous_print_template_static', 'enforce_read_only_role']
    assert [hook for hook in hooks if hook in guards] == guards


def test_mount_access(monkeypatch):
    _ordered('change_own_password', 'api_csrf_refresh', 'native_api_assistant_chat',
             'native_api_outbound_qr_config')
    bindings = w.app.extensions['wms.native_api.bindings']
    assert bindings is w._native_bindings
    assert bindings.csrf is w.csrf
    for enabled in (True, False):
        monkeypatch.setattr(w, 'price_dimension_enabled', lambda: enabled)
        assert bindings.price_dimension_enabled() is enabled


def test_bind_speech():
    assert w.app.extensions['wms_asr_endpoint'] is w._asr_tokenhub_endpoint


def test_bind_replenishment(monkeypatch):
    extensions = w.app.extensions
    assert extensions['wms_extracted_draft'] is w._ai_create_draft_from_extracted
    monkeypatch.setattr(w, '_ai_replenishment_out_qty_by_material', lambda days: {5: days})
    assert extensions['wms_replenishment_out'](7) == {5: 7}
    for enabled in (True, False):
        monkeypatch.setattr(w, 'price_dimension_enabled', lambda: enabled)
        assert extensions['wms_replenishment_prices']() is enabled


def test_bind_status(monkeypatch):
    status = w.app.extensions['wms_assistant_status']
    monkeypatch.setattr(w, '_ai_llm_model', lambda *, purpose: 'test-' + purpose)
    assert status.model(purpose='vision') == 'test-vision'
    assert w._native_bindings.ai_llm_model() == 'test-text'


def test_bind_insights(monkeypatch):
    handlers = w.app.extensions['wms_insight_handlers']
    assert handlers.flow == w._query_router.flow
    assert handlers.stock == w._query_router.stock
    monkeypatch.setattr(w, '_ai_fast_route_response', lambda message, context: context[message])
    assert handlers.fast_route('key', {'key': 'test'}) == 'test'


def test_mount_material_lookup():
    _ordered('unbind_employee_picker_device', 'material_all_api', 'material_info_api')


def test_mount_procurement():
    _ordered('material_info_api', 'project_bom_shortage', 'review_project_requisition',
             'api_purchase_order_todo_summary', 'api_purchase_order_selectable')


def test_mount_navigation():
    _ordered('api_purchase_order_selectable', 'api_document_navigation', 'api_ai_agent_budget_check')


def test_mount_controls():
    _ordered('api_ai_agent_budget_check', 'api_ai_data_retention_validate',
             'api_ai_business_quality_snapshot', 'api_ai_launch_acceptance_metrics')


def test_mount_acceptance():
    _ordered('api_ai_launch_acceptance_metrics', 'api_ai_rollout_status',
             'api_ai_acceptance_go_no_go', 'index')


def test_mount_dashboard():
    _ordered('index', 'api_subcontract_quick_issue', 'ai_ops_dashboard',
             'ai_replenishment_page', 'ai_agent_task_list')


def test_mount_document_jobs():
    _ordered('ai_document_job_list', 'ai_material_alias_list', 'ai_document_confirm')


def test_mount_sharing():
    _ordered('ai_document_confirm', 'share_order_pdf', 'share_order_image', 'wechat_helper_tasks')


def test_mount_ocr():
    _ordered('wechat_helper_report_task', 'document_ocr_page', 'api_document_ocr',
             'api_ai_document_feedback')


def test_mount_workbenches():
    _ordered('ai_warehouse_workbench_page', 'ai_purchase_workbench_page',
             'ai_sales_workbench_page', 'ai_supplier_evaluation_page',
             'api_sales_order_selectable', 'api_ai_sales_draft_check')


def test_entry_only_calls_assembly_stages():
    root = Path(w.__file__).parent
    entry = ast.parse((root / 'app.py').read_bytes())
    from scripts.verify_wms_bugs import _assembly_sources

    sources, _ = _assembly_sources((root / 'app.py').read_text(encoding='utf-8'))
    # Only invoked phases and direct re-exports. Verify bindings, then the actual calls.
    scopes = [entry, *(ast.parse(source) for source in sources.values())]
    imports = {}
    for scope in scopes:
        for node in scope.body:
            if isinstance(node, ast.ImportFrom) and node.module.startswith('assembly.'):
                for item in node.names:
                    if not item.name.startswith(('mount_', 'bind_', '_assemble_')):
                        continue
                    assert not item.asname
                    if node.module in ('assembly.entry_catalog', 'assembly.operations_api'):
                        assert scope is entry and node.module.split('.')[-1] in sources
                        continue
                    assert item.name not in imports
                    imports[item.name] = node.module
    calls = []
    # A constants re-export can live beside a real mount. Inspect calls in
    # every mount separately, never allow a registration in an entry factory.
    mounts = {}
    registrars = []
    for path in (root / 'assembly').glob('*.py'):
        for fn in ast.parse(path.read_bytes()).body:
            if not isinstance(fn, ast.FunctionDef) or not fn.name.startswith(('mount_', 'bind_')):
                continue
            assert fn.name not in mounts
            mounts[fn.name] = 'assembly.' + path.stem
            registrars.extend(n.func.id for n in ast.walk(fn) if isinstance(n, ast.Call)
                              and isinstance(n.func, ast.Name) and n.func.id.startswith('register_')
                              and n.func.id.endswith('_routes'))
    assert 'register_work_order_demand_routes' in registrars
    assert 'register_material_control_routes' in registrars
    assert len(registrars) == len(set(registrars)) == 75
    for name, owner in mounts.items():
        assert imports[name] == owner
    # Keep the entire entry and every stage in scope. Only a real mount
    # (never a sibling declaration, factory, or module body) may register.
    registration_calls = set()
    for scope in scopes[1:]:
        for fn in scope.body:
            if isinstance(fn, ast.FunctionDef) and fn.name in mounts:
                assert not fn.decorator_list and not fn.args.defaults and not any(fn.args.kw_defaults)
                registration_calls.update(n for n in ast.walk(fn) if isinstance(n, ast.Call)
                                          and ast.unparse(n.func) in registrars)
    for node in (n for tree in scopes for n in ast.walk(tree)):
        if isinstance(node, ast.Call):
            name = ast.unparse(node.func)
            if name.startswith('register_') and name.endswith('_routes'):
                assert node in registration_calls
            assert name not in {'app.register_blueprint', 'register_project_bom_operations'}
            if name in imports:
                calls.append(name)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and ast.unparse(target.value) == 'app.extensions':
                    assert ast.literal_eval(target.slice) == 'wms_maintenance_paths'
    stages = {node.name: 'assembly.' + path.stem for path in (root / 'assembly').glob('*.py')
              for node in ast.parse(path.read_bytes()).body if isinstance(node, ast.FunctionDef)}
    assert stages == imports
    assert sorted(calls) == sorted(stages)
