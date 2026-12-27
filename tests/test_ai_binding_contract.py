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
    for name in ('legacy_migrate.py', 'legacy_stock_tables.py', 'sqlite_startup.py',
                 'sqlite_printing_schema.py', 'sqlite_inventory_schema.py',
                 'sqlite_order_schema.py', 'sqlite_opening_schema.py'):
        tree = ast.parse((_APP_DIR / name).read_bytes())
        problems.extend((name, line) for line in _reverse_imports(tree))
        assert not any(isinstance(n, ast.Name) and n.id == 'globals' for n in ast.walk(tree))
    for folder in ('ai', 'assembly', 'core', 'models', 'routes', 'services'):
        for path in (_APP_DIR / folder).rglob('*.py'):
            tree = ast.parse(path.read_bytes(), filename=str(path))
            relative = path.relative_to(_APP_DIR).as_posix()
            for line in _reverse_imports(tree, runtime_status=relative == 'services/runtime_status.py'):
                problems.append((relative, line))
    assert not problems


# 迁出时删去对应名称。单看函数数量无法拦截“迁走一项又塞入一项”。
MAX_ENTRY_FUNCTIONS = 9
MAX_ENTRY_LINES = 983
_ENTRY_NAMES = frozenset("""
_compute_asset_version
_prepare_startup_files
_register_sqlite_pragma_listener
_run_explicit_startup_maintenance
_set_sqlite_pragma
backfill_empty_warehouse_documents
ensure_default_warehouses
init_notification_scheduler
initialize_database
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


def test_shared_read_dependencies_are_one_way():
    """WMS-AI-THINK-001-FIX-REPORTS. Include function-local imports in both old cycles."""
    from ai import business_reads, read_queries, read_scope
    from services import print_report_values, report_filters, report_print_preview
    from services import report_payload, warehouse_monthly_report

    for name in ('_attributes', '_canonical_spec', '_mark_live_read', '_movement_materials',
                 '_named_materials', '_number', '_warehouse', 'is_purchase_arrival_query'):
        shared = getattr(read_scope, name)
        assert getattr(business_reads, name) is getattr(read_queries, name) is shared
    assert report_filters.visible_report_data is print_report_values.visible_report_data
    assert report_print_preview.visible_report_data is print_report_values.visible_report_data
    assert report_payload.visible_report_data is print_report_values.visible_report_data
    assert warehouse_monthly_report.visible_report_data is print_report_values.visible_report_data

    forbidden = {
        report_payload: {'services.report_print_preview', 'doc_print_excel'},
        warehouse_monthly_report: {'services.report_print_preview', 'doc_print_excel'},
        business_reads: {'ai.read_queries'},
        read_scope: {'ai.read_queries', 'ai.business_reads'},
        report_filters: {'services.report_print_preview', 'doc_print_excel'},
        print_report_values: {'services.report_print_preview', 'doc_print_excel'},
    }
    for module, targets in forbidden.items():
        imports = set()
        for node in ast.walk(ast.parse(Path(module.__file__).read_bytes())):
            if isinstance(node, ast.Import):
                imports.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.add(node.module)
                imports.update(f'{node.module}.{a.name}' for a in node.names)
        assert not imports.intersection(targets), module.__name__
