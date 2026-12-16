"""采购入库、销售退货两种整单入口不依赖视图回调。"""
from datetime import date
import json

import pytest
from sqlalchemy import event

import app as w
from models import Customer, DocumentPushLine
from tests.test_flow_chain_20261214 import _masters, _balances
from tests.test_project_equipment_http import engineering_case, receipt_case, _post


@pytest.fixture(params=['purchase', 'return'])
def inbound(engineering_case, request):
    client, keys = engineering_case
    vendor, b = _masters(keys)
    a, mid = keys[2:]
    if request.param == 'purchase':
        url = '/in_order/add'
        data = dict(business_type='采购入库', supplier_id=vendor, warehouse_id=a, save_and_complete=True,
                    items=[dict(code='RETRY', quantity=4, price=2)])
    else:
        with w.app.app_context():
            shipment = w.OutOrder(order_no='SHIP', status='completed', warehouse='重试仓', customer='C-RET',
                                  business_type='销售出库', operator_id=w.User.query.one().id)
            line = w.OutOrderItem(out_order=shipment, material_id=mid, quantity=5, price=10, amount=50,
                                  contract_no='HT-RET')
            w.db.session.add_all([Customer(code='C-RET', name='合成退货客户'), shipment, line])
            w.db.session.commit()
            data = dict(shipment_id=shipment.id, warehouse_id=b, save_and_complete=True,
                        date=date.today().isoformat(), items=[dict(source_id=line.id, quantity=4)])
        url = '/sales/returns/new'
    return client, url, data, mid


def test_post_in_order_in_transaction(inbound, monkeypatch):
    client, url, data, mid = inbound
    headers = {'X-Idempotency-Key': 'inbound'}
    called, commits = [], []

    def blocked(*args, **kwargs):
        called.append(True)
        raise AssertionError('禁止回调入库完成视图')

    def committed(session):
        commits.append(True)

    with monkeypatch.context() as patch:
        patch.setitem(w.app.view_functions, 'complete_in_order', blocked)
        target = w.db.session.session_factory
        event.listen(target, 'after_commit', committed)
        try:
            response = client.post(url, json=data, headers=headers)
        finally:
            event.remove(target, 'after_commit', committed)
        assert not called
        assert response.status_code == 200 and response.json['completed'], response.json
        assert len(commits) == 1
        assert client.post(url, json=data, headers=headers).json == response.json
        other = dict(data, items=[dict(data['items'][0], quantity=2)])
        assert client.post(url, json=other, headers=headers).status_code == 409
    oid = response.json['id']
    assert _balances(mid) == {data['warehouse_id']: 4}
    with w.app.app_context():
        order = w.InOrder.query.one()
        assert order.id == oid and order.status == 'completed'
        assert w.OperationAudit.query.filter_by(operation='complete_in_order').count() == 1
        assert w.StockTransaction.query.filter_by(reference_type='in_order').one().quantity == 4
        receipt = w.MobileApiRequest.query.filter_by(request_key='inbound').one()
        assert json.loads(receipt.response_json)['response'] == response.json
        if 'shipment_id' in data:
            assert order.contract_no == 'HT-RET'
            link = DocumentPushLine.query.filter_by(target_document_type='sales_return').one()
            assert (link.source_item_id, link.pushed_quantity) == (data['items'][0]['source_id'], 4)
    assert client.post(f'/in_order/{oid}/complete', json={}).status_code == 400
    _post(client, f'/in_order/{oid}/revert', {}, 'cancel')
    assert _balances(mid) == {data['warehouse_id']: 0}


@pytest.mark.parametrize('fault', ['audit', 'commit', 'missing', 'role'])
def test_inbound_rejection_leaves_no_partial_source_stock_or_receipt(inbound, fault):
    client, url, data, mid = inbound
    if fault == 'role':
        with w.app.app_context():
            w.User.query.one().role = 'production'
            w.db.session.commit()
    if fault == 'missing':
        with w.app.app_context():
            w.Warehouse.query.update({'is_default': False})
            w.db.session.commit()
        data.pop('warehouse_id')
    attempted = []

    def fail(*args, **kwargs):
        attempted.append(True)
        raise RuntimeError('synthetic fault')

    target = w.OperationAudit if fault == 'audit' else w.db.session.session_factory
    hook = 'before_insert' if fault == 'audit' else 'before_commit'
    if fault in ('audit', 'commit'):
        event.listen(target, hook, fail)
    try:
        response = client.post(url, json=data, headers={'X-Idempotency-Key': 'reject'})
    finally:
        if fault in ('audit', 'commit'):
            event.remove(target, hook, fail)
    assert response.status_code >= 400 and response.json['status'] == 'error', response.json
    if fault == 'role':
        assert response.status_code == 403
    if fault in ('audit', 'commit'):
        assert attempted
    assert _balances(mid) == {}
    with w.app.app_context():
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == 0
        assert DocumentPushLine.query.count() == 0
        assert w.MobileApiRequest.query.filter_by(request_key='reject').count() == 0
        assert w.OperationAudit.query.filter_by(operation='complete_in_order').count() == 0


def test_auto_requisition_failure_rolls_back_inbound_and_link(engineering_case, monkeypatch):
    import services.in_order_completion as service
    client, keys = engineering_case
    vendor, _ = _masters(keys)
    a, mid = keys[2:]
    original = service.execute_auto_push_requisition
    created = []

    def rejected(*args, **kwargs):
        issue, error = original(*args, **kwargs)
        assert not error and issue
        created.append(issue.id)
        return None, '合成领料失败'

    monkeypatch.setattr(service, 'execute_auto_push_requisition', rejected)
    data = dict(business_type='采购入库', supplier_id=vendor, warehouse_id=a, save_and_complete=True,
                auto_push_requisition=True, items=[dict(code='RETRY', quantity=4, price=2)])
    response = client.post('/in_order/add', json=data, headers={'X-Idempotency-Key': 'auto-fail'})
    assert created and response.json['msg'] == '合成领料失败'
    assert _balances(mid) == {}
    with w.app.app_context():
        assert w.InOrder.query.count() == w.OutOrder.query.count() == 0
        assert w.InOrderItem.query.count() == w.OutOrderItem.query.count() == 0
        assert DocumentPushLine.query.count() == 0
        assert w.MobileApiRequest.query.filter_by(request_key='auto-fail').count() == 0
        assert w.OperationAudit.query.filter_by(operation='complete_in_order').count() == 0
