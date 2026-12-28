"""AI document confirmation and existing draft references. Only run in the isolated test runtime."""
import hashlib
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from flask import url_for
from scripts.verify_db_guard import require_isolated_test_runtime

require_isolated_test_runtime()
APP_DIR = Path(__file__).resolve().parents[1] / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app as w  # noqa: E402


@pytest.fixture
def arrival(monkeypatch):
    from ai.rate_guard import reset
    from ai.history import _AI_CHAT_HISTORY, _CHANNEL_CONVERSATION

    monkeypatch.setitem(w.app.config, 'TESTING', True)
    monkeypatch.setitem(w.app.config, 'WTF_CSRF_ENABLED', False)
    for name in ('_ai_call_llm_intent', '_ai_llm_parse_stock_intent', '_voice_llm_chat', '_ai_call_llm_chat'):
        monkeypatch.setattr(w, name, lambda *args, **kwargs: None)
    reset()
    _AI_CHAT_HISTORY.clear()
    _CHANNEL_CONVERSATION.clear()
    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()
        actor = w.User(username='arrival_qa', role='admin', password_hash='unusable-synthetic', must_change_password=False)
        other = w.User(username='other_qa', role='warehouse', password_hash='unusable-synthetic', must_change_password=False)
        wh = w.Warehouse(code='WH-SYN', name='主仓', is_default=True, status='active')
        wh2 = w.Warehouse(code='WH-AUX', name='辅仓', is_default=False, status='active')
        supplier = w.Supplier(code='S-XD', name='鑫达')
        unit = w.Unit(code='SET', name='套')
        category = w.MaterialCategory(name='轴承类', code='CAT-SYN')
        w.db.session.add_all([actor, other, wh, wh2, supplier, unit, category])
        w.db.session.flush()
        material = w.Material(code='B-6204', name='轴承', spec='6204', unit_id=unit.id, category_id=category.id,
                              supplier_id=supplier.id, stock=0, price=10)
        w.db.session.add(material)
        w.set_system_setting('ai_feature_rollout_mode', 'all')
        w.set_system_setting('ai_feature_global_enabled', '1')
        w.set_system_setting('ai_feature_drafts_enabled', '1')
        w.db.session.commit()
        ids = actor.id, actor.get_id(), other.id, material.id
    yield ids
    with w.app.app_context():
        w.db.session.remove()
        w.db.drop_all()
    reset()
    _AI_CHAT_HISTORY.clear()
    _CHANNEL_CONVERSATION.clear()


@pytest.mark.parametrize('stream', [False, True])
def test_actual_assistant_distinguishes_replayed_notice_and_new_arrival(arrival, stream):
    actor_id, session_id, other_id, mid = arrival
    notice = '明天发鑫达 6204 轴承 100 套'
    form = {'row_count': '1', 'use_row_0': '1', 'material_id_0': str(mid), 'quantity_0': '100',
            'inbound_business_type': 'purchase_in', 'header_supplier': '鑫达'}

    def ask(key, message_id):
        client = w.app.test_client()
        with client.session_transaction() as session:
            session['_user_id'] = session_id
            session['_fresh'] = True
        path = '/api/ai/chat/stream' if stream else '/api/ai/warehouse_assistant'
        response = client.post(path, json={'message': notice, 'request_id': key},
                               headers={'X-WMS-Message-Id': message_id} if message_id else {})
        assert response.status_code == 200, response.get_json()
        if stream:
            events = [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
                      if line.startswith('data: ')]
            body = {'reply': ''.join(e['content'] for e in events if e.get('type') == 'token'),
                    'actions': next((e['content'] for e in events if e.get('type') == 'actions'), [])}
        else:
            body = response.get_json()
        paths = [urlsplit(a.get('url', '')).path for a in body.get('actions', [])]
        confirms = [s for s in paths if s.startswith('/ai/document_confirm/')]
        assert len(confirms) <= 1
        return client, body, confirms

    def validate(count):
        with w.app.app_context():
            w.db.session.remove()
            orders = w.InOrder.query.order_by(w.InOrder.id).all()
            assert len(orders) == w.InOrderItem.query.count() == count
            assert w.AIDraftIdempotency.query.filter_by(status='completed', user_id=actor_id).count() == count
            for order in orders:
                assert order.status == 'pending' and order.business_type == '采购入库'
                assert order.operator_id == actor_id and order.items[0].quantity == 100
            assert w.Material.query.one().stock == 0 and w.StockTransaction.query.count() == 0
            return [o.order_no for o in orders]

    first, result, pending = ask('syn-notice-1', 'SYN-MSG-1')
    assert pending, result.get('reply')
    validate(0)
    confirmed = first.post(pending[0], data=form)
    assert confirmed.status_code == 302 and confirmed.location.startswith('/in_order/')
    repeat = first.post(pending[0], data=form)
    assert repeat.status_code == 302 and repeat.location == confirmed.location
    number, = validate(1)
    with w.app.app_context():
        stored = w.AIDraftIdempotency.query.one()
        assert json.loads(stored.business_key)['external_message_id'] == 'SYN-MSG-1'
        old = datetime.now() - timedelta(days=1)
        stored.created_at = stored.updated_at = stored.completed_at = old
        job = w.AIDocumentJob.query.filter_by(user_id=actor_id, status='draft_created').one()
        job.created_at = job.updated_at = old
        w.db.session.commit()
        assert w._ai_find_completed_draft_by_external_message_id(other_id, 'SYN-MSG-1') is None
    _, duplicate, redirects = ask('syn-notice-2', 'SYN-MSG-1')
    assert number in duplicate['reply'] and not redirects
    assert validate(1) == [number]
    other, fresh, actions = ask('syn-notice-3', None)
    assert actions and any('查看原草稿' in a.get('label', '') for a in fresh['actions'])
    prompt = other.get(actions[0])
    assert prompt.status_code == 200 and number in prompt.text and 'confirm_new_arrival' in prompt.text
    denied = other.post(actions[0], data=form)
    assert denied.status_code == 200 and '确认本次为新的独立到货' in denied.text
    assert validate(1) == [number]
    approved = other.post(actions[0], data={**form, 'confirm_new_arrival': '1'})
    assert approved.status_code == 302 and approved.location != confirmed.location
    orders = validate(2)
    assert orders[0] == number and orders[0] != orders[1]

    # The same text with a different reliable source ID is a separate arrival.
    third, result, pending = ask('syn-notice-4', 'SYN-MSG-2')
    assert pending and not any('查看原草稿' in a.get('label', '') for a in result.get('actions', []))
    assert validate(2) == orders
    created = third.post(pending[0], data=form)
    assert created.status_code == 302 and created.location.startswith('/in_order/')
    all_numbers = validate(3)
    assert all_numbers[:2] == orders and len(set(all_numbers)) == 3
    _, repeated, redirects = ask('syn-notice-5', 'SYN-MSG-2')
    assert not redirects and all_numbers[2] in repeated['reply']
    assert validate(3) == all_numbers


@pytest.mark.parametrize('kind,model,number_field,endpoint,extra', [
    ('in_order', w.InOrder, 'order_no', 'in_order_detail', {'warehouse': '主仓'}),
    ('out_order', w.OutOrder, 'order_no', 'out_order_detail', {'warehouse': '主仓'}),
    ('sales_out_order', w.OutOrder, 'order_no', 'out_order_detail', {'warehouse': '主仓', 'business_type': '销售出库'}),
    ('transfer', w.TransferOrder, 'transfer_no', 'transfer_detail',
     {'from_warehouse': '主仓', 'to_warehouse': '辅仓', 'from_location': '', 'to_location': ''}),
    ('check', w.InventoryCheck, 'check_no', 'check_detail', {'warehouse': '主仓'}),
    ('adjustment', w.AdjustmentOrder, 'adjustment_no', 'adjustment_detail',
     {'warehouse': '主仓', 'adjustment_type': 'surplus'}),
    ('purchase_request', w.PurchaseRequest, 'request_no', 'purchase_request_detail', {}),
])
def test_ai_generated_document_ref_and_owner_scope(arrival, kind, model, number_field, endpoint, extra):
    actor_id, _, other_id, _ = arrival
    text, number = '合成到货提醒', 'SYN-ORDER-01'
    with w.app.test_request_context('/'):
        job = w.AIDocumentJob(user_id=actor_id, source='text', document_type=kind, source_text_summary=text)
        doc = model(**{number_field: number}, status='pending', operator_id=actor_id, **extra)
        w.db.session.add_all([job, doc])
        w.db.session.commit()
        w._ai_mark_document_job_draft_created(job.id, kind, {'order_no': number})
        stored_type = 'out_order' if kind == 'sales_out_order' else kind
        assert job.status == 'draft_created'
        assert (job.generated_document_type, job.generated_document_id, job.generated_document_no) == (stored_type, doc.id, number)
        find = w._ai_find_same_content_draft
        assert find(other_id, kind, text) is None
        assert find(actor_id, kind, text, exclude_document_job_id=job.id) is None
        assert find(actor_id, kind, text + '另单') is None
        assert find(actor_id, 'check' if kind != 'check' else 'in_order', text) is None
        hit = find(actor_id, kind, text)
        assert hit['document_job_id'] == job.id and hit['draft_id'] == doc.id
        identity = [model.__name__, doc.id, number, doc.created_at.isoformat()]
        marker = hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
        assert hit['order_no'] == number and hit['url'] == url_for(endpoint, id=doc.id, from_result=marker)
        job.generated_document_no = 'SYN-OLD-DOCUMENT'
        w.db.session.commit()
        assert find(actor_id, kind, text) is None
        job.generated_document_no = number
        job.status = 'cancelled'
        w.db.session.commit()
        assert find(actor_id, kind, text) is None
        job.status = 'draft_created'
        job.generated_document_type = 'unknown'
        w.db.session.commit()
        assert find(actor_id, kind, text) is None
        job.generated_document_type = stored_type
        w.db.session.delete(doc)
        w.db.session.commit()
        assert find(actor_id, kind, text) is None
        assert not w.StockTransaction.query.count()


@pytest.mark.parametrize('path', ['message', 'confirmation', 'other_account'])
def test_saved_receipt_links_only_to_its_original_document_and_account(arrival, path):
    actor_id, session_id, other_id, _ = arrival
    with w.app.test_request_context('/'):
        order = w.InOrder(order_no='SYN-NEW', warehouse='主仓', operator_id=actor_id, status='pending')
        w.db.session.add(order)
        w.db.session.flush()
        number = order.order_no if path == 'other_account' else 'SYN-OLD'
        detail = url_for('in_order_detail', id=order.id)
        record = w.AIDraftIdempotency(
            user_id=actor_id, capability='in_order_draft', idempotency_key='syn-confirm',
            status='completed', confirmation_token='synthetic-receipt', draft_type='in_order',
            draft_id=order.id, draft_no=number, business_key=json.dumps({'external_message_id': 'SYN-1'}),
            response_snapshot=json.dumps({'url': detail, 'order_no': number}),
        )
        w.db.session.add(record)
        w.db.session.commit()
        if path == 'message':
            assert w._ai_find_completed_draft_by_external_message_id(actor_id, 'SYN-1') is None
            return
        if path == 'other_account':
            session_id = w.db.session.get(w.User, other_id).get_id()
        home = url_for('index')
    client = w.app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = session_id
        session['_fresh'] = True
    response = client.get('/ai/document_confirm/synthetic-receipt')
    assert response.status_code == 302 and response.location == home
    with w.app.app_context():
        assert w.InOrder.query.one().order_no == 'SYN-NEW'
        assert w.StockTransaction.query.count() == 0
