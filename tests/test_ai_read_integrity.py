"""AI-C01-FIX-ABILITY-20270101 / AI-C01-FIX-QUANTITY-20270101. Verify scope separately from totals."""
import pytest
import app as w
from tests.test_ai_text_query_regressions import ask, query_case
from ai.quantity_reasoning import arithmetic_reply


@pytest.mark.parametrize('question,wanted', [
    ('帮我算一下：340个零件，每箱装14个，已发7箱，还剩多少个？', ('还剩 242个',)),
    ('订购90米，已到57.8米，其中2.7米退回，净收与还欠分别多少？', ('55.1米', '34.9米')),
    ('生产16件，每件需要1.5米材料，另加5%损耗，总共需要多少米？', ('共需 25.2米',)),
    ('账面14.8米，实盘15.2米，差异应该怎么处理？', ('差异 0.4米', '盘点')),
    ('生产8件，每件用0.75米，增加20%损耗，请计算总共需要多少米？', ('共需 7.2米',)),
    ('每件要1米，每件又要2米，生产10件，需要多少米？', ('请核对', '暂不计算')),
    ('生产9件，每件用4米，备用3米，另减2米，共需多少米？', ('请核对', '暂不计算')),
])
def test_complete_arithmetic_in_either_order(question, wanted):
    reply = arithmetic_reply(question)
    assert reply and all(token in reply for token in wanted), reply


@pytest.mark.parametrize('question', ['那原料仓A还够用吗？', '换成原料仓A呢？'])
def test_replacement_keeps_demand_not_quantity_from_answer(query_case, question):
    history = [dict(role='user', content='成品仓B要领15套A001，够不够？'),
               dict(role='assistant', content='旧记录显示110套')]
    body = ask(query_case, question, history=history)
    assert all(t in body['reply'].replace(' ', '') for t in ('原料仓A', '需求15套', '缺口7套')), body
    assert '110套' not in str(body)


@pytest.mark.parametrize('question,wanted', [
    ('原料仓A要领A004 -1.7套，够不够？', '大于0'),
    ('原料仓A要领A004 12套还是2套，够用吗？', '请明确'),
    ('原料仓A要领A004 12套，够用吗？', '缺口9套'),
])
def test_code_and_quantity_are_separate(query_case, question, wanted):
    body = ask(query_case, question)
    assert wanted in body['reply'].replace(' ', ''), body
    if '缺口' not in wanted:
        assert '数量足够' not in body['reply'] and '缺口' not in body['reply']


@pytest.mark.parametrize('question', [
    '今天入库的碳纤维绝缘套有多少？',
    '哪些稀土陶瓷片的采购订单还在待收货？',
])
def test_unknown_noun_in_filter_position(query_case, question):
    body = ask(query_case, question)
    assert '物料' in body['reply'] and not body['cards'], body
    assert '54套' not in body['reply'] and 'PO26110001' not in str(body)


def test_warehouse_total_accepts_current_valuation_only(query_case):
    w.set_system_setting('price_dimension_enabled', '1')
    w.db.session.commit()
    data = ask(query_case, '查询成品仓B全部库存金额，按当前价格估算')
    assert '成品仓B' in data['reply'] and '1000元' in data['reply'].replace(' ', ''), data
    explicit = ask(query_case, '按当前档案单价计算，原料仓A库存价值是多少？')
    assert '140元' in explicit['reply'].replace(' ', '') and '原料仓A' in explicit['reply'], explicit
    refused = ask(query_case, '查询成品仓B全部库存金额，按上次采购价格估算')
    assert '1000元' not in refused['reply'].replace(' ', '')


def test_question_about_optional_source_is_not_a_live_query(query_case):
    query_case[1].role = 'sales'
    w.set_system_setting('ai_feature_rollout_mode', 'role')
    w.db.session.commit()
    body = ask(query_case, '如何手工新增没有采购订单的采购入库单？')
    assert '可选来源' in body['reply'] and '必填' in body['reply'] and not body['cards'], body


def test_warehouse_alert_uses_only_the_selected_balance(query_case):
    w.set_system_setting('inventory_alert_enabled', '1')
    query_case[4].min_stock = 12
    w.db.session.commit()
    for name, expected in [('成品仓B','normal'), ('原料仓A','low')]:
        card, = ask(query_case, f'查询{name}的A001库存')['cards']
        assert card['alert_status'] == expected and card['min_stock'] == 12, card


def test_shortage_totals_independent_of_display_limit(query_case, monkeypatch):
    w.set_system_setting('inventory_alert_enabled', '1')
    for index in range(13):
        w.db.session.add(w.Material(name=f'短缺{index}', code=f'X-{index}', min_stock=3, stock=0))
    w.db.session.commit()
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a, **k: True)
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda *a, **k: dict(intent='stock_alerts', params={}))
    body = ask(query_case, '列出低库存预警有几项')
    assert '低库存13项' in body['reply'].replace(' ', '') and len(body['cards']) == 8, body


def test_category_quantities_separate_units(query_case):
    from ai.analysis.inventory_answers import _ai_analysis_category_summary
    cat = w.MaterialCategory(code='ZZ', name='装配备件')
    u = w.Unit(code='M', name='米')
    w.db.session.add_all([cat, u])
    w.db.session.flush()
    query_case[4].category_id = query_case[5].category_id = cat.id
    query_case[5].unit_id = u.id
    w.db.session.commit()
    from flask_login import login_user
    with w.app.test_request_context('/api/ai/warehouse_assistant'):
        login_user(query_case[1])
        reply = _ai_analysis_category_summary('装配备件').replace(' ', '')
    assert '108套' in reply and '3米' in reply and '111' not in reply, reply


def test_ranked_quantities_stay_separate_from_numeric_specs(query_case):
    import re
    result = ask(query_case, '今天入库数量排名前2')
    compact = re.sub(r'[\s：:，,]', '', result['reply'])
    assert '第1名' in compact and '6204数量54套' in compact, result
    assert '620454套' not in compact
