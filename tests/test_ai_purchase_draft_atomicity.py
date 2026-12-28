"""AI-R01-FIX-RECEIPT-20261228-001 采购收货的原请求丢失办理权后不能再留下业务草稿或占用。"""
from datetime import date, datetime, timedelta

import pytest
from flask_login import login_user

from tests.test_ai_delivery_unit_review import _check, _notice, delivery
from tests.test_ai_notice_replay import arrival, w
from ai.documents import purchase_match_drafts as purchase
from ai.draft_idempotency import get_ai_draft_idempotency_service


def _purchase_case(mid, mode, available, token):
    material = w.db.session.get(w.Material, mid)
    order = w.PurchaseOrder(order_no='QA-PO', date=date.today(), status='pending',
                            supplier_id=material.supplier_id)
    line = w.PurchaseOrderItem(material_id=mid, quantity=available,
                               received_quantity=0, price=4)
    order.items.append(line)
    w.db.session.add(order)
    w.db.session.commit()
    source, line_id = order.id, line.id

    def receive():
        matched = [{'material': material, 'quantity': 2}]
        if mode == 'context':
            return purchase._ai_try_create_in_order_from_context_purchase_order(
                matched, context={'page_url': f'/purchase_order/{source}'}, confirmation_token=token)
        return purchase._ai_try_create_in_order_from_purchase_order_matches(
            matched, confirmation_token=token)
    return source, line_id, receive


@pytest.mark.parametrize('mode', ['match', 'context'])
@pytest.mark.parametrize('state', ['normal', 'processing', 'completed', 'last'])
def test_purchase_delivery_uses_only_the_winning_claim(delivery, monkeypatch, mode, state):
    _, actor, mid, _ = delivery
    with w.app.test_request_context('/'):
        assert w.db.engine.url.database == ':memory:'
        assert login_user(w.db.session.get(w.User, actor))
        source, line_id, receive = _purchase_case(mid, mode, 2 if state == 'last' else 5, 'qa-arrival')

        # 只安排先后次序。两次请求均由真实服务竞争同一行，提交条件用真实数据库判断。
        svc = get_ai_draft_idempotency_service()
        original_acquire = svc.acquire
        timeline = []

        def delayed(**kwargs):
            old = original_acquire(**kwargs)
            assert old.acquired and old.claim_stamp
            old.claim_stamp = datetime.now() - timedelta(hours=2)
            old.record.updated_at = old.claim_stamp
            w.db.session.commit()
            monkeypatch.setattr(svc, 'acquire', original_acquire)
            if state in ('completed', 'last'):
                result, error = receive()
                assert error is None and result['order_no']
                timeline.append(result)
            else:
                new = original_acquire(**kwargs)
                assert new.acquired and new.record.id == old.record.id and new.claim_stamp != old.claim_stamp
                timeline.append(new.claim_stamp)
            return old

        if state != 'normal':
            monkeypatch.setattr(svc, 'acquire', delayed)
        shown, error = receive()
        if state == 'normal':
            assert not error and shown['order_no']
            again, failure = receive()
            assert not failure and again == shown
        else:
            assert len(timeline) == 1
        w.db.session.remove()
        receipt = w.AIDraftIdempotency.query.one()
        assert receipt.user_id == actor
        expected = 0 if state == 'processing' else 1
        docs = w.InOrder.query.all()
        held = w.db.session.get(w.PurchaseOrderItem, line_id).received_quantity
        assert w.db.session.get(w.Material, mid).stock == 12
        assert w.StockTransaction.query.one().quantity == 12
        assert (len(docs), w.InOrderItem.query.count(), held) == (expected, expected, 2 * expected), (
            [doc.order_no for doc in docs], receipt.draft_no, held, shown, error)
        assert w.OperationLog.query.filter_by(operation_type='采购单下推采购入库单').count() == expected
        if state == 'processing':
            assert receipt.status == 'processing' and receipt.updated_at == timeline[0]
            assert shown is None and '接管' in error
            return
        doc, = docs
        assert not error and receipt.status == 'completed'
        assert receipt.draft_id == doc.id and receipt.draft_no == shown['order_no'] == doc.order_no
        assert doc.status == 'pending' and doc.source_purchase_order_id == source
        assert doc.items[0].source_purchase_order_item_id == line_id and doc.items[0].quantity == 2
        if state in ('completed', 'last'):
            assert shown == timeline[0]


@pytest.mark.parametrize('mode', ['match', 'context'])
def test_purchase_commit_failure_preserves_zero_reservation_and_safe_retry(delivery, mode):
    from sqlalchemy import event

    _, actor, mid, _ = delivery
    with w.app.test_request_context('/'):
        assert w.db.engine.url.database == ':memory:'
        assert login_user(w.db.session.get(w.User, actor))
        _, line_id, receive = _purchase_case(mid, mode, 5, 'qa-retry')
        attempts = []
        shown, error = None, ''

        def error_writing_receipt(conn, cursor, statement, parameters, context, many):
            sql = statement.lower()
            if sql.startswith('update ') and w.AIDraftIdempotency.__tablename__ in sql and 'response_snapshot' in sql:
                attempts.append(1)
                raise RuntimeError('QA receipt update unavailable')

        event.listen(w.db.engine, 'before_cursor_execute', error_writing_receipt)
        try:
            try:
                shown, error = receive()
            except RuntimeError as exc:
                assert str(exc) == 'QA receipt update unavailable'
                w.db.session.rollback()
        finally:
            event.remove(w.db.engine, 'before_cursor_execute', error_writing_receipt)
        w.db.session.expire_all()
        assert attempts == [1]
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == 0
        assert w.db.session.get(w.PurchaseOrderItem, line_id).received_quantity == 0
        assert w.AIDraftIdempotency.query.one().status == 'failed'
        assert w.OperationLog.query.filter_by(operation_type='采购单下推采购入库单').count() == 0
        assert not shown and '请核对采购单' in error
        result, error = receive()
        assert result and not error and result['order_no'] == w.InOrder.query.one().order_no
        assert w.AIDraftIdempotency.query.one().status == 'completed'
        assert w.db.session.get(w.PurchaseOrderItem, line_id).received_quantity == 2
        assert w.InOrderItem.query.one().quantity == 2 and w.StockTransaction.query.one().quantity == 12
        assert w.OperationLog.query.filter_by(operation_type='采购单下推采购入库单').one().target_id == w.InOrder.query.one().id


@pytest.mark.parametrize('finished', [False, True])
def test_old_writer_failure_cannot_invalidate_a_new_inbound_request(delivery, monkeypatch, finished):
    from ai.documents import receipt_issue_drafts

    _, actor, mid, _ = delivery
    with w.app.test_request_context('/'):
        assert w.db.engine.url.database == ':memory:'
        assert login_user(w.db.session.get(w.User, actor))
        svc = get_ai_draft_idempotency_service()
        acquire = svc.acquire
        material = w.db.session.get(w.Material, mid)
        winner = []

        def submit():
            return w._ai_create_in_order_draft(
                '合成到货', manual_confirmation=True, confirmation_token='qa-old-writer',
                business_type='采购入库', resolved_items=[(material, 2)],
                confirmed_supplier_id=material.supplier_id)

        def interrupted_numbering(*args, **kwargs):
            raise RuntimeError('old writer interrupted')

        def delayed(**kwargs):
            old = acquire(**kwargs)
            assert old.acquired
            old.claim_stamp = datetime.now() - timedelta(hours=2)
            old.record.updated_at = old.claim_stamp
            w.db.session.commit()
            monkeypatch.setattr(svc, 'acquire', acquire)
            if finished:
                result, error = submit()
                assert not error and result['order_no']
                winner.append(result['order_no'])
            else:
                pending = acquire(**kwargs)
                assert pending.acquired and pending.claim_stamp != old.claim_stamp
                winner.append(pending.claim_stamp)
            monkeypatch.setattr(receipt_issue_drafts, 'generate_order_no', interrupted_numbering)
            return old

        monkeypatch.setattr(svc, 'acquire', delayed)
        with pytest.raises(RuntimeError, match='old writer interrupted'):
            submit()
        w.db.session.remove()
        receipt = w.AIDraftIdempotency.query.one()
        assert receipt.status == ('completed' if finished else 'processing')
        if finished:
            assert receipt.draft_no == winner[0] == w.InOrder.query.one().order_no
            assert w.InOrderItem.query.one().quantity == 2
        else:
            assert receipt.updated_at == winner[0] and not w.InOrder.query.count()
        assert w.StockTransaction.query.one().quantity == 12


def test_actual_ai_confirmation_and_resend_hold_only_one_purchase_line(delivery):
    client, uid, mid, _ = delivery
    with w.app.app_context():
        material = w.db.session.get(w.Material, mid)
        order = w.PurchaseOrder(order_no='QA-AI-MATCH', date=date.today(), status='pending',
                                supplier_id=material.supplier_id)
        order.items.append(w.PurchaseOrderItem(material_id=mid, quantity=10, received_quantity=0, price=4))
        w.db.session.add(order)
        w.db.session.commit()
        source, line = order.id, order.items[0].id
    action, _, form, job = _notice(delivery, '件')
    _check(delivery)
    with w.app.app_context():
        assert w.db.session.get(w.PurchaseOrderItem, line).received_quantity == 0
    saved = client.post(action, data=form)
    assert saved.status_code == 302 and saved.location.startswith('/in_order/')
    replay = client.post(action, data=form)
    assert replay.status_code == 302 and replay.location == saved.location
    _check(delivery, 10)
    with w.app.app_context():
        result = w.InOrder.query.one()
        original = w.db.session.get(w.AIDocumentJob, job)
        receipt = w.AIDraftIdempotency.query.one()
        assert result.source_purchase_order_id == source and result.items[0].source_purchase_order_item_id == line
        assert w.db.session.get(w.PurchaseOrderItem, line).received_quantity == 10
        assert receipt.draft_no == original.generated_document_no == result.order_no
        assert receipt.draft_id == original.generated_document_id == result.id
        assert receipt.user_id == result.operator_id == uid
        assert receipt.capability == 'purchase_receive_draft'
        assert receipt.status == 'completed'
