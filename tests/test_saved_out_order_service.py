"""普通出库整单必须保留完成权限，并与来源、三账和回执一起提交。"""
import json
import pytest
from sqlalchemy import event

import app as w
from tests.test_arch_inventory_concurrency import _compete, pair
from tests.test_native_request_concurrent import file_case
from tests.test_document_edit_conflicts import revision
from tests.test_flow_chain_20261214 import _masters, _balances
from tests.test_project_equipment_http import engineering_case, receipt_case, _post

URL = '/out_order/add'


def _out_order(qty=3, code='RETRY', source='重试仓'):
    return dict(save_and_complete=True, warehouse=source, business_type='领料单',
                items=[dict(code=code, quantity=qty, price=2)])


@pytest.fixture
def stores(engineering_case):
    client, keys = engineering_case
    vendor, other = _masters(keys)
    wh, mid = keys[2:]
    for store, count in ((wh, 10), (other, 2)):
        _post(client, '/in_order/add', dict(save_and_complete=True, business_type='采购入库',
              supplier_id=vendor, warehouse_id=store,
              items=[dict(code='RETRY', quantity=count, price=1)]), f'supply-{store}')
    assert _balances(mid) == {wh: 10, other: 2}
    return client, wh, other, mid


def test_post_out_order_in_transaction(stores, monkeypatch):
    client, a, b, mid = stores
    called, commits = [], []

    def blocked(*args, **kwargs):
        called.append(True)
        raise AssertionError('出库不得回调完成视图')

    def committed(session):
        commits.append(True)

    headers = {'X-Idempotency-Key': 'out-order'}
    with monkeypatch.context() as patch:
        patch.setitem(w.app.view_functions, 'complete_out_order', blocked)
        target = w.db.session.session_factory
        event.listen(target, 'after_commit', committed)
        try:
            result = client.post(URL, json=_out_order(), headers=headers)
        finally:
            event.remove(target, 'after_commit', committed)
        assert not called
        assert result.status_code == 200 and result.json['completed']
        assert len(commits) == 1
        assert _post(client, URL, _out_order(), 'out-order') == result.json
        assert client.post(URL, json=_out_order(2), headers=headers).status_code == 409
    oid = result.json['id']
    assert _balances(mid) == {a: 7, b: 2}
    recovered = client.get('/out_order/save-result', headers=headers)
    assert recovered.status_code == 200
    assert recovered.json['data'] == dict(id=oid, order_no=result.json['order_no'], order_status='completed')
    with w.app.app_context():
        assert w.Material.query.one().stock == 9
        assert w.OutOrder.query.one().status == 'completed'
        assert w.OperationAudit.query.filter_by(operation='complete_out_order').count() == 1
        txns = w.StockTransaction.query.filter_by(reference_type='out_order').all()
        assert sorted((t.warehouse_id, t.reference_id, t.quantity) for t in txns) == [(a, oid, -3)]
        row = w.MobileApiRequest.query.filter_by(request_key='out-order').one()
        assert json.loads(row.response_json)['response'] == result.json
    assert client.post(f'/out_order/{oid}/complete', json={}).status_code == 400
    _post(client, f'/out_order/{oid}/revert', {}, 'reverse')
    assert _balances(mid) == {a: 10, b: 2}


@pytest.mark.parametrize('fault', ['audit', 'commit', 'shortage', 'missing', 'wrong_store', 'role'])
def test_out_order_failure_does_not_commit_partial_issue(stores, fault):
    client, a, b, mid = stores
    request = _out_order(11 if fault == 'shortage' else 3)
    if fault == 'missing':
        request['warehouse'] = ''
        with w.app.app_context():
            w.Warehouse.query.update({'is_default': False})
            w.db.session.commit()
    if fault == 'wrong_store':
        request['warehouse'] = '乙仓'
    if fault == 'role':
        with w.app.app_context():
            w.User.query.one().role = 'production'
            w.db.session.commit()
    hit = []

    def fail(*args, **kwargs):
        hit.append(True)
        raise RuntimeError('synthetic failure')

    target = w.OperationAudit if fault == 'audit' else w.db.session.session_factory
    hook = 'before_insert' if fault == 'audit' else 'before_commit'
    if fault in ('audit', 'commit'):
        event.listen(target, hook, fail)
    try:
        response = client.post(URL, json=request, headers={'X-Idempotency-Key': 'failed-out-order'})
    finally:
        if fault in ('audit', 'commit'):
            event.remove(target, hook, fail)
    assert response.status_code >= 400 and response.json['status'] == 'error'
    if fault == 'role':
        assert response.status_code == 403
    if fault in ('audit', 'commit'):
        assert hit
    assert _balances(mid) == {a: 10, b: 2}
    with w.app.app_context():
        assert w.OutOrder.query.count() == w.OutOrderItem.query.count() == 0
        assert w.StockTransaction.query.filter_by(reference_type='out_order').count() == 0
        assert w.MobileApiRequest.query.filter_by(request_key='failed-out-order').count() == 0
        assert w.OperationAudit.query.filter_by(operation='complete_out_order').count() == 0


def test_stale_saved_out_order(stores):
    client, a, b, mid = stores
    oid = _post(client, URL, dict(_out_order(), save_and_complete=False), 'draft')['id']
    token = revision(client, f'/out_order/add?order_id={oid}')
    headers = {'X-WMS-Document-Revision': token}
    changed = dict(_out_order(2), order_id=oid, save_and_complete=False)
    assert client.post(URL, json=changed, headers=headers).status_code == 200
    stale = dict(_out_order(), order_id=oid)
    assert client.post(URL, json=stale, headers=headers).status_code == 409
    assert _balances(mid) == {a: 10, b: 2}


def test_competing_out_orders(pair):
    users, warehouses, codes, mid, material = pair

    def actor(index):
        client = w.app.test_client()
        with client.session_transaction() as session:
            session['_user_id'] = str(users[index])
            session['_fresh'] = True
        return client

    _post(actor(0), '/adjustment/add', dict(warehouse_id=warehouses[0], adjustment_type='surplus',
          save_and_complete=True, items=[dict(code=material, quantity=5, reason='合成结存')]), 'stock')

    def send(index):
        return actor(index).post(URL, json=dict(_out_order(4, material), warehouse_id=warehouses[0], warehouse='', business_type='其他出库'),
                                 headers={'X-Idempotency-Key': 'race'})

    outcomes = _compete(send)
    assert sorted(status for status, _ in outcomes) == [200, 400], outcomes
    assert _balances(mid) == {warehouses[0]: 1}
    with w.app.app_context():
        assert w.OutOrder.query.one().status == 'completed'
        assert w.StockTransaction.query.filter_by(reference_type='out_order').count() == 1


def test_production_can_create_issue_draft_but_not_complete(stores):
    client, a, b, mid = stores
    with w.app.app_context():
        w.User.query.one().role = 'production'
        w.db.session.commit()
    oid = _post(client, URL, dict(_out_order(), save_and_complete=False), 'production-draft')['id']
    assert client.post(f'/out_order/{oid}/complete', json={}).status_code == 403
    assert _balances(mid) == {a: 10, b: 2}
    with w.app.app_context():
        assert w.OutOrder.query.one().status == 'pending'
        assert not w.StockTransaction.query.filter_by(reference_type='out_order').count()


@pytest.mark.parametrize('direct', [True, False])
def test_out_order_log_failure_after_commit(stores, monkeypatch, direct):
    client, a, b, mid = stores
    key = 'post-commit-log'
    payload = _out_order()
    payload['save_and_complete'] = direct
    messages = []
    original = w.app.logger.info

    def injected(msg, *args, **kwargs):
        if '完成：' in str(msg):
            messages.append(msg)
            raise OSError('synthetic log write failure')
        return original(msg, *args, **kwargs)

    headers = {'X-Idempotency-Key': key}
    if not direct:
        saved = _post(client, URL, payload, key)
    with monkeypatch.context() as patch:
        patch.setattr(w.app.logger, 'info', injected)
        result = (client.post(URL, json=payload, headers=headers) if direct else
                  client.post(f"/out_order/{saved['id']}/complete", json={}))
    assert len(messages) == 1
    assert _balances(mid) == {a: 7, b: 2}
    with w.app.app_context():
        assert w.OutOrder.query.one().status == 'completed'
        assert w.StockTransaction.query.filter_by(reference_type='out_order').one().quantity == -3
        assert w.OperationAudit.query.filter_by(operation='complete_out_order').count() == 1
    if direct:
        replay = _post(client, URL, payload, key)
        assert replay['completed'] and _balances(mid) == {a: 7, b: 2}
        assert result.json == replay
    assert result.status_code == 200 and result.json['status'] == 'success'
