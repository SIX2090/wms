"""直接办理必须与手工完成共用调整规则，不得反调路由。"""
import json

import pytest
from sqlalchemy import event

import app as w
from tests.test_web_document_idempotency import receipt_case


def _adjustment(wid, qty=4, kind='surplus'):
    return dict(save_and_complete=True, adjustment_type=kind, warehouse_id=wid,
                items=[dict(code='RETRY', quantity=qty, reason='合成调整')])


def test_saved_adjustment_posts_once_without_dispatch(receipt_case, monkeypatch):
    client, source = receipt_case
    wid = source['warehouse_id']
    request = _adjustment(wid)
    headers = {'X-Idempotency-Key': 'only-adjust-once'}
    calls = []

    def blocked(*args, **kwargs):
        calls.append(True)
        raise AssertionError('整单保存不得通过视图回调办理调整')

    with monkeypatch.context() as patch:
        patch.setitem(w.app.view_functions, 'complete_adjustment', blocked)
        first = client.post('/adjustment/add', json=request, headers=headers)
        assert not calls
        assert first.status_code == 200 and first.json['completed'] is True
        replay = client.post('/adjustment/add', json=request, headers=headers)
        assert replay.status_code == 200 and replay.json == first.json
        conflict = client.post('/adjustment/add', json=_adjustment(wid, 7), headers=headers)
        assert conflict.status_code == 409
        assert not calls

    with w.app.app_context():
        order = w.AdjustmentOrder.query.one()
        assert order.id == first.json['id'] and order.status == 'completed'
        assert json.loads(w.MobileApiRequest.query.one().response_json)['response'] == first.json
        assert w.Material.query.one().stock == 4
        row = w.StockTransaction.query.one()
        assert (row.reference_id, row.quantity) == (order.id, 4)
        assert w.OperationAudit.query.filter_by(operation='complete_adjustment').count() == 1
        assert w.OperationLog.query.filter_by(operation_type='完成库存调整').count() == 1

    oid = first.json['id']
    repeated = client.post(f'/adjustment/{oid}/complete', json={})
    assert repeated.status_code == 400
    assert client.post(f'/adjustment/{oid}/revert', json={}).json['status'] == 'success'
    with w.app.app_context():
        assert w.Material.query.one().stock == 0
        assert sorted(row.quantity for row in w.StockTransaction.query) == [-4, 4]
        assert w.AdjustmentOrder.query.one().status == 'pending'


@pytest.mark.parametrize('fault', ['shortage', 'permission', 'audit', 'commit'])
def test_saved_adjustment_rolls_back_before_receipt(receipt_case, monkeypatch, fault):
    client, source = receipt_case
    wid = source['warehouse_id']
    request = _adjustment(wid, kind='loss' if fault == 'shortage' else 'surplus')
    headers = {'X-Idempotency-Key': 'adjustment-retry-on-error'}
    hit = []

    def reject(*args, **kwargs):
        hit.append(True)
        raise RuntimeError('synthetic write refused')

    if fault == 'permission':
        with w.app.app_context():
            w.User.query.one().role = 'viewer'
            w.db.session.commit()
    target = w.OperationAudit if fault == 'audit' else w.db.session.session_factory
    hook = 'before_insert' if fault == 'audit' else 'before_commit'
    if fault in ('audit', 'commit'):
        event.listen(target, hook, reject)
    try:
        response = client.post('/adjustment/add', json=request, headers=headers)
    finally:
        if fault in ('audit', 'commit'):
            event.remove(target, hook, reject)
    assert response.status_code >= 400 and response.json['status'] == 'error'
    if fault == 'permission':
        assert response.status_code == 403
    if fault in ('audit', 'commit'):
        assert hit
    with w.app.app_context():
        assert w.AdjustmentOrder.query.count() == w.AdjustmentOrderItem.query.count() == 0
        assert w.MobileApiRequest.query.count() == w.StockTransaction.query.count() == 0
        assert w.OperationAudit.query.filter_by(operation='complete_adjustment').count() == 0
        assert w.Material.query.one().stock == 0


def test_prepare_saved_stock(receipt_case):
    client, source = receipt_case
    request = _adjustment(source['warehouse_id'])
    denied = client.post('/adjustment/add', json=request)
    assert denied.status_code == 409
    with w.app.app_context():
        w.Warehouse.query.one().is_default = False
        w.db.session.commit()
    request.pop('warehouse_id')
    response = client.post('/adjustment/add', json=request, headers={'X-Idempotency-Key': 'no-warehouse'})
    assert response.status_code == 400 and '仓库' in response.json['msg']
    with w.app.app_context():
        assert w.AdjustmentOrder.query.count() == w.MobileApiRequest.query.count() == 0
        assert w.StockTransaction.query.count() == w.OperationAudit.query.count() == 0


def test_complete_pending_adjustment(receipt_case):
    from tests.test_document_edit_conflicts import revision
    client, source = receipt_case
    draft = dict(_adjustment(source['warehouse_id']), save_and_complete=False)
    saved = client.post('/adjustment/add', json=draft, headers={'X-Idempotency-Key': 'draft'})
    assert saved.status_code == 200
    oid = saved.json['id']
    page = f'/adjustment/add?order_id={oid}'
    old = revision(client, page)
    changed = dict(draft, order_id=oid, remark='最新修改')
    assert client.post('/adjustment/add', json=changed, headers={'X-WMS-Document-Revision': old}).status_code == 200
    post = dict(changed, save_and_complete=True)
    assert client.post('/adjustment/add', json=post, headers={'X-WMS-Document-Revision': old}).status_code == 409
    with w.app.app_context():
        assert w.StockTransaction.query.count() == 0
        assert w.AdjustmentOrder.query.one().status == 'pending'
    current = revision(client, page)
    done = client.post('/adjustment/add', json=post, headers={'X-WMS-Document-Revision': current})
    assert done.status_code == 200 and done.json['completed'] is True
    with w.app.app_context():
        assert w.StockTransaction.query.one().quantity == 4
        assert w.AdjustmentOrder.query.one().status == 'completed'
        assert w.MobileApiRequest.query.count() == 1


def test_concurrent_adjustment_receipts_use_one_transaction(receipt_case, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import create_engine

    engine = create_engine('sqlite:///' + str(tmp_path / 'adjustment.db'), connect_args={'timeout': 30})
    with w.app.app_context():
        monkeypatch.setitem(w.db.engines, None, engine)
        w.db.create_all()
        actor = w.User(username='qa-adjust', role='warehouse', password_hash='unused', must_change_password=False)
        warehouse = w.Warehouse(code='A', name='调整仓', status='active')
        other = w.Warehouse(code='B', name='对照仓', status='active')
        material = w.Material(code='RETRY', name='测试', stock=0)
        w.db.session.add_all([actor, warehouse, other, material])
        w.db.session.commit()
        uid, wid = actor.id, warehouse.id
        w.db.session.remove()
    ready = Barrier(2, timeout=15)

    def send(_):
        client = w.app.test_client()
        with client.session_transaction() as session:
            session['_user_id'] = str(uid)
            session['_fresh'] = True
        ready.wait()
        response = client.post('/adjustment/add', json=_adjustment(wid), headers={'X-Idempotency-Key': 'race'})
        return response.status_code, response.json

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, replay = pool.map(send, (1, 2))
        assert first == replay and first[0] == 200 and first[1]['completed'] is True
        with w.app.app_context():
            assert w.AdjustmentOrder.query.one().status == 'completed'
            assert w.Material.query.one().stock == 4
            row = w.StockTransaction.query.one()
            assert (row.warehouse_id, row.quantity) == (wid, 4)
            assert json.loads(w.MobileApiRequest.query.one().response_json)['response'] == first[1]
            assert w.OperationAudit.query.filter_by(operation='complete_adjustment').count() == 1
            w.db.session.remove()
    finally:
        engine.dispose()
