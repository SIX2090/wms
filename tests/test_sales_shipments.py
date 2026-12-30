"""Delivery register: real role, source, receipt, pricing and isolation checks."""
from datetime import date
from uuid import uuid4

import pytest
import app as w
from tests.test_menu_document_regressions import menu_documents, soup  # noqa: F401

URL = '/sales/shipments'


@pytest.fixture
def shipped(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1')
        orders = [w.db.session.get(w.OutOrder, i) for i in ids['out_order']['销售出库']]
        for order in orders:
            order.status = 'completed'
        w.db.session.get(w.Customer, ids['customer']).address = '客户路8号'
        w.db.session.get(w.Warehouse, ids['warehouses'][0]).location = '发货路3号'
        w.db.session.commit()
        notes = [dict(source_id=o.id, number=o.order_no, customer=o.customer,
                      destination='分站' + str(i)) for i, o in enumerate(orders)]
    payload = dict(key=uuid4().hex, shipped_on=date.today().isoformat(), carrier='跨越速运',
                   waybill='KY123', origin='发货路3号', freight='913.47', notes=notes)
    return clients, ids, payload


def test_register_sales_shipment_routes(shipped):
    clients, ids, data = shipped
    c = clients('warehouse')
    page = soup(c.get(URL))
    menu = page.select_one('a.flyout-link[href="/sales/outbound_selection"]')
    assert menu.find_next_sibling('a')['href'] == URL
    assert page.find('a', href=URL + '/new').get_text(strip=True) == '新增'
    assert page.find('a', href=URL + '/new?pick=1').get_text(strip=True) == '选择送货单下推'
    note = data['notes'][0]
    url = URL + '/new?source_id=' + str(note['source_id'])
    for path in ['/out_order/' + str(note['source_id']), '/sales/outbound']:
        assert soup(c.get(path)).find('a', href=url)
    form = c.get(url).get_data(as_text=True)
    assert '发货路3号' in form and '客户路8号' in form and note['number'] in form
    assert c.get(URL + '/new?source_id=0').status_code == 400
    assert c.get(URL + '/new?source_id=' + str(ids['out_order']['领料单'][0])).status_code == 400


def test_sales_shipment_sources(shipped):
    clients, ids, data = shipped
    c = clients('sales')
    rows = c.get(URL + '/sources?q=菜单客户').get_json()
    assert rows['total'] == 2 and rows['total_pages'] == rows['page'] == 1
    assert rows['page_size'] > 1
    assert {row['warehouse'] for row in rows['data']} == {'菜单甲仓', '菜单乙仓'}
    assert {row['number'] for row in rows['data']} == {n['number'] for n in data['notes']}
    with w.app.app_context():
        w.db.session.get(w.OutOrder, data['notes'][1]['source_id']).status = 'pending'
        w.db.session.commit()
    assert c.get(URL + '/sources').get_json()['total'] == 1
    assert c.post(URL + '/save', json=data).status_code == 400
    assert 'KY123' not in c.get(URL).get_data(as_text=True)


def test_sales_shipment_save(shipped):
    clients, ids, data = shipped
    c = clients('sales')
    data['notes'][0]['returned_on'] = data['shipped_on']
    data['signed'] = True
    result = c.post(URL + '/save', json=data)
    assert result.status_code == 200, result.get_data(as_text=True)
    record_id = result.get_json()['data']['id']
    page = soup(c.get(URL + '?receipt=pending&q=KY123'))
    assert page.get_text().count('913.47') == 1
    assert '已签收' in page.text and '未签回' in page.text and '已签回' in page.text
    assert 'KY123' not in soup(c.get(URL + '?receipt=returned')).text
    assert c.post(URL + '/save', json=data).status_code == 409
    assert c.post(URL + '/save', json=dict(data, key=uuid4().hex, waybill=' ky123 ')).status_code == 409
    data.update(id=record_id, version=1)
    data['notes'][1]['returned_on'] = data['shipped_on']
    assert c.post(URL + '/save', json=data).status_code == 200
    assert clients('warehouse').post(URL + '/save', json=data).status_code == 409
    assert 'KY123' not in soup(c.get(URL + '?receipt=pending')).text
    assert 'KY123' in soup(c.get(URL + '?receipt=returned&q=' + data['notes'][1]['number'])).text
    split = dict(data, id=None, version=None, key=uuid4().hex, waybill='KY456', notes=data['notes'][:1])
    assert c.post(URL + '/save', json=split).status_code == 200
    history = soup(c.get(URL + '?source_id=' + str(data['notes'][0]['source_id'])))
    assert 'KY456' in history.text and 'KY123' in history.text
    assert 'KY456' not in soup(c.get(URL + '?source_id=' + str(data['notes'][1]['source_id']))).text
    with w.app.app_context():
        from models import SalesShipment, ShipmentNote
        assert SalesShipment.query.count() == 2 and ShipmentNote.query.count() == 3
        assert w.db.session.get(w.Material, ids['material']).stock == 0
        assert w.OperationLog.query.filter_by(target_type='sales_shipment').count() == 3


def test_sales_shipment_manual_and_visibility(shipped):
    clients, ids, data = shipped
    data['notes'] = [dict(customer='手工客户', number='纸单06', destination='深圳')]
    for role in ('purchase', 'finance'):
        assert clients(role).post(URL + '/save', json=data).status_code == 403
    c = clients()
    for changes in (dict(freight='-1'), dict(freight='0.009'), dict(notes=[]),
                    dict(notes=[dict(customer=' ', destination='深圳')])):
        assert c.post(URL + '/save', json=dict(data, **changes)).status_code == 400
    saved = c.post(URL + '/save', json=data).get_json()['data']
    assert '手工客户' in soup(clients('finance').get(URL + '?q=纸单06')).text
    with w.app.app_context():
        w.set_system_setting('shipment_freight_enabled', '0')
        w.db.session.commit()
    for path in (URL, URL + '/' + str(saved['id'])):
        assert '913.47' not in c.get(path).get_data(as_text=True)
    data.update(id=saved['id'], version=1, freight='1')
    assert c.post(URL + '/save', json=data).status_code == 403
    data.pop('freight')
    assert c.post(URL + '/save', json=data).status_code == 200
    with w.app.app_context():
        from models import SalesShipment
        assert str(w.db.session.get(SalesShipment, saved['id']).freight) == '913.47'


def test_shipment_contract_project(shipped):
    clients, ids, data = shipped
    c = clients('warehouse')
    first, second = data['notes']
    with w.app.app_context():
        order = w.db.session.get(w.OutOrder, second['source_id'])
        order.items[0].contract_no = 'HT-02'
        order.items[0].project_name = '二期工程'
        w.db.session.commit()
    rows = c.get(URL + '/sources?q=二期工程').get_json()
    assert rows['total'] == 1 and rows['data'][0]['contract_no'] == 'HT-02'
    direct = soup(c.get(URL + '/new?source_id=' + str(first['source_id'])))
    assert direct.select_one('#noteRows [name=project_name]')['value'] == '行工程'
    first.update(contract_no='错误合同', project_name='错误工程')
    data['notes'].append(dict(customer='纸单客户', destination='上海', contract_no='HT-03', project_name='三期工程'))
    saved = c.post(URL + '/save', json=data).get_json()['data']
    page = soup(c.get(URL + '?q=HT-03'))
    assert '错误合同' not in page.text and '错误工程' not in page.text
    assert len(page.select('#salesShipmentGroupedTable tbody tr')) == 1
    for tr, pair in zip(page.select('[data-shipment-note]'), [('LINE-C', '行工程'), ('HT-02', '二期工程'),
                                                 ('HT-03', '三期工程')], strict=True):
        assert all(value in tr.text for value in pair)
    assert 'KY123' in soup(c.get(URL + '?q=二期工程')).text
    assert 'KY123' not in soup(c.get(URL + '?q=四期工程')).text
    form = soup(c.get(URL + '/' + str(saved['id'])))
    assert [n['value'] for n in form.select('#noteRows [name=contract_no]')] == ['LINE-C', 'HT-02', 'HT-03']
    with w.app.app_context():
        w.db.session.get(w.OutOrder, first['source_id']).items[0].project_name = '新名称'
        w.db.session.commit()
    data.update(id=saved['id'], version=1)
    first['returned_on'] = data['shipped_on']
    assert c.post(URL + '/save', json=data).status_code == 200
    assert '行工程' in soup(c.get(URL)).text


def test_shipment_multiple_terms_and_paging(shipped):
    clients, ids, data = shipped
    c = clients('sales')
    data['notes'] = data['notes'][:1]
    source = data['notes'][0]['source_id']
    with w.app.app_context():
        order = w.db.session.get(w.OutOrder, source)
        order.contract_no, order.project_name = '单头合同', '单头工程'
        for number, name in [('LINE-C', '行工程'), ('HT-04', '四期工程')]:
            w.db.session.add(w.OutOrderItem(out_order_id=source, material_id=ids['material'], quantity=1,
                                            price=1, amount=1, contract_no=number, project_name=name))
        w.db.session.commit()
    row = c.get(URL + '/sources?q=HT-04').get_json()['data'][0]
    assert row['contract_no'] == 'LINE-C、HT-04' and row['project_name'] == '行工程、四期工程'
    for i in range(31):
        result = c.post(URL + '/save', json=dict(data, key=uuid4().hex, waybill=f'PAGE-{i}'))
        assert result.status_code == 200
    day = data['shipped_on']
    params = dict(q='四期工程', receipt='pending', start=day, end=day, source_id=str(source), embedded='1')
    page = soup(c.get(URL, query_string=params))
    link = page.find('a', string='下一页')['href']
    from urllib.parse import parse_qsl, urlsplit
    assert dict(parse_qsl(urlsplit(link).query)) == dict(params, page='2')
    last = soup(c.get(link))
    assert len(last.select('tbody tr')) == 1
    assert 'PAGE-0' in last.text and 'LINE-C、HT-04' in last.text and '行工程、四期工程' in last.text


def test_shipment_platform_profiles_are_account_scoped(shipped):
    clients, ids, data = shipped

    def profile(c):
        page = soup(c.get(URL + '/new'))
        panel = page.select_one('#shipmentPlatforms')
        assert {b['data-platform'] for b in panel.select('button[type=button]')} == {'hll', 'kye'}
        assert page.select_one('dialog#platformPreview #applyPlatform')
        key = panel['data-profile']
        assert len(key) == 64 and key.isalnum()
        return key

    warehouse = profile(clients('warehouse'))
    assert warehouse == profile(clients('warehouse'))
    assert warehouse != profile(clients('sales'))
    for role in ('finance', 'purchase'):
        denied = clients(role).get(URL + '/new', headers={'Accept': 'application/json'})
        assert denied.status_code == 403 and b'data-profile' not in denied.data
    assert clients('finance').get(URL + '/new').status_code == 403
    redirect = clients('purchase').get(URL + '/new')
    assert redirect.status_code == 302 and redirect.location == '/'


def test_sales_shipment_kye(shipped, monkeypatch):
    from services import kye_api
    clients, _, _ = shipped
    warehouse = clients('warehouse')
    url = URL + '/kye'
    page = soup(warehouse.get(URL + '/new'))
    assert page.select_one('#kyeLookup')['data-url'] == url
    called = []
    bill = 'KY1234567890123'

    def lookup(number, *, show_price):
        called.append((number, show_price))
        return dict(waybill=number, origin='起点', destination='终点')

    monkeypatch.setattr(kye_api, 'query_kye_shipment', lookup)
    monkeypatch.setattr(kye_api, 'query_kye_receipts', lambda n: dict(files=['https://photo.ky-express.com/a']))
    from services import runtime_status
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: True)
    assert warehouse.post(url, json=dict(waybill=bill)).status_code == 503
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: False)
    for payload in ({}, {'waybill': '坏单号'}, {'waybill': bill, 'customerCode': '123'},
                    {'waybill': bill, 'action': 'save'}, {'waybill': bill, 'show_price': True}):
        assert warehouse.post(url, json=payload).status_code == 400
    for role in ('purchase', 'finance', 'production'):
        assert clients(role).post(url, json=dict(waybill=bill)).status_code == 403
    assert not called
    result = warehouse.post(url, json=dict(waybill='  ' + bill.lower()))
    assert result.status_code == 200 and result.json['data']['origin'] == '起点'
    assert 'no-store' in result.headers['Cache-Control']
    assert called == [(bill, True)]
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    assert clients('sales').post(url, json=dict(waybill=bill)).status_code == 200
    assert called[-1] == (bill, False)
    assert warehouse.post(url, json=dict(waybill=bill, action='receipt')).json['data']['files']
    with w.app.app_context():
        from models import SalesShipment
        assert SalesShipment.query.count() == 0


def test_pending_shipment_fee(shipped):
    clients, _, data = shipped
    c = clients('warehouse')
    paid = dict(data, waybill='KY012340', freight='0')
    assert c.post(URL + '/save', json=paid).status_code == 200
    pending = dict(data, waybill='KY012341', key=uuid4().hex, freight=None)
    record = c.post(URL + '/save', json=pending).json['data']
    path = URL + '?pending_fee=1'
    page = soup(c.get(path))
    assert 'KY012341' in page.text and 'KY012340' not in page.text
    assert page.select_one('[name=pending_fee][checked]')
    with w.app.app_context():
        w.set_system_setting('shipment_freight_enabled', '0')
        w.db.session.commit()
    hidden = soup(c.get(path))
    assert not hidden.select_one('[name=pending_fee]')
    assert 'KY012341' in hidden.text and 'KY012340' in hidden.text
    with w.app.app_context():
        w.set_system_setting('shipment_freight_enabled', '1')
        w.db.session.commit()
    pending.update(id=record['id'], version=1, freight='165.50', signed=True)
    assert c.post(URL + '/save', json=pending).status_code == 200
    assert 'KY012341' not in soup(c.get(path)).text
    assert '165.50' in soup(c.get(URL + '?receipt=pending')).text
    # 收回单前运费可能调整，经办人在同一笔记录上重新核对。
    pending.update(version=2, freight='178.25')
    assert c.post(URL + '/save', json=pending).status_code == 200
    updated = soup(c.get(URL + '?receipt=pending'))
    matches = [tr for tr in updated.select('#salesShipmentGroupedTable tbody tr')
               if 'KY012341' in tr.get_text()]
    assert len(matches) == 1 and matches[0].select_one('[data-column-key=freight]').text == '178.25'
    assert '165.50' not in updated.text
    with w.app.app_context():
        from models import SalesShipment
        assert SalesShipment.query.filter_by(waybill='KY012341').one().id == record['id']


def test_finance_read_only_shipment_menu(shipped):
    clients,_,_=shipped
    home=soup(clients('finance').get('/'))
    assert home.select_one('a.flyout-link[href="/sales/shipments"]')
    assert not home.select_one('a[href="/sales/shipments/new"]')
    assert clients('finance').get(URL+'/new').status_code == 403
