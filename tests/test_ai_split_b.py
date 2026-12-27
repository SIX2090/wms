"""AI-R10, AI-R11, AI-SALES-F02, AI-C12. Entry contracts shared by both versions."""
import csv
from datetime import date
from io import StringIO

import pytest
from bs4 import BeautifulSoup
from flask_login import login_user

import app as w
from tests.test_ai_text_query_regressions import ask, query_case


def _enable():
    w.set_system_setting('ai_feature_global_enabled', '1')
    w.set_system_setting('ai_feature_rollout_mode', 'all')
    w.db.session.commit()


@pytest.mark.parametrize('role', [
    'admin', 'warehouse', 'purchase', 'sales', 'finance', 'production', 'user', 'viewer',
])
def test_workbench_access(query_case, role):
    client, user = query_case[:2]
    user.role = role
    _enable()
    for area, api, roles in [
        ('warehouse', 'warehouse', {'admin', 'warehouse'}),
        ('purchase', 'purchase_followup', {'admin', 'purchase', 'warehouse'}),
        ('sales', 'sales_followup', {'admin', 'sales', 'warehouse'}),
    ]:
        page = client.get(f'/ai/{area}_workbench', headers={'Accept': 'application/json'})
        response = client.get(f'/api/ai/{api}_workbench')
        if role in roles:
            assert page.status_code == response.status_code == 200
            assert f'/api/ai/{api}_workbench' in page.get_data(as_text=True)
            body = response.get_json()
            assert body['status'] == 'success'
            board = body['workbench']
            assert board['read_only_valid'] and len(board['sections']) == 7
            assert (board['user_id'], board['role']) == (user.id, role)
        else:
            assert page.status_code == response.status_code == 403
            assert 'workbench' not in response.get_json()
    for path in ('/ai/ops', '/ai/prelaunch'):
        result = client.get(path, headers={'Accept': 'application/json'})
        assert result.status_code == (200 if role == 'admin' else 403)
    assert w.InOrder.query.count() == 3
    assert w.StockTransaction.query.count() == 3


def test_pending_pages_keep_full_count_and_source(query_case):
    client, _, wa, wb = query_case[:4]
    orders = {f'B-Q-{i:02}' for i in range(24)}
    for index, number in enumerate(sorted(orders)):
        w.db.session.add(w.InOrder(order_no=number, date=date.today(), status='pending',
                                   warehouse=(wa.name, wb.name, '')[index % 3]))
    _enable()
    board = client.get('/api/ai/warehouse_workbench').get_json()['workbench']
    section = next(s for s in board['sections'] if s['key'] == 'today_inbound_pending')
    assert section['count'] == 25 and len(section['items']) == 5
    found = []
    for page, size in [(1, 20), (2, 5)]:
        response = client.get('/ai/warehouse_workbench?section=today_inbound_pending&page=' + str(page))
        assert response.status_code == 200
        doc = BeautifulSoup(response.data, 'html.parser')
        links = doc.select('[data-wms-ai-workbench-detail] tbody a')
        assert len(links) == size
        found.extend(a.get_text(strip=True) for a in links)
    assert set(found) == orders | {'QA-IN-3'}
    assert w.InOrder.query.filter_by(warehouse='').count() == 8
    purchase = client.get('/api/ai/purchase_followup_workbench').get_json()['workbench']
    assert purchase['pending_receipt_qty'] == 6
    assert purchase['remaining_to_push_qty'] == 4


def test_price_switch_real_suggestions_and_csv(query_case):
    client, user, wa, wb, material = query_case[:5]
    material.min_stock = material.reorder_point = 200
    material.price = 9876.54
    _enable()
    for enabled in (True, False):
        w.set_system_setting('price_dimension_enabled', str(int(enabled)))
        w.db.session.commit()
        for wh, expected in [(wa, 8), (wb, 100)]:
            response = client.post('/api/ai/replenishment_suggestions', json={'warehouse_id': wh.id})
            assert response.status_code == 200
            data = response.get_json()
            assert data['summary']['price_enabled'] is enabled
            assert data['summary']['warehouse_name'] == wh.name
            item = next(row for row in data['suggestions'] if row['material_code'] == 'A001')
            assert item['current_stock'] == expected
            assert item['price'] == (9876.54 if enabled else None)
            assert ('9876.54' in response.get_data(as_text=True)) == enabled
            export = client.get('/ai/replenishment_smart', query_string={
                'warehouse_id': wh.id, 'risk': 'all', 'export': 'csv',
            })
            assert export.status_code == 200 and export.mimetype == 'text/csv'
            text = export.data.decode('utf-8-sig')
            rows = list(csv.DictReader(StringIO(text)))
            assert {row['物料编码'] for row in rows} == {'A001', 'A004'}
            assert float(next(r['当前库存'] for r in rows if r['物料编码'] == 'A001')) == expected
            assert '9876.54' not in text and '单价' not in text and '金额' not in text
    assert material.price == 9876.54
    assert w.StockTransaction.query.count() == 3


def test_registered_stock_routes_and_legacy_warehouse(query_case):
    client, user, wa, wb, material = query_case[:5]
    tx = w.StockTransaction.query.filter_by(warehouse_id=wb.id, material_id=material.id).one()
    tx.warehouse_id, tx.location = None, wb.code
    _enable()
    with w.app.test_request_context('/api/ai/warehouse_assistant'):
        login_user(user)
        for wh, expected in [(wa, 8), (wb, 100)]:
            for key, message in [('stock_query', '查A001库存'), ('stock_flow_query', '查A001最近流水')]:
                question = '查' + wh.name + '的' + message[1:]
                assert w._ai_dispatch_registered_tool(key, question, {}) is None
                result = w._ai_dispatch_registered_tool('warehouse_insights', question, {})
                assert result.status_code == 200
                data = result.get_json()
                assert wh.name in data['reply'] and str(expected) in data['reply']
                assert w.AI_TOOL_DISPATCHERS[key](question, {}).get_json() == data
        assert w._ai_dispatch_registered_tool('no_such_tool', '查询库存', {}) is None
    assert '没有找到仓库' in ask(query_case, '查火星仓A001库存')['reply']
    assert tx.warehouse_id is None and w.StockTransaction.query.count() == 3
