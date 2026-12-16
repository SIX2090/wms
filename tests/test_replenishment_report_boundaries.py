"""Replenishment and sales queries must also be importable without a Flask application."""
import ast
from pathlib import Path

import pytest


@pytest.mark.parametrize('module', [
    'services.inventory_replenishment', 'services.sales_report_print', 'services.purchase_followup',
    'services.sales_fulfillment',
    'services.purchase_execution', 'services.report_filters', 'core.wecom',
    'models.print', 'core.print_settings', 'utils',
    'services.business_initialization', 'services.initialization_tables',
    'services.mobile_ai_access', 'services.native_request_idempotency', 'ai.ops.rollout_runtime',
    'models.core', 'services.wechat_share_cleanup',
    'services.warehouse_monthly_report', 'services.material_movement_report', 'services.ledger_references',
    'services.purchase_fulfillment', 'services.in_order_completion',
    'services.report_detail_summary', 'services.project_bom_supply',
])
def test_query_dependencies_have_no_app_or_route_imports(module):
    source = Path(__file__).resolve().parents[1] / 'app' / (module.replace('.', '/') + '.py')
    imports = []
    for node in ast.walk(ast.parse(source.read_text(encoding='utf-8'))):
        if isinstance(node, ast.ImportFrom):
            imports.append((node.lineno, node.module or ''))
        elif isinstance(node, ast.Import):
            imports.extend((node.lineno, item.name) for item in node.names)
    assert not [(line, name) for line, name in imports if name.split('.')[0] in {'app', 'routes'}]
