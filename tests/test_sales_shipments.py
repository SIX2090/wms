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
        w.set_system_setting('price_dimension_enabled', '0')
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
