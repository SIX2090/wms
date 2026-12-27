"""BUG-2026-12-27-040. Default selection is a page action, not API consent."""
import pytest

import app as w
from services.warehouse_stock_service import apply_stock_delta


@pytest.fixture()
def report_client():
    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        w.db.drop_all()
        w.db.create_all()
        actor = w.User(username='report-scope', role='admin', password_hash='unused',
                       status='normal', must_change_password=False)
        warehouses = [w.Warehouse(name=f'测试仓{i}', code=f'SCOPE{i}', is_default=i == 1,
                                  status='active') for i in range(1, 5)]
        material = w.Material(code='SCOPE-M', name='四仓物料', stock=0, price=3)
        w.db.session.add_all([actor, material, *warehouses])
        w.db.session.flush()
        for i, warehouse in enumerate(warehouses, 1):
            ok, reason = apply_stock_delta(material, 10 * i, transaction_type='in',
                                           warehouse=warehouse, reference_type='scope_seed')
            assert ok, reason
        w.db.session.commit()
        user_id = actor.get_id()
        ids = [warehouse.id for warehouse in warehouses]
    client = w.app.test_client()
    with client.session_transaction() as session:
        session.update(_user_id=user_id, _fresh=True)
    yield client, ids
    with w.app.app_context():
        assert w.StockTransaction.query.count() == 4
        assert sum(row.quantity for row in w.StockTransaction.query.all()) == 100
        w.db.session.remove()
        w.db.drop_all()


def _rejected(response):
    assert response.status_code == 400, response.request.path
    assert '请选择仓库' in (response.get_json()['msg'] if response.is_json else response.get_data(as_text=True))
    assert 'SCOPE-M'.encode() not in response.data


def test_report_channels_require_selection(report_client):
    client, _ = report_client
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()
    assert len(w.REPORT_BUILDERS) == 28
    for key in w.REPORT_BUILDERS:
        for params in ({}, {'warehouse_id': ''}, {'warehouse_id': '  '}):
            _rejected(client.get('/report/api/' + key, query_string=params))
            _rejected(client.get('/report/api/query', query_string=dict(params, report_type=key, export='excel')))
            for action in ('print_excel', 'print_preview'):
                _rejected(client.get(f'/report/{key}/{action}', query_string=params))


def test_report_default_page_and_explicit_quantities(report_client):
    from bs4 import BeautifulSoup

    client, ids = report_client
    for key, field in [('inventory_turnover', 'closing_quantity'), ('material_movement', 'balance_quantity'),
                       ('inventory_analysis', 'stock'), ('inventory_aging', 'stock')]:
        view = client.get('/report/view/' + key)
        assert view.status_code == 200
        selected = BeautifulSoup(view.data, 'html.parser').select_one('#warehouse_id option[selected]')
        assert selected and selected['value'] == str(ids[0])
        for index, wid in enumerate(ids, 1):
            body = client.get('/report/api/' + key, query_string={'warehouse_id': wid}).get_json()
            assert [row[field] for row in body['data']] == [10 * index]
        assert client.get('/report/api/' + key + '?warehouse_id=0').status_code == 400
    for key in ('purchase_order_execution', 'out_detail', 'purchase_in_detail'):
        assert client.get('/report/api/' + key + '?warehouse_id=0').status_code == 200


def test_stock_search_and_document_exports_require_selection(report_client):
    client, ids = report_client
    for path in ('/in_order/export', '/out_order/export', '/check/export', '/adjustment/export'):
        for params in ({}, {'warehouse_id': ''}):
            _rejected(client.get(path, query_string=params))
        assert client.get(path, query_string={'warehouse_id': ids[1]}).status_code == 200
    for params in ({}, {'warehouse_id': ''}):
        _rejected(client.post('/api/query/search', data=dict(params, keyword='SCOPE-M')))
        _rejected(client.get('/stock_query', query_string=dict(params, search='SCOPE-M')))
    assert client.get('/stock_query').status_code == 200
    assert client.get('/stock_query?warehouse_id=0').status_code == 200

    for nav in ('embedded=1', 'mobile=1'):
        assert client.get('/stock_query?' + nav).status_code == 200
        _rejected(client.get('/stock_query?' + nav + '&warehouse_id='))
        _rejected(client.get('/stock_query?' + nav + '&page=2'))
    for query in ('', '?warehouse_id=', '?warehouse_id=+'):
        _rejected(client.post('/report/dashboard/ai_insights' + query))
