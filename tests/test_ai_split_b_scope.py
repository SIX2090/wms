"""AI-C01, AI-C02, AI-C10, AI-C12. Query scopes and confirmed replenishment."""
from flask import session
from flask_login import login_user

import app as w
from ai.documents.purchase_prompts import _purchase_request_estimate
from tests.test_ai_text_query_regressions import ask, query_case


def test_explicit_all_and_default_demand(query_case):
    _, user, wa, wb = query_case[:4]
    with w.app.test_request_context('/api/ai/warehouse_assistant'):
        login_user(user)
        data = w._ai_fast_route_response('查全部仓库A001库存').get_json()
        assert '库存合计 108套' in data['reply']
        assert [card['title'] for card in data['cards']] == [wa.name, wb.name]
    default = ask(query_case, 'A001要领10套够不够')
    assert '库存 8' in default['reply'] and '缺口 2' in default['reply']


def test_denied_warehouse_does_not_expose_data(query_case):
    client, user, _, wb = query_case[:4]
    user.role = 'sales'
    w.set_system_setting('ai_feature_global_enabled', '1')
    w.set_system_setting('ai_feature_rollout_mode', 'all')
    w.db.session.commit()
    with w.app.test_request_context('/api/ai/warehouse_assistant'):
        login_user(user)
        data = w._ai_stock_query_response(f'查{wb.name}的A001库存').get_json()
        assert '没有权限' in data['reply'] and '100套' not in str(data)
    response = client.post('/api/ai/replenishment_suggestions', json={'warehouse_id': wb.id})
    assert response.status_code == 403 and 'suggestions' not in response.get_json()
    export = client.get('/ai/replenishment_smart', query_string={'warehouse_id': wb.id, 'export': 'csv'},
                        headers={'Accept': 'application/json'})
    assert export.status_code == 403 and export.mimetype != 'text/csv'


def test_confirm_replenishment_once(query_case):
    client, user, _, _, _, material = query_case[:6]
    material.min_stock = material.reorder_point = 10
    for name in ('inventory_alert_enabled', 'ai_feature_global_enabled', 'ai_feature_drafts_enabled'):
        w.set_system_setting(name, '1')
    w.set_system_setting('ai_feature_rollout_mode', 'all')
    w.db.session.commit()
    with w.app.test_request_context('/api/ai/warehouse_assistant'):
        login_user(user)
        rows, skipped = w._ai_purchase_replenishment_candidates()
        assert not skipped and len(rows) == 1
        assert rows[0]['material'] == material and rows[0]['suggested_qty'] == 7
        data = w._ai_create_purchase_request_draft_response('生成请购草稿').get_json()
        url = next(a['url'] for a in data['actions'] if '/ai/document_confirm/' in a['url'])
        pending = session['_ai_document_confirmations']
    assert w.PurchaseRequest.query.count() == 0
    with client.session_transaction() as state:
        state['_ai_document_confirmations'] = pending
    form = {'row_count': '1', 'use_row_0': '1', 'material_id_0': str(material.id), 'quantity_0': '7'}
    first = client.post(url, data=form)
    retry = client.post(url, data=form)
    assert first.status_code == retry.status_code == 302 and first.location == retry.location
    order = w.PurchaseRequest.query.one()
    line = w.PurchaseRequestItem.query.one()
    assert (order.status, order.operator_id, order.total_amount) == ('pending', user.id, 140)
    assert (line.material_id, line.quantity, line.estimated_amount) == (material.id, 7, 140)
    assert _purchase_request_estimate(rows[0], material.price) == line.estimated_amount
    assert w.StockTransaction.query.count() == 3
