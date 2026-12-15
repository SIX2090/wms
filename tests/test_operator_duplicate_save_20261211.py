"""BUG-2026-12-11-013: guard a second tab before it writes a second document."""
from datetime import date
from types import SimpleNamespace

import pytest

import app as wms
from app import db
from tests.test_document_create_number_conflicts import case, payload


@pytest.mark.parametrize(
    'root, model',
    [('/out_order', wms.OutOrder), ('/in_order', wms.InOrder)],
    ids=['requisition', 'purchase-receipt'],
)
def test_new_document_duplicate_warnings(case, root, model):
    clients, ids = case
    first_tab, second_tab = clients
    initial = payload('requisition', ids, '')
    initial['date'] = date.today().isoformat()
    if model is wms.InOrder:
        with wms.app.app_context():
            supplier = wms.Supplier(code='DC-PARTS', name='隔离配件供应商')
            db.session.add(supplier)
            db.session.commit()
            initial['supplier_id'] = supplier.id
        initial['business_type'] = '采购入库'
        del initial['department_id']

    first_key = {'X-Idempotency-Key': 'operator-first-tab'}
    second_key = {'X-Idempotency-Key': 'operator-second-tab'}
    endpoint = root + '/add'
    first = first_tab.post(endpoint, json=initial, headers=first_key).get_json()
    assert first['status'] == 'success', first

    # Another tab can retain an earlier reference price for the same physical lines.
    retried = dict(initial, items=[dict(initial['items'][0], price=3)])
    duplicate = second_tab.post(endpoint, json=retried, headers=second_key).get_json()
    assert duplicate['code'] == 'DUPLICATE_DOCUMENT'
    assert len(duplicate['anomalies']) == 1
    original = duplicate['anomalies'][0]
    assert original['existing_order'] == first['order_no']
    assert original['existing_id'] == first['id']
    assert original['existing_status'] == 'pending'
    assert first['order_no'] in original['msg']
    with wms.app.app_context():
        assert model.query.count() == 1
    assert first_tab.post(endpoint, json=initial, headers=first_key).get_json() == first

    result = root + '/save-result'
    pending = first_tab.get(result, headers=first_key).get_json()
    assert pending['data'] == {
        'id': first['id'], 'order_no': first['order_no'], 'order_status': 'pending',
    }
    assert second_tab.get(result, headers=second_key).get_json()['data'] is None

    wrong = dict(retried, confirmed_duplicate_order_nos=['unrelated-number'])
    assert second_tab.post(endpoint, json=wrong, headers=second_key).get_json()['code'] == 'DUPLICATE_DOCUMENT'

    reviewed = dict(retried, confirmed_duplicate_order_nos=[first['order_no']])
    separate = second_tab.post(endpoint, json=reviewed, headers=second_key).get_json()
    assert separate['status'] == 'success', separate
    assert separate['id'] != first['id']
    assert second_tab.post(endpoint, json=reviewed, headers=second_key).get_json() == separate
    with wms.app.app_context():
        assert model.query.count() == 2


def test_duplicate_warnings_confirmed():
    from services.document_duplicate import duplicate_warnings_confirmed

    first = {'type': 'duplicate_order', 'existing_order': 'IN-FIRST'}
    second = {'type': 'duplicate_order', 'existing_order': 'IN-SECOND'}
    reviewed = {'confirmed_duplicate_order_nos': ['IN-FIRST', 'IN-SECOND']}
    assert duplicate_warnings_confirmed([first, second], reviewed)
    assert not duplicate_warnings_confirmed([first, second], dict(reviewed, confirmed_duplicate_order_nos=['IN-FIRST']))
    assert not duplicate_warnings_confirmed([first, {'type': 'duplicate_item'}], reviewed)



def test_duplicate_order_warning():
    from services.document_duplicate import duplicate_order_warning

    order = SimpleNamespace(date=date.today(), items=[object()])
    original = SimpleNamespace(id=42, order_no='IN-ORIGINAL', status='completed')
    warning = duplicate_order_warning(order, original)
    assert warning['existing_id'] == original.id
    assert warning['existing_order'] == original.order_no
    assert warning['existing_status'] == 'completed'
    assert '1 行明细' in warning['msg']


def test_web_document_save_result(case):
    clients, _ = case
    endpoint = '/out_order/save-result'
    assert clients[0].get(endpoint).status_code == 400
    headers = {'X-Idempotency-Key': 'nonexistent-test-key'}
    assert clients[0].get(endpoint, headers=headers).get_json() == {'status': 'success', 'data': None}



def test_purchase_role_has_an_actionable_read_only_entry(case):
    clients, ids = case
    with wms.app.app_context():
        user = db.session.get(wms.User, ids['user'])
        user.role = 'purchase'
        db.session.commit()

    response = clients[0].get('/in_order/add', headers={'Accept': 'text/html'})
    assert response.status_code == 403
    html = response.get_data(as_text=True)
    assert '收货入库请交由仓管办理' in html
    assert '查看采购订单' in html
    assert 'id="addForm"' not in html


@pytest.mark.parametrize('root', ['/in_order', '/out_order'])
def test_save_result_never_follows_a_reused_draft_id(case, root):
    from tests.document_revision_client import document_post

    (first, second), ids = case
    body = payload('requisition', ids, '')
    with wms.app.app_context():
        operator = wms.User(username='other-operator', role='warehouse',
                            password_hash='unused-test-fixture', must_change_password=False)
        db.session.add(operator)
        if root == '/in_order':
            supplier = wms.Supplier(code='ID-REUSE', name='合成供应商')
            db.session.add(supplier)
            db.session.flush()
            body.update(supplier_id=supplier.id, business_type='采购入库')
            del body['department_id']
        db.session.commit()
        other = operator.id
        movements = wms.StockTransaction.query.count()
    with second.session_transaction() as session:
        session['_user_id'] = str(other)
        session['_fresh'] = True
    key = {'X-Idempotency-Key': 'independent-operator-key'}
    lookup = root + '/save-result'
    old = first.post(root + '/add', json=body, headers=key).get_json()
    assert old['status'] == 'success', old
    assert first.get(lookup, headers=key).get_json()['data']['order_no'] == old['order_no']
    assert second.get(lookup, headers=key).get_json()['data'] is None
    removed = document_post(first, f"{root}/{old['id']}/delete")
    assert removed.status_code == 200 and removed.get_json()['status'] == 'success', removed.get_json()
    assert first.get(lookup, headers=key).get_json()['data'] is None
    new = second.post(root + '/add', json=body, headers=key).get_json()
    assert new['status'] == 'success', new
    assert old['id'] == new['id'] and old['order_no'] != new['order_no']
    assert second.get(lookup, headers=key).get_json()['data'] == {
        'id': new['id'], 'order_no': new['order_no'], 'order_status': 'pending',
    }
    with wms.app.app_context():
        assert wms.StockTransaction.query.count() == movements
    assert first.get(lookup, headers=key).get_json() == {'status': 'success', 'data': None}
