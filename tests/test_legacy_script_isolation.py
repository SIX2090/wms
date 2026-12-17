"""不导入或执行旧脚本。只校验真实保护调用与独立拒绝分支。"""
import ast
from pathlib import Path

import pytest

from tests import test_audit_growth_ratchets as growth
from tests.test_standalone_verify_db_guard_20261108 import executable_statements, isolated_guard

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = (
    'enumerate_routes.py',
    'fix_revert_stock_issue.py',
    'repro_material_delete.py',
    'repro_material_delete_ref.py',
    'verify_batch_limit.py',
    'verify_bug_2026_07_29_all.py',
    'verify_bug_2026_08_02_001.py',
    'verify_bug_2026_08_02_002.py',
    'verify_bug_2026_08_02_003.py',
    'verify_bug_2026_08_02_004.py',
    'verify_bug_2026_08_02_007.py',
    'verify_empty_database_startup.py',
    'verify_future_date_guard.py',
    'verify_ledger_required_material.py',
    'verify_opening_stock_multi_warehouse.py',
    'verify_other_order_toolbar.py',
    'verify_sales_module.py',
    'verify_warehouse_reports.py',
)


@pytest.mark.parametrize('filename', SCRIPTS)
def test_script_refuses_unverified_runtime_before_application(filename):
    tree = ast.parse((ROOT / 'scripts' / filename).read_text(encoding='utf-8-sig'))
    body = executable_statements(tree)
    name = {'verify_batch_limit.py': '_bootstrap_app', 'verify_sales_module.py': 'run_runtime_tests'}.get(filename)
    if name:
        entry = next(n for n in body if isinstance(n, ast.FunctionDef) and n.name == name)
        body = executable_statements(entry)
    guard, memory, runtime = body[:3]
    assert isinstance(guard, ast.If) and ast.unparse(guard.test) == '__package__'
    for branch in (guard.body, guard.orelse):
        assert len(branch) == 1 and branch[0].module == 'verify_db_guard'
        assert {a.name for a in branch[0].names if not a.asname} == {
            'require_synthetic_memory_database', 'require_isolated_test_runtime'}
    assert ast.unparse(memory) == 'require_synthetic_memory_database()'
    assert ast.unparse(runtime) == 'require_isolated_test_runtime()'
    imports = [n.lineno for n in ast.walk(tree)
               if (isinstance(n, ast.ImportFrom) and n.module == 'app')
               or (isinstance(n, ast.Import) and any(a.name == 'app' for a in n.names))]
    loaders = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
               and isinstance(n.func, ast.Name) and n.func.id == 'load_synthetic_test_app']
    assert len(loaders) == 1 and runtime.lineno < loaders[0].lineno
    assert all(loaders[0].lineno < line for line in imports)
    assert not any(isinstance(n, ast.Import) and any(a.name == 'app' for a in n.names)
                   for n in ast.walk(tree))
    prefix = compile(ast.Module([memory, runtime], []), filename, 'exec')

    def reject_runtime():
        raise SystemExit('unverified runtime')

    for env, reason in [({'DATABASE_URL': 'sqlite:///unexpected.db'}, '安全阻断'),
                        ({'WMS_DATABASE_URI': 'sqlite:///unexpected.db'}, '安全阻断'),
                        ({}, 'unverified runtime')]:
        with pytest.raises(SystemExit, match=reason):
            exec(prefix, {'require_synthetic_memory_database': isolated_guard(env),
                          'require_isolated_test_runtime': reject_runtime})


def test_single_new_write_or_exemption_breaks_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(growth, 'TEMPLATES', tmp_path)
    monkeypatch.setattr(growth, 'APP', tmp_path)
    for file, line, count, check, limit in [
        ('probe.html', "fetch('/probe', {method: 'POST'})\n", growth._raw_write_fetch_count,
         growth.test_template_raw_write_fetch_does_not_grow, 1),
        ('probe.py', '# pydantic:reason=synthetic\n', growth._pydantic_exemption_count,
         growth.test_pydantic_exemptions_do_not_grow, 278),
    ]:
        path = tmp_path / file
        path.write_text(line * limit, encoding='utf-8')
        assert count() == limit
        check()
        path.write_text(line * (limit + 1), encoding='utf-8')
        assert count() == limit + 1
        with pytest.raises(AssertionError):
            check()
