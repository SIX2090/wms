"""工程、发货、标签和采购读接口不得再依赖主应用的初始化顺序。"""
import ast
import inspect
from pathlib import Path

import pytest

from tests.test_purchase_selection_search_scope import selection_case


@pytest.mark.parametrize('module', [
    'project_bom', 'project_bom_sheet', 'project_bom_operations', 'project_progress', 'label', 'sales_shipment',
    'purchase_order_lookup',
])
def test_route_imports_without_main(module):
    path = Path(__file__).resolve().parents[1] / 'app' / 'routes' / f'{module}.py'
    tree = ast.parse(path.read_bytes())
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imports.append(node.module)
        elif isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
    assert 'app' not in imports
    if module == 'purchase_order_lookup':
        assert 'routes.purchase_order' not in imports


def test_project_work_order_contract_dependency():
    from services import project_bom, project_bom_supply
    assert project_bom_supply.project_work_order_contract is project_bom.project_work_order_contract
    source = ast.parse(inspect.getsource(project_bom))
    assert not any(isinstance(node, ast.ImportFrom) and node.module == 'services.project_bom_supply'
                   for node in ast.walk(source))


def test_register_project_bom_operations(selection_case):
    from app import app
    urls = {rule.endpoint: rule.rule for rule in app.url_map.iter_rules()}
    assert urls['project_bom_shortage'] == '/contract/<int:id>/project-bom/shortage'
    assert urls['create_project_purchase_request'] == '/contract/<int:id>/project-bom/purchase-request'
    assert urls['create_project_requisition'] == '/contract/<int:id>/project-bom/requisition'
    assert urls['review_project_requisition'] == '/requisition/<int:id>/project-bom/review'
    client = app.test_client()
    response = client.get('/contract/1/project-bom/shortage', headers={'Accept': 'application/json'})
    assert response.status_code == 401


def test_register_purchase_order_lookup_routes(selection_case):
    w, client, ids = selection_case
    for endpoint, path in (
        ('api_purchase_order_todo_summary', '/api/purchase_order/todo_summary'),
        ('api_purchase_order_selectable', '/api/purchase_order/selectable'),
    ):
        rules = list(w.app.url_map.iter_rules(endpoint))
        assert [rule.rule for rule in rules] == [path]
        assert rules[0].methods == {'GET', 'HEAD', 'OPTIONS'}
        assert inspect.unwrap(w.app.view_functions[endpoint]).__module__ == 'routes.purchase_order_lookup'
        assert client.post(path).status_code == 405
    data = client.get('/api/purchase_order/selectable?page=2&limit=1').get_json()
    assert data['total'] == 2 and data['total_pages'] == 2
    assert [item['purchase_order_id'] for item in data['items']] == [ids['orders'][1]]


def test_build_purchase_order_todo_summary(selection_case):
    w, client, ids = selection_case
    order = w.db.session.get(w.PurchaseOrder, ids['orders'][0])
    order.total_amount = 31.25
    w.db.session.commit()
    summary = w.build_purchase_order_todo_summary()
    assert summary['open_count'] == 2
    assert summary['pending_receipt_qty'] == summary['remaining_qty'] == 20
    for setting, expected in [('0', None), ('1', 31.25)]:
        w.set_system_setting('price_dimension_enabled', setting)
        w.db.session.commit()
        data = client.get('/api/purchase_order/todo_summary').get_json()
        assert data['summary']['open_count'] == 2
        assert data['orders'][0]['id'] == order.id
        assert data['orders'][0]['total_amount'] == expected


def test_purchase_order_status_label():
    from app import purchase_order_status_label
    assert purchase_order_status_label('partial') == '部分入库'
    assert purchase_order_status_label('closed') == '已关闭'
    assert purchase_order_status_label('legacy') == 'legacy'
    assert purchase_order_status_label(None) == '-'
