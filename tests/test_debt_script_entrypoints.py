"""旧验证脚本必须复核同一隔离内存库，禁止在使用点直接初始化应用。"""
import ast
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = (
    'scripts/crawl_all_pages.py',
    'scripts/enumerate_routes.py',
    'scripts/fix_revert_stock_issue.py',
    'scripts/repro_material_delete.py',
    'scripts/repro_material_delete_ref.py',
    'scripts/verify_batch_limit.py',
    'scripts/verify_bug_2026_07_29_all.py',
    'scripts/verify_bug_2026_08_02_001.py',
    'scripts/verify_bug_2026_08_02_002.py',
    'scripts/verify_bug_2026_08_02_003.py',
    'scripts/verify_bug_2026_08_02_004.py',
    'scripts/verify_bug_2026_08_02_005.py',
    'scripts/verify_bug_2026_08_02_007.py',
    'scripts/verify_empty_database_startup.py',
    'scripts/verify_future_date_guard.py',
    'scripts/verify_init_business_data.py',
    'scripts/verify_ledger_required_material.py',
    'scripts/verify_opening_stock_multi_warehouse.py',
    'scripts/verify_other_order_toolbar.py',
    'scripts/verify_real_db_warehouse_stock.py',
    'scripts/verify_sales_module.py',
    'scripts/verify_warehouse_reports.py',
    'scripts/verify_wms_bugs.py',
)
BLOCKED = {'crawl_all_pages.py', 'verify_bug_2026_08_02_005.py',
           'verify_init_business_data.py', 'verify_real_db_warehouse_stock.py'}


@pytest.mark.parametrize('path', SCRIPTS)
def test_script_loads_verified_memory_app(path):
    tree = ast.parse((ROOT / path).read_bytes())
    if Path(path).name in BLOCKED:
        first = next(n for n in tree.body if not isinstance(n, ast.Expr)
                     and not (isinstance(n, ast.ImportFrom) and n.module == '__future__'))
        assert isinstance(first, ast.Raise)
    raw = [n for n in ast.walk(tree)
           if (isinstance(n, ast.Import) and any(a.name == 'app' for a in n.names))
           or (isinstance(n, ast.ImportFrom) and n.module == 'app'
               and any(a.name == 'app' for a in n.names))]
    assert not raw, path
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name) and n.func.id == 'load_synthetic_test_app']
    assert len(calls) == 1
    imports = [n.lineno for n in ast.walk(tree)
               if isinstance(n, ast.ImportFrom) and n.module == 'app']
    assert all(calls[0].lineno < line for line in imports)
