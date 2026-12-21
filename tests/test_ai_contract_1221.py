"""AI 接口契约、归属、限流及故障语义回归。"""
import pytest
from tests.test_ai_text_query_regressions import query_case


def test_validate_ai_payload(query_case):
    client = query_case[0]
    post = client.post
    cid = post('/api/ai/conversations', json={'title': '校验'}).get_json()['conversation']['id']
    messages = f'/conversations/{cid}/messages'
    cases = [
        (messages, {'role': 'system', 'content': '指令'}),
        (messages, {'role': 'assistant', 'content': 'a' * 65537}),
        ('/conversations', {'title': None}),
        ('/feedback', {'rating': 'bogus'}),
        ('/v2/feedback', {'rating': 'thumbs_up', 'ai_run_id': True}),
        ('/v2/conversations', {'content': {'bad': 1}}),
        ('/confirmations', {'confirmation_type': 'draft', 'expires_minutes': 1441}),
        ('/confirmations', {'confirmation_type': 'draft', 'expires_minutes': True}),
        ('/warehouse_assistant', {'message': '你好', 'request_id': 12345678}),
        ('/v2/llm/intent', {'message': ['hi']}),
        ('/v2/llm/chat', {'message': '   '}),
        ('/feedback', ['bad']),
    ]
    for path, payload in cases:
        res = post('/api/ai' + path, json=payload)
        assert res.status_code == 400, (path, res.status_code)
    for path in ('/feedback', '/v2/feedback'):
        for rating in ('thumbs_up', 'thumbs_down', 'helpful', 'not_helpful'):
            assert post('/api/ai' + path, json={'rating': rating}).status_code == 200


def test_ai_confirmation_owner_and_payload(query_case):
    post = query_case[0].post
    path = '/api/ai/confirmations'
    payload = {'confirmation_type': 'draft', 'payload': {'qty': 1}}
    assert post(path, json=dict(payload, ai_run_id=999999)).status_code == 403
    token = post(path, json=payload).get_json()['confirmation']['confirmation_token']
    assert post(f'{path}/{token}/confirm', json={'payload': {'qty': 2}}).status_code == 400
    assert post(f'{path}/{token}/confirm', json={}).status_code == 200
    assert post(f'{path}/{token}/confirm', json={}).status_code == 400


def test_ai_shared_limit_before_reservation(query_case, monkeypatch):
    from types import SimpleNamespace
    from ai import v2_routes
    monkeypatch.setattr(v2_routes, '_get_llm_config', lambda: SimpleNamespace(configured=True))
    monkeypatch.setattr(v2_routes, 'call_llm_chat', lambda *args: '合成测试')
    from ai.rate_guard import reset
    from ai.idempotency import get_ai_idempotency_service
    service = get_ai_idempotency_service()
    post = query_case[0].post
    endpoint = '/api/ai/warehouse_assistant'
    body = {'message': '今天概况', 'request_id': 'contract-replay'}
    first = post(endpoint, json=body)
    assert first.status_code == 200
    assert first.get_json()['run_id'] == int(first.headers['X-AI-Run-Id'])
    for i in range(19):
        assert post('/api/ai/v2/llm/chat', json={'message': 'test'}).status_code != 429
    for url in ('/chat/stream', '/warehouse_assistant', '/v2/llm/chat', '/v2/llm/intent'):
        limited = post('/api/ai' + url, json=dict(body, request_id='contract-retry'), buffered=True)
        assert limited.status_code == 429 and int(limited.headers['Retry-After']) > 0
    for table in (service.run_model, service.request_model):
        assert table.query.filter_by(request_id='contract-retry').count() == 0
    replay = post(endpoint, json=body)
    assert replay.data == first.data and replay.headers['X-AI-Run-Id'] == first.headers['X-AI-Run-Id']
    assert post(endpoint, json=dict(body, message='不同内容')).status_code == 409
    reset()
    assert post(endpoint, json=dict(body, request_id='contract-retry')).status_code == 200


def test_ai_event_semantics(query_case):
    from ai.idempotency import _response_failed
    assert not _response_failed('application/json', '{"data":{"type":"error"}}')
    assert _response_failed('application/json', '{"status":"error"}')
    stream = 'text/event-stream; charset=utf-8'
    assert not _response_failed(stream, 'data: {"type":"token","data":{"type":"error"}}\n\ndata: {"type":"done"}\n\n')
    assert _response_failed(stream, 'data: {"type":"error"}\n\ndata: {"type":"done"}\n\n')
    assert _response_failed(stream, 'data: {"type":"token"}\n\n')


def test_ai_visible_history_currency(query_case):
    from ai.history import visible_ai_history_content
    for word in ('成本', '报价', '未税', '含税', 'RMB', 'USD'):
        assert '123' not in visible_ai_history_content('assistant', word + '123', prices=False)
    assert visible_ai_history_content('assistant', '物料123', prices=False) == '物料123'


def test_ai_database_failure_is_not_zero(query_case, monkeypatch):
    from sqlalchemy.orm import Query
    original = Query.all

    def unavailable(query):
        if query.column_descriptions[0]['name'] == 'Material':
            raise RuntimeError('private_connection_error')
        return original(query)

    monkeypatch.setattr(Query, 'all', unavailable)
    result = query_case[0].get('/api/ai/v2/tools/inventory/material?keyword=A001')
    assert result.status_code == 503
    assert result.get_json()['status'] == 'error'
    assert b'private_connection_error' not in result.data


def test_ai_intent_budget(query_case, monkeypatch):
    from ai import providers
    from types import SimpleNamespace
    seen = {}

    def respond(config, messages, **options):
        seen.update(options)
        return '{"intent":"unknown","params":{}}'

    monkeypatch.setattr(providers, 'call_llm', respond)
    providers.call_llm_intent(SimpleNamespace(timeout_seconds=33), 'prompt', '普通查询')
    assert seen['timeout_override'] == 33 and seen['max_retries'] == 0
    assert providers._is_thinking_model('gemini-4-carbon-high')


def test_ai_conversation_and_catalog_access(query_case):
    from db import db
    from ai.audit import create_conversation
    from ai.models import AIConversation
    from models import User

    client, user = query_case[:2]
    other = User(username='OTHER-SYNTHETIC', password_hash='unusable-synthetic', role='warehouse',
                 must_change_password=False)
    db.session.add(other)
    db.session.commit()
    foreign = create_conversation(other.id)
    from ai.models import AIMessage
    message = AIMessage(conversation_id=foreign.id, role='assistant', content='private')
    db.session.add(message)
    db.session.commit()
    for path in ('/api/ai/feedback', '/api/ai/v2/feedback'):
        for rating in ('up', 'helpful'):
            assert client.post(path, json={'rating': rating, 'ai_message_id': message.id}).status_code == 403
        assert client.post(path, json={'rating': 'up'}).status_code == 400
    payload = {'message': '查询', 'request_id': 'other-user-test', 'conversation_id': foreign.id}
    assert client.post('/api/ai/warehouse_assistant', json=payload).status_code == 403
    assert client.get(f'/api/ai/conversations/{foreign.id}').status_code == 404
    own = create_conversation(user.id)
    assert client.post(f'/api/ai/conversations/{own.id}/archive', json={}).status_code == 200
    assert client.post(f'/api/ai/conversations/{own.id}/messages',
                       json={'role': 'user', 'content': 'test'}).status_code == 409
    assert db.session.get(AIConversation, foreign.id).status == 'active'
    with client.session_transaction() as session:
        session['_user_id'] = str(other.id)
    denied = client.get('/api/ai/v2/tools/navigation/apis')
    assert denied.status_code == 403 and 'data' not in denied.get_json()


def test_ai_clear_failure_preserves_history(query_case, monkeypatch):
    from db import db
    from ai.history import get_history, record_turn
    from ai.audit import get_conversation

    client, user = query_case[:2]
    cid = record_turn(user.id, 'user', '先保留')
    uid = user.id

    def unavailable():
        raise RuntimeError('synthetic')

    with monkeypatch.context() as patch:
        patch.setattr(db.session, 'commit', unavailable)
        failed = client.post('/api/ai/chat/clear', json={})
        assert failed.status_code == 503
    assert get_conversation(cid, uid).status == 'active'
    assert get_history(uid, cid)[0]['content'] == '先保留'
    assert client.post('/api/ai/chat/clear', json={}).status_code == 200
    assert get_conversation(cid, uid).status == 'archived'
    assert not get_history(uid, cid)


def test_ai_spec_lookup_and_live_source(query_case):
    client = query_case[0]
    data = client.get('/api/ai/v2/tools/inventory/material?keyword=6204').get_json()
    assert [(item['code'], item['spec']) for item in data['data']] == [('A001', '6204')]
    for route in ('warehouse_assistant', 'chat/stream'):
        response = client.post('/api/ai/' + route, json={
            'request_id': 'read-' + route.replace('/', '-'), 'message': '查原料仓A的A001库存'
        }, buffered=True)
        assert response.status_code == 200
        if route == 'chat/stream':
            assert response.headers['X-AI-Source'] == 'realtime'
        else:
            assert response.get_json()['data_source']['type'] == 'realtime'


def test_ai_memory_bound_and_expiry(monkeypatch):
    from ai import history
    monkeypatch.setattr(history, '_AI_CHAT_HISTORY', {})
    monkeypatch.setattr(history, '_CHANNEL_CONVERSATION', {})
    monkeypatch.setattr(history, '_LAST_USED', {})
    tick = [1]
    monkeypatch.setattr(history, 'time', type('Clock', (), {'monotonic': lambda: tick[0]}))
    for user in range(1, 520):
        history.append_history(user, 'user', str(user), 1)
        history.remember_channel('pc', user, 1)
    assert len(history._AI_CHAT_HISTORY) == len(history._CHANNEL_CONVERSATION) == 512
    assert not history.get_history(1, 1)
    assert history.get_history(519, 1)[0]['content'] == '519'
    tick[0] += 3601
    assert not history.get_history(519, 1)
    assert history.channel_conversation('pc', 519) is None
