"""AI-C01 价格开关须同时作用于普通回复及事件流。"""
import json

import pytest

from tests.test_ai_text_query_regressions import query_case, ask, wms


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('question,amount', [
    ('原料仓A库存金额多少', '140元'),
    ('成品仓B库存价值多少', '1000元'),
    ('资金占用多少', '1140'),
])
def test_stock_value_visibility_by_channel(query_case, stream, question, amount):
    with wms.app.app_context():
        before = [(m.id, m.price) for m in wms.Material.query.order_by(wms.Material.id)]
        movements = wms.StockTransaction.query.count()
    for enabled in (True, False, True):
        with wms.app.app_context():
            wms.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            wms.db.session.commit()
        result = ask(query_case, question, stream)
        text = json.dumps(result, ensure_ascii=False).replace(',', '')
        if enabled:
            assert amount in text
        else:
            assert amount not in text and '¥' not in text
            assert '价格' in result['reply'] and '关闭' in result['reply']
    with wms.app.app_context():
        assert [(m.id, m.price) for m in wms.Material.query.order_by(wms.Material.id)] == before
        assert wms.StockTransaction.query.count() == movements


def test_price_sensitive_analysis_and_cards(query_case):
    from flask_login import login_user
    with wms.app.test_request_context('/api/ai/warehouse_assistant'):
        login_user(query_case[1])
        category = wms.MaterialCategory(name='合成分类', code='SYN')
        wms.db.session.add(category)
        wms.db.session.flush()
        from datetime import datetime, timedelta
        query_case[4].created_at = datetime.now() - timedelta(days=100)
        query_case[4].category_id = category.id
        query_case[7].total_amount = 9876.54
        wms.InOrder.query.first().total_amount = 7654.32
        wms.db.session.commit()
        for enabled in (True, False, True):
            wms.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            wms.db.session.commit()
            category_reply = wms._ai_analysis_category_summary()
            assert '合成分类' in category_reply and '108' in category_reply
            assert ('¥1,080.00' in category_reply) == enabled
            month = wms._ai_report_mom_insights()
            assert '入库单数' in month and ('¥' in month) == enabled
            slow = wms._ai_stage4_slow_moving_report()
            assert 'A001' in slow and ('当前参考价估值' in slow) == enabled
            performance = wms._ai_stage4_supplier_performance_report(days=30)
            assert '合成供应商' in performance and ('9,876.54' in performance) == enabled
            from ai.history import visible_ai_history_content
            from ai.idempotency import contains_replay_price
            for report in (slow, performance, category_reply, month):
                assert (visible_ai_history_content('assistant', report, prices=False) != report) == enabled
                assert contains_replay_price(json.dumps({'reply': report})) == enabled
            for response, marker, money in [
                (wms._ai_supplier_profile_response('合成供应商', force=True), '合成供应商', '9,876.54'),
                (wms._ai_exception_workbench_response('异常工作台', force=True), 'A001', '1,080.00'),
                (wms._ai_replenishment_planning_response('补货预测', force=True), '补货', '建议金额'),
                (wms._ai_purchase_workbench_response('采购工作台', force=True), '采购工作台', '采购价异常'),
            ]:
                data = json.dumps(response.get_json(), ensure_ascii=False)
                assert marker in data, marker
                assert (money in data) == enabled, marker
                assert contains_replay_price(data) == enabled, marker
                if not enabled:
                    assert '7,654.32' not in data and '金额' not in data
            assert query_case[7].total_amount == pytest.approx(9876.54)


def test_sales_check_price_payload(query_case):
    with wms.app.app_context():
        customer = wms.Customer(code='SYN-C', name='合成客户')
        wms.db.session.add(customer)
        wms.db.session.flush()
        order = wms.SalesOrder(order_no='QA-SO', status='draft', customer_id=customer.id,
                               warehouse='原料仓A', warehouse_id=query_case[2].id,
                               total_amount=2469.12, operator_id=query_case[1].id)
        wms.db.session.add(order)
        wms.db.session.flush()
        wms.db.session.add(wms.SalesOrderItem(sales_order_id=order.id, material_id=query_case[4].id,
                                             quantity=2, price=1234.56, tax_rate=0))
        wms.db.session.commit()
        oid = order.id
        old = wms.SalesOrder(order_no='HISTORY', status='confirmed', customer_id=customer.id,
                             warehouse='原料仓A', warehouse_id=query_case[2].id, operator_id=query_case[1].id)
        wms.db.session.add(old)
        wms.db.session.flush()
        wms.db.session.add(wms.SalesOrderItem(sales_order_id=old.id, material_id=query_case[4].id,
                                             quantity=2, price=20, tax_rate=0))
        wms.db.session.commit()
    for enabled in (True, False, True):
        with wms.app.app_context():
            wms.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            wms.db.session.commit()
        result = query_case[0].post(f'/api/ai/sales/{oid}/draft_check', json={})
        assert result.status_code == 200 and result.json['status'] == 'success'
        assert result.json['sales_order']['lines'][0]['quantity'] == 2
        raw = result.get_data(as_text=True)
        for value in ('1234.56', '2469.12', '"price"', '"total_amount"', '"tax_included_amount"'):
            assert (value in raw) == enabled, value
        anomaly = query_case[0].get(f'/api/ai/sales_order/{oid}/anomaly_analysis')
        assert anomaly.status_code == 200
        body = json.dumps(anomaly.json, ensure_ascii=False)
        assert ('1234.56' in body) == enabled
        assert ('价格异常' in body) == enabled


def test__ai_report_prices_visible(query_case):
    with wms.app.app_context():
        for active in (True, False, True):
            wms.set_system_setting('price_dimension_enabled', str(int(active)))
            wms.db.session.commit()
            assert wms._ai_report_prices_visible() is active


def test_without_sales_price_fields():
    from services.price_visibility import without_sales_price_fields
    original = {'evidence': {'outbound_draft': {'lines': [{'quantity': 2, 'price': 3, 'amount': '6.00'}]}}}
    assert without_sales_price_fields(original) == {'evidence': {'outbound_draft': {'lines': [{'quantity': 2}]}}}
    assert original['evidence']['outbound_draft']['lines'][0]['price'] == 3


@pytest.mark.parametrize('route,required,hidden', [
    ('inventory/value', 'material_count', ('total_value', 'value')),
    ('purchase/insights', 'pending_count', ('total_amount', 'amount')),
    ('purchase/suppliers', 'order_count', ('total_amount',)),
    ('purchase/pending', 'order_no', ('total_amount',)),
])
def test_v2_tool_amount_visibility(query_case, route, required, hidden):
    with wms.app.app_context():
        query_case[7].status = 'pending'
        query_case[7].total_amount = 9876.54
        wms.db.session.commit()
    for enabled in (True, False, True):
        with wms.app.app_context():
            wms.set_system_setting('price_dimension_enabled', str(int(enabled)))
            wms.db.session.commit()
        result = query_case[0].get('/api/ai/v2/tools/' + route)
        assert result.status_code == 200 and result.json['status'] == 'success'
        raw = json.dumps(result.json['data'], ensure_ascii=False)
        assert f'"{required}"' in raw
        for key in hidden:
            assert (f'"{key}"' in raw) == enabled, key
        if not enabled:
            assert '9876.54' not in raw


@pytest.mark.parametrize('endpoint', ['detail', 'v2'])
@pytest.mark.parametrize('question,amount', [
    ('原料仓A库存金额多少', '140元'), ('资金占用多少', '1140'),
])
def test_price_history_reloaded_by_current_setting(query_case, endpoint, question, amount):
    from ai.models import AIMessage
    client = query_case[0]
    with wms.app.app_context():
        wms.set_system_setting('price_dimension_enabled', '1')
        wms.db.session.commit()
    answer = ask(query_case, question, True)['reply']
    assert amount in answer.replace(',', '')
    with wms.app.app_context():
        msg = AIMessage.query.filter_by(role='assistant').one()
        assert msg.content == answer
        cid = msg.conversation_id
    for visible in (True, False, True):
        with wms.app.app_context():
            wms.set_system_setting('price_dimension_enabled', '1' if visible else '0')
            wms.db.session.commit()
        response = client.get(f'/api/ai/conversations/{cid}' if endpoint == 'detail'
                              else f'/api/ai/v2/conversations?session_id={cid}')
        assert response.status_code == 200, response.json
        rows = response.json['messages' if endpoint == 'detail' else 'data']
        assert next(r['content'] for r in rows if r['role'] == 'user') == question
        reply = next(r['content'] for r in rows if r['role'] == 'assistant')
        if visible:
            assert reply == answer
        else:
            assert amount not in json.dumps(response.json, ensure_ascii=False).replace(',', '')
            assert '价格' in reply and '关闭' in reply
    with wms.app.app_context():
        assert AIMessage.query.filter_by(role='assistant').one().content == answer


@pytest.mark.parametrize('endpoint', ['warehouse_assistant', 'chat/stream'])
def test_ai_price_replay_rechecks_current_switch(query_case, endpoint):
    from uuid import uuid4
    client = query_case[0]
    path = '/api/ai/' + endpoint
    payload = dict(request_id=str(uuid4()), message='原料仓A库存金额多少', history=[])
    original = None
    for visible in (True, False, True):
        with wms.app.app_context():
            wms.set_system_setting('price_dimension_enabled', '1' if visible else '0')
            wms.db.session.commit()
        reply = client.post(path, json=payload, buffered=True)
        if visible:
            assert reply.status_code == 200 and b'140' in reply.data
            if original is None:
                original = reply.data
            assert original == reply.data
        else:
            assert reply.status_code == 403 and b'140' not in reply.data
    with wms.app.app_context():
        assert wms.AIRequestIdempotency.query.one().response_body.encode() == original


def test_visible_ai_history_content():
    from ai.history import visible_ai_history_content
    for text in ('100个元件', '库存100件', '按库存金额查询', '库存 10，物料编码 0123'):
        assert visible_ai_history_content('assistant', text, prices=False) == text
    for text in ('预计金额 1,234.56', '库存金额 140元', '合计 ¥1,140.00', '单价：0.00'):
        assert visible_ai_history_content('user', text, prices=False) == text
        assert visible_ai_history_content('assistant', text, prices=True) == text
        assert '已隐藏' in visible_ai_history_content('assistant', text, prices=False)


def test_contains_replay_price():
    from ai.idempotency import contains_replay_price
    assert contains_replay_price(json.dumps({'cards': [{'amount': 0}]}))
    assert contains_replay_price(json.dumps({'reply': '总价 ¥1.25'}))
    assert contains_replay_price(''.join('data: ' + json.dumps({'type': 'token', 'content': part})
                                          + '\n\n' for part in ['1', '40', '元']))
    assert not contains_replay_price(json.dumps({'cards': [{'quantity': 140}], 'reply': '单号 140'}))


@pytest.mark.parametrize('header', ['采购金额', '当前参考价估值'])
def test_price_table_history_and_stream_replay(header):
    from ai.history import visible_ai_history_content
    from ai.idempotency import contains_replay_price
    text = f'| 物料 | {header} | 备注 |\n|---|---:|---|\n| A001 | 9,876.54 | 待办 |'
    stream = ''.join('data: ' + json.dumps({'type': 'token', 'content': part})
                     + '\n\n' for part in (text[:9], text[9:]))
    assert contains_replay_price(stream)
    assert '9,876.54' not in visible_ai_history_content('assistant', text, prices=False)
    assert text == visible_ai_history_content('assistant', text, prices=True)


@pytest.mark.parametrize('question,title,token', [
    ('呆滞库存分析', '当前参考价估值', '1,080.00'),
    ('滞销库存分析', '当前参考价估值', '1,080.00'),
    ('分析慢动销库存', '当前参考价估值', '1,080.00'),
    ('供应商履约分析', '采购金额', '9,876.54')])
def test_two_table_history_round_trip(query_case, question, title, token):
    from ai.models import AIMessage
    from uuid import uuid4
    from datetime import datetime, timedelta
    client = query_case[0]
    with wms.app.app_context():
        assert str(wms.db.engine.url) == 'sqlite:///:memory:'
        query_case[4].created_at = datetime.now() - timedelta(days=100)
        query_case[7].total_amount = 9876.54
        wms.set_system_setting('price_dimension_enabled', '1')
        wms.db.session.commit()
    payload = dict(request_id=str(uuid4()), message=question, history=[], page_url='/stock_query')
    path = '/api/ai/chat/stream'
    reply = client.post(path, json=payload, buffered=True)
    assert reply.status_code == 200
    events = [json.loads(s[6:]) for s in reply.get_data(as_text=True).splitlines() if s.startswith('data: ')]
    body = ''.join((ev.get('content', '') for ev in events if ev.get('type') == 'token'))
    assert title in body and token in body, body[:320]
    with wms.app.app_context():
        row = AIMessage.query.filter_by(role='assistant').one()
        cid = row.conversation_id
        assert token in row.content
    for flag in ('0', '1'):
        with wms.app.app_context():
            wms.set_system_setting('price_dimension_enabled', flag)
            wms.db.session.commit()
        for url in (f'/api/ai/conversations/{cid}', f'/api/ai/v2/conversations?session_id={cid}'):
            r = client.get(url)
            assert r.status_code == 200
            assert (token in json.dumps(r.json, ensure_ascii=False)) == (flag == '1')
        replay = client.post(path, json=payload, buffered=True)
        if flag == '0':
            assert replay.status_code == 403 and token.encode() not in replay.data
        else:
            assert replay.status_code == 200 and replay.data == reply.data
    with wms.app.app_context():
        assert AIMessage.query.filter_by(role='assistant').count() == 1
        assert wms.AIRequestIdempotency.query.one().response_body.encode() == reply.data


def test_report_prices_visible(query_case):
    from ai.legacy import report_prices_visible

    with wms.app.app_context():
        for enabled in (False, True, False):
            wms.set_system_setting('price_dimension_enabled', str(int(enabled)))
            wms.db.session.commit()
            assert report_prices_visible() is enabled


def test_build_supplier_profile(query_case):
    from ai.analysis.supplier_profile import build_supplier_profile
    from flask_login import login_user

    with wms.app.test_request_context('/api/ai/warehouse_assistant'):
        login_user(query_case[1])
        supplier = wms._ai_supplier_from_message('合成供应商')
        assert supplier
        reply, cards, actions = build_supplier_profile(supplier, prices_visible=lambda: False)
        assert supplier.name in reply and supplier.name in cards[0]['title']
        assert '金额' not in reply and all('金额' not in c['meta'] for c in cards)
        assert [a['label'] for a in actions] == ['供应商档案', '采购订单', '采购报表']
