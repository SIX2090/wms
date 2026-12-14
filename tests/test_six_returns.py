"""Business route tests. Only the isolated application and synthetic receipts."""
import pytest
import app as w
from tests.test_web_document_idempotency import receipt_case
from tests.test_flow_guards_20261214 import _receive
from tests.test_project_equipment_http import _post
from tests.test_document_edit_conflicts import revision


@pytest.fixture
def issued(receipt_case):
    client, payload = receipt_case
    _receive(client, payload, 120)
    with w.app.app_context():
        mat = w.Material.query.one()
        supplier = w.Supplier(code='SC', name='外协')
        w.db.session.add(supplier)
        w.db.session.flush()
        order = w.SubcontractOrder(order_no='SC-V', warehouse='重试仓', status='processing', supplier_id=supplier.id)
        w.db.session.add(order)
        w.db.session.flush()
        issue = w.SubcontractIssue(issue_no='ISS-V', warehouse='重试仓', status='pending',
                                   subcontract_order_id=order.id, supplier_id=supplier.id)
        w.db.session.add(issue)
        w.db.session.flush()
        w.db.session.add(w.SubcontractIssueItem(issue_id=issue.id, material_id=mat.id, quantity=100))
        w.db.session.commit()
        oid, iid, mid = order.id, issue.id, mat.id
    _post(client, f'/subcontract_issue/{iid}/complete', {}, 'send')
    return client, oid, iid, mid


@pytest.mark.parametrize('mode', ['edit', 'revert', 'duplicate', 'close', 'complete', 'association'])
def test_subcontract_return_guard(issued, mode):
    client, oid, iid, mid = issued
    url = f'/subcontract/{oid}/create_return_draft'
    def create(qty):
        return _post(client, url, {'items': [dict(material_id=mid, quantity=qty)]}, f'back-{qty}')['id']
    did = create(12)
    with w.app.app_context():
        assert w.Material.query.one().stock == 20
        draft = w.db.session.get(w.InOrder, did)
        item = draft.items[0]
        lid = item.id
        if mode == 'association':
            link = w.DocumentPushLine.query.filter_by(source_document_type='subcontract_issue',
                       source_document_id=iid, target_document_id=did, target_item_id=lid).one_or_none()
            assert link and link.pushed_quantity == 12
            return
        if mode == 'complete':
            item.quantity = 120  # simulate stale pending draft, never change posted stock
            w.db.session.commit()
    if mode == 'edit':
        token = revision(client, f'/in_order/add?order_id={did}')
        resp = client.post('/in_order/item/update', headers={'X-WMS-Document-Revision': token},
                           data=dict(id=lid, quantity=110, price=0))
    elif mode == 'close':
        resp = client.post(f'/subcontract/{oid}/complete', json={})
    elif mode == 'complete':
        resp = client.post(f'/in_order/{did}/complete', json={})
    else:
        _post(client, f'/in_order/{did}/complete', {}, 'back12')
        second = create(8)
        _post(client, f'/in_order/{second}/complete', {}, 'back8')
        if mode == 'duplicate':
            resp = client.post(url, json={'items':[dict(material_id=mid, quantity=81)]})
        else:
            resp = client.post(f'/subcontract_issue/{iid}/revert', json={})
    assert resp.status_code in (400, 409) and '退' in resp.json['msg'], resp.json
    with w.app.app_context():
        assert w.Material.query.one().stock == (40 if mode in ('duplicate', 'revert') else 20)
        assert w.db.session.get(w.SubcontractIssue, iid).status == 'completed'

def test_pending_return_release_and_reversal(issued):
    client, oid, iid, mid = issued
    url = f'/subcontract/{oid}/create_return_draft'
    def payload(q):
        return dict(items=[dict(material_id=mid,quantity=q)])
    first = _post(client,url,payload(60),'held')['id']
    blocked = client.post(url,json=payload(50))
    assert blocked.status_code in (400,409), blocked.json
    _post(client,f'/in_order/{first}/delete',{},'unreserve')
    second = _post(client,url,payload(50),'unheld')['id']
    _post(client,f'/in_order/{second}/complete',{},'return-50')
    _post(client,f'/in_order/{second}/revert',{},'reverse-50')
    _post(client,f'/in_order/{second}/delete',{},'drop-50')
    _post(client,f'/subcontract_issue/{iid}/revert',{},'undo-issue')
    with w.app.app_context():
        assert w.Material.query.one().stock == 120
        assert sum(t.quantity for t in w.StockTransaction.query.all()) == 120


def test_manual_subcontract_issue_and_receipt(issued):
    client, oid, iid, mid = issued
    with w.app.app_context():
        w.db.session.add(w.SubcontractItem(subcontract_order_id=oid,material_id=mid,quantity=10))
        w.db.session.commit()
    for kind, qty, balance in [('issue',5,15),('receive',3,18)]:
        form = dict(subcontract_order_id=oid, material_id=mid, material_code='RETRY', quantity=qty,
                    warehouse='重试仓', save_and_complete='1',scrap_quantity='1',price='2')
        for _ in range(2):
            r = client.post(f'/subcontract/{kind}/add',data=form,
                            headers={'X-Idempotency-Key':'manual-'+kind})
            assert r.status_code == 200 and r.json.get('completed') is True, r.json
        with w.app.app_context():
            assert w.Material.query.one().stock == balance
            assert sum(t.quantity for t in w.StockTransaction.query.all()) == balance


@pytest.mark.parametrize('mode',['inactive','wrong_unit','changed','mismatch'])
def test_subcontract_material_status(issued, mode):
    client, oid, iid, mid = issued
    form = dict(subcontract_order_id=oid,material_id=mid,material_code='RETRY',quantity=2,warehouse='重试仓')
    if mode == 'changed':
        pending = client.post('/subcontract/issue/add',data=form)
        assert pending.status_code == 200
    with w.app.app_context():
        if mode == 'wrong_unit':
            unit = w.Unit(name='箱',code='PACK')
            w.db.session.add(unit)
            w.db.session.flush()
            form['unit_id'] = unit.id
        elif mode == 'mismatch':
            form['material_code'] = 'OTHER'
        else:
            w.db.session.get(w.Material,mid).status = 'inactive'
        w.db.session.commit()
    if mode == 'changed':
        r = client.post(f"/subcontract/issue/{pending.json['id']}/complete",json={})
    else:
        r = client.post('/subcontract/issue/add',data=form)
    assert r.status_code == 400, r.json
    with w.app.app_context():
        assert w.Material.query.one().stock == 20
        assert w.SubcontractIssue.query.filter_by(status='completed').count() == 1
