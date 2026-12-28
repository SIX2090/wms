"""AI draft results must keep referring to the original document after deletion."""
import json
from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from bs4 import BeautifulSoup
from flask import url_for
from flask_login import login_user

from tests.document_revision_client import document_post
from tests.test_ai_delivery_unit_review import _check, _notice, delivery
from tests.test_ai_notice_replay import arrival, w


def _job_result(client, job_id):
    page = client.get(f'/ai/document_jobs/{job_id}')
    assert page.status_code == 200
    return [a['href'] for a in BeautifulSoup(page.data, 'html.parser').select('a[href]')
            if a.get_text(strip=True) == '打开结果']


@pytest.mark.parametrize('entry', ['confirmation', 'saved', 'job', 'reload', 'same'])
def test_delivery_link_after_synthetic_replacement(delivery, entry):
    c, uid, mid, unit = delivery
    action, _, form, job_id = _notice(delivery, '件')
    _check(delivery)
    response = c.post(action, data=form)
    assert response.status_code == 302 and response.location.startswith('/in_order/')
    _check(delivery, 10)
    with w.app.test_request_context('/'):
        receipt = w.AIDraftIdempotency.query.filter_by(user_id=uid, status='completed').one()
        original = w.InOrder.query.one()
        key, number = original.id, original.order_no
        assert receipt.draft_id == key and receipt.draft_no == number
        job = w.db.session.get(w.AIDocumentJob, job_id)
        assert job.user_id == uid and job.generated_document_no == number
        assert job.generated_document_id == key
        links = dict(confirmation=response.location, saved=json.loads(receipt.response_snapshot)['url'])
        same = w._ai_find_same_content_draft(uid, job.document_type, job.source_text_summary)
        assert same and same['order_no'] == number
        links['same'] = same['url']
    links['job'], = _job_result(c, job_id)
    links['reload'] = links['job']
    old = links[entry]
    assert urlsplit(old).path == f'/in_order/{key}'
    before = c.get(old, follow_redirects=True)
    assert before.status_code == 200 and number in before.text
    removed = document_post(c, f'/in_order/{key}/delete')
    assert removed.status_code == 200 and removed.json['status'] == 'success', removed.json
    with w.app.app_context():
        assert not w.InOrder.query.count()
        product = w.db.session.get(w.Material, mid)
        replacement = w.InOrder(order_no='QA-LATER', status='pending', business_type='采购入库',
                                operator_id=uid, supplier_id=product.supplier_id, warehouse='主仓')
        replacement.items.append(w.InOrderItem(material_id=mid, quantity=7, price=4, amount=28))
        w.db.session.add(replacement)
        w.db.session.commit()
        assert replacement.id == key and replacement.order_no != number
    manual = c.get(f'/in_order/{key}', follow_redirects=True)
    assert manual.status_code == 200 and 'QA-LATER' in manual.text
    with w.app.app_context():
        assert w.InOrder.query.one().items[0].quantity == 7
        assert w.db.session.get(w.Material, mid).stock == 12
        assert w.StockTransaction.query.one().quantity == 12
    if entry == 'reload':
        assert not _job_result(c, job_id), '已失效的结果不应作为原草稿提供'
        return
    rejected = c.get(old, follow_redirects=True)
    assert rejected.status_code == 409 and 'QA-LATER' not in rejected.text, (
        entry, number, rejected.status_code, 'QA-LATER' in rejected.text)
    assert rejected.cache_control.no_store and '来源单' in rejected.text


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
def test_old_assistant_result_link_is_checked_at_display_time(arrival, kind, model, number_field, endpoint, extra):
    uid, session_id, _, _ = arrival
    client = w.app.test_client()
    with client.session_transaction() as state:
        state.update(_user_id=session_id, _fresh=True)
    with w.app.test_request_context('/'):
        doc = model(**{number_field: 'SYN-OLD'}, status='pending', operator_id=uid, **extra)
        w.db.session.add(doc)
        w.db.session.commit()
        key = doc.id
        number, old = w._ai_draft_url_if_exists(kind, key, 'SYN-OLD')
        assert number == 'SYN-OLD' and urlsplit(old).path == url_for(endpoint, id=key)
        assert w._ai_draft_url_if_exists(kind, key, 'SYN-OTHER') == (None, None)
    live = client.get(old, follow_redirects=True)
    assert live.status_code == 200 and 'SYN-OLD' in live.text
    with w.app.app_context():
        # 这里只验证单据读取端。删除办理走实际入库页面的案例另测。
        w.db.session.delete(w.db.session.get(model, key))
        w.db.session.commit()
        replacement = model(**{number_field: 'SYN-NEXT'}, status='pending', operator_id=uid, **extra)
        w.db.session.add(replacement)
        w.db.session.commit()
        assert replacement.id == key
    current = client.get(urlsplit(old).path, follow_redirects=True)
    assert current.status_code == 200 and 'SYN-NEXT' in current.text
    stale = client.get(old, follow_redirects=True)
    assert stale.status_code == 409 and 'SYN-NEXT' not in stale.text, (kind, stale.status_code)
    assert stale.cache_control.no_store
    with w.app.app_context():
        assert getattr(model.query.one(), number_field) == 'SYN-NEXT'
        assert w.StockTransaction.query.count() == 0


@pytest.mark.parametrize('missing', [None, '', '   '])
def test_id_only_legacy_result_never_identifies_a_document(arrival, missing):
    uid, *_ = arrival
    with w.app.test_request_context('/'):
        doc = w.InOrder(order_no='OTHER', status='pending', warehouse='主仓', operator_id=uid)
        w.db.session.add(doc)
        w.db.session.commit()
        assert w._ai_draft_url_if_exists('in_order', doc.id, missing) == (None, None)


@pytest.mark.parametrize('case', ['valid', 'reused', 'missing', 'changed', 'wrong_marker'])
def test_old_notice_receipt_verifies_the_record_instead_of_following_saved_url(arrival, case):
    uid, *_ = arrival
    with w.app.test_request_context('/'):
        first, second = [w.InOrder(order_no=n, status='pending', warehouse='主仓', operator_id=uid)
                         for n in ('OLD-DOC', 'OTHER-DOC')]
        w.db.session.add_all([first, second])
        w.db.session.flush()
        receipt = w.AIDraftIdempotency(
            user_id=uid, capability='in_order_draft', idempotency_key='syn-confirm',
            status='completed', draft_type='in_order',
            draft_id=second.id if case == 'reused' else first.id,
            draft_no='' if case == 'missing' else first.order_no,
            business_key=json.dumps({'external_message_id': 'SYN-A'}),
            response_snapshot=json.dumps({'order_no': second.order_no if case == 'changed' else first.order_no,
                                          'url': url_for('in_order_detail', id=second.id) +
                                                 ('?from_result=invalid' if case == 'wrong_marker' else ''),
                                          'items': [{'quantity': 9}]}),
        )
        w.db.session.add(receipt)
        w.db.session.commit()
        result = w._ai_find_completed_draft_by_external_message_id(uid, 'SYN-A')
        assert w.InOrder.query.count() == 2 and not w.StockTransaction.query.count()
        if case != 'valid':
            assert result is None
            return
        assert result['order_no'] == first.order_no and result['items'] == [{'quantity': 9}]
        assert urlsplit(result['url']).path == url_for('in_order_detail', id=first.id)
        assert 'from_result=' in result['url'] and json.loads(receipt.response_snapshot)['url'].endswith(str(second.id))


@pytest.mark.parametrize('entry', ['expired_page', 'pending_copy', 'changed_quantity'])
def test_old_confirmation_of_deleted_result_only_offers_manual_review(delivery, entry):
    client, actor, _, _ = delivery
    url, _, form, job_id = _notice(delivery, '件')
    copy = w.app.test_client()
    with client.session_transaction() as original, copy.session_transaction() as restore:
        restore['_user_id'] = original['_user_id']
        restore['_fresh'] = True
        restore['_ai_document_confirmations'] = original['_ai_document_confirmations']
    first = client.post(url, data=form)
    assert first.status_code == 302 and first.location.startswith('/in_order/')
    _check(delivery, 10)
    deleted = document_post(client, urlsplit(first.location).path + '/delete')
    assert deleted.status_code == 200 and deleted.json['status'] == 'success'
    target = client if entry == 'expired_page' else copy
    with target.session_transaction() as state:
        state.pop('_flashes', None)
    if entry == 'changed_quantity':
        form['quantity_0'] = '9'
    response = target.post(url, data=form)
    with w.app.app_context():
        assert w.StockTransaction.query.one().quantity == 12
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == 0
        receipt = w.AIDraftIdempotency.query.one()
        assert receipt.status == 'completed' and receipt.document_job_id == job_id and receipt.user_id == actor
    assert response.status_code == 302 and '/in_order/' not in response.location
    with target.session_transaction() as state:
        assert any('核对' in msg and '草稿' in msg for _, msg in state.get('_flashes', []))


def test_old_external_delivery_after_deletion_is_not_treated_as_a_new_delivery(arrival):
    uid, session_id, _, mid = arrival

    def send(key):
        c = w.app.test_client()
        with c.session_transaction() as state:
            state.update(_user_id=session_id, _fresh=True)
        result = c.post('/api/ai/warehouse_assistant',
                        json={'message': '明天发鑫达 6204 轴承 100 套', 'request_id': key},
                        headers={'X-WMS-Message-Id': 'SYN-A-DUPLICATE'})
        assert result.status_code == 200, result.get_json()
        return c, result.get_json()

    client, original = send('syn-notice-1')
    confirmation, = [a['url'] for a in original['actions'] if '/ai/document_confirm/' in a['url']]
    form = {'row_count': '1', 'use_row_0': '1', 'material_id_0': str(mid), 'quantity_0': '100',
            'inbound_business_type': 'purchase_in', 'header_supplier': '鑫达'}
    created = client.post(confirmation, data=form)
    assert created.status_code == 302 and created.location.startswith('/in_order/')
    _, valid = send('syn-notice-2')
    assert any(a['url'] == created.location for a in valid['actions'])
    deleted = document_post(client, urlsplit(created.location).path + '/delete')
    assert deleted.status_code == 200 and deleted.json['status'] == 'success'
    _, stale = send('syn-notice-3')
    assert not any('/ai/document_confirm/' in a['url'] or '/in_order/' in a['url']
                   for a in stale.get('actions', [])), stale.get('actions')
    assert '核对' in stale['reply'] and '草稿' in stale['reply']
    with w.app.app_context():
        assert not w.InOrder.query.count() and not w.StockTransaction.query.count()
        assert w.AIDocumentJob.query.filter_by(user_id=uid).count() == 1
        assert w.AIDraftIdempotency.query.one().status == 'completed'


@pytest.mark.parametrize('entry', ['confirm', 'retry'])
@pytest.mark.parametrize('state', ['still_there', 'deleted'])
def test_completed_document_job_keeps_receipt_when_reopened(delivery, entry, state):
    client, actor, _, _ = delivery
    url, _, form, job_id = _notice(delivery, '件')
    saved = client.post(url, data=form)
    assert saved.status_code == 302 and saved.location.startswith('/in_order/')
    _check(delivery, 10)
    if state == 'deleted':
        deleted = document_post(client, urlsplit(saved.location).path + '/delete')
        assert deleted.status_code == 200 and deleted.json['status'] == 'success'
    with client.session_transaction() as data:
        data.pop('_flashes', None)
    with w.app.app_context():
        assert not w._ai_llm_configured()
    opened = client.post(f'/ai/document_jobs/{job_id}/{entry}')
    with w.app.app_context():
        job = w.db.session.get(w.AIDocumentJob, job_id)
        receipt = w.AIDraftIdempotency.query.one()
        assert job.status == 'draft_created' and receipt.status == 'completed'
        assert job.generated_document_no == receipt.draft_no
        assert job.generated_document_id == receipt.draft_id and job.user_id == actor
        assert w.AIDocumentJob.query.count() == 1 and w.StockTransaction.query.one().quantity == 12
        assert w.InOrder.query.count() == (1 if state == 'still_there' else 0)
    assert opened.status_code == 302
    if state == 'still_there':
        assert opened.location == saved.location
    else:
        assert opened.location == f'/ai/document_jobs/{job_id}'
        with client.session_transaction() as data:
            assert any('核对' in msg and '草稿' in msg for _, msg in data.get('_flashes', []))


def test_notice_replay_is_not_limited_to_the_latest_100_results(arrival):
    uid, *_ = arrival
    with w.app.test_request_context('/'):
        original = w.InOrder(order_no='EARLIER-DOC', status='pending', warehouse='主仓', operator_id=uid)
        w.db.session.add(original)
        w.db.session.flush()
        for i in range(102):
            w.db.session.add(w.AIDraftIdempotency(
                user_id=uid, capability='in_order_draft', idempotency_key=f'qa-{i}',
                status='completed', draft_type='in_order', draft_id=original.id, draft_no=original.order_no,
                business_key=json.dumps({'external_message_id': f'QA-{i}'}),
                response_snapshot=json.dumps({'order_no': original.order_no, 'url': '/in_order/1'}),
            ))
        w.db.session.commit()
        found = w._ai_find_completed_draft_by_external_message_id(uid, 'QA-0')
        assert found and found['order_no'] == original.order_no
        assert urlsplit(found['url']).path == url_for('in_order_detail', id=original.id)
        assert 'from_result=' in found['url']
        assert w.AIDraftIdempotency.query.count() == 102 and w.StockTransaction.query.count() == 0


@pytest.mark.parametrize('same_number', [False, True])
def test_ordinary_ai_draft_replay_checks_the_original_creation(arrival, same_number):
    actor, sid, _, mid = arrival
    client = w.app.test_client()
    with client.session_transaction() as signed_in:
        signed_in['_user_id'] = sid
        signed_in['_fresh'] = True
    with w.app.test_request_context('/'):
        assert login_user(w.db.session.get(w.User, actor))
        material = w.db.session.get(w.Material, mid)

        def receive():
            return w._ai_create_in_order_draft(
                '入库到主仓', manual_confirmation=True, confirmation_token='qa-checked-arrival',
                resolved_items=[(material, 2)], confirmed_supplier_id=material.supplier_id)

        saved, error = receive()
        assert not error and saved and saved['order_no'] == w.InOrder.query.one().order_no
        again, error = receive()
        assert not error and again == saved and w.InOrderItem.query.one().quantity == 2
        doc = w.InOrder.query.one()
        key, number, created = doc.id, doc.order_no, doc.created_at
    removed = document_post(client, f'/in_order/{key}/delete')
    assert removed.status_code == 200 and removed.json['status'] == 'success'
    with w.app.test_request_context('/'):
        assert login_user(w.db.session.get(w.User, actor))
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == 0
        material = w.db.session.get(w.Material, mid)
        later = w.InOrder(order_no=number if same_number else 'LATER', warehouse='主仓',
                          status='pending', operator_id=actor, created_at=created + timedelta(seconds=1))
        w.db.session.add(later)
        w.db.session.commit()
        assert later.id == key and later.created_at != created
        conflict, error = receive()
        assert not conflict and '核对' in error and '草稿' in error
        assert w.InOrder.query.one().order_no == later.order_no and not w.StockTransaction.query.count()
        assert w.AIDraftIdempotency.query.one().draft_no == number


@pytest.mark.parametrize('known', ['original', 'deleted', 'no_number', 'different'])
def test_old_confirmation_job_without_receipt_never_authorizes_a_new_order(delivery, known):
    client, actor, _, _ = delivery
    url, _, form, job_id = _notice(delivery, '件')
    another = w.app.test_client()
    with client.session_transaction() as original, another.session_transaction() as again:
        again['_user_id'] = original['_user_id']
        again['_fresh'] = True
        again['_ai_document_confirmations'] = original['_ai_document_confirmations']
    first = client.post(url, data=form)
    assert first.status_code == 302 and first.location.startswith('/in_order/')
    _check(delivery, 10)
    with w.app.app_context():
        assert w.db.engine.url.database == ':memory:'
        job = w.db.session.get(w.AIDocumentJob, job_id)
        receipt = w.AIDraftIdempotency.query.one()
        assert receipt.document_job_id == job.id and receipt.user_id == actor
        assert job.generated_document_no == receipt.draft_no and job.status == 'draft_created'
        expected = receipt.draft_no
        if known == 'no_number':
            job.generated_document_no = ''
        if known == 'different':
            job.generated_document_no = 'IN-QA-UNCONFIRMED'
        # Simulate an older job whose separate receipt is unavailable.
        w.db.session.delete(receipt)
        w.db.session.commit()
    if known == 'deleted':
        removed = document_post(client, urlsplit(first.location).path + '/delete')
        assert removed.status_code == 200 and removed.json['status'] == 'success'
    form['quantity_0'] = '9'
    response = another.post(url, data=form)
    with w.app.app_context():
        assert w.StockTransaction.query.one().quantity == 12
        assert [x.order_no for x in w.InOrder.query.all()] == ([] if known == 'deleted' else [expected])
        assert w.InOrderItem.query.count() == (0 if known == 'deleted' else 1)
        assert w.AIDraftIdempotency.query.count() == 0
        assert w.db.session.get(w.AIDocumentJob, job_id).status == 'draft_created'
    assert response.status_code == 302
    if known == 'original':
        assert response.location == first.location
    else:
        assert '/in_order/' not in response.location
        with another.session_transaction() as state:
            assert any('核对' in msg and '草稿' in msg for _, msg in state.get('_flashes', []))


@pytest.mark.parametrize('entry', ['view', 'confirm', 'retry'])
def test_completed_receipt_survives_lost_job_update(delivery, entry):
    client, uid, _, _ = delivery
    url, _, form, job_id = _notice(delivery, '件')
    saved = client.post(url, data=form)
    assert saved.status_code == 302 and saved.location.startswith('/in_order/')
    _check(delivery, 10)
    with w.app.app_context():
        job = w.db.session.get(w.AIDocumentJob, job_id)
        receipt = w.AIDraftIdempotency.query.one()
        assert job.user_id == uid == receipt.user_id
        assert job.id == receipt.document_job_id and job.generated_document_id == receipt.draft_id
        assert not w._ai_llm_configured()
        # 草稿和回执已一起提交。模拟稍后的识别任务更新未成功。
        job.generated_document_type = job.generated_document_no = job.generated_document_id = None
        job.status = 'pending_confirmation'
        job.completed_at = None
        w.db.session.commit()
    if entry == 'view':
        assert _job_result(client, job_id) == [saved.location]
    else:
        replay = client.post(f'/ai/document_jobs/{job_id}/{entry}')
        assert replay.status_code == 302 and replay.location == saved.location
    _check(delivery, 10)
    with w.app.app_context():
        assert w.AIDocumentJob.query.one().status == 'pending_confirmation'
        assert w.AIDraftIdempotency.query.one().status == 'completed'


@pytest.mark.parametrize('source', ['legacy_job', 'legacy_receipt'])
@pytest.mark.parametrize('has_completion', [True, False])
def test_document_created_after_the_original_completion_is_never_the_original(arrival, source, has_completion):
    actor, *_ = arrival
    with w.app.test_request_context('/'):
        doc = w.InOrder(order_no='OTHER', status='pending', warehouse='主仓', operator_id=actor)
        w.db.session.add(doc)
        w.db.session.flush()
        done = doc.created_at - timedelta(days=1)
        if source == 'legacy_job':
            job = w.AIDocumentJob(
                user_id=actor, source='text', document_type='in_order', status='draft_created',
                generated_document_type='in_order', generated_document_id=doc.id,
                generated_document_no=doc.order_no, created_at=done, updated_at=done, completed_at=done if has_completion else None,
            )
            w.db.session.add(job)
            w.db.session.commit()
            from ai.documents.draft_references import _ai_document_job_url
            assert not _ai_document_job_url(job)
        else:
            w.db.session.add(w.AIDraftIdempotency(
                user_id=actor, capability='in_order_draft', idempotency_key='syn-old',
                status='completed', draft_type='in_order', draft_id=doc.id, draft_no=doc.order_no,
                business_key=json.dumps({'external_message_id': 'SYN-PREV'}),
                response_snapshot=json.dumps({'order_no': doc.order_no, 'url': '/in_order/1'}),
                created_at=done, updated_at=done, completed_at=done if has_completion else None,
            ))
            w.db.session.commit()
            assert w._ai_find_completed_draft_by_external_message_id(actor, 'SYN-PREV') is None
        assert w.InOrder.query.count() == 1 and not w.StockTransaction.query.count()


def test_same_delivery_text_checks_older_jobs_without_crossing_accounts(arrival):
    actor, _, other, _ = arrival
    text = '到货复核合成物料八件'
    with w.app.test_request_context('/'):
        job = w.AIDocumentJob(user_id=actor, source='text', document_type='in_order', source_text_summary=text)
        doc = w.InOrder(order_no='IN-ORIGINAL', warehouse='主仓', status='pending', operator_id=actor)
        w.db.session.add_all([job, doc])
        w.db.session.commit()
        w._ai_mark_document_job_draft_created(job.id, 'in_order', {'order_no': doc.order_no})
        for index in range(51):
            w.db.session.add(w.AIDocumentJob(user_id=actor, source='text', status='draft_created',
                                           document_type='in_order', source_text_summary=f'合成批次{index}'))
        w.db.session.commit()
        assert w.AIDocumentJob.query.count() == 52
        assert w._ai_find_same_content_draft(other, 'in_order', text) is None
        match = w._ai_find_same_content_draft(actor, 'in_order', text)
        assert match and match['document_job_id'] == job.id and match['order_no'] == doc.order_no
        assert 'from_result=' in match['url']
        assert w._ai_find_same_content_draft(actor, 'in_order', text, exclude_document_job_id=job.id) is None
        assert w.InOrder.query.count() == 1 and not w.StockTransaction.query.count()


@pytest.mark.parametrize('has_owner_receipt', [False, True])
def test_job_with_conflicting_receipts_does_not_offer_another_confirmation(arrival, has_owner_receipt):
    from ai.documents.draft_references import _ai_document_job_url

    reviewer, _, owner, _ = arrival
    with w.app.test_request_context('/'):
        job = w.AIDocumentJob(user_id=owner, source='text', document_type='in_order',
                              status='pending_confirmation', confirmation_token='syn-still-pending')
        w.db.session.add(job)
        w.db.session.flush()
        actors = [reviewer, owner] if has_owner_receipt else [reviewer]
        for uid in actors:
            order = w.InOrder(order_no=f'IN-QA-{uid}', status='pending', warehouse='主仓', operator_id=uid)
            w.db.session.add(order)
            w.db.session.flush()
            w.db.session.add(w.AIDraftIdempotency(
                user_id=uid, document_job_id=job.id, capability='in_order_draft',
                idempotency_key=f'syn-result-{uid}', status='completed',
                draft_type='in_order', draft_id=order.id, draft_no=order.order_no,
                response_snapshot=json.dumps({'order_no': order.order_no}),
            ))
        w.db.session.commit()
        # 一个任务若已有其他账号的回执，不外泄目标，也不再授权重办。
        assert not _ai_document_job_url(job)
        key = job.id
        login = w.db.session.get(w.User, owner).get_id()
    client = w.app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = login
        session['_fresh'] = True
    assert _job_result(client, key) == []
    answer = client.post(f'/ai/document_jobs/{key}/confirm')
    assert answer.status_code == 302 and urlsplit(answer.location).path == f'/ai/document_jobs/{key}'
    with client.session_transaction() as state:
        assert any('来源单' in text for _, text in state.get('_flashes', []))
        assert not state.get('_ai_document_confirmations')
    with w.app.app_context():
        assert w.AIDocumentJob.query.one().status == 'pending_confirmation'
        assert w.InOrder.query.count() == len(actors)
        assert w.StockTransaction.query.count() == 0
