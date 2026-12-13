"""Sales contract identity, report projections and Excel preflight."""
from datetime import date
from io import BytesIO

from openpyxl import Workbook, load_workbook
import pytest

from tests.document_revision_client import document_post
from tests.test_money_route_synthetic_20261109 import money_case


def _post_excel(c, rows, **form):
    book = Workbook()
    sheet = book.active
    sheet.append(['订单号', '客户名称', '发货仓库', '物料编码', '数量', '单价', '币别', '交期',
                  '合同编号', '工程名称', '物料名称', '单位'])
    for row in rows:
        sheet.append(row)
    stream = BytesIO()
    book.save(stream)
    stream.seek(0)
    return c.client.post('/sales/import', data={**form, 'file': (stream, 'sales.xlsx')})


def _line(c):
    return ['SO-TRACE', '合成金额客户', c.warehouse, 'B-M', 2, 10, 'CNY', '2026-12-22']


def _contracts(c):
    w = c.w
    a, b = (w.Contract(contract_no=key, project_name=key + '工程', status='active') for key in ('XA', 'XB'))
    w.db.session.add_all([a, b])
    w.db.session.commit()
    return a.id, b.id


def test_sales_contract_identity(money_case):
    c = money_case
    w = c.w
    a, b = _contracts(c)
    row = dict(code='B-M', quantity=2, price=10, contract_no='XA', project_name='XA工程')
    payload = dict(customer_id=c.customer, warehouse_id=c.wh1, items=[row])
    created = c.client.post('/sales/add', json=payload)
    assert created.status_code == 200, created.json
    oid = created.json['id']
    path = f'/sales/{oid}'

    def read():
        w.db.session.remove()
        return w.db.session.get(w.SalesOrder, oid)

    order = read()
    assert order.contract_id == order.items[0].contract_id == a
    lid = order.items[0].id
    row['line_id'] = lid
    payload['remark'] = '仅改备注'
    assert document_post(c.client, path + '/edit', json=payload).status_code == 200
    assert read().contract_id == a
    row.update(contract_no='XB', project_name='XB工程')
    assert document_post(c.client, path + '/edit', json=payload).status_code == 200
    order = read()
    assert order.contract_id == order.items[0].contract_id == b
    assert order.items[0].id == lid
    row.update(contract_id=a)
    assert document_post(c.client, path + '/edit', json=payload).status_code == 400
    assert read().items[0].contract_id == b
    row.pop('contract_id')
    payload['items'].append(dict(code='B-M', quantity=1, price=0, contract_no='XA'))
    assert document_post(c.client, path + '/edit', json=payload).status_code == 200
    order = read()
    assert order.contract_id is None and {i.contract_id for i in order.items} == {a, b}
    copied = document_post(c.client, path + '/copy', json={})
    assert copied.status_code == 200, copied.json
    assert {i.contract_id for i in w.db.session.get(w.SalesOrder, copied.json['id']).items} == {a, b}
    assert c.client.post(path + '/confirm', json={}).status_code == 200
    out = c.client.get(f'/sales/report/export?warehouse_id={c.wh1}')
    rows = list(load_workbook(BytesIO(out.data)).active.values)
    assert {(r[3], r[4]) for r in rows[1:]} == {('XA', 'XA工程'), ('XB', 'XB工程')}


@pytest.mark.parametrize('idx,value', [(1, '错误客户'), (2, '合成金额乙仓'), (6, 'USD'), (7, '2026-12-23')])
def test_sales_import_group_conflict(money_case, idx, value):
    c = money_case
    first = _line(c)
    second = first.copy()
    second[idx] = value
    r = _post_excel(c, [first, second])
    assert r.status_code == 400 and '3' in r.json['msg'] and str(value) in r.json['msg']
    assert not c.w.SalesOrder.query.filter_by(order_no='SO-TRACE').first()


@pytest.mark.parametrize('price', [-12, 'abc', 'NaN'])
def test_sales_import_bad_price(money_case, price):
    row = _line(money_case)
    row[5] = price
    r = _post_excel(money_case, [row])
    assert r.status_code == 400 and '单价' in r.json['msg'] and '2' in r.json['msg']


def test_sales_import_missing_material(money_case):
    c = money_case
    row = _line(c)
    row[3] = 'TYPO-X'
    r = _post_excel(c, [row], confirm_create_materials='1')
    assert r.status_code == 400 and '单位' in r.json['msg']
    assert not c.w.Material.query.filter_by(code='TYPO-X').first()
    row += ['', '', '合成新物料', '件']
    r = _post_excel(c, [row])
    assert r.status_code == 400 and r.json['requires_confirm']
    assert not c.w.Material.query.filter_by(code='TYPO-X').first()
    r = _post_excel(c, [row], confirm_create_materials='1')
    assert r.status_code == 200 and c.w.Material.query.filter_by(code='TYPO-X').one().unit_id


def test_sales_import_preflight(money_case):
    c = money_case
    a, _ = _contracts(c)
    good = _line(c) + ['XA', 'XA工程']
    good[5] = 0
    bad = good.copy()
    bad[:3] = ['SO-BAD', '跳过的客户', '不存在的仓库']
    result = _post_excel(c, [bad, good])
    assert result.status_code == 200 and result.json['item_count'] == 1
    assert c.w.Customer.query.filter_by(name='跳过的客户').count() == 0
    order = c.w.SalesOrder.query.filter_by(order_no='SO-TRACE').one()
    assert order.contract_id == order.items[0].contract_id == a
    assert order.items[0].price == 0
