"""对账单按过账凭证独算，分别比对分页、下载与打印。"""
from collections import Counter
from datetime import date
from io import BytesIO
import json

from bs4 import BeautifulSoup
from openpyxl import load_workbook
import pytest

import app as w
from tests.document_revision_client import document_post
from tests.test_project_equipment_http import _post, engineering_case, receipt_case
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot
from tests.test_n2_warehouse import _receive, _second, _stores


def _posted(client, keys, vendor, stores, kind):
    rows = []
    for i, (wid, name) in enumerate(stores.items()):
        def post(path, **payload):
            return _post(client, path, payload, f'n2-{i}-{path}')

        def add(model, oid, warehouse, qty, price):
            with w.app.app_context():
                order = w.db.session.get(model, oid)
                assert order.status == 'completed' and order.warehouse == warehouse
                line, = order.items
                assert (line.quantity, line.amount) == (abs(qty), abs(qty)*price)
                rows.append((order.order_no, warehouse, qty, qty*price))
                return line.id

        if kind == 'supplier':
            with w.app.app_context():
                mid = w.Material.query.filter_by(code='S2-A').one().id
            po = post('/purchase_order/save', supplier_id=vendor, date=str(date.today()),
                      items=[dict(code='S2-A', material_id=mid, quantity=30+i, price=2)])['id']
            with w.app.app_context():
                line = w.db.session.get(w.PurchaseOrder, po).items[0].id
            receipt = post(f'/purchase_order/{po}/create_in_order', warehouse_id=wid,
                           items=[dict(item_id=line, quantity=30+i)])['id']
            post(f'/in_order/{receipt}/complete')
            with w.app.app_context():
                assert w.db.session.get(w.InOrder, receipt).items[0].source_purchase_order_item_id == line
            origin = add(w.InOrder, receipt, name, 30+i, 2)
            back = post('/out_order/add', warehouse_id=wid, business_type='采购退货出库',
                        supplier_id=vendor, source_in_order_id=receipt, purchase_return_disposition='replace',
                        save_and_complete=True, items=[dict(code='S2-A', quantity=2, price=2,
                                                           source_in_order_item_id=origin)])['id']
            post(f'/out_order/{back}/revert')
            post(f'/out_order/{back}/complete')
            add(w.OutOrder, back, name, -2, 2)
            continue
        _receive(client, vendor, wid, 30+i)
        if kind == 'customer':
            sale = post('/sales/add', customer_id=keys[1], contract_id=keys[0], warehouse_id=wid,
                        items=[dict(code='S2-A', quantity=10+i, price=3)])['id']
            post(f'/sales/{sale}/confirm')
            with w.app.app_context():
                line = w.db.session.get(w.SalesOrder, sale).items[0].id
            out = post('/sales/create_outbound_from_selection', items=[
                dict(sales_order_item_id=line, quantity=8+i)])['id']
            post(f'/out_order/{out}/complete')
            source = add(w.OutOrder, out, name, 8+i, 3)
            target = list(stores)[(i+1) % 4]
            back = post('/sales/returns/new', shipment_id=out, warehouse_id=target, date=str(date.today()),
                        items=[dict(source_id=source, quantity=1)])['id']
            for n, action in enumerate(('complete', 'revert', 'complete')):
                _post(client, f'/in_order/{back}/{action}', {}, f'back-{i}-{n}')
            add(w.InOrder, back, stores[target], -1, 3)
            with w.app.app_context():
                assert w.db.session.get(w.InOrder, back).items[0].source_sales_order_item_id == line
        else:
            def form(path, tag, **data):
                result = document_post(client, path, data=data, headers={'X-Idempotency-Key': f'sub-{i}-{tag}'})
                assert result.status_code == 200 and result.json['status'] == 'success', result.json
                return result.json
            order = form('/subcontract/add', 'new', supplier_id=vendor, warehouse_id=wid)['id']
            root = f'/subcontract/{order}'
            form(root+'/item/add', 'fg', material_code='S2-FG', quantity=10+i)
            form(root+'/issue', 'raw', material_code='S2-A', quantity=10+i)
            for qty in [4, 6+i]:
                rid = form(root+'/receive', qty, material_code='S2-FG', quantity=qty, price=5)['receive_id']
                if qty == 4:
                    for action in ['revert', 'complete']:
                        resp = document_post(client, f'/subcontract/receive/{rid}/{action}', json={})
                        assert resp.json['status'] == 'success'
                with w.app.app_context():
                    rec = w.db.session.get(w.SubcontractReceive, rid)
                    assert (rec.status, rec.warehouse, rec.subcontract_order_id) == ('completed', name, order)
                    assert [(l.quantity, l.amount) for l in rec.items] == [(qty, qty*5)]
                    rows.append((rec.receive_no, name, qty, qty*5))
    return rows


def _sheet(rows, kind, price):
    header, *data = rows
    wh = header.index('仓库')
    qty = header.index('合格收货量' if kind == 'subcontract_fee' else '数量')
    money = {'supplier': '金额', 'customer': '含税金额', 'subcontract_fee': '加工费金额'}[kind]
    assert any('金额' in h or '单价' in h or '加工费' in h for h in header) == price
    index = 1 if kind == 'subcontract_fee' else 2
    return Counter((r[index], r[wh], float(r[qty]), float(r[header.index(money)]) if price else None)
                   for r in data if len(r) == len(header) and r[index] and r[wh])


@pytest.mark.parametrize('kind', ['supplier', 'customer', 'subcontract_fee'])
def test_statement_warehouse_source_totals_and_download(engineering_case, record_property, kind):
    client, keys = engineering_case
    vendor, _, _, uid, _ = _masters(keys)
    stores = _stores()
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()
    vouchers = _posted(client, keys, vendor, stores, kind)
    record_property('posted', json.dumps(vouchers, ensure_ascii=False))
    assert len(vouchers) == 8
    original = _snapshot()
    key = kind + '_reconciliation'
    api = '/report/api/' + key
    preview = f'/report/{key}/print_preview'
    print_book = f'/report/{key}/print_excel'
    no = 'receive_no' if kind == 'subcontract_fee' else 'order_no'
    for role, actor in [('admin', client), ('warehouse', _second(uid))]:
        assert actor.get(api).status_code == 400
        for price in [False, True]:
            with w.app.app_context():
                w.set_system_setting('price_dimension_enabled', str(int(price)))
                w.db.session.commit()
            for scope in [*stores, 0]:
                expected = Counter((n, h, q, a if price else None) for n, h, q, a in vouchers
                                   if not scope or stores[scope] == h)
                count = expected.total()
                assert count == (2 if scope else 8)
                filters = dict(warehouse_id=scope, page_size=1, include_prices=1)
                actual = Counter()
                for page in range(1, count+1):
                    response = actor.get(api, query_string=dict(filters, page=page))
                    body = response.json
                    assert response.status_code == 200, (role, scope, body)
                    assert (body['total'], body['total_pages'], body['page']) == (count, count, page)
                    row, = body['data']
                    assert ('amount' in row) == ('price' in row) == price
                    actual[(row[no], row['warehouse'], row['quantity'], row.get('amount'))] += 1
                    sums = body['summary']
                    assert (sums['count'], sums['quantity']) == (count, sum(r[2] for r in expected.elements()))
                    assert ('amount' in sums) == price
                    if price:
                        assert sums['amount'] == sum(r[3] for r in expected.elements())
                assert actual == expected
                export = actor.get(api, query_string=dict(filters, page=2, export='excel'))
                assert export.status_code == 200 and export.data[:2] == b'PK'
                cells = list(load_workbook(BytesIO(export.data), read_only=True, data_only=True).active.values)
                assert _sheet(cells, kind, price) == expected
                printed = actor.get(preview, query_string=dict(filters, page=2))
                assert printed.status_code == 200
                rows = [[cell.get_text(' ', strip=True) for cell in tr.select('td, th')]
                        for tr in BeautifulSoup(printed.data, 'html.parser').select('table tr')]
                assert _sheet(rows[1:], kind, price) == expected
                sheet = actor.get(print_book, query_string=dict(filters, page=2))
                assert sheet.status_code == 200 and sheet.data[:2] == b'PK'
                printable = list(load_workbook(BytesIO(sheet.data), read_only=True, data_only=True).active.values)
                assert _sheet(printable[1:], kind, price) == expected
                record_property('reconciled', json.dumps([role, price, key, scope, list(actual.elements()), sums],
                                                         ensure_ascii=False))
    with w.app.app_context():
        w.db.session.get(w.User, uid).role = 'purchase' if kind == 'customer' else 'sales'
        w.db.session.commit()
    denied = _second(uid)
    for path in (api+'?warehouse_id=0', api+'?warehouse_id=0&export=excel', preview+'?warehouse_id=0',
                 print_book+'?warehouse_id=0'):
        result = denied.get(path, headers={'X-Requested-With': 'XMLHttpRequest'})
        if path.startswith(preview):
            assert (result.status_code, result.location) == (302, '/')
        else:
            assert result.status_code == 403 and result.json['status'] == 'error'
        assert not result.data.startswith(b'PK')
        assert all(n.encode() not in result.data for n, *_ in vouchers)
    assert _snapshot() == original
