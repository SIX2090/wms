# -*- coding: utf-8 -*-
"""卡片 5 纯单元测试：统一价格可见性策略服务（60 组合矩阵 + 零 app/flask 依赖 + 首批三路由接线契约）。"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.price_visibility import (  # noqa: E402
    DEFAULT_PRICE_KEYS,
    OPENING_PRICE_MAINTENANCE_ROLES,
    PricePurpose,
    can_expose_price,
    can_maintain_opening_price,
    filter_price_keys,
    mask_price_value,
)

POLICY_PATH = APP_DIR / 'services' / 'price_visibility.py'
FORBIDDEN_IMPORTS = frozenset({'app', 'routes', 'flask', 'flask_login', 'db', 'models'})
SIX_BUSINESS_ROLES = ('admin', 'warehouse', 'finance', 'purchase', 'sales', 'production')
ALL_FIVE_PURPOSES = (
    PricePurpose.OPENING_MAINTENANCE,
    PricePurpose.DOCUMENT_QUERY,
    PricePurpose.REPORT_DISPLAY,
    PricePurpose.EXPORT_CSV_EXCEL,
    PricePurpose.PRINT_PREVIEW,
)


def _extract_func_source(file_path: Path, func_name: str) -> str:
    source = file_path.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(file_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return ast.get_source_segment(source, node) or ''
    raise AssertionError(f'{file_path.name} 未找到函数 {func_name}')


def test_price_visibility_module_has_zero_app_or_flask_imports():
    """架构纯度：app/services/price_visibility.py 静态 AST 确认 0 次导入 app/routes/flask/flask_login/db/models。"""
    source = POLICY_PATH.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(POLICY_PATH))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split('.', 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split('.', 1)[0])
    leaked = imported_roots & FORBIDDEN_IMPORTS
    assert leaked == set(), f'price_visibility.py 出现禁止依赖: {sorted(leaked)}'


def test_can_maintain_opening_price():
    """A9 精确覆盖：仅 admin 与 warehouse 具备期初计价维护资格，含空白/大小写归一与空值拒绝。"""
    assert OPENING_PRICE_MAINTENANCE_ROLES == frozenset({'admin', 'warehouse'})
    for allowed in ('admin', 'warehouse', ' ADMIN ', 'Warehouse'):
        assert can_maintain_opening_price(allowed) is True
    for denied in ('finance', 'purchase', 'sales', 'production', 'viewer', 'user', '', '   ', None):
        assert can_maintain_opening_price(denied) is False


@pytest.mark.parametrize('price_enabled', [False, True])
@pytest.mark.parametrize('role', SIX_BUSINESS_ROLES)
@pytest.mark.parametrize('purpose', ALL_FIVE_PURPOSES)
def test_can_expose_price_60_combinations(price_enabled, role, purpose):
    """完整 60 组合矩阵（2 开关 × 6 角色 × 5 用途）：严格区分期初维护计价与查询/报表/导出/打印隐价。"""
    actual = can_expose_price(purpose, role, price_enabled=price_enabled)
    if purpose is PricePurpose.OPENING_MAINTENANCE:
        expected = role in ('admin', 'warehouse')
    else:
        expected = price_enabled
    assert actual is expected, (
        f'组合 (price_enabled={price_enabled}, role={role!r}, purpose={purpose.value!r}) '
        f'预期 {expected}，实际 {actual}'
    )


def test_can_expose_price():
    """A9 精确覆盖：支持字符串用途名、viewer/user/None 角色及未知用途 fail-closed。"""
    assert can_expose_price('opening_maintenance', 'warehouse', price_enabled=False) is True
    assert can_expose_price('opening_maintenance', 'finance', price_enabled=True) is False
    assert can_expose_price('document_query', 'admin', price_enabled=False) is False
    assert can_expose_price('document_query', 'viewer', price_enabled=True) is True
    assert can_expose_price('export_csv_excel', 'user', price_enabled=False) is False
    assert can_expose_price('print_preview', None, price_enabled=False) is False
    assert can_expose_price('report_display', None, price_enabled=True) is True

    for invalid_purpose in ('', 'unknown_purpose', 'opening_export', None):
        with pytest.raises(ValueError):
            can_expose_price(invalid_purpose, 'admin', price_enabled=True)


def test_filter_price_keys():
    """A9 精确覆盖：关价时移除价格键、开价时原样保留（含 0 值），且绝不原地修改调用方字典。"""
    assert DEFAULT_PRICE_KEYS == ('price', 'amount')
    original = {'id': 1, 'quantity': 10, 'price': 0, 'amount': 0.0, 'remark': '零元样品'}

    hidden = filter_price_keys(original, expose=False)
    assert hidden == {'id': 1, 'quantity': 10, 'remark': '零元样品'}
    assert 'price' in original and 'amount' in original

    visible = filter_price_keys(original, expose=True)
    assert visible == original and visible is not original

    custom = filter_price_keys(
        {'id': 2, 'estimated_price': 12.5, 'estimated_amount': 25.0, 'qty': 2},
        expose=False,
        keys=('estimated_price', 'estimated_amount'),
    )
    assert custom == {'id': 2, 'qty': 2}


def test_mask_price_value():
    """A9 精确覆盖：开价保留真实 0/0.0/非零值，关价返回隐藏占位值（默认 None，不以 0 冒充）。"""
    assert mask_price_value(0, expose=True) == 0
    assert mask_price_value(0.0, expose=True) == 0.0
    assert mask_price_value(77.77, expose=True) == 77.77
    assert mask_price_value(77.77, expose=False) is None
    assert mask_price_value(0, expose=False) is None
    assert mask_price_value(77.77, expose=False, hidden_value='') == ''


def test_pilot_routes_wired_to_price_visibility_policy():
    """首批试点三路由接入契约：opening_stock / report / export 均经由 price_visibility 裁决并声明精确用途。"""
    opening_path = APP_DIR / 'routes' / 'opening_stock.py'
    report_path = APP_DIR / 'routes' / 'report.py'
    export_path = APP_DIR / 'routes' / 'export.py'

    for path in (opening_path, report_path, export_path):
        src = path.read_text(encoding='utf-8')
        assert 'from services.price_visibility import' in src, f'{path.name} 未导入统一价格策略服务'

    detail_src = _extract_func_source(opening_path, 'opening_stock_doc_detail')
    assert 'PricePurpose.OPENING_MAINTENANCE' in detail_src
    assert 'can_expose_price(' in detail_src

    add_src = _extract_func_source(opening_path, 'opening_stock_doc_add')
    assert 'can_maintain_opening_price(' in add_src

    line_src = _extract_func_source(opening_path, 'get_opening_stock')
    assert 'PricePurpose.DOCUMENT_QUERY' in line_src
    assert 'filter_price_keys(' in line_src

    report_purpose_map = {
        'report_dashboard_ai_insights': 'PricePurpose.REPORT_DISPLAY',
        'report_view': 'PricePurpose.REPORT_DISPLAY',
        'report_api_query': 'PricePurpose.REPORT_DISPLAY',
        'report_print_excel': 'PricePurpose.PRINT_PREVIEW',
        'report_print_preview': 'PricePurpose.PRINT_PREVIEW',
        'report_inout_print': 'PricePurpose.EXPORT_CSV_EXCEL',
        'report_stock_print': 'PricePurpose.EXPORT_CSV_EXCEL',
        'report_stock_print_preview': 'PricePurpose.PRINT_PREVIEW',
    }
    for fn_name, expected_purpose in report_purpose_map.items():
        fn_src = _extract_func_source(report_path, fn_name)
        assert expected_purpose in fn_src, f'report.py:{fn_name} 未声明 {expected_purpose}'
        assert 'can_expose_price(' in fn_src, f'report.py:{fn_name} 未调用 can_expose_price'

    for fn_name in ('export_in_order', 'export_purchase_request', 'export_after_sale_out'):
        fn_src = _extract_func_source(export_path, fn_name)
        assert 'PricePurpose.EXPORT_CSV_EXCEL' in fn_src, f'export.py:{fn_name} 未声明 EXPORT_CSV_EXCEL'
        assert 'can_expose_price(' in fn_src, f'export.py:{fn_name} 未调用 can_expose_price'
