from tests.frontend_page_source import in_order_add_data
import pytest

import app as w
from tests.document_revision_client import document_post
from tests.test_web_document_idempotency import receipt_case


@pytest.fixture
def purchase(receipt_case):
    client, payload = receipt_case
    with w.app.app_context():
        w.db.session.add(w.Contract(contract_no='HD261103', project_name='原工程'))
        w.db.session.commit()
    payload['business_type'] = '采购入库'
    return client, payload


@pytest.mark.parametrize('number', ['HD261103', '1103'])
def test_resolve_purchase_receipt_contract(purchase, number):
    client, payload = purchase
    item = payload['items'][0]
    payload['items'] = [dict(item, contract_no=number),
                        dict(item, contract_no=' HD261120 ', project_name=' 深圳第二园区 '),
                        dict(item, contract_no='HD261120'), item]
    headers = {'X-Idempotency-Key': 'save-contract'}
    for _ in range(2):
        result = client.post('/in_order/add', json=payload, headers=headers)
        assert result.status_code == 200, result.json
    with w.app.app_context():
        old, new = w.Contract.query.order_by(w.Contract.id).all()
        assert [(x.contract_id, x.contract_no, x.project_name)
                for x in w.InOrderItem.query.order_by(w.InOrderItem.id)] == [
                    (old.id, 'HD261103', '原工程'), (new.id, 'HD261120', '深圳第二园区'),
                    (new.id, 'HD261120', '深圳第二园区'), (None, None, None)]
    assert '深圳第二园区' in client.get('/contract?search=HD261120').text


@pytest.mark.parametrize('number,name,message', [
    ('HD-NEW', '', '工程名称'), ('', '新工程', '合同编号'),
    ('1103', '', '多个'), ('HD261103', '另一工程', '原工程'),
    ('HD-FIRST', '冲突工程', '新工程'),
])
def test_invalid_later_contract_rolls_back_receipt_and_archive(purchase, number, name, message):
    client, payload = purchase
    with w.app.app_context():
        w.db.session.add(w.Contract(contract_no='WX1103', project_name='另一档案'))
        w.db.session.commit()
    first = payload['items'][0]
    payload['items'] = [dict(first, contract_no='HD-FIRST', project_name='新工程'),
                        dict(first, contract_no=number, project_name=name)]
    result = client.post('/in_order/add', json=payload)
    assert result.status_code == 400, result.json
    assert '第 2 行' in result.json['msg'] and message in result.json['msg']
    with w.app.app_context():
        assert w.Contract.query.count() == 2
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == 0

@pytest.mark.parametrize('change', ['rename', 'project', 'deactivate', 'delete'])
def test_selected_purchase_contract_conflict_rolls_back(purchase, change):
    client, payload = purchase
    with w.app.app_context():
        contract_id = w.Contract.query.one().id
        editor = w.User(username='contract-editor', role='warehouse', password_hash='unused',
                        must_change_password=False)
        w.db.session.add(editor)
        w.db.session.commit()
        editor_id = editor.id
    archive_client = w.app.test_client()
    with archive_client.session_transaction() as state:
        state['_user_id'] = str(editor_id)
        state['_fresh'] = True
    if change == 'delete':
        response = archive_client.post(f'/contract/{contract_id}/delete')
    else:
        response = archive_client.post(f'/contract/{contract_id}/edit', data={
            'contract_no': 'HD-CHANGED' if change == 'rename' else 'HD261103',
            'project_name': '变更后的工程' if change == 'project' else '原工程',
            'status': 'inactive' if change == 'deactivate' else 'active',
        })
    assert response.json['status'] == 'success'
    item = payload['items'][0]
    payload['items'] = [
        dict(item, contract_no='HD-MANUAL', project_name='本次手工合同'),
        dict(item, contract_id=contract_id, contract_no='HD261103', project_name='原工程'),
    ]
    failed = client.post('/in_order/add', json=payload)
    assert failed.status_code == 400 and '重新选择' in failed.json['msg'], failed.json
    with w.app.app_context():
        assert w.Contract.query.count() == (0 if change == 'delete' else 1)
        assert w.Contract.query.filter_by(contract_no='HD-MANUAL').first() is None
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == 0


def test_purchase_contract_inactive_history_remains_reopenable(purchase):
    client, payload = purchase
    with w.app.app_context():
        contract_id = w.Contract.query.one().id
    payload['items'][0].update(contract_id=contract_id, contract_no='HD261103', project_name='原工程')
    created = client.post('/in_order/add', json=payload)
    assert created.status_code == 200, created.json
    oid = created.json['id']
    with w.app.app_context():
        w.Contract.query.one().status = 'inactive'
        w.db.session.commit()
        line_id = w.InOrderItem.query.one().id

    blocked = client.post('/in_order/add', json=payload)
    assert blocked.status_code == 400 and '停用' in blocked.json['msg']
    payload.update(order_id=oid)
    payload['items'][0].update(line_id=line_id, quantity=2)
    result = document_post(client, '/in_order/add', json=payload)
    assert result.status_code == 200, result.json
    with w.app.app_context():
        line = w.InOrderItem.query.one()
        assert (line.contract_id, line.contract_no, line.project_name, line.quantity) == (
            contract_id, 'HD261103', '原工程', 2)


def test_full_numeric_contract_wins_over_suffix(purchase):
    client, payload = purchase
    with w.app.app_context():
        w.db.session.add(w.Contract(contract_no='1103', project_name='数字合同'))
        w.db.session.commit()
    payload['items'][0]['contract_no'] = '1103'
    assert client.post('/in_order/add', json=payload).status_code == 200
    with w.app.app_context():
        assert w.InOrderItem.query.one().project_name == '数字合同'


def test_purchase_grid_has_archive_and_uses_it_on_draft_edit(purchase):
    client, payload = purchase
    created = client.post('/in_order/add', json=payload)
    oid = created.json['id']
    page = client.get(f'/in_order/add?order_id={oid}')
    assert any(row['contract_no'] == 'HD261103' for row in in_order_add_data(page.text)['receiptContracts'])
    assert in_order_add_data(client.get('/in_order/add?type=product').text)['receiptContracts'] is None
    payload.update(order_id=oid)
    payload['items'][0]['contract_no'] = '1103'
    assert document_post(client, '/in_order/add', json=payload).status_code == 200
    result = document_post(client, f'/in_order/{oid}/item/add', data={
        'material_code': 'RETRY', 'quantity': 1, 'contract_no': 'HD-NEW', 'project_name': '新增工程'})
    assert result.status_code == 200, result.json
    with w.app.app_context():
        assert [(r.contract_no, r.project_name) for r in w.InOrderItem.query.order_by(w.InOrderItem.id)] == [
            ('HD261103', '原工程'), ('HD-NEW', '新增工程')]
        assert w.Contract.query.count() == 2
