"""委外整单在原表单和两套网址下共用单次办理事务。"""
import json

import pytest
from sqlalchemy import event

import app as w
from tests.test_arch_inventory_concurrency import _compete, pair
from tests.test_document_edit_conflicts import revision
from tests.test_flow_chain_20261214 import _balances, _masters
from tests.test_native_request_concurrent import file_case
from tests.test_project_equipment_http import engineering_case, receipt_case, _post


def _parent(warehouse, mid):
    with w.app.app_context():
        supplier = w.Supplier(code='SC', name='合成外协')
        w.db.session.add(supplier)
        w.db.session.flush()
        order = w.SubcontractOrder(order_no='SC-F', warehouse=warehouse, status='pending', supplier_id=supplier.id)
        w.db.session.add(order)
        w.db.session.flush()
        w.db.session.add(w.SubcontractItem(subcontract_order_id=order.id, material_id=mid, quantity=10))
        w.db.session.commit()
        return order.id


@pytest.fixture
def workshop(engineering_case):
    client, keys = engineering_case
    vendor, other = _masters(keys)
    wh, mid = keys[2:]
    for store, count in ((wh, 10), (other, 2)):
        _post(client, '/in_order/add', dict(save_and_complete=True, business_type='采购入库',
              supplier_id=vendor, warehouse_id=store,
              items=[dict(code='RETRY', quantity=count, price=1)]), f'supply-{store}')
    parent = _parent('重试仓', mid)
    form = dict(subcontract_order_id=parent, material_id=mid, material_code='RETRY', quantity=3,
                warehouse='重试仓', save_and_complete='1', scrap_quantity='1', price='2')
    return client, form, wh, other, mid


def test_post_subcontract_issue_in_transaction(workshop, monkeypatch):
    client, form, a, b, mid = workshop
    url = '/subcontract/issue/add'
    headers = {'X-Idempotency-Key': 'send'}
    called, commits = [], []

    def blocked(*args, **kwargs):
        called.append(True)
        raise AssertionError('委外发料不得回调视图')

    def committed(session):
        commits.append(True)

    with monkeypatch.context() as patch:
        patch.setitem(w.app.view_functions, 'complete_subcontract_issue', blocked)
        target = w.db.session.session_factory
        event.listen(target, 'after_commit', committed)
        try:
            response = client.post(url, data=form, headers=headers)
        finally:
            event.remove(target, 'after_commit', committed)
        assert not called
        assert response.status_code == 200 and response.json['completed'], response.json
        assert len(commits) == 1
        assert client.post(url, data=form, headers=headers).json == response.json
        assert client.post(url, data=dict(form, quantity=2), headers=headers).status_code == 409
    oid = response.json['id']
    assert _balances(mid) == {a: 7, b: 2}
    with w.app.app_context():
        assert w.SubcontractIssue.query.one().status == 'completed'
        assert w.SubcontractOrder.query.one().status == 'processing'
        assert w.OperationAudit.query.filter_by(operation='complete_subcontract_issue').count() == 1
        txn = w.StockTransaction.query.filter_by(reference_type='subcontract_issue').one()
        assert (txn.warehouse_id, txn.reference_id, txn.quantity) == (a, oid, -3)
        receipt = w.MobileApiRequest.query.filter_by(request_key='send').one()
        assert json.loads(receipt.response_json)['response'] == response.json
    assert client.post(f'/subcontract_issue/{oid}/complete', json={}).status_code == 400
    _post(client, f'/subcontract_issue/{oid}/revert', {}, 'reverse')
    assert _balances(mid) == {a: 10, b: 2}


@pytest.mark.parametrize('fault', ['audit', 'commit', 'role', 'missing', 'shortage'])
def test_failed_issue_preserves_parent_and_both_stores(workshop, fault):
    client, form, a, b, mid = workshop
    attempted = []
    with w.app.app_context():
        if fault == 'role':
            w.User.query.one().role = 'purchase'
        if fault == 'missing':
            w.Warehouse.query.update({'is_default': False})
            w.SubcontractOrder.query.one().warehouse = ''
            form['warehouse'] = ''
        if fault == 'shortage':
            form['warehouse'] = '乙仓'
        w.db.session.commit()

    def fail(*args, **kwargs):
        attempted.append(True)
        raise RuntimeError('synthetic failure')

    target = w.OperationAudit if fault == 'audit' else w.db.session.session_factory
    hook = 'before_insert' if fault == 'audit' else 'before_commit'
    if fault in ('audit', 'commit'):
        event.listen(target, hook, fail)
    try:
        response = client.post('/subcontract_issue/add', data=form,
                               headers={'X-Idempotency-Key': 'reject', 'X-Requested-With': 'XMLHttpRequest'})
    finally:
        if fault in ('audit', 'commit'):
            event.remove(target, hook, fail)
    assert response.json['status'] == 'error'
    if fault == 'role':
        assert response.status_code == 403
    if fault == 'shortage':
        assert response.status_code == 200 and '库存不足' in response.json['msg']
    if fault in ('audit', 'commit'):
        assert attempted
    assert _balances(mid) == {a: 10, b: 2}
    with w.app.app_context():
        assert w.SubcontractOrder.query.one().status == 'pending'
        assert w.SubcontractIssue.query.count() == w.SubcontractIssueItem.query.count() == 0
        assert w.StockTransaction.query.filter_by(reference_type='subcontract_issue').count() == 0
        assert w.MobileApiRequest.query.filter_by(request_key='reject').count() == 0
        assert w.OperationAudit.query.filter_by(operation='complete_subcontract_issue').count() == 0


def test_issue_stale_version(workshop):
    client, form, a, b, mid = workshop
    oid = client.post('/subcontract_issue/add', data=dict(form, save_and_complete='0')).json['id']
    url = f'/subcontract_issue/{oid}'
    token = revision(client, url)
    assert token
    with w.app.app_context():
        w.SubcontractIssueItem.query.one().quantity = 4
        w.db.session.commit()
    response = client.post(url + '/complete', json={}, headers={'X-WMS-Document-Revision': token})
    assert response.status_code == 409
    assert _balances(mid) == {a: 10, b: 2}


def test_concurrent_issue_keeps_parent_and_one_receipt(pair):
    users, warehouses, codes, mid, material = pair

    def actor(index):
        client = w.app.test_client()
        with client.session_transaction() as session:
            session['_user_id'] = str(users[index])
            session['_fresh'] = True
        return client

    parent = _parent(codes[0], mid)
    _post(actor(0), '/adjustment/add', dict(warehouse_id=warehouses[0], adjustment_type='surplus',
          save_and_complete=True, items=[dict(code=material, quantity=5, reason='合成结存')]), 'stock')

    def send(index):
        form = dict(subcontract_order_id=parent, warehouse_id=warehouses[0], material_id=mid,
                    material_code=material, quantity=4, save_and_complete='1')
        return actor(index).post('/subcontract/issue/add', data=form, headers={'X-Idempotency-Key': 'race'})

    outcomes = _compete(send)
    assert sorted(data['status'] for _, data in outcomes) == ['error', 'success'], outcomes
    assert _balances(mid) == {warehouses[0]: 1}
    with w.app.app_context():
        assert w.SubcontractIssue.query.one().status == 'completed'
        assert w.MobileApiRequest.query.filter_by(request_key='race').count() == 1
        assert w.StockTransaction.query.filter_by(reference_type='subcontract_issue').count() == 1


def test_post_subcontract_receive_in_transaction(workshop, monkeypatch):
    client, form, a, b, mid = workshop
    url = '/subcontract/receive/add'
    headers = {'X-Idempotency-Key': 'arrived'}
    commits, called = [], []

    def blocked(*args, **kwargs):
        called.append(True)
        raise AssertionError('委外收货不得回调视图')

    def committed(session):
        commits.append(True)

    with monkeypatch.context() as patch:
        patch.setitem(w.app.view_functions, 'complete_subcontract_receive', blocked)
        target = w.db.session.session_factory
        event.listen(target, 'after_commit', committed)
        try:
            response = client.post(url, data=form, headers=headers)
        finally:
            event.remove(target, 'after_commit', committed)
        assert not called
        assert response.status_code == 200 and response.json['completed'], response.json
        assert len(commits) == 1
        assert client.post(url, data=form, headers=headers).json == response.json
        assert client.post(url, data=dict(form, quantity=2), headers=headers).status_code == 409
    oid = response.json['id']
    assert _balances(mid) == {a: 13, b: 2}
    with w.app.app_context():
        document = w.SubcontractReceive.query.one()
        assert (document.status, document.total_quantity, document.total_scrap) == ('completed', 3, 1)
        assert document.items[0].price == 2
        assert w.SubcontractOrder.query.one().status == 'processing'
        assert w.OperationAudit.query.filter_by(operation='complete_subcontract_receive').count() == 1
        movement = w.StockTransaction.query.filter_by(reference_type='subcontract_receive').one()
        assert (movement.warehouse_id, movement.reference_id, movement.quantity) == (a, oid, 3)
        receipt = w.MobileApiRequest.query.filter_by(request_key='arrived').one()
        assert json.loads(receipt.response_json)['response'] == response.json
    assert client.post(f'/subcontract_receive/{oid}/complete', json={}).status_code == 400
    _post(client, f'/subcontract_receive/{oid}/revert', {}, 'undo-receive')
    assert _balances(mid) == {a: 10, b: 2}


def test_concurrent_receipts_cannot_reopen_completed_order(pair):
    users, warehouses, codes, mid, material = pair
    parent = _parent(codes[0], mid)

    def submit(index):
        client = w.app.test_client()
        with client.session_transaction() as session:
            session['_user_id'] = str(users[index])
            session['_fresh'] = True
        form = dict(subcontract_order_id=parent, warehouse_id=warehouses[0], material_id=mid,
                    material_code=material, quantity=10, price=2, save_and_complete='1')
        return client.post('/subcontract_receive/add', data=form, headers={'X-Idempotency-Key': 'race'})

    outcomes = _compete(submit)
    assert sorted(status for status, _ in outcomes) == [200, 400], outcomes
    assert _balances(mid) == {warehouses[0]: 10}
    with w.app.app_context():
        assert w.SubcontractOrder.query.one().status == 'completed'
        assert w.SubcontractReceive.query.one().status == 'completed'
        assert w.MobileApiRequest.query.filter_by(request_key='race').count() == 1
        assert w.StockTransaction.query.filter_by(reference_type='subcontract_receive').count() == 1


@pytest.mark.parametrize('fault', ['audit', 'commit', 'role', 'missing', 'negative_fee'])
def test_failed_receive_preserves_parent_and_both_stores(workshop, fault):
    client, form, a, b, mid = workshop
    attempted = []
    with w.app.app_context():
        if fault == 'role':
            w.User.query.one().role = 'purchase'
        if fault == 'missing':
            w.Warehouse.query.update({'is_default': False})
            w.SubcontractOrder.query.one().warehouse = ''
            form['warehouse'] = ''
        if fault == 'negative_fee':
            form['price'] = '-2'
        w.db.session.commit()

    def fail(*args, **kwargs):
        attempted.append(True)
        raise RuntimeError('synthetic failure')

    target = w.OperationAudit if fault == 'audit' else w.db.session.session_factory
    hook = 'before_insert' if fault == 'audit' else 'before_commit'
    if fault in ('audit', 'commit'):
        event.listen(target, hook, fail)
    try:
        response = client.post('/subcontract_receive/add', data=form,
                               headers={'X-Idempotency-Key': 'reject', 'X-Requested-With': 'XMLHttpRequest'})
    finally:
        if fault in ('audit', 'commit'):
            event.remove(target, hook, fail)
    assert response.json['status'] == 'error'
    if fault == 'role':
        assert response.status_code == 403
    if fault == 'negative_fee':
        assert '负' in response.json['msg']
    if fault in ('audit', 'commit'):
        assert attempted
    assert _balances(mid) == {a: 10, b: 2}
    with w.app.app_context():
        assert w.SubcontractOrder.query.one().status == 'pending'
        assert w.SubcontractReceive.query.count() == w.SubcontractReceiveItem.query.count() == 0
        assert w.StockTransaction.query.filter_by(reference_type='subcontract_receive').count() == 0
        assert w.MobileApiRequest.query.filter_by(request_key='reject').count() == 0
        assert w.OperationAudit.query.filter_by(operation='complete_subcontract_receive').count() == 0


def test_receive_stale_version(workshop):
    client, form, a, b, mid = workshop
    oid = client.post('/subcontract_receive/add', data=dict(form, save_and_complete='0')).json['id']
    url = f'/subcontract_receive/{oid}'
    token = revision(client, url)
    assert token
    with w.app.app_context():
        w.SubcontractReceiveItem.query.one().quantity = 4
        w.db.session.commit()
    response = client.post(url + '/complete', json={}, headers={'X-WMS-Document-Revision': token})
    assert response.status_code == 409
    assert _balances(mid) == {a: 10, b: 2}
