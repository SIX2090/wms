"""BUG-2026-12-18-021: receipt items, counts and links share the requested type."""
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from flask_login import login_user

import app as w
from tests.test_ai_text_query_regressions import ask, query_case


@pytest.fixture
def mixed(query_case):
    _, _, wa, wb, _, other, supplier, _ = query_case
    for number, kind, offset, wh, partner in (
        ('MANUAL', '采购入库', 0, wa, None),
        ('EARLY', '采购入库', -1, wa, supplier),
        ('FUTURE', '采购入库', 1, wa, supplier),
        ('PRODUCT', '产品入库', 0, wb, None),
        ('MISC', '其他入库', 0, wa, supplier),
        ('RETURN', '销售退货入库', 0, wa, None),
    ):
        order = w.InOrder(order_no=number, date=date.today()+timedelta(days=offset),
                          business_type=kind, status='completed', warehouse=wh.name,
                          supplier_id=partner.id if partner else None)
        w.db.session.add(order)
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(in_order_id=order.id, material_id=other.id, quantity=7,
                                      price=1, amount=7))
    w.db.session.commit()
    yield query_case
    assert query_case[4].stock == 108
    assert w.InOrder.query.count() == 9


def numbers(data):
    return {next(n for n in ('QA-IN-1','QA-IN-2','QA-IN-3','MANUAL','PRODUCT','MISC','RETURN','EARLY','FUTURE')
                 if n in card['meta']) for card in data['cards']}


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('text,kind,expected', [
    ('今天采购入库什么东西', '采购入库', {'QA-IN-1','QA-IN-2','MANUAL'}),
    ('今天采购入库有哪些物料', '采购入库', {'QA-IN-1','QA-IN-2','MANUAL'}),
    ('今天采购入库了哪些物料？', '采购入库', {'QA-IN-1','QA-IN-2','MANUAL'}),
    ('今天原料仓A采购入库了什么', '采购入库', {'QA-IN-1','MANUAL'}),
    ('合成供应商今天采购入库什么东西', '采购入库', {'QA-IN-1','QA-IN-2'}),
    ('今日产品入库有哪些', '产品入库', {'PRODUCT'}),
    ('今天其他入库几张', '其他入库', {'MISC'}),
    ('今天销售退货入库了什么', '销售退货入库', {'RETURN'}),
    ('今天成品仓B其他入库有哪些', '其他入库', set()),
    ('今天入库什么东西', '入库', {'QA-IN-1','QA-IN-2','MANUAL','PRODUCT','MISC','RETURN'}),
])
def test_today_type(mixed, stream, text, kind, expected):
    data = ask(mixed, text, stream)
    assert numbers(data) == expected
    assert len(data['cards']) == len(expected)
    assert kind in data['reply']
    assert (f'{len(expected)} 张' if expected else '没有') in data['reply']
    assert all(urlsplit(action['url']).path == '/in_order' for action in data['actions'])
    query = parse_qs(urlsplit(data['actions'][0]['url']).query)
    assert query['status'] == ['completed']
    assert query['date_start'] == query['date_end'] == [date.today().isoformat()]
    if kind != '入库':
        assert query['business_type'] == [kind]
    if '原料仓A' in text:
        assert query['warehouse_id'] == [str(mixed[2].id)]
    if '合成供应商' in text:
        assert query['supplier_id'] == [str(mixed[6].id)]


def test_type_before_limit(mixed):
    with w.app.test_request_context('/'):
        login_user(mixed[1])
        for i in range(14):
            order = w.InOrder.query.filter_by(order_no='MISC').one()
            w.db.session.add(w.InOrderItem(in_order_id=order.id, material_id=mixed[5].id,
                                          quantity=1, price=1, amount=1))
        w.db.session.commit()
        data = w._ai_execute_intent('今天的采购入库', {'intent':'today_received_materials'}).get_json()
        assert numbers(data) == {'QA-IN-1', 'QA-IN-2', 'MANUAL'}
        assert '3 张采购入库单' in data['reply']


def test_local_type(mixed, monkeypatch):
    with w.app.test_request_context('/'):
        login_user(mixed[1])
        monkeypatch.setattr(w, '_ai_try_local_skills', lambda msg: (None, ''))
        data = w._ai_rule_based_response('今天采购入库什么东西').get_json()
        assert numbers(data) == {'QA-IN-1', 'QA-IN-2', 'MANUAL'}


def test_voice_type(mixed, monkeypatch):
    w.db.session.add(w.ApiToken(token='synthetic-receipts', user_id=mixed[1].id,
                                expires_at=datetime.now() + timedelta(hours=1), revoked=False))
    w.db.session.commit()
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda text: {'intent':'today_received_materials','params':{}})
    response = w.app.test_client().post('/api/mobile/voice_intent', json={'text':'今天采购入库什么东西'},
                                       headers={'Authorization':'Bearer synthetic-receipts'})
    assert response.status_code == 200
    data = response.get_json()['data']
    assert data['action'] == 'reply'
    assert '3 张采购入库单' in data['speak']
    assert numbers(data) == {'QA-IN-1', 'QA-IN-2', 'MANUAL'}


def test_real_list_matches_purchase_cards(mixed):
    import re
    data = ask(mixed, '今天采购入库什么东西')
    linked = set()
    assert len(data['actions']) == 2
    for action in data['actions']:
        response = mixed[0].get(action['url'])
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert '采购入库明细表' in html
        linked.update(re.findall(r'aria-label="待打 ([^"]+)"', html))
    assert linked == numbers(data) == {'QA-IN-1', 'QA-IN-2', 'MANUAL'}


def test_today_supplier_intent(mixed):
    with w.app.test_request_context('/'):
        login_user(mixed[1])
        data = w._ai_execute_intent('合成供应商今天的采购入库', {
            'intent':'query_supplier_deliveries','params':{'supplier':mixed[6].name}}).get_json()
        assert numbers(data) == {'QA-IN-1','QA-IN-2'}


def test_competing_types_do_not_show_all(mixed):
    data = ask(mixed, '今天采购入库和产品入库分别有哪些')
    assert not data['cards'] and '类型' in data['reply']


def test_purchase_preview_total(mixed):
    order = w.InOrder.query.filter_by(order_no='MANUAL').one()
    for _ in range(12):
        w.db.session.add(w.InOrderItem(in_order_id=order.id, material_id=mixed[5].id,
                                      quantity=1, price=1, amount=1))
    w.db.session.commit()
    data = ask(mixed, '今天采购入库什么东西', True)
    assert '3 张采购入库单' in data['reply']
    assert '15 条' in data['reply'] and '前 12 条' in data['reply']
    assert len(data['cards']) == 12 and numbers(data) == {'MANUAL'}
    assert len(data['actions']) == 2 and '全部明细' in data['reply']
