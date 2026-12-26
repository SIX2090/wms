"""BUG-2026-12-26-015 / AI-C15-FIX-RUN. Real model adapter, synthetic HTTP responses."""
from unittest.mock import MagicMock

import pytest
from flask import g
from flask_login import login_user
from sqlalchemy import create_engine, event

import app as w
from ai.models import AIMessage
from tests.test_ai_text_query_regressions import query_case  # noqa: F401

_real_chat = w._ai_call_llm_chat


@pytest.fixture
def provider(monkeypatch, query_case):
    monkeypatch.setattr(w, '_ai_call_llm_chat', _real_chat)
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda text: {'intent': 'general_chat', 'params': {}})
    monkeypatch.setattr(w, '_ai_llm_configured', lambda: True)
    monkeypatch.setattr(w, '_ai_llm_headers', lambda: {})
    monkeypatch.setattr(w, '_ai_llm_endpoint', lambda: 'https://wms.invalid/v1')
    post = MagicMock()
    monkeypatch.setattr(w, 'safe_ai_post', post)
    post.return_value.status_code, post.return_value.ok = 200, True
    post.return_value.json.return_value = {'choices': [{'message': {'content': '按频次分区'}}]}
    return post


@pytest.mark.parametrize('failure', [False, True])
def test_assistant_history_replay_and_metrics_share_one_run(query_case, provider, failure):
    client, user = query_case[:2]
    if failure:
        provider.return_value.json.return_value = {'choices': []}
    body = dict(request_id='ai-accounting-001', message='介绍一下高效整理货架的方法')
    url = '/api/ai/warehouse_assistant'
    first = client.post(url, json=body)
    replay = client.post(url, json=body)
    assert first.status_code == replay.status_code == 200
    assert first.json == replay.json and provider.call_count == 1
    assert ('空内容' if failure else '按频次分区') in first.json['reply']
    run = w.AIRun.query.one()
    assert run.user_id == user.id and run.status == ('failed' if failure else 'completed')
    assert run.id == first.json['run_id'] == w.AIRequestIdempotency.query.one().ai_run_id
    assert str(run.id) == first.headers['X-AI-Run-Id'] == replay.headers['X-AI-Run-Id']
    assert AIMessage.query.count() == 2
    assert AIMessage.query.filter_by(role='assistant').one().ai_run_id == run.id
    with w.app.test_request_context('/'):
        login_user(user)
        assert w._ai_ww_query_failed_tasks()[0] == int(failure)


def test_report_owns_one_run_after_assistant_in_shared_app_context(query_case, provider):
    client, user, warehouse = query_case[:3]
    assistant = client.post('/api/ai/warehouse_assistant', json=dict(
        request_id='ai-prior-002', message='介绍一下高效整理货架的方法'))
    assert assistant.status_code == 200
    uid = user.id
    result = client.post('/report/dashboard/ai_insights', query_string={'warehouse_id': warehouse.id})
    assert result.status_code == 200 and result.json['insights'] == '按频次分区', result.json
    assert provider.call_count == 2
    w.db.session.remove()
    runs = w.AIRun.query.order_by(w.AIRun.id).all()
    assert [(r.user_id, r.endpoint) for r in runs] == [
        (uid, '/api/ai/warehouse_assistant'), (uid, 'report_dashboard_ai_insights')]
    assert runs[0].id == assistant.json['run_id']
    assert all(r.status == 'completed' for r in runs)


@pytest.fixture(params=['memory', 'file'])
def isolated_account(request, query_case):
    if request.param == 'memory':
        return query_case[1]
    return request.getfixturevalue('file_account')


@pytest.fixture
def file_account(tmp_path, query_case):
    # Use a real second connection for the file-lock case. Restore the fixture's memory binding.
    w.db.session.remove()
    original = w.db.engines[None]
    engine = create_engine('sqlite:///' + (tmp_path / 'runs.db').as_posix())
    try:
        w._register_sqlite_pragma_listener(engine)
        w.db.engines[None] = engine
        w.db.create_all()
        user = w.User(username='RUN-FILE', password_hash='synthetic', role='admin', must_change_password=False)
        w.db.session.add(user)
        w.db.session.commit()
        yield user
    finally:
        w.db.session.remove()
        w.db.engines[None] = original
        engine.dispose()


def test_record_chat_run(isolated_account, provider):
    """A read-only standalone request persists once per user and request."""
    user = isolated_account
    other = w.User(username='RUN-OTHER', password_hash='synthetic', role='admin', must_change_password=False)
    w.db.session.add(other)
    w.db.session.commit()
    expected = []
    for actor in (user, other):
        with w.app.test_request_context('/standalone', headers={'X-Request-Id': 'same-client-id'}):
            login_user(actor)
            expected.append(actor.id)
            assert w.User.query.count() >= 2 and w.db.session().in_transaction()
            assert not w.db.session.connection().connection.driver_connection.in_transaction
            assert _real_chat('整理货架') == '按频次分区'
            first_id = getattr(g, 'ai_history_run_id', None)
            assert _real_chat('复核货架') == '按频次分区'
            assert first_id and g.ai_history_run_id == first_id
    w.db.session.remove()
    runs = w.AIRun.query.order_by(w.AIRun.id).all()
    assert [r.user_id for r in runs] == expected
    assert all(r.status == 'completed' and r.completed_at and len(r.request_hash) == 64 for r in runs)
    assert provider.call_count == 4


@pytest.mark.parametrize('finish', ['commit', 'rollback', 'error'])
def test_chat_never_finishes_business_transaction(isolated_account, provider, finish, caplog):
    user = isolated_account
    with w.app.test_request_context('/standalone'):
        login_user(user)
        db = w.db.session()
        original = user.username
        user.username = 'RUN-UNCOMMITTED'
        db.flush()
        if finish == 'error':
            db.connection().exec_driver_sql(
                "CREATE TEMP TRIGGER reject_run BEFORE INSERT ON ai_run BEGIN SELECT RAISE(ABORT,'fixture'); END")
        endings = []
        event.listen(db, 'after_commit', lambda *_: endings.append('commit'))
        event.listen(db, 'after_rollback', lambda *_: endings.append('rollback'))
        assert _real_chat('整理货架') == '按频次分区'
        assert not endings
        db.refresh(user)
        assert user.username == 'RUN-UNCOMMITTED'
        assert w.AIRun.query.count() == (0 if finish == 'error' else 1)
        if finish == 'error':
            assert 'AI LLM run telemetry skipped' in caplog.text
            db.connection().exec_driver_sql('DROP TRIGGER reject_run')
        if finish == 'commit':
            db.commit()
        else:
            db.rollback()
        db.refresh(user)
        assert user.username == ('RUN-UNCOMMITTED' if finish == 'commit' else original)
        assert w.AIRun.query.count() == int(finish == 'commit')


def test_standalone_timeout_record_survives_session_close(query_case, provider):
    provider.side_effect = TimeoutError('private detail')
    with w.app.test_request_context('/standalone'):
        login_user(query_case[1])
        assert '超时' in _real_chat('整理货架')
    w.db.session.remove()
    run = w.AIRun.query.one()
    assert run.status == 'failed' and run.error_message == 'TimeoutError'


def test_contended_file_writer_does_not_finish_current_session(file_account, provider, caplog):
    with w.app.test_request_context('/standalone'):
        login_user(file_account)
        session = w.db.session()
        statement = session.connection()
        statement.exec_driver_sql('PRAGMA busy_timeout=50')
        with w.db.engine.connect() as competing:
            competing.exec_driver_sql('BEGIN IMMEDIATE')
            assert _real_chat('整理货架') == '按频次分区'
            assert 'AI LLM run telemetry skipped' in caplog.text
            assert statement is session.connection()
        assert not w.AIRun.query.count()
        file_account.username = 'RUN-STILL-USABLE'
        session.commit()
        session.refresh(file_account)
        assert file_account.username == 'RUN-STILL-USABLE'


def test_recording_does_not_autoflush_pending_business_objects(query_case, provider):
    with w.app.test_request_context('/standalone'):
        user = query_case[1]
        login_user(user)
        def model_result():
            user.username = 'NOT-FLUSHED'
            return {'choices': [{'message': {'content': '按频次分区'}}]}

        provider.return_value.json.side_effect = model_result
        assert _real_chat('整理货架') == '按频次分区'
        assert user in w.db.session.dirty
        w.db.session.rollback()
        assert user.username != 'NOT-FLUSHED'
        assert w.AIRun.query.count() == 1


@pytest.mark.parametrize('path', [
    '/api/ai/inventory_health', '/api/ai/replenishment_suggestions',
    '/api/ai/supplier_evaluation', '/api/ai/recommend_location', '/api/ai/demand_forecast',
    '/in_order', '/out_order',
])
def test_independent_business_calls_record_once(query_case, provider, path):
    """AI-C15-FIX-RUN. Two duplicate warnings make two model calls in one request."""
    from datetime import date
    from services.warehouse_stock_service import apply_stock_delta

    client, user, warehouse, _, material, other, supplier, _ = query_case
    uid = user.id
    payload = {'warehouse_id': warehouse.id}
    expected = 1
    if path in ('/in_order', '/out_order'):
        inbound = path == '/in_order'
        model, line = (w.InOrder, w.InOrderItem) if inbound else (w.OutOrder, w.OutOrderItem)
        counterparty = {'supplier_id': supplier.id} if inbound else {'customer': '合成客户'}
        for index in range(3):
            order = model(order_no=f'RUN-{index}', status='pending', date=date.today(),
                          warehouse=warehouse.name, **counterparty)
            w.db.session.add(order)
            w.db.session.flush()
            w.db.session.add(line(material_id=other.id, quantity=3, price=2, amount=6,
                                  **{path[1:] + '_id': order.id}))
        path += f'/{order.id}/check_anomalies'
        expected = 2
    elif path == '/api/ai/recommend_location':
        payload['material_id'] = material.id
    elif path == '/api/ai/supplier_evaluation':
        payload = {}
    elif path in ('/api/ai/demand_forecast', '/api/ai/replenishment_suggestions'):
        other.min_stock = 10
        other.safety_stock = 15
        with w.app.test_request_context('/'):
            login_user(user)
            ok, error = apply_stock_delta(other, -3, transaction_type='out',
                                          reference_type='qa_query', warehouse=warehouse)
            assert ok, error
    w.db.session.commit()
    result = client.post(path, json=payload)
    assert result.status_code == 200, result.text
    assert provider.call_count == expected, result.json
    assert '按频次分区' in str(result.json)
    if expected == 2:
        assert [a['ai_suggestion'] for a in result.json['anomalies']] == ['按频次分区'] * 2
    w.db.session.remove()
    run = w.AIRun.query.one()
    assert run.user_id == uid and run.status == 'completed' and run.completed_at
    assert not AIMessage.query.count()


def test_native_assistant_model_run_replay(query_case, provider, monkeypatch):
    """AI-C15-FIX-RUN Android transport uses its own receipt and the shared history."""
    client, user = query_case[:2]
    uid = user.id
    monkeypatch.setattr(w, 'get_bearer_user', lambda: w.db.session.get(w.User, uid))
    data = dict(request_id='qa-native-008', text='介绍一下高效整理货架的方法')
    first = client.post('/api/mobile/assistant_chat', json=data)
    second = client.post('/api/mobile/assistant_chat', json=data)
    assert first.status_code == second.status_code == 200 and first.json == second.json
    assert provider.call_count == w.MobileApiRequest.query.count() == 1
    run = w.AIRun.query.one()
    assert run.user_id == uid and run.status == 'completed'
    assert AIMessage.query.count() == 2
    assert AIMessage.query.filter_by(role='assistant').one().ai_run_id == run.id
