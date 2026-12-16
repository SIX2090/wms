"""领料整单成功、权限与异常必须在真实单据链路验证。"""
import json

import pytest
from sqlalchemy import event

import app as w
from tests.test_arch_inventory_concurrency import _compete, pair
from tests.test_native_request_concurrent import file_case
from tests.test_document_edit_conflicts import revision
from tests.test_flow_chain_20261214 import _masters, _balances
from tests.test_project_equipment_http import engineering_case, receipt_case, _post


@pytest.fixture
def stocked(engineering_case):
    client, keys = engineering_case
    vendor, other = _masters(keys)
    wh, mid = keys[2:]
    for store, count in ((wh, 10), (other, 20)):
        _post(client, '/in_order/add', dict(save_and_complete=True, business_type='采购入库',
              supplier_id=vendor, warehouse_id=store,
              items=[dict(code='RETRY', quantity=count, price=1)]), f'supply-{store}')
    assert _balances(mid) == {wh: 10, other: 20}
    return client, wh, other, mid


def _request(wh, quantity=3):
    return dict(save_and_complete=True, header=dict(warehouse_id=wh),
                items=[dict(code='RETRY', quantity=quantity)])


def test_saved_requisition_uses_service_and_one_commit(stocked, monkeypatch):
    client, wh, other, mid = stocked
    url = '/requisition/save_table'
    headers = {'X-Idempotency-Key': 'issue-once'}
    calls, commits = [], []

    def blocked(*args, **kwargs):
        calls.append(True)
        raise AssertionError('领料整单不能调用完成视图')

    def committed(session):
        commits.append(True)

    with monkeypatch.context() as patch:
        patch.setitem(w.app.view_functions, 'complete_requisition', blocked)
        target = w.db.session.session_factory
        event.listen(target, 'after_commit', committed)
        try:
            result = client.post(url, json=_request(wh), headers=headers)
        finally:
            event.remove(target, 'after_commit', committed)
        assert not calls
        assert result.status_code == 200 and result.json['completed'] is True
        assert len(commits) == 1
        replay = client.post(url, json=_request(wh), headers=headers)
        assert replay.status_code == 200 and replay.json == result.json
        assert client.post(url, json=_request(wh, 4), headers=headers).status_code == 409
    assert _balances(mid) == {wh: 7, other: 20}
    with w.app.app_context():
        order = w.ProductionRequisition.query.one()
        assert order.status == 'completed' and order.items[0].issued_quantity == 3
        assert order.req_no == result.json['order_no']
        row = w.MobileApiRequest.query.filter_by(request_key='issue-once').one()
        assert json.loads(row.response_json)['response'] == result.json
        assert w.OperationAudit.query.filter_by(operation='complete_requisition').count() == 1
        assert w.OperationLog.query.filter_by(operation_type='工单领料完成').count() == 1
    oid = result.json['id']
    assert client.post(f'/requisition/{oid}/complete', json={}).status_code == 400
    _post(client, f'/requisition/{oid}/revert', {}, 'issue-reversal')
    assert _balances(mid) == {wh: 10, other: 20}
    with w.app.app_context():
        assert w.ProductionRequisition.query.one().status == 'pending'


@pytest.mark.parametrize('fault', ['permission', 'warehouse', 'shortage', 'audit', 'commit'])
def test_requisition_rejects_without_deducting(stocked, monkeypatch, fault):
    client, wh, other, mid = stocked
    hits = []

    def fail(*args, **kwargs):
        hits.append(True)
        raise RuntimeError('synthetic refusal')

    request = _request(wh, 11 if fault == 'shortage' else 3)
    if fault in ('permission', 'warehouse'):
        with w.app.app_context():
            if fault == 'permission':
                w.User.query.one().role = 'viewer'
            else:
                w.db.session.get(w.Warehouse, wh).is_default = False
                request['header'] = {}
            w.db.session.commit()
    target = w.OperationAudit if fault == 'audit' else w.db.session.session_factory
    hook = 'before_insert' if fault == 'audit' else 'before_commit'
    if fault in ('audit', 'commit'):
        event.listen(target, hook, fail)
    try:
        response = client.post('/requisition/save_table', json=request,
                               headers={'X-Idempotency-Key': 'issue-fail'})
    finally:
        if fault in ('audit', 'commit'):
            event.remove(target, hook, fail)
    assert response.status_code >= 400 and response.json['status'] == 'error'
    if fault == 'permission':
        assert response.status_code == 403
    if fault in ('audit', 'commit'):
        assert hits
    assert _balances(mid) == {wh: 10, other: 20}
    with w.app.app_context():
        assert w.ProductionRequisition.query.count() == w.ProductionRequisitionItem.query.count() == 0
        assert w.MobileApiRequest.query.filter_by(request_key='issue-fail').count() == 0
        assert w.OperationAudit.query.filter_by(operation='complete_requisition').count() == 0
        assert w.StockTransaction.query.filter_by(reference_type='requisition').count() == 0


def test_saved_requisition_rejects_stale_edit(stocked):
    client, wh, other, mid = stocked
    url = '/requisition/save_table'
    draft = dict(_request(wh), save_and_complete=False)
    oid = _post(client, url, draft, 'req-draft')['id']
    header = {'X-WMS-Document-Revision': revision(client, f'/requisition/{oid}')}
    changed = dict(_request(wh, 4), order_id=oid, save_and_complete=False)
    assert client.post(url, json=changed, headers=header).status_code == 200
    stale = dict(_request(wh), order_id=oid)
    assert client.post(url, json=stale, headers=header).status_code == 409
    assert _balances(mid) == {wh: 10, other: 20}
    with w.app.app_context():
        order = w.ProductionRequisition.query.one()
        assert order.status == 'pending' and order.items[0].quantity == 4


def test_concurrent_issue(pair):
    users, warehouses, _, mid, code = pair
    with w.app.app_context():
        material = w.db.session.get(w.Material, mid)
        material.unit = w.Unit(code='PCS-QA', name='件')
        w.db.session.commit()

    def actor(uid):
        client = w.app.test_client()
        with client.session_transaction() as session:
            session['_user_id'] = str(uid)
            session['_fresh'] = True
        return client

    _post(actor(users[0]), '/adjustment/add', dict(warehouse_id=warehouses[0],
          adjustment_type='surplus', save_and_complete=True,
          items=[dict(code=code, quantity=5, reason='合成结存')]), 'setup-stock')

    def send(index):
        payload = _request(warehouses[0], 4)
        payload['items'][0]['code'] = code
        return actor(users[index]).post('/requisition/save_table', json=payload,
                                        headers={'X-Idempotency-Key': 'same-request-key'})

    outcomes = _compete(send)
    assert sorted(status for status, _ in outcomes) == [200, 400], outcomes
    assert _balances(mid) == {warehouses[0]: 1}
    with w.app.app_context():
        order = w.ProductionRequisition.query.one()
        assert order.status == 'completed'
        assert w.OperationAudit.query.filter_by(operation='complete_requisition').count() == 1
        assert w.MobileApiRequest.query.filter_by(request_key='same-request-key').one().user_id == order.operator_id
