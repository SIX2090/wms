"""基础资料、库存、打印、工程、发货和采购等路由不得再依赖主应用的初始化顺序。"""
import ast
import inspect
from pathlib import Path

import pytest

from tests.test_purchase_selection_search_scope import selection_case


@pytest.mark.parametrize('module', [
    'project_bom', 'project_bom_sheet', 'project_bom_operations', 'project_progress', 'label', 'sales_shipment',
    'purchase_order_lookup', 'material_lookup', 'document_navigation',
    'category', 'customer', 'department', 'employee', 'supplier', 'unit', 'unit_supplier_import',
    'label_barcode', 'print_routing', 'stock_query',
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
    if module in ('category', 'print_routing'):
        assert not any(name and name.startswith('routes.') for name in imports)
    if module == 'purchase_order_lookup':
        assert 'routes.purchase_order' not in imports


def test_sales_shipment_receipt_dependency():
    path = Path(__file__).resolve().parents[1] / 'app' / 'routes' / 'sales_shipment.py'
    imports = [alias.name for node in ast.walk(ast.parse(path.read_bytes()))
               if isinstance(node, ast.ImportFrom) and node.module == 'routes.shipment_receipts'
               for alias in node.names]
    assert set(imports) <= {'register_shipment_receipts'}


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


def test_register_material_lookup_routes(selection_case):
    w, _, _ = selection_case
    for kind in ('all', 'search', 'info'):
        endpoint = f'material_{kind}_api'
        rule, = w.app.url_map.iter_rules(endpoint)
        assert inspect.unwrap(w.app.view_functions[endpoint]).__module__ == 'routes.material_lookup'
        assert rule.rule == f'/api/material/{kind}'
        assert rule.methods == {'GET', 'POST', 'HEAD', 'OPTIONS'}
        client = w.app.test_client()
        for method in ('get', 'post'):
            response = getattr(client, method)(rule.rule, headers={'Accept': 'application/json'})
            assert response.status_code == 401


def test_register_document_navigation_routes(selection_case):
    w, client, _ = selection_case
    rule, = w.app.url_map.iter_rules('api_document_navigation')
    view = w.app.view_functions['api_document_navigation']
    assert inspect.unwrap(view).__module__ == 'routes.document_navigation'
    assert rule.rule == '/api/document_navigation/<module_key>'
    assert rule.methods == {'GET', 'HEAD', 'OPTIONS'}
    path = '/api/document_navigation/in_order'
    # selection_case 持有应用上下文。匿名请求独立加载用户，避免 Flask-Login
    # 在外层 g 中保留匿名身份并污染后面的仓管请求。
    with w.app.app_context():
        assert w.app.test_client().get(path, headers={'Accept': 'application/json'}).status_code == 401
    assert client.get(path).status_code == 200
    assert client.get('/api/document_navigation/unknown').status_code == 404
    assert client.get(path, query_string={'business_type': '销售出库'}).status_code == 400


def test_register_supplier_routes(selection_case):
    w, _, _ = selection_case
    for endpoint, url, methods in (
        ('supplier_list', '/supplier', {'GET'}),
        ('add_supplier', '/supplier/add', {'GET', 'POST'}),
        ('get_supplier', '/supplier/<int:supplier_id>', {'GET'}),
        ('edit_supplier', '/supplier/<int:supplier_id>/edit', {'POST'}),
        ('delete_supplier', '/supplier/delete', {'POST'}),
    ):
        rule, = w.app.url_map.iter_rules(endpoint)
        assert rule.rule == url
        assert rule.methods - {'HEAD', 'OPTIONS'} == methods


def test_shared_options_cache_and_workstation():
    from routes import options_api, print_queue, print_routing
    from services import options_cache, print_workstation

    assert options_api._POOL_CACHE is options_cache._POOL_CACHE
    assert options_api._POOL_LOCK is options_cache._POOL_LOCK
    assert options_api.invalidate_options_pool is options_cache.invalidate_options_pool
    assert print_queue.workstation_is_online is print_workstation.workstation_is_online
    assert print_routing.workstation_is_online is print_workstation.workstation_is_online
