import io
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from openpyxl import Workbook, load_workbook
import pytest

import app as w
from tests.test_menu_document_regressions import menu_documents
from tests.test_product_header_contract import contract_case, receipt_case


def upload_contracts(client, rows):
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    content = io.BytesIO()
    workbook.save(content)
    content.seek(0)
    return client.post('/contract/import', data={'file': (content, 'contracts.xlsx')})


def add_contract(client, number, project, status='active', remark=''):
    response = client.post('/contract/add', data={
        'contract_no': number, 'project_name': project, 'status': status, 'remark': remark,
    })
    assert response.json['status'] == 'success', response.json


@pytest.mark.parametrize('batch', [False, True], ids=['single', 'batch'])
def test_contract_delete_blockers_preserve_product_header_reference(contract_case, batch):
    client, payload = contract_case
    payload.update(contract_no='HD261017', project_name='')
    created = client.post('/in_order/add', json=payload)
    assert created.json['status'] == 'success', created.json
    with w.app.app_context():
        contract_id = w.Contract.query.one().id
        order = w.InOrder.query.one()
        assert order.contract_no == 'HD261017'
        assert order.contract_id is None
        assert all(not item.contract_no for item in order.items)
    if batch:
        response = client.post('/contract/delete', json={'ids': [contract_id]})
    else:
        response = client.post(f'/contract/{contract_id}/delete')
    assert response.json['status'] == 'error', response.json
    assert '入库单' in response.json['msg']
    with w.app.app_context():
        assert w.db.session.get(w.Contract, contract_id) is not None
        assert w.InOrder.query.one().contract_no == 'HD261017'


@pytest.mark.parametrize('document', ['purchase_order', 'sales_order'])
def test_contract_delete_blockers_keep_order_headers_without_fk(menu_documents, document):
    clients, ids = menu_documents
    client = clients()
    add_contract(client, 'DOC-01', '关联工程')
    add_contract(client, 'FREE-01', '无关联工程')
    with w.app.app_context():
        contract_id = w.Contract.query.filter_by(contract_no='DOC-01').one().id
        free_id = w.Contract.query.filter_by(contract_no='FREE-01').one().id
        if document == 'purchase_order':
            header = w.PurchaseOrder(order_no='PO-CONTRACT', contract_no='DOC-01')
            w.db.session.add(header)
        else:
            header = w.db.session.get(w.SalesOrder, ids['sales'])
            header.contract_no = 'DOC-01'
        w.db.session.commit()

    response = client.post('/contract/delete', json={'ids': [contract_id, free_id]})
    assert response.json['status'] == 'success', response.json
    assert '已删除 1 个合同' in response.json['msg']
    assert 'DOC-01' in response.json['msg']
    with w.app.app_context():
        assert w.db.session.get(w.Contract, contract_id) is not None
        assert w.db.session.get(w.Contract, free_id) is None


def test_import_contract_keeps_existing_columns_absent_from_workbook(menu_documents):
    client = menu_documents[0]()
    add_contract(client, 'HD-OLD', '原工程', 'inactive', '保留原备注')
    response = upload_contracts(client, [
        ['合同编号', '工程名称'],
        ['HD-OLD', '新工程'],
        ['HD-NEW', '新增工程'],
    ])
    assert response.json['status'] == 'success', response.json
    with w.app.app_context():
        old = w.Contract.query.filter_by(contract_no='HD-OLD').one()
        new = w.Contract.query.filter_by(contract_no='HD-NEW').one()
        assert (old.project_name, old.status, old.remark) == ('新工程', 'inactive', '保留原备注')
        assert (new.project_name, new.status, new.remark) == ('新增工程', 'active', None)


def test_import_contract_reads_reordered_columns_and_explicit_empty_remark(menu_documents):
    client = menu_documents[0]()
    add_contract(client, 'HD-OLD', '原工程', 'active', '待清空的备注')
    response = upload_contracts(client, [
        ['备注', '工程名称', '合同编号', '状态'],
        [None, '更新工程', 'HD-OLD', '停用'],
        [None, None, None, None],
        [None, '新增工程', 'HD-NEW', '启用'],
    ])
    assert response.json['status'] == 'success', response.json
    assert '跳过空行 1 条' in response.json['msg']
    with w.app.app_context():
        updated = w.Contract.query.filter_by(contract_no='HD-OLD').one()
        assert (updated.project_name, updated.status, updated.remark) == ('更新工程', 'inactive', None)
        assert w.Contract.query.filter_by(contract_no='HD-NEW').one().status == 'active'


def test_import_contract_rejects_invalid_later_status_atomically(menu_documents):
    client = menu_documents[0]()
    add_contract(client, 'HD-OLD', '原工程', 'active', '保留')
    response = upload_contracts(client, [
        ['合同编号', '工程名称', '状态'],
        ['HD-OLD', '更新工程', '停用'],
        ['HD-NEW', '新增工程', '停用中'],
    ])
    assert response.status_code == 400, response.json
    assert response.json['status'] == 'error'
    assert '第 3 行' in response.json['msg'] and '状态' in response.json['msg']
    with w.app.app_context():
        old = w.Contract.query.one()
        assert (old.contract_no, old.project_name, old.status, old.remark) == ('HD-OLD', '原工程', 'active', '保留')


def test_add_and_edit_contract_reject_invalid_status(menu_documents):
    client = menu_documents[0]()
    add_contract(client, 'HD-OLD', '原工程', 'inactive')
    with w.app.app_context():
        contract_id = w.Contract.query.one().id
    for url in ('/contract/add', f'/contract/{contract_id}/edit'):
        response = client.post(url, data={
            'contract_no': 'HD-WRONG', 'project_name': '错误工程', 'status': '停用中',
        })
        assert response.json['status'] == 'error', response.json
        assert '状态' in response.json['msg']
    with w.app.app_context():
        old = w.Contract.query.one()
        assert (old.contract_no, old.status) == ('HD-OLD', 'inactive')


def test_contract_listing_query_preserves_special_character_filters_and_export_order(menu_documents):
    client = menu_documents[0]()
    for number, project, status in (
        ('A', 'R&D+1 东区', 'active'),
        ('B', 'R&D+1 西区', 'active'),
        ('C', 'R&D+1 置停', 'inactive'),
        ('D', 'Road', 'active'),
    ):
        add_contract(client, number, project, status)
    query = {'search': 'R&D+1', 'status': 'active', 'sort': 'contract_no', 'order': 'desc'}
    page = BeautifulSoup(client.get('/contract', query_string=query).text, 'html.parser')
    expected = [cell.get_text(strip=True) for cell in page.select('#contractTable tbody td:nth-child(2) .copy-text')]
    assert expected == ['B', 'A']
    link = page.select_one('a[href^="/contract/export"]')['href']
    assert parse_qs(urlsplit(link).query) == {key: [value] for key, value in query.items()}
    response = client.get(link)
    assert response.status_code == 200
    with io.BytesIO(response.data) as content:
        workbook = load_workbook(content, read_only=True, data_only=True)
        try:
            rows = list(workbook.active.values)
        finally:
            workbook.close()
    assert [row[0] for row in rows[1:]] == expected
