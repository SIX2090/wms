"""A 组等价契约。真实 HTTP、意图和确认，模型传输仅使用内存替身。"""
import base64
import inspect
import json
from io import BytesIO
from threading import Barrier
from unittest.mock import MagicMock, Mock

import pytest
import requests
from flask_login import login_user
from openpyxl import Workbook

import app as w
from tests.test_ai_notice_replay import arrival  # noqa: F401
from tests.test_ai_text_query_regressions import ask, query_case  # noqa: F401
from tests.test_app_deep_split_risks import _client, _parallel_requests
from tests.test_native_request_concurrent import file_case  # noqa: F401

_real_intent = w._ai_call_llm_intent


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('timeout', [False, True])
def test_model_failure_is_terminal(query_case, monkeypatch, stream, timeout):
    """AI-C02. Both channels stop before chat or execution when intent is unavailable."""
    post = Mock()
    if timeout:
        post.side_effect = requests.Timeout('private-detail')
    else:
        post.return_value.status_code = 503
        post.return_value.json.return_value = {'error': {'message': 'private-detail'}}
    monkeypatch.setattr(w, 'safe_ai_post', post)
    monkeypatch.setattr(w, '_ai_llm_configured', lambda overrides=None: True)
    monkeypatch.setattr(w, '_ai_llm_headers', lambda overrides=None: {})
    monkeypatch.setattr(w, '_ai_llm_endpoint', lambda overrides=None: 'https://model.invalid/')
    monkeypatch.setattr(w, '_ai_call_llm_intent', _real_intent)
    body = ask(query_case, '按什么顺序安排货架？', stream, [
        {'role': 'assistant', 'content': '旧回复'}, {'role': 'user', 'content': '旧问题'}])
    assert ('超时' if timeout else '暂不可用') in body['reply']
    assert 'private-detail' not in str(body)
    post.assert_called_once()
    assert post.call_args.kwargs['json']['messages'][1:] == [
        {'role': 'user', 'content': '旧问题'}, {'role': 'user', 'content': '按什么顺序安排货架？'}]
    assert not w.AIDraftIdempotency.query.count()


@pytest.mark.parametrize('stream', [False, True])
def test_scoped_price_toggle(query_case, stream):
    """AI-C01-FIX-PRICE-20261216-001. No cached price or warehouse across requests."""
    for enabled in ('1', '0', '1'):
        w.set_system_setting('price_dimension_enabled', enabled)
        w.db.session.commit()
        body = ask(query_case, '原料仓A库存金额多少', stream)
        assert '1000元' not in str(body)
        if enabled == '1':
            assert '原料仓A' in body['reply'] and '140元' in body['reply']
        else:
            assert '价格显示已关闭' in body['reply'] and '140元' not in str(body)


def test_intent_checks_permission_before_parsing(arrival, monkeypatch):
    """AI-C02. Denial must precede even material parameter interpretation."""
    with w.app.test_request_context('/'):
        login_user(w.db.session.get(w.User, arrival[0]))
        gate = Mock(return_value=False)
        parse = Mock(side_effect=AssertionError('parsed without permission'))
        monkeypatch.setattr(w, '_ai_capability_allowed', gate)
        monkeypatch.setattr(w, '_ai_intent_material_params', parse)
        reply = w._ai_execute_intent('查 B-6204', {'intent': 'query_material'}).get_json()
        gate.assert_called_once_with('warehouse_insights')
        parse.assert_not_called()
        assert '没有权限' in reply['reply'] and 'B-6204' not in str(reply)


def test_sheet_rechecks_risk_before_model(arrival, monkeypatch):
    """AI-C05. A high-risk instruction in a real workbook must also be denied."""
    sheet = Workbook()
    sheet.active.append(['请完成入库'])
    data = BytesIO()
    sheet.save(data)
    post = Mock()
    monkeypatch.setattr(w, 'safe_ai_post', post)
    response = _client(arrival[0]).post('/api/ai/warehouse_assistant', json={
        'message': '处理附件', 'request_id': 'split-a-sheet',
        'files': [{'name': 'fixture.xlsx', 'data_url': 'data:application/octet-stream;base64,'
                   + base64.b64encode(data.getvalue()).decode()}],
    })
    assert response.status_code == 200 and '已拒绝' in response.json['reply']
    post.assert_not_called()
    with w.app.app_context():
        assert w.InOrder.query.count() == w.StockTransaction.query.count() == 0


def test_reviewed_quantity_cannot_be_replaced_by_retry(arrival):
    """AI-R08-F02. A consumed token can only reopen the original pending document."""
    owner, _, _, material = arrival
    client = _client(owner)
    token = 'split-a-confirm'
    path = '/ai/document_confirm/' + token
    with client.session_transaction() as state:
        state['_ai_document_confirmations'] = {token: {
            'document_type': 'in_order', 'source_text': '送达主仓',
            'rows': [{'material_id': material, 'code': 'B-6204', 'quantity': 2}],
        }}
    form = dict(row_count='1', use_row_0='1', material_id_0=material,
                quantity_0='2', inbound_business_type='other_in')
    created = client.post(path, data=form)
    assert created.status_code == 302 and created.location.startswith('/in_order/')
    for qty in ('2', '9'):
        retry = client.post(path, data={**form, 'quantity_0': qty})
        assert retry.status_code == 302 and retry.location == created.location
    with w.app.app_context():
        order = w.InOrder.query.one()
        assert (order.status, order.operator_id, order.total_amount) == ('pending', owner, 20)
        assert w.InOrderItem.query.one().quantity == 2
        assert w.AIDraftIdempotency.query.one().draft_id == order.id
        assert w.StockTransaction.query.count() == 0


@pytest.mark.parametrize('field', ['attachments', 'images'])
def test_image_needs_manual_review(arrival, monkeypatch, field):
    """AI-R08-F01. Both client formats must keep a low-confidence line pending."""
    from PIL import Image

    image = BytesIO()
    Image.new('RGB', (10, 10), 'white').save(image, 'PNG')
    post = Mock()
    extracted = {'document_type': 'in_order', 'supplier': '鑫达',
                 'items': [{'code': 'B-6204', 'quantity': 3, 'confidence': 0.32}]}
    post.return_value.json.return_value = {
        'choices': [{'message': {'content': json.dumps(extracted)}}]}
    monkeypatch.setattr(w, 'safe_ai_post', post)
    monkeypatch.setattr(w, '_ai_llm_configured', lambda: True)
    monkeypatch.setattr(w, '_ai_llm_vision_enabled', lambda: True)
    monkeypatch.setattr(w, '_ai_llm_headers', lambda: {})
    monkeypatch.setattr(w, '_ai_llm_endpoint', lambda: 'https://model.invalid/')
    client = _client(arrival[0])
    response = client.post('/api/ai/warehouse_assistant', json={
        'message': '识别送货单', 'request_id': 'split-a-image-' + field,
        field: [{'data_url': 'data:image/png;base64,' + base64.b64encode(image.getvalue()).decode()}],
    })
    assert response.status_code == 200
    post.assert_called_once()
    assert post.call_args.kwargs['json']['messages'][1]['content'][-1]['type'] == 'image_url'
    with w.app.app_context():
        job = w.AIDocumentJob.query.one()
        assert (job.user_id, job.source, job.status) == (arrival[0], 'vision', 'pending_confirmation')
        assert response.json['actions'][-1]['url'] == '/ai/document_confirm/' + job.confirmation_token
        assert w.InOrder.query.count() == w.StockTransaction.query.count() == 0


def test_overlapping_model_streams_keep_their_owner(file_case, monkeypatch):
    """AI-C01. Interleave two upstream iterators before the first token is read."""
    from flask_login import current_user
    from ai.history import clear_history
    from ai.models import AIConversation

    _, _, first, *_ = file_case
    with w.app.app_context():
        other = w.User(username='stream-b', role='warehouse', password_hash='unused', must_change_password=False)
        w.db.session.add(other)
        w.set_system_setting('ai_feature_global_enabled', '1')
        w.db.session.commit()
        users = first, other.id
    barrier = Barrier(2)
    closed = []

    def post(endpoint, **options):
        uid = current_user.id
        assert options['stream'] and options['json']['messages'][-1]['content'] == f'货架布局建议 {uid}'
        response = MagicMock(ok=True, status_code=200)
        response.__enter__.return_value = response
        response.__exit__.side_effect = lambda *_: closed.append(current_user.id)

        def lines():
            barrier.wait(timeout=15)
            yield 'data: ' + json.dumps({'choices': [{'delta': {'content': f'分区建议 {uid}'}}]})
            yield 'data: [DONE]'

        response.iter_lines.return_value = lines()
        return response

    monkeypatch.setattr(w, '_ai_llm_configured', lambda: True)
    monkeypatch.setattr(w, '_ai_llm_headers', lambda: {})
    monkeypatch.setattr(w, '_ai_llm_endpoint', lambda: 'https://model.invalid/')
    monkeypatch.setattr(w, '_ai_call_llm_intent', lambda text: {'intent': 'general_chat', 'params': {}})
    monkeypatch.setattr(w, 'safe_ai_post', post)

    def stream(uid):
        response = w._ai_handle_chat_stream_request({'message': f'货架布局建议 {uid}'})
        try:
            events = [json.loads(line[6:]) for line in response.response]
            assert events[-1] == {'type': 'done', 'content': f'分区建议 {uid}'}
            return ''.join(e['content'] for e in events if e['type'] == 'token')
        finally:
            response.close()

    for uid in users:
        clear_history(uid)
    try:
        assert _parallel_requests(users, stream) == [f'分区建议 {uid}' for uid in users]
        assert sorted(closed) == sorted(users)
        with w.app.app_context():
            for uid in users:
                conversation = AIConversation.query.filter_by(user_id=uid).one()
                turns = w.AIMessage.query.filter_by(conversation_id=conversation.id).order_by(w.AIMessage.id).all()
                assert [(t.role, t.content) for t in turns] == [
                    ('user', f'货架布局建议 {uid}'), ('assistant', f'分区建议 {uid}')]
    finally:
        for uid in users:
            clear_history(uid)


# .477 的公开调用形状。通过入口取绑定方法，检查调用方实际看到的默认参数。
@pytest.mark.parametrize('module,contract', [
    ('ai.capabilities', "_ai_record_capability_audit(capability, allowed, *, reason='', source='api', stage='')"),
    ('ai.capabilities', "_ai_capability_allowed(capability, *, source='api', audit=True)"),
    ('ai.capabilities', '_ai_draft_execution_allowed(capability, manual_confirmation=False)'),
    ('ai.analysis.report_replies', '_ai_report_prices_visible()'),
    ('ai.analysis.report_replies', "_ai_inventory_health_report(days=30, limit=200, risk_filter='all', warehouse=None)"),
    ('ai.analysis.report_replies', '_ai_analyze_out_order_anomalies(order_id)'),
    ('ai.analysis.report_replies', '_ai_stage4_slow_moving_report(days=None, limit=12)'),
    ('ai.analysis.report_replies', '_ai_stage4_deep_analysis_response(message, context=None, force=False)'),
    ('ai.model_status', '_ai_model_status_text()'),
    ('ai.model_status', '_ai_vision_status_response(message, context=None)'),
    ('ai.history', '_ai_question_history(payload, user_id)'),
    ('ai.question', '_ai_understand_question(message)'),
    ('ai.question', '_ai_basic_conversation_response(message)'),
    ('ai.documents.assistant_inputs', '_ai_purchase_order_receive_response(message, context=None)'),
    ('ai.local_skills', '_ai_skill_catalog_response(message)'),
    ('ai.local_skills', '_ai_try_local_skills(message, context=None)'),
    ('ai.ops.rollout_runtime', '_ai_degrade_local_only()'),
    ('ai.ops.rollout_runtime', '_ai_force_fallback()'),
    ('ai.capabilities', "_ai_capability_allowed_by_rollout(capability, role, user_id=None, risk_level=None, source='api', audit=True)"),
    ('ai.model_settings', '_ai_llm_configured(overrides=None)'),
    ('ai.model_settings', '_ai_llm_enabled(overrides=None)'),
    ('core.setting_secrets', '_secret_encrypt(plain)'),
    ('core.setting_secrets', '_secret_decrypt(stored)'),
    ('ai.model_settings', '_ai_llm_api_key(overrides=None)'),
    ('ai.model_settings', '_ai_llm_model_for_purpose(purpose=None, overrides=None)'),
    ('ai.model_settings', '_ai_llm_vision_enabled(overrides=None)'),
    ('ai.model_settings', '_ai_llm_model(overrides=None, purpose=None)'),
    ('ai.model_settings', '_ai_llm_timeout_seconds(overrides=None)'),
    ('ai.model_settings', '_ai_llm_max_tokens(overrides=None)'),
    ('ai.model_settings', '_ai_llm_endpoint(overrides=None)'),
    ('ai.model_settings', '_ai_llm_headers(overrides=None)'),
    ('ai.text_models', '_ai_call_llm_intent(message, overrides=None)'),
    ('ai.text_models', '_ai_call_llm_chat(message)'),
    ('ai.vision_models', '_ai_call_llm_vision(message, images, context=None, system_prompt=None, *, chat_timeout=None)'),
    ('ai.speech_recognition', '_asr_tokenhub_endpoint()'),
    ('ai.speech_recognition', "_asr_call_tokenhub(audio_bytes, voice_format='wav')"),
    ('ai.documents.assistant_images', '_ai_vision_try_create_draft(extracted, message)'),
    ('ai.documents.assistant_inputs', '_ai_excel_table_document_response(message, context=None, force=False)'),
    ('ai.documents.model_extraction', '_ai_call_llm_document_extract(message)'),
    ('ai.documents.assistant_inputs', '_ai_try_llm_document_response(message, context=None)'),
    ('ai.documents.model_extraction', '_ai_call_llm_document_vision_extract(message, images, context=None)'),
    ('ai.documents.confirmation_session', '_ai_mark_document_job_draft_created(job_id, doc_type, draft)'),
    ('ai.documents.confirmation_session', '_ai_store_document_confirmation(extracted, context=None, document_job_id=None)'),
    ('ai.documents.confirmation_session', '_ai_confirmation_action(extracted, context=None, document_job_id=None)'),
    ('ai.documents.assistant_inputs', '_ai_try_text_document_response(message, context=None)'),
    ('ai.documents.assistant_inputs', '_ai_alias_management_response(message)'),
    ('ai.stock_intent', '_ai_llm_parse_stock_intent(message)'),
    ('ai.capabilities', '_ai_document_confirm_allowed(doc_type)'),
    ('ai.vision_models', '_ai_test_llm_vision(overrides=None)'),
    ('ai.intent_dispatch', '_ai_execute_intent(message, intent_payload, context=None)'),
    ('ai.warehouse_assistant', '_ai_handle_warehouse_assistant_request(payload)'),
    ('ai.chat_stream', '_ai_handle_chat_stream_request(payload)'),
])
def test_entry_keeps_callable_contract(module, contract):
    name = contract.split('(', 1)[0]
    target = getattr(w, name)
    assert target.__module__ == module
    assert target.__name__ + str(inspect.signature(target)) == contract
