"""售后整单和独立完成共用仓库校验、扣账与回执事务。"""
import json
import pytest
from sqlalchemy import event

import app as w
from tests.test_arch_inventory_concurrency import _compete, pair
from tests.test_native_request_concurrent import file_case
from tests.test_document_edit_conflicts import revision
from tests.test_flow_chain_20261214 import _masters, _balances
from tests.test_project_equipment_http import engineering_case, receipt_case, _post

URL = '/after_sale_out/add'


def _after_sale(qty=3, code='RETRY', source='重试仓'):
    return dict(save_and_complete=True, warehouse=source, customer='合成客户',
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


def test_post_after_sale_in_transaction(stores, monkeypatch):
    client, a, b, mid = stores
    called, commits = [], []

    def blocked(*args, **kwargs):
        called.append(True)
        raise AssertionError('售后不得回调完成视图')

    def committed(session):
        commits.append(True)

    headers = {'X-Idempotency-Key': 'after-sale'}
    with monkeypatch.context() as patch:
        patch.setitem(w.app.view_functions, 'complete_after_sale_out_order', blocked)
        target = w.db.session.session_factory
        event.listen(target, 'after_commit', committed)
        try:
            result = client.post(URL, json=_after_sale(), headers=headers)
        finally:
            event.remove(target, 'after_commit', committed)
        assert not called
        assert result.status_code == 200 and result.json['completed']
        assert len(commits) == 1
        assert _post(client, URL, _after_sale(), 'after-sale') == result.json
        assert client.post(URL, json=_after_sale(2), headers=headers).status_code == 409
    oid = result.json['id']
    assert _balances(mid) == {a: 7, b: 2}
    with w.app.app_context():
        assert w.Material.query.one().stock == 9
        assert w.AfterSaleOutOrder.query.one().status == 'completed'
        assert w.OperationAudit.query.filter_by(operation='complete_after_sale_out').count() == 1
        txns = w.StockTransaction.query.filter_by(reference_type='after_sale_out_order').all()
        assert sorted((t.warehouse_id, t.reference_id, t.quantity) for t in txns) == [(a, oid, -3)]
        row = w.MobileApiRequest.query.filter_by(request_key='after-sale').one()
        assert json.loads(row.response_json)['response'] == result.json
    assert client.post(f'/after_sale_out/{oid}/complete', json={}).status_code == 400
    _post(client, f'/after_sale_out/{oid}/revert', {}, 'reverse')
    assert _balances(mid) == {a: 10, b: 2}


@pytest.mark.parametrize('fault', ['audit', 'commit', 'shortage', 'missing', 'wrong_store', 'role'])
def test_after_sale_failure_does_not_commit_partial_issue(stores, fault):
    client, a, b, mid = stores
    request = _after_sale(11 if fault == 'shortage' else 3)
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
        response = client.post(URL, json=request, headers={'X-Idempotency-Key': 'failed-after-sale'})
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
        assert w.AfterSaleOutOrder.query.count() == w.AfterSaleOutOrderItem.query.count() == 0
        assert w.StockTransaction.query.filter_by(reference_type='after_sale_out_order').count() == 0
        assert w.MobileApiRequest.query.filter_by(request_key='failed-after-sale').count() == 0
        assert w.OperationAudit.query.filter_by(operation='complete_after_sale_out').count() == 0


def test_stale_saved_after_sale(stores):
    client, a, b, mid = stores
    oid = _post(client, URL, dict(_after_sale(), save_and_complete=False), 'draft')['id']
    token = revision(client, f'/after_sale_out/{oid}/edit')
    headers = {'X-WMS-Document-Revision': token}
    changed = dict(_after_sale(2), order_id=oid, save_and_complete=False)
    assert client.post(URL, json=changed, headers=headers).status_code == 200
    stale = dict(_after_sale(), order_id=oid)
    assert client.post(URL, json=stale, headers=headers).status_code == 409
    assert _balances(mid) == {a: 10, b: 2}


def test_competing_after_sales(pair):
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
        return actor(index).post(URL, json=_after_sale(4, material, codes[0]),
                                 headers={'X-Idempotency-Key': 'race'})

    outcomes = _compete(send)
    assert sorted(status for status, _ in outcomes) == [200, 400], outcomes
    assert _balances(mid) == {warehouses[0]: 1}
    with w.app.app_context():
        assert w.AfterSaleOutOrder.query.one().status == 'completed'
        assert w.StockTransaction.query.filter_by(reference_type='after_sale_out_order').count() == 1
