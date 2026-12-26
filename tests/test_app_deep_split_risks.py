"""六个深拆入口的行为边界。复用双账号、双仓的隔离合成库。"""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import MagicMock

import pytest
import requests
from flask import has_request_context, session
from flask_login import login_user
from sqlalchemy import event

import app as w
from tests.test_ai_notice_replay import arrival  # noqa: F401
from tests.test_native_request_concurrent import file_case  # noqa: F401


def _client(user_id):
    client = w.app.test_client()
    with client.session_transaction() as state:
        state['_user_id'] = str(user_id)
        state['_fresh'] = True
    return client


def test_ai_execute_intent(arrival):
    """AI-C02，意图缺失、未知、参数异常及业务权限交集。"""
    with w.app.test_request_context('/'):
        user = w.db.session.get(w.User, arrival[0])
        login_user(user)
        run = w._ai_execute_intent
        assert run('普通问题', None) is None
        assert run('普通问题', {'intent': 'unregistered_tool'}) is None
        assert '你好' in run('你好', {'intent': 'greeting'}).get_json()['reply']
        for params, prompt in [({}, '哪个供应商'), ({'days': True}, '多少天'),
                               ({'days': 0}, '多少天'), ({'supplier': '错误名称'}, '哪个供应商')]:
            reply = run('鑫达送货', {'intent': 'query_supplier_deliveries', 'params': params})
            assert prompt in reply.get_json()['reply']
        user.role = 'viewer'
        w.db.session.commit()
        for intent in ('analysis_idle', 'analysis_turnover', 'analysis_consumption_trend',
                       'query_material', 'stock_transactions', 'query_supplier_deliveries'):
            reply = run('查 B-6204', {'intent': intent}).get_json()
            assert '没有权限' in reply['reply'] and 'warehouse_insights' in reply['reply']
            assert 'B-6204' not in str(reply)
        assert not w.StockTransaction.query.count()


@pytest.mark.parametrize('role,allowed', [
    ('admin', True), ('warehouse', True), ('purchase', True), ('sales', True),
    ('production', True), ('finance', False), ('viewer', False), ('user', False),
])
def test_ai_handle_warehouse_assistant_request(arrival, role, allowed):
    """AI-C01、AI-C05，两个 HTTP 通道均须先校验角色，允许使用也不得完成单据。"""
    with w.app.app_context():
        w.db.session.get(w.User, arrival[0]).role = role
        w.db.session.commit()
    client = _client(arrival[0])
    for path in ('warehouse_assistant', 'chat/stream'):
        response = client.post('/api/ai/' + path, buffered=True, json={
            'message': '请完成入库', 'request_id': f'actor-{role}-{path.replace("/", "-")}',
        })
        assert response.status_code == (200 if allowed else 403), response.text
        if allowed:
            if path == 'warehouse_assistant':
                body = response.get_json()['reply']
            else:
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                assert events[-1]['type'] == 'done'
                body = events[-1]['content']
            assert '已拒绝' in body and '手工确认' in body
    with w.app.app_context():
        assert w.InOrder.query.count() == w.StockTransaction.query.count() == 0


@pytest.mark.parametrize('items,hint,lines', [
    ([], '没有物料能自动匹配', 0),
    ([{'code': 'B-6204', 'quantity': 2, 'confidence': 0.32}], '置信度偏低', 1),
    ([{'code': 'B-6204', 'quantity': 2}] * 2, '1 条未匹配', 2),
    ([{'code': 'B-6204', 'quantity': 2}], '不会直接创建', 1),
])
def test_ai_create_draft_from_extracted(arrival, items, hint, lines):
    """AI-C07，识别只生成确认任务。重复物料行不丢弃，低置信度在服务端仍要复核。"""
    with w.app.test_request_context('/'):
        login_user(w.db.session.get(w.User, arrival[0]))
        assert w._ai_create_draft_from_extracted({'document_type': 'unknown'}) is None
        result = w._ai_create_draft_from_extracted(
            {'document_type': 'in_order', 'items': items, 'source_text': '送到主仓'}, source='vision')
        body = result.get_json()
        assert hint in body['reply']
        job = w.AIDocumentJob.query.one()
        assert job.user_id == arrival[0] and job.status == 'pending_confirmation'
        assert job.confirmation_token in body['actions'][-1]['url']
        pending = session['_ai_document_confirmations'][job.confirmation_token]
        assert len(pending['rows']) == lines
        assert pending['document_job_id'] == job.id
        if lines == 2:
            assert [r['match_status'] for r in pending['rows']] == ['matched', 'unmatched']
        if items and items[0].get('confidence'):
            draft, error = w._ai_create_confirmed_document_draft(
                'in_order', pending['rows'], document_job_id=job.id, confirmation_token=job.confirmation_token)
            assert draft is None and '门禁校验失败' in error
        assert w.InOrder.query.count() == w.StockTransaction.query.count() == 0


def test_ai_create_confirmed_document_draft(arrival):
    """AI-R08-F02，真实确认操作必须持有本会话凭据，重复 POST 只返回本人原草稿。"""
    owner, _, other, material_id = arrival
    first, second = _client(owner), _client(other)
    token = 'fixture-review-token'
    path = '/ai/document_confirm/' + token
    with first.session_transaction() as state:
        state['_ai_document_confirmations'] = {token: {
            'document_type': 'in_order', 'source_text': '送达主仓',
            'rows': [{'material_id': material_id, 'code': 'B-6204', 'quantity': 2.15}],
        }}
    form = dict(row_count='1', use_row_0='1', material_id_0=material_id, quantity_0='2.15',
                inbound_business_type='other_in')
    assert first.get(path).status_code == 200
    assert second.post(path, data=form).status_code == 302
    with w.app.app_context():
        assert w.InOrder.query.count() == 0
    created = first.post(path, data=form)
    assert created.status_code == 302 and created.location.startswith('/in_order/')
    assert first.post(path, data=form).location == created.location
    assert second.post(path, data=form).location != created.location
    with w.app.app_context():
        order = w.InOrder.query.one()
        assert (order.operator_id, order.status, order.warehouse) == (owner, 'pending', '主仓')
        assert (order.items[0].quantity, order.total_amount) == (2.15, 21.5)
        receipt = w.AIDraftIdempotency.query.one()
        assert (receipt.status, receipt.user_id, receipt.draft_id) == ('completed', owner, order.id)
        assert receipt.confirmation_token == token
        assert w.Material.query.one().stock == 0 and w.StockTransaction.query.count() == 0


def test_confirmed_draft_detail_write_failure(arrival):
    """AI-R01，表头已刷出后注入行写入失败，不能提交残单或成功回执。"""
    with w.app.test_request_context('/'):
        login_user(w.db.session.get(w.User, arrival[0]))
        seen = []

        def fail_detail(mapper, connection, target):
            seen.append(target.in_order_id)
            raise RuntimeError('synthetic line failure')

        event.listen(w.InOrderItem, 'before_insert', fail_detail)
        try:
            draft, error = w._ai_create_confirmed_document_draft(
                'in_order', [{'material_id': arrival[3], 'quantity': 1}], source_text='主仓',
                confirmation_token='fixture-write-failure')
        finally:
            event.remove(w.InOrderItem, 'before_insert', fail_detail)
        assert len(seen) == 1 and seen[0]
        assert draft is None and error
        w.db.session.remove()
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == 0
        assert w.AIDraftIdempotency.query.filter_by(status='completed').count() == 0
        assert w.StockTransaction.query.count() == 0


@pytest.mark.parametrize('mode', ['normal', 'cancel', 'timeout', 'interrupted', 'truncated'])
def test_ai_handle_chat_stream_request(arrival, mode, monkeypatch):
    """AI-C01，使用真实流式生成器和会话，仅替换上游意图与网络。"""
    monkeypatch.setattr(w, '_ai_llm_configured', lambda: True)
    monkeypatch.setattr(w, '_ai_llm_headers', lambda: {})
    monkeypatch.setattr(w, '_ai_llm_endpoint', lambda: 'https://wms.invalid/v1')
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda text: {'intent': 'general_chat', 'params': {}})
    post = MagicMock()
    monkeypatch.setattr(w, 'safe_ai_post', post)
    upstream = post.return_value
    upstream.status_code, upstream.ok = 200, True
    upstream.__enter__.return_value = upstream

    def lines():
        yield 'data: ' + json.dumps({'choices': [{'delta': {'content': '按周转率分区'}}]})
        if mode == 'interrupted':
            raise requests.ConnectionError('private transport detail')
        if mode == 'normal':
            yield 'data: [DONE]'

    upstream.iter_lines.return_value = lines()
    if mode == 'timeout':
        post.side_effect = requests.Timeout('private timeout')
    with w.app.test_request_context('/api/ai/chat/stream'):
        login_user(w.db.session.get(w.User, arrival[0]))
        response = w._ai_handle_chat_stream_request({'message': '如何安排这些货架？'})
        post.assert_not_called()
        assert response.mimetype == 'text/event-stream'
        try:
            stream = iter(response.response)
            events = [json.loads(next(stream)[6:])]
            if mode != 'cancel':
                events.extend(json.loads(line[6:]) for line in stream)
        finally:
            response.close()
        post.assert_called_once()
        if mode != 'timeout':
            upstream.__exit__.assert_called_once()
            assert events[0] == {'type': 'token', 'content': '按周转率分区'}
        if mode == 'normal':
            assert events[-1] == {'type': 'done', 'content': '按周转率分区'}
        elif mode == 'cancel':
            assert len(events) == 1
        else:
            assert events[-1]['type'] == 'error'
            assert 'private' not in str(events)
    assert not has_request_context()
    with w.app.app_context():
        assert w.AIMessage.query.count() == (2 if mode == 'normal' else 0)


@pytest.mark.parametrize('failure', [False, True])
def test_merge_material_duplicates(arrival, failure):
    """MATERIAL-MERGE-HUMAN-001，跨仓与历史无仓流水保留引用，删除源档时异常必须全回滚。"""
    with w.app.test_request_context('/'):
        login_user(w.db.session.get(w.User, arrival[0]))
        db = w.db
        target = db.session.get(w.Material, arrival[3])
        source = w.Material(code='B-OLD', name=target.name, spec=target.spec, unit_id=target.unit_id, stock=0)
        db.session.add(source)
        db.session.flush()
        target_id, source_id = target.id, source.id
        from services.warehouse_stock_service import apply_stock_delta
        a, b = w.Warehouse.query.order_by(w.Warehouse.id).all()
        for material, wh, quantity in ((target, a, 5), (source, b, 3), (source, a, 2)):
            ok, error = apply_stock_delta(material, quantity, transaction_type='in',
                                          reference_type='synthetic', reference_id=quantity, warehouse=wh)
            assert ok, error
        # 模拟既有缺仓历史，不变更流水数量。
        historical = w.StockTransaction.query.filter_by(reference_id=2).one()
        historical.warehouse_id = None
        historical.location = ''
        db.session.commit()

        def references():
            return [(row.material_id, row.warehouse_id, row.reference_id, row.quantity)
                    for row in w.StockTransaction.query.order_by(w.StockTransaction.id)]

        original = [(target_id, a.id, 5, 5), (source_id, b.id, 3, 3), (source_id, None, 2, 2)]
        assert references() == original
        if failure:
            def fail_delete(mapper, connection, instance):
                raise RuntimeError('synthetic delete failure')

            event.listen(w.Material, 'before_delete', fail_delete)
            try:
                with pytest.raises(RuntimeError, match='synthetic delete failure'):
                    w.merge_material_duplicates(target_id, source_id)
            finally:
                event.remove(w.Material, 'before_delete', fail_delete)
            db.session.rollback()
            assert references() == original
            assert db.session.get(w.Material, target_id).stock == 5
            assert db.session.get(w.Material, source_id).stock == 5
            assert w.AIMaterialAlias.query.count() == 0
        else:
            stats = w.merge_material_duplicates(target_id, source_id)
            db.session.commit()
            assert stats['ledger_ok'] and stats['stock_after'] == 10
            assert w.Material.query.one().stock == 10
            assert references() == [(target_id, *row[1:]) for row in original]
            assert w.AIMaterialAlias.query.one().material_id == target_id
            with pytest.raises(ValueError, match='物料不存在'):
                w.merge_material_duplicates(target_id, source_id)
            assert references() == [(target_id, *row[1:]) for row in original]


def _parallel_requests(users, operation):
    barrier = Barrier(len(users))

    def worker(uid):
        with w.app.test_request_context('/'):
            connection = w.db.session.connection().connection.driver_connection
            login_user(w.db.session.get(w.User, uid))
            barrier.wait(timeout=15)
            return id(connection), operation(uid)

    with ThreadPoolExecutor(max_workers=len(users)) as pool:
        pairs = list(pool.map(worker, users))
    assert len({pair[0] for pair in pairs}) == len(users)
    return [pair[1] for pair in pairs]


def test_concurrent_confirmation_receipts(file_case):
    """AI-R01，同账号同凭据同时确认，只落一份 pending 草稿。"""
    _, _, user_id, material_id, warehouse, _ = file_case

    def confirm(uid):
        return w._ai_create_confirmed_document_draft(
            'in_order', [{'material_id': material_id, 'quantity': 3}],
            source_text=warehouse, confirmation_token='concurrent-review',
        )

    results = _parallel_requests([user_id, user_id], confirm)
    with w.app.test_request_context('/'):
        login_user(w.db.session.get(w.User, user_id))
        replay, error = confirm(user_id)
        assert replay and error is None
        assert any(draft for draft, _ in results)
        for draft, reason in results:
            if draft:
                assert draft['order_no'] == replay['order_no'] and not reason
            else:
                assert '重复提交' in reason
        order = w.InOrder.query.one()
        assert (order.order_no, order.status, order.operator_id) == (replay['order_no'], 'pending', user_id)
        assert w.InOrderItem.query.one().quantity == 3
        assert w.AIDraftIdempotency.query.one().status == 'completed'
        assert w.StockTransaction.query.count() == 0 and w.Material.query.one().stock == 0


def test_concurrent_stream_users(file_case):
    """AI-C01，两个用户同时正常流式回复，持久化会话归属应当独立。"""
    from ai.history import clear_history
    from ai.models import AIConversation

    _, _, first, *_ = file_case
    with w.app.app_context():
        user = w.User(username='concurrent-warehouse', role='warehouse', password_hash='unused',
                      must_change_password=False)
        w.db.session.add(user)
        w.set_system_setting('ai_feature_global_enabled', '1')
        w.db.session.commit()
        users = (first, user.id)

    prompts = dict(zip(users, ('你好', '您好')))

    def ask(uid):
        response = w._ai_handle_chat_stream_request({'message': prompts[uid]})
        try:
            events = [json.loads(line[6:]) for line in response.response]
        finally:
            response.close()
        assert events[-1]['type'] == 'done'
        return events[-1]['content']

    for uid in users:
        clear_history(uid)
    try:
        replies = _parallel_requests(users, ask)
        with w.app.app_context():
            assert AIConversation.query.count() == 2
            for uid, reply in zip(users, replies):
                conv = AIConversation.query.filter_by(user_id=uid).one()
                turns = w.AIMessage.query.filter_by(conversation_id=conv.id).order_by(w.AIMessage.id).all()
                assert [(t.role, t.content) for t in turns] == [('user', prompts[uid]), ('assistant', reply)]
    finally:
        for uid in users:
            clear_history(uid)


def test_merge_receipt_concurrent_change(file_case):
    """预览后另一连接已改动引用，即使条数和总量都不变也不能沿用旧确认。"""
    from services.material_merge_preview import MergePreviewChanged, issue_merge_preview, require_merge_preview
    from services.warehouse_stock_service import apply_stock_delta

    _, _, uid, target, warehouse, _ = file_case
    with w.app.test_request_context('/'):
        login_user(w.db.session.get(w.User, uid))
        material = w.db.session.get(w.Material, target)
        other = w.Material(code='OLD-MERGE', name=material.name, stock=0)
        w.db.session.add(other)
        w.db.session.flush()
        ok, error = apply_stock_delta(other, 5, transaction_type='in', warehouse=warehouse)
        assert ok, error
        w.db.session.commit()
        source = other.id
        preview = issue_merge_preview(w.material_merge_preview(target, source))
        original = w.db.session.connection().connection.driver_connection

        def edit():
            with w.app.app_context():
                assert w.db.session.connection().connection.driver_connection is not original
                w.StockTransaction.query.one().remark = 'new reference content'
                w.db.session.commit()

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(edit).result(timeout=30)
        with pytest.raises(MergePreviewChanged):
            require_merge_preview(preview['preview_token'], target, source, True, False)
        w.db.session.rollback()
        assert w.db.session.get(w.Material, source).stock == 5
        assert w.db.session.get(w.Material, target).stock == 0
        row = w.StockTransaction.query.one()
        assert (row.material_id, row.quantity, row.remark) == (source, 5, 'new reference content')
