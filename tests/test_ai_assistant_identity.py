"""BUG-2026-12-18-019: the assistant's name and its model are different questions."""
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
import app as w
from tests.test_ai_text_query_regressions import ask, query_case


def assert_identity(reply):
    assert 'WMS AI 助手' in reply
    assert all(word not in reply for word in ('模型', '配置', 'API Key', 'gpt-', '草稿'))


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('text,intent', [
    ('你好，你叫什么名字', 'model_status'),
    ('您好！请问你叫什么名字？', 'greeting'),
    ('我该怎么称呼你？', 'general_chat'),
    ('你是谁？', None),
    ('你的名字是什么', None),
    ('简单介绍一下你自己', 'assistant_identity'),
])
def test_identity(query_case, monkeypatch, stream, text, intent):
    classify = Mock(return_value={'intent': intent, 'params': {}} if intent else None)
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a: bool(intent))
    monkeypatch.setattr(w, '_ai_call_llm_intent', classify)
    monkeypatch.setattr(w, 'safe_ai_post', Mock(side_effect=AssertionError('unexpected second model call')))
    reply = ask(query_case, text, stream)['reply']
    assert_identity(reply)
    if intent:
        classify.assert_called_once_with(text)
    else:
        classify.assert_not_called()


@pytest.mark.parametrize('stream', [False, True])
def test_model_and_material_keep_their_subject(query_case, monkeypatch, stream):
    monkeypatch.setattr(w, '_ai_llm_configured', lambda *a: True)
    monkeypatch.setattr(w, '_ai_llm_model', lambda *a, **k: 'qa-model')
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda text: {'intent':'model_status','params':{}})
    assert 'qa-model' in ask(query_case, '你好，你用的模型叫什么名字？', stream)['reply']
    assert '库存 100' in ask(query_case, '你好，成品仓B的A001叫什么名字，有多少库存？', stream)['reply']
    assert query_case[4].stock == 108


@pytest.mark.parametrize('intent', ['model_status', 'assistant_identity'])
def test_voice_identity(query_case, monkeypatch, intent):
    w.db.session.add(w.ApiToken(token='synthetic-identity', user_id=query_case[1].id,
                                expires_at=datetime.now() + timedelta(hours=1), revoked=False))
    w.db.session.commit()
    client = w.app.test_client()
    headers = {'Authorization':'Bearer synthetic-identity'}
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda text: {'intent':intent, 'params':{}})
    response = client.post('/api/mobile/voice_intent', json={'text':'你好，你叫什么名字'}, headers=headers)
    assert response.status_code == 200
    data = response.get_json()['data']
    assert data['action'] == 'reply'
    assert_identity(data['speak'])


def test_normalize_identity():
    raw = {'intent':'assistant_identity', 'params':{}}
    assert w._ai_normalize_intent(raw) == raw
