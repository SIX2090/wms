"""双仓人工调拨由业务服务在一次事务内写配对流水。"""
import json
import pytest
from sqlalchemy import event

import app as w
from tests.test_arch_inventory_concurrency import _compete, pair
from tests.test_native_request_concurrent import file_case
from tests.test_document_edit_conflicts import revision
from tests.test_flow_chain_20261214 import _masters, _balances
from tests.test_project_equipment_http import engineering_case, receipt_case, _post

URL = '/transfer/save_table'


def _transfer(qty=3, code='RETRY', source='重试仓', target='乙仓'):
    return dict(save_and_complete=True, header=dict(from_warehouse=source, to_warehouse=target),
                items=[dict(code=code, quantity=qty)])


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


def test_post_transfer_in_transaction(stores, monkeypatch):
    client, a, b, mid = stores
    called, commits = [], []

    def blocked(*args, **kwargs):
        called.append(True)
        raise AssertionError('调拨不得回调完成视图')

    def committed(session):
        commits.append(True)

    headers = {'X-Idempotency-Key': 'transfer'}
    with monkeypatch.context() as patch:
        patch.setitem(w.app.view_functions, 'complete_transfer', blocked)
        target = w.db.session.session_factory
        event.listen(target, 'after_commit', committed)
        try:
            result = client.post(URL, json=_transfer(), headers=headers)
        finally:
            event.remove(target, 'after_commit', committed)
        assert not called
        assert result.status_code == 200 and result.json['completed']
        assert len(commits) == 1
        assert _post(client, URL, _transfer(), 'transfer') == result.json
        assert client.post(URL, json=_transfer(2), headers=headers).status_code == 409
    oid = result.json['id']
    assert _balances(mid) == {a: 7, b: 5}
    with w.app.app_context():
        assert w.Material.query.one().stock == 12
        assert w.TransferOrder.query.one().status == 'completed'
        assert w.OperationAudit.query.filter_by(operation='complete_transfer').count() == 1
        txns = w.StockTransaction.query.filter_by(reference_type='transfer').all()
        assert sorted((t.warehouse_id, t.reference_id, t.quantity) for t in txns) == [(a, oid, -3), (b, oid, 3)]
        row = w.MobileApiRequest.query.filter_by(request_key='transfer').one()
        assert json.loads(row.response_json)['response'] == result.json
    assert client.post(f'/transfer/{oid}/complete', json={}).status_code == 400
    _post(client, f'/transfer/{oid}/revert', {}, 'reverse')
    assert _balances(mid) == {a: 10, b: 2}


@pytest.mark.parametrize('fault', ['audit', 'commit', 'shortage', 'missing', 'alias', 'role'])
def test_transfer_failure_does_not_commit_partial_pair(stores, fault):
    client, a, b, mid = stores
    request = _transfer(11 if fault == 'shortage' else 3)
    if fault == 'missing':
        request['header']['to_warehouse'] = ''
    if fault == 'alias':
        request['header']['to_warehouse'] = 'RETRY'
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
        response = client.post(URL, json=request, headers={'X-Idempotency-Key': 'failed-transfer'})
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
        assert w.TransferOrder.query.count() == w.TransferOrderItem.query.count() == 0
        assert w.StockTransaction.query.filter_by(reference_type='transfer').count() == 0
        assert w.MobileApiRequest.query.filter_by(request_key='failed-transfer').count() == 0
        assert w.OperationAudit.query.filter_by(operation='complete_transfer').count() == 0


def test_stale_saved_transfer(stores):
    client, a, b, mid = stores
    oid = _post(client, URL, dict(_transfer(), save_and_complete=False), 'draft')['id']
    token = revision(client, f'/transfer/{oid}')
    headers = {'X-WMS-Document-Revision': token}
    changed = dict(_transfer(2), order_id=oid, save_and_complete=False)
    assert client.post(URL, json=changed, headers=headers).status_code == 200
    stale = dict(_transfer(), order_id=oid)
    assert client.post(URL, json=stale, headers=headers).status_code == 409
    assert _balances(mid) == {a: 10, b: 2}


def test_competing_transfers(pair):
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
        return actor(index).post(URL, json=_transfer(4, material, *codes),
                                 headers={'X-Idempotency-Key': 'race'})

    outcomes = _compete(send)
    assert sorted(status for status, _ in outcomes) == [200, 400], outcomes
    assert _balances(mid) == {warehouses[0]: 1, warehouses[1]: 4}
    with w.app.app_context():
        assert w.TransferOrder.query.one().status == 'completed'
        assert w.StockTransaction.query.filter_by(reference_type='transfer').count() == 2
