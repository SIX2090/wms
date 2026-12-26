"""WMS-AI-THINK-001-FIX-FILTER. Synthetic stock and mocked classification only."""
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

import app as w
from tests.test_ai_text_query_regressions import ask, query_case


@pytest.fixture
def scoped_case(query_case):
    a, b = query_case[4:6]
    a.name, a.spec = '宝胜电线', '1*1.5mm2 红色'
    b.name, b.spec = '宝胜电线', '1*2.5mm2 蓝色'
    a.created_at = b.created_at = datetime.now() - timedelta(days=130)
    w.db.session.commit()
    return query_case


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('prompt', ['原料仓A红色电线有多少90天未出库的呆料？',
                                    '原料仓A1.5平方电线有多少呆料？',
                                    '原料仓A有多少超过90天的红色电线呆料？'])
def test_idle_category_and_attributes(scoped_case, stream, prompt):
    result = ask(scoped_case, prompt, stream)['reply']
    assert '原料仓A' in result and '1 种' in result
    assert 'A001' in result and '8套' in result and 'A004' not in result


@pytest.mark.parametrize('prompt', ['原料仓A不存在的零件有多少90天未出库的呆料？',
                                    '原料仓A有多少超过90天的火星零件呆料？',
                                    '原料仓A绿色电线有多少呆料？'])
def test_unknown_idle_filter_never_broadens(scoped_case, prompt):
    reply = ask(scoped_case, prompt)['reply']
    assert '核对' in reply and 'A001' not in reply and 'A004' not in reply


@pytest.mark.parametrize('stream', [False, True])
def test_idle_warehouse_followup(scoped_case, stream):
    history = [dict(role='user', content='原料仓A的A001超过120天的呆料有多少？')]
    for prompt, scope, qty in [('成品仓B呢？', '成品仓B', '100套'), ('原料仓A呢？', '原料仓A', '8套')]:
        reply = ask(scoped_case, prompt, stream, history)['reply']
        assert '至少121天' in reply and scope in reply and qty in reply
        assert 'A001' in reply and 'A004' not in reply
        history.append(dict(role='user', content=prompt))
    assert '没有找到仓库' in ask(scoped_case, '九号仓呢？', stream, history)['reply']
    direct = ask(scoped_case, '成品仓B的A001库存有多少？', stream, history)['reply']
    assert '100套' in direct and '呆滞' not in direct


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('question', ['今天和明天预计到货有哪些？', '今天和昨天待到货有哪些？',
                                      '今天和明天的待收货有哪些？'])
def test_mixed_due_dates_are_not_silently_dropped(query_case, stream, question):
    reply = ask(query_case, question, stream)['reply']
    assert '分别查询' in reply and 'PO26110001' not in reply


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize(('question', 'expected'), [('原料仓A有多少呆料？', '2 种'),
                                                    ('今天有到A001吗？', '54套')])
def test_live_facts_need_authorized_records_even_after_chat_classification(scoped_case, monkeypatch, stream,
                                                                          question, expected):
    monkeypatch.setattr(w, '_ai_llm_configured', lambda: True)
    intent = MagicMock(return_value={'intent': 'general_chat', 'params': {}})
    monkeypatch.setattr(w, '_ai_call_llm_intent', intent)
    monkeypatch.setattr(w, '_ai_call_llm_chat', lambda *a, **kw: '无依据的答复')
    monkeypatch.setattr(w, 'safe_ai_post', lambda *a, **kw: pytest.fail('unexpected provider request'))
    reply = ask(scoped_case, question, stream)['reply']
    intent.assert_called_once_with(question)
    assert expected in reply and '无依据' not in reply


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize(('text', 'expected'), [
    ('仓库有铜排？', '108套'),
    ('仓库里有没有60*10铜排？', '108套'),
    ('原料仓A还有铜排吗？', '8套'),
    ('铜排仓有铜排吗？', '100套'),
    ('九号仓有铜排吗？', '没有找到仓库'),
    ('仓库有A9999吗？', '找不到匹配的物料'),
])
def test_warehouse_availability_after_chat_classification(query_case, monkeypatch, stream, text, expected):
    item = query_case[4]
    item.name, item.spec = '铜排', '60*10'
    query_case[3].name = '铜排仓'
    w.db.session.commit()
    monkeypatch.setattr(w, '_ai_llm_configured', lambda: True)
    intent = MagicMock(return_value={'intent': 'general_chat', 'params': {}})
    monkeypatch.setattr(w, '_ai_call_llm_intent', intent)
    monkeypatch.setattr(w, '_ai_call_llm_chat', lambda *a, **kw: pytest.fail('chat cannot verify stock'))
    monkeypatch.setattr(w, 'safe_ai_post', lambda *a, **kw: pytest.fail('unexpected provider request'))
    reply = ask(query_case, text, stream)['reply']
    intent.assert_called_once_with(text)
    assert expected in reply
    if expected.endswith('套'):
        assert '60*10' in reply
        if expected != '108套':
            assert '108套' not in reply


def test_warehouse_availability_keeps_other_topics(query_case):
    from ai.read_queries import read_query_response
    intent = {'intent': 'general_chat', 'params': {}}
    for text in ('仓库有什么作用？', '仓库有什么轴承管理建议？', '仓库有轴承入库流程吗？'):
        assert read_query_response(text, intent_payload=intent) is None


def test_warehouse_availability_requires_successful_classification(query_case, monkeypatch):
    from ai.read_queries import read_query_response
    chat = {'intent': 'general_chat', 'params': {}}
    with w.app.test_request_context('/'):
        from flask_login import login_user
        login_user(query_case[1])
        response = read_query_response('仓库有不存在的配件吗？', intent_payload=chat)
        assert response is not None and '核对' in response.get_json()['reply']
        monkeypatch.setattr(w, 'get_warehouse_stock_quantities',
                            lambda *a, **kw: pytest.fail('missing classification cannot start a stock read'))
        # 只读查询已直接导入库存服务，两个引用都必须禁止调用。
        monkeypatch.setattr('ai.read_queries.get_warehouse_stock_quantities', w.get_warehouse_stock_quantities)
        monkeypatch.setattr(w, '_ai_stage4_deep_analysis_response', lambda *a: None)
        assert read_query_response('仓库有A001吗？', intent_payload=None) is None
