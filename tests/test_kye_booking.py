"""普通速运预约，合成发货单，断网验证。"""
from datetime import datetime, timedelta
from pathlib import Path
import subprocess

import pytest
from uuid import uuid4
from bs4 import BeautifulSoup
from tests.test_sales_shipments import URL, shipped, menu_documents, w  # noqa: F401

SEND = URL + '/kye/booking'
TRACK = URL + '/kye/track'
DIRECT = URL + '/kye/order'
CONTACTS = URL + '/kye/addresses'


def test_kye_input_helpers():
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
global.window = {};
require('./app/static/js/pages/kye-input.js');
const {parse,measure} = window.kyeInput;
const address = '广东省示例市甲区模拟路12号';
const expected = {person:'王小明', phone:'13800001111', address};
assert.deepEqual(parse('王小明，138 0000 1111，'+address),expected);
assert.deepEqual(parse(address+' 王小明收 13800001111'),expected);
assert.deepEqual(parse('收件人：王小明\n联系电话：13800001111\n详细地址：'+address),expected);
assert.equal(parse('王小明 0752-1234567 '+address).phone,'0752-1234567');
assert.equal(parse(address+' 13800001111').person,'');
assert.equal(parse('13800001111 13900001111 '+address),null);
assert.equal(parse('王小明 '+address),null);
assert.deepEqual(measure([[100,100,100,2],[50,50,50,1]]),{count:3,raw:2.125,volume:2.13});
assert.equal(measure([[10,20,20,1],[10,20,20,1]]).volume,0.01);
assert.equal(measure([[1,1,1,1]]).volume,0);
"""], cwd=Path(__file__).resolve().parents[1], check=True)


def test_booking_contacts_and_repeat(booking):
    c, clients, _, _, _, _, calls = booking
    data = dict(direct_request(booking), order_name='下单甲', order_mobile='13900001111',
                contact_name='仓库乙', contact_phone='13800002222', driver_remark='取件前联系',
                provider='10')
    for change in [dict(order_name=''), dict(order_mobile='1234'), dict(contact_phone=''),
                   dict(contact_name=''), dict(provider='30'), dict(driver_remark='长' * 151)]:
        assert c.post(DIRECT, json=dict(data, **change)).status_code == 400
    assert not calls
    assert c.post(DIRECT, json=data).status_code == 200
    item = calls[0]['orderInfos'][0]
    sender = item['preWaybillDelivery']
    assert sender['orderName'] == '下单甲' and sender['orderMobile'] == data['order_mobile']
    assert sender['contactName'] == '仓库乙' and sender['contactPhone'] == data['contact_phone']
    assert sender['mobile'] == data['sender_phone']
    assert item['driverRemark'] == '取件前联系' and item['receiptProvider'] == '10'
    for query in ['role=order&q=1111', 'role=order&q=13900001111', 'role=sender&q=0002',
                  'role=contact&q=2222', 'pay=10', 'scope=mine']:
        assert 'KY1234567890' in c.get(TRACK + '?' + query).text
    for query in ['role=sender&q=1111', 'role=order&q=0002', 'pay=20']:
        assert 'KY1234567890' not in c.get(TRACK + '?' + query).text
    assert 'KY1234567890' not in clients('sales').get(TRACK + '?scope=mine').text
    url = SEND + '?repeat=' + item['orderId']
    page = BeautifulSoup(c.get(url).data, 'html.parser')
    assert page.select_one('#kyeBooking')['data-key'] != data['key']
    assert page.select_one('[name=recipient]')['value'] == data['recipient']
    assert page.select_one('[name=origin]').text == data['origin']
    for field in ['pickup', 'order_mobile', 'order_name']:
        assert not page.select_one('[name=' + field + ']').get('value')
    assert not page.select_one('#confirmBooking[checked]')
    assert c.get(SEND + '?repeat=' + uuid4().hex).status_code == 404
    assert len(calls) == 1
    contacts = c.post(CONTACTS, json=dict(side='receive', action='history')).json['data']
    assert contacts['total'] == 1 and contacts['rows'][0]['phone'] == data['phone']
    assert c.post(CONTACTS, json=dict(side='send', action='history', q=data['recipient'])).json['data']['total'] == 0


def test_history_addresses(booking, monkeypatch):
    from models import KyeWaybill
    from services import kye_enterprise
    c, _, _, _, _, _, calls = booking
    data = direct_request(booking)
    data.update(receipt=20, provider='10', requirements=[])
    assert c.post(DIRECT, json=data).status_code == 200
    item = calls[0]['orderInfos'][0]
    assert 'receiptProvider' not in item and 'driverRemark' not in item
    assert 'contactPhone' not in item['preWaybillDelivery'] and 'orderMobile' not in item['preWaybillDelivery']
    with w.app.app_context():
        scope = kye_enterprise._settings()[0]
        for i in range(12):
            w.db.session.add(KyeWaybill(scope=scope if i < 11 else 'other', waybill=f'KY4440000{i}',
                pickup=datetime.now(), sender='不带寄方手机', recipient=f'历史收件人{i}',
                origin='寄货地', destination='送达路', phone='13800000001', channel='系统对接', transport='已签收'))
        w.db.session.commit()
    query = dict(action='history', side='receive', q='历史收件人')
    result = c.post(CONTACTS, json=query).json['data']
    assert result['total'] == 11 and result['total_pages'] == 2 and len(result['rows']) == 10
    assert len(c.post(CONTACTS, json=dict(query, page=2)).json['data']['rows']) == 1
    assert c.post(CONTACTS, json=dict(query, side='send', q='寄货地')).json['data']['total'] == 0
    monkeypatch.setenv('WMS_KYE_ENV', 'production')
    monkeypatch.setenv('WMS_KYE_ORDER_ENV', 'production')
    assert c.get(SEND + '?repeat=' + item['orderId']).status_code == 404
    assert not c.post(CONTACTS, json=dict(query, q='')).json['data']['total']
    assert len(calls) == 1


def test_sales_logistics_addresses(booking):
    c, clients, _, _, _, _, calls = booking
    args = dict(side='send', action='save', person='测试联系人', phone='13800003333',
                address='合成地址一号', company='示例甲')
    assert clients('finance').post(CONTACTS, json=args).status_code in (302, 403)
    assert c.post(CONTACTS, json=dict(args, phone='错误号码')).status_code == 400
    assert c.post(CONTACTS, json=args).status_code == 200
    assert c.post(CONTACTS, json=args).status_code == 409
    query = dict(side='send', action='list', q='示例')
    result = c.post(CONTACTS, json=query).json['data']
    assert result['total'] == result['total_pages'] == 1
    assert c.post(CONTACTS, json=dict(query, side='receive')).json['data']['total'] == 0
    other = clients('sales')
    assert other.post(CONTACTS, json=query).json['data']['total'] == 0
    remove = dict(side='send', action='remove', id=result['rows'][0]['id'])
    assert other.post(CONTACTS, json=remove).status_code == 404
    assert c.post(CONTACTS, json=remove).status_code == 200
    assert c.post(CONTACTS, json=query).json['data']['total'] == 0
    assert not calls


def test_query_kye_paper(booking, monkeypatch):
    from services import kye_api
    c, _, _, _, _, key, _ = booking
    bill = 'KY1234567890'
    response = dict(waybillNumber=bill, receiptFlag='10', receiptWaybillNumber='KY99887766',
                    exteriorRouteList=[dict(id=100, routeStep='签收完毕', uploadDate='2026-12-23 12:00:00')])

    def mock(self, method, payload):
        assert method == 'open.api.openCommon.getReceiptAreaAndHandler'
        assert payload == {'waybillNumber': bill}
        return response

    monkeypatch.setattr(kye_api._Client, '_call', mock)
    def read():
        return c.post(URL + '/kye', json=dict(waybill=bill, action='paper'))
    result = read().json['data']
    assert result['number'] == 'KY99887766' and result['signed_at'] == '2026-12-23 12:00:00'
    assert '签收完毕' in result['events'][0]
    response.update(receiptWaybillNumber='')
    assert not read().json['data']['signed_at']
    response.update(receiptFlag='30')
    assert '照片' in read().json['data']['status']
    response.update(waybillNumber='KY1234567899')
    assert read().status_code == 502
    def denied(self, method, payload):
        raise kye_api.KyePermissionError('10108')
    monkeypatch.setattr(kye_api._Client, '_call', denied)
    failed = read()
    assert failed.status_code == 502 and '10108' in failed.json['msg']
    assert 'data' not in failed.json
    with w.app.app_context():
        row = w.db.session.get(w.SalesShipment, key)
        assert not row.signed and not row.notes[0].returned_on


def direct_request(booking):
    _, _, _, form, data, _, _ = booking
    note = data['notes'][0]
    return dict(form, key=uuid4().hex, origin=data['origin'], payment='月结',
                destination=note['destination'], phone=note['phone'], customer='合成收货公司', sources=[])


@pytest.mark.parametrize('mode', ['direct', 'existing', 'source'])
def test_booking_insurance(booking, mode):
    c, _, path, form, old, _, calls = booking
    body = dict(form) if mode == 'existing' else direct_request(booking)
    if mode == 'source':
        note = old['notes'][0]
        body.update(customer=note['customer'], sources=[{k:note[k] for k in ('source_id', 'number')}], split=True)
    page = BeautifulSoup(c.get(path.replace('/order', '/booking') if mode == 'existing' else SEND).data, 'html.parser')
    assert not page.select_one('[name=insured]').has_attr('checked')
    assert page.select_one('[name=insurance_value][disabled]')
    body.update(insured=True, insurance_value='1234.56')
    url = path if mode == 'existing' else DIRECT
    assert c.post(url, json=body).status_code == 200
    item = calls[0]['orderInfos'][0]
    assert item['insuranceValue'] == 1234.56 and item['receiptFlag'] == 10
    assert c.post(url, json=body).status_code == 409 and len(calls) == 1
    assert '1234.56' in c.get(TRACK).text
    lookup = dict(action='records', waybill='KY1234567890')
    assert c.post(URL+'/kye', json=lookup).json['data']['orders'][0]['insurance_value'] == '1234.56'
    repeat = BeautifulSoup(c.get(SEND+'?repeat='+item['orderId']).data, 'html.parser')
    assert not repeat.select_one('[name=insured]').has_attr('checked')
    assert not repeat.select_one('[name=insurance_value]').get('value')
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    assert '1234.56' not in c.get(TRACK).text
    assert '1234.56' not in c.post(URL+'/kye', json=lookup).text


def test_booking_insurance_validation(booking):
    c, _, _, _, _, _, calls = booking
    data = direct_request(booking)
    for bad in [None, '', False, True, '0', '-1', '0.001', '1.234', 'NaN', 'Infinity', '1e6', '10000000000']:
        response = c.post(DIRECT, json=dict(data, insured=True, insurance_value=bad))
        assert response.status_code == 400 and '保价' in response.json['msg']
    assert c.post(DIRECT, json=dict(data, insured=False, insurance_value=1)).status_code == 400
    assert not calls
    assert c.post(DIRECT, json=dict(data, insured=False)).status_code == 200
    assert 'insuranceValue' not in calls[0]['orderInfos'][0]


def test_kye_track_records(booking, monkeypatch):
    from services import runtime_status, kye_enterprise
    from models import KyeWaybill
    c, clients, _, _, _, _, calls = booking
    assert c.post(DIRECT, json=direct_request(booking)).status_code == 200
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: True)
    body = dict(action='records', waybill='ky1234567890')
    with w.app.app_context():
        for scope, name in [(kye_enterprise._settings()[0], '已同步甲'), ('another', '无关乙')]:
            w.db.session.add(KyeWaybill(scope=scope, waybill='KY1234567890', pickup=datetime.now(),
                sender=name, recipient='接收人', origin='东区', destination='西区',
                phone='13800000009', channel='非系统对接', transport='已签收'))
        w.db.session.commit()
    res = c.post(URL+'/kye', json=body)
    assert res.status_code == 200 and 'no-store' in res.headers['Cache-Control']
    result = res.json['data']
    assert result['waybill'] == 'KY1234567890' and result['enterprise']['sender'] == '已同步甲'
    assert result['orders'][0]['recipient'] == '测试收方' and result['orders'][0]['sandbox']
    assert not result['shipments'] and '无关乙' not in str(result)
    assert clients('finance').post(URL+'/kye', json=body).status_code in (302, 403)
    assert len(calls) == 1


def test_kye_track_filters(booking):
    c, _, path, form, data, _, calls = booking
    assert c.post(path, json=form).status_code == 200
    note = data['notes'][0]
    for q in ['测试收方', '测试寄方', '合成街', note['number'], note['customer'], form['sender_phone'], form['goods']]:
        assert 'KY1234567890' in c.get(TRACK, query_string={'q':q, 'receipt':'pending'}).text
    assert 'KY1234567890' in c.get(TRACK + '?receipt=missing').text
    for filters in [{'q':'不存在的地址'}, {'receipt':'returned'}, {'receipt':'unbound'},
                    {'receipt':'archived'}, {'q':'%'}]:
        assert 'KY1234567890' not in c.get(TRACK, query_string=filters).text
    assert c.get(TRACK+'?receipt=bogus').status_code == 400
    assert len(calls) == 1


def test_track_dispatch_dates_and_state(booking):
    from models import KyeDispatch
    c, _, _, _, _, _, calls = booking
    data = direct_request(booking)
    assert c.post(DIRECT, json=data).status_code == 200
    day = datetime.now().date() - timedelta(days=2)
    with w.app.app_context():
        parcel = KyeDispatch.query.one()
        parcel.created_at = datetime.combine(day, datetime.max.time())
        w.db.session.commit()
    args = dict(period='custom', start=str(day), end=str(day), role='recipient', q=data['phone'][-4:],
                state='已下单')
    result = c.get(TRACK, query_string=args)
    assert result.status_code == 200 and 'KY1234567890' in result.text
    for diff in [dict(state='结果待核'), dict(role='sender'), dict(receipt='missing'),
                 dict(start=str(day + timedelta(days=1)), end=str(day + timedelta(days=1))),
                 dict(start=str(day - timedelta(days=1)), end=str(day - timedelta(days=1)))]:
        result = c.get(TRACK, query_string=dict(args, **diff))
        assert result.status_code == 200 and 'KY1234567890' not in result.text
    for diff in [dict(start=''), dict(end='wrong'), dict(end='2999-01-01'), dict(state='运输中'),
                 dict(start=str(day + timedelta(days=1)))]:
        assert c.get(TRACK, query_string=dict(args, **diff)).status_code == 400
    assert len(calls) == 1


def test_track_customer_pagination(booking):
    from models import KyeDispatch
    c, _, _, _, _, _, calls = booking
    data = direct_request(booking)
    assert c.post(DIRECT, json=data).status_code == 200
    with w.app.app_context():
        original = KyeDispatch.query.one()
        for i in range(20):
            w.db.session.add(KyeDispatch(request_key=uuid4().hex, order_no=uuid4().hex,
                waybill=f'KY88888000{i:02}', customer=original.customer, state=original.state,
                environment=original.environment, operator_id=original.operator_id, details=original.details))
        w.db.session.commit()
    first = BeautifulSoup(c.get(TRACK, query_string=dict(q=data['customer'], receipt='unbound',
        scope='mine', pay='10', state='已下单', period='custom', start='2020-01-01',
        end=str(datetime.now().date()))).data, 'html.parser')
    link = first.select_one('#localOrders a[href*="page=2"]')['href']
    assert 'receipt=unbound' in link and 'scope=mine' in link and 'pay=10' in link
    assert 'start=2020-01-01' in link and 'period=custom' in link and 'state=' in link
    second = BeautifulSoup(c.get(link).data, 'html.parser')
    assert len(first.select('#localOrders [data-track]')) == 20
    assert len(second.select('#localOrders [data-track]')) == 1
    assert len({e['data-track'] for page in (first, second) for e in page.select('#localOrders [data-track]')}) == 21
    assert len(calls) == 1


def test_sales_logistics_booking(booking):
    c, clients, _, _, _, key, calls = booking
    for path in [SEND, TRACK, f'{URL}/{key}/kye/booking']:
        assert clients('finance').get(path).status_code in (302, 403)
    page = BeautifulSoup(c.get(URL).data, 'html.parser')
    for path in [SEND, TRACK]:
        assert page.select_one(f'a.flyout-link[href="{path}"]')
    assert page.select_one(f'a[href="{URL}/{key}/kye/booking"]')
    form = BeautifulSoup(c.get(SEND).data, 'html.parser')
    for field in ('sender', 'sender_phone', 'origin', 'recipient', 'phone', 'destination', 'goods', 'packages'):
        assert form.select_one(f'#kyeBooking [name="{field}"][required]')
    assert not form.select_one('#billPeriod')
    assert '选择送货单' in form.get_text()
    assert len(form.select('#kyeBooking [data-paste]')) == 2
    assert form.select_one('#parcelMeasure') and form.select_one('[data-after="60"]')
    existing = BeautifulSoup(c.get(f'{URL}/{key}/kye/booking').data, 'html.parser')
    assert not existing.select('[data-paste], #pasteAddress')
    assert existing.select_one('[name="phone"][readonly]')['value'] == '13800000001'
    assert not calls


def test_sales_logistics_track(booking):
    c, _, _, _, _, _, calls = booking
    track = BeautifulSoup(c.get(TRACK).data, 'html.parser')
    assert track.select_one('#billPeriod [selected]')['value'] == '30'
    dialog = track.select_one('#verifyBooking')
    assert dialog.select_one('form[method="dialog"][aria-describedby="verifyWarning"]')
    assert '查询被拒或调价未决不能认定失败' in dialog.select_one('#verifyWarning').get_text()
    assert track.select_one('#kyeReceipts') and not track.select_one('#kyeBooking')
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    assert 'billPeriod' not in c.get(TRACK).text
    assert 'kyeReceipts' in c.get(TRACK).text
    assert not calls


def test_sales_logistics_bind(booking):
    from models import KyeDispatch
    c, clients, _, _, original, _, calls = booking
    data = direct_request(booking)
    assert clients('finance').post(DIRECT, json=data).status_code in (302, 403)
    for diff in [dict(confirm=False), dict(phone='****'), dict(environment='production'),
                 dict(waybill='KY123456'), dict(destination=''), dict(payment='现金'), dict(version=2)]:
        assert c.post(DIRECT, json=dict(data, **diff)).status_code in (400, 403)
    assert not calls
    with w.app.app_context():
        assert not w.SalesShipment.query.filter_by(request_key=data['key']).first()
        assert not KyeDispatch.query.count()
    result = c.post(DIRECT, json=data)
    assert result.status_code == 200
    assert result.json['data']['state'] == '已下单'
    assert result.json['data']['waybill'] == 'KY1234567890'
    assert c.post(DIRECT, json=data).status_code == 409
    assert len(calls) == 1
    item = calls[0]['orderInfos'][0]
    assert item['preWaybillPickup']['person'] == data['recipient']
    assert item['preWaybillDelivery']['person'] == data['sender']
    assert item['preWaybillPickup']['mobile'] == data['phone']
    with w.app.app_context():
        assert not w.SalesShipment.query.filter_by(request_key=data['key']).first()
        parcel = KyeDispatch.query.one()
        assert parcel.waybill == 'KY1234567890' and not parcel.shipment_id
        assert 'paymentCustomer' not in parcel.details
        bind = f'{URL}/kye/dispatch/{parcel.id}/bind'
    assert 'KY1234567890' not in c.get(URL).text
    assert 'KY1234567890' in c.get(TRACK).text
    assert 'KY1234567890' in c.get(TRACK + '?q=0002&period=30').text
    assert 'KY1234567890' not in c.get(TRACK + '?q=0001&period=year').text
    assert c.post(URL + '/save', json=dict(original, key=uuid4().hex, waybill='KY1234567890')).status_code == 409
    note = original['notes'][0]
    payload = dict(order_no=item['orderId'], customer=note['customer'], split=True,
                   sources=[{k:note[k] for k in ('source_id','number')}])
    assert clients('finance').post(bind, json=payload).status_code in (302, 403)
    for diff in [dict(sources=[]), dict(customer='伪造'), dict(split=False)]:
        assert c.post(bind, json=dict(payload, **diff)).status_code == 400
    assert c.post(bind, json=payload).status_code == 409
    payload['review'] = c.post(bind, json=dict(payload, preview=True)).json['data']['review']
    assert c.post(bind, json=payload).status_code == 409
    payload['confirmed'] = True
    result = c.post(bind, json=payload)
    assert result.status_code == 200
    assert c.post(bind, json=payload).status_code == 409 and len(calls) == 1
    with w.app.app_context():
        row = w.SalesShipment.query.filter_by(request_key=data['key']).one()
        assert row.waybill == 'KY1234567890' and row.freight is None and not row.signed
        assert row.notes[0].customer == note['customer'] and row.notes[0].source_id == note['source_id']
        assert row.bookings[0].order_no == item['orderId']
        assert KyeDispatch.query.one().shipment_id == row.id
    assert 'KY1234567890' in c.get(result.json['data']['url']).text
    rows = BeautifulSoup(c.get(TRACK).data, 'html.parser').select('#localOrders tbody tr')
    assert len(rows) == 1 and item['orderId'] in rows[0].text and not rows[0].select_one('[data-bind]')


def test_create_booking_shipment(booking, monkeypatch):
    from services import kye_api
    c, _, _, _, original, _, calls = booking
    data = direct_request(booking)
    note = original['notes'][0]
    source = {k:note[k] for k in ('source_id', 'number')}
    data.update(customer=note['customer'], sources=[source])
    assert c.post(DIRECT, json=dict(data, customer='错误客户')).status_code == 400
    assert c.post(DIRECT, json=dict(data, sources=[source, source])).status_code == 400
    assert c.post(DIRECT, json=dict(data, sources=[dict(source, number='错误单号')])).status_code == 400
    assert c.post(DIRECT, json=data).status_code == 400
    assert not calls

    def timeout(self, method, payload):
        calls.append(payload)
        raise kye_api.KyeTimeout('timeout')

    monkeypatch.setattr(kye_api._Client, '_call', timeout)
    data['split'] = True
    assert c.post(DIRECT, json=data).json['data']['state'] == '结果待核'
    assert c.post(DIRECT, json=data).status_code == 409 and len(calls) == 1
    with w.app.app_context():
        row = w.SalesShipment.query.filter_by(request_key=data['key']).one()
        assert row.notes[0].source_id == note['source_id'] and row.bookings[0].active
        assert not row.waybill


def test_book_dispatch(booking, monkeypatch):
    from models import KyeDispatch
    from services import kye_api
    c, _, _, _, _, _, calls = booking
    data = direct_request(booking)
    def timeout(self, method, payload):
        calls.append(payload)
        raise kye_api.KyeTimeout('timeout')
    monkeypatch.setattr(kye_api._Client, '_call', timeout)
    assert c.post(DIRECT, json=data).json['data']['state'] == '结果待核'
    assert c.post(DIRECT, json=data).status_code == 409 and len(calls) == 1
    with w.app.app_context():
        parcel = KyeDispatch.query.one()
        assert not parcel.shipment_id and not parcel.waybill
        assert not w.SalesShipment.query.filter_by(request_key=data['key']).first()
        number = parcel.order_no
    assert number in c.get(TRACK).text and number not in c.get(URL).text


def test_submit_order(booking):
    c, _, _, _, original, _, calls = booking
    data = direct_request(booking)
    note = original['notes'][0]
    data.update(customer=note['customer'], sources=[{k:note[k] for k in ('source_id', 'number')}],
                split=True, payment='到付')
    result = c.post(DIRECT, json=data)
    assert result.status_code == 200 and result.json['data']['state'] == '已下单'
    assert c.post(DIRECT, json=data).status_code == 409
    assert len(calls) == 1 and 'paymentCustomer' not in calls[0]['orderInfos'][0]
    assert 'KY1234567890' in c.get(URL).text
    with w.app.app_context():
        row = w.SalesShipment.query.filter_by(request_key=data['key']).one()
        assert row.notes[0].number == note['number'] and row.payment == '到付'
        assert row.bookings[0].waybill == row.waybill


@pytest.fixture
def booking(shipped, monkeypatch):
    from services import kye_api, runtime_status

    clients, _, data = shipped
    for k in ('APP_KEY', 'APP_SECRET', 'CUSTOMER_CODE', 'PLATFORM_FLAG'):
        monkeypatch.setenv('WMS_KYE_' + k, 'fixture')
    monkeypatch.setenv('WMS_KYE_ENV', 'sandbox')
    monkeypatch.setenv('WMS_KYE_ORDER_ENV', 'sandbox')
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: False)
    data.update(waybill='', freight=None, payment='月结', notes=data['notes'][:1])
    data['notes'][0].update(phone='13800000001', destination='测试省测试市甲区合成街8号')
    client = clients('warehouse')
    key = client.post(URL + '/save', json=data).get_json()['data']['id']
    path = f'{URL}/{key}/kye/order'
    form = dict(version=1, environment='sandbox', confirm=True, sender='测试寄方', sender_phone='13800000002',
                recipient='测试收方', service=20, goods='配件', packages=2, weight='5.20', volume=None,
                pickup=(datetime.now() + timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M'),
                receipt=10, receipt_count=1, requirements=['10'])
    calls = []

    def simulate(self, method, payload):
        assert self.env == 'sandbox' and method == 'open.api.openCommon.batchOrder'
        calls.append(payload)
        item = payload['orderInfos'][0]
        return dict(success=[dict(orderId=item['orderId'], waybillNumber='KY1234567890')],
                    failure=[], unconfirm=[])

    monkeypatch.setattr(kye_api._Client, '_call', simulate)
    return client, clients, path, form, data, key, calls


def test_sales_shipment_order(booking):
    client, _, path, form, data, key, calls = booking
    assert client.post(path, json=form).status_code == 200
    assert len(calls) == 1
    payload = calls[0]
    item = payload['orderInfos'][0]
    assert payload['repeatCheck'] == '10' and payload['platformFlag'] == 'fixture'
    assert item['dismantling'] == 10 and item['pickupMode'] == '20'
    assert 'insuranceValue' not in item
    assert item['goodsTime'] == form['pickup'].replace('T', ' ')
    assert item['receiptFlag'] == 10 and item['receiptRequirements'] == ['10']
    assert item['paymentCustomer'] == 'fixture' and item['preWaybillPickup']['mobile'] == '13800000001'
    assert item['preWaybillDelivery']['address'] == data['origin']
    assert client.post(path, json=form).status_code == 409 and len(calls) == 1
    with w.app.app_context():
        row = w.db.session.get(w.SalesShipment, key)
        assert row.waybill == 'KY1234567890' and not row.signed and row.freight is None
        assert not row.notes[0].returned_on
        data.update(id=key, version=row.version, waybill='KY555555555')
    assert client.post(URL + '/save', json=data).status_code == 409
    page = client.get(URL + '?q=' + item['orderId']).get_data(as_text=True)
    assert '已下单' in page and 'KY1234567890' in page and '沙盒' in page


@pytest.mark.parametrize('case', ['timeout', 'pending', 'mismatch', 'mixed', 'empty', 'reject'])
def test_booking_outcome(booking, monkeypatch, case):
    from services import kye_api
    c, _, path, form, _, key, calls = booking

    def simulate(self, method, payload):
        calls.append(payload)
        item = dict(orderId=payload['orderInfos'][0]['orderId'], waybillNumber='KY987654321')
        if case == 'timeout':
            raise kye_api.KyeTimeout('sensitive')
        if case == 'pending':
            return dict(unconfirm=[item])
        if case == 'reject':
            return dict(failure=[dict(orderId=item['orderId'], message='sensitive')])
        if case == 'mixed':
            return dict(failure=[item], success=[item])
        if case == 'mismatch':
            return dict(success=[dict(item, orderId='other')])
        return {}

    monkeypatch.setattr(kye_api._Client, '_call', simulate)
    res = c.post(path, json=form)
    assert res.status_code == 200 and 'sensitive' not in res.get_data(as_text=True)
    state = {'pending': '待确认', 'reject': '下单失败'}.get(case, '结果待核')
    assert state in c.get(URL).get_data(as_text=True)
    with w.app.app_context():
        row = w.db.session.get(w.SalesShipment, key)
        assert not row.waybill and not row.signed
        form.update(version=row.version)
    if case != 'reject':
        assert c.post(path, json=form).status_code == 409 and len(calls) == 1
    else:
        assert c.post(path, json=form).status_code == 200 and len(calls) == 2
        assert calls[0]['orderInfos'][0]['orderId'] != calls[1]['orderInfos'][0]['orderId']


def test_booking_guards(booking, monkeypatch):
    c, clients, path, form, _, _, calls = booking
    assert clients('finance').post(path, json=form).status_code in (302, 403)
    for diff in [dict(confirm=False), dict(packages=0), dict(weight='1.234'),
                 dict(pickup='2000-01-01T13:00'), dict(sender_phone='abc'), dict(service=999),
                 dict(customerCode='forged')]:
        assert c.post(path, json=dict(form, **diff)).status_code == 400
    assert c.post(path, json=dict(form, version=99)).status_code == 409
    assert c.post(path, json=dict(form, environment='production')).status_code == 403
    monkeypatch.delenv('WMS_KYE_ORDER_ENV')
    assert c.post(path, json=form).status_code == 403
    assert not calls


def test_booking_environment(booking, monkeypatch):
    from services import kye_booking
    assert kye_booking.booking_environment() == 'sandbox'
    monkeypatch.setattr(kye_booking.runtime_status, 'external_operations_paused', lambda: True)
    assert not kye_booking.booking_environment()
    c, _, path, form, _, _, calls = booking
    assert c.post(path, json=form).status_code == 403
    assert not calls


def test_book_shipment(booking, monkeypatch):
    from services import kye_api
    c, _, path, form, data, key, calls = booking

    def during_send(self, method, payload):
        # 占位已落盘，即使另一窗口读取了最新版本也不能再次发出订单。
        with w.app.app_context():
            row = w.db.session.get(w.SalesShipment, key)
            assert row.bookings[0].active and row.bookings[0].order_no == payload['orderInfos'][0]['orderId']
            assert 'paymentCustomer' not in row.bookings[0].details
            data.update(id=key, version=row.version)
        calls.append(payload)
        return dict(unconfirm=[dict(orderId=payload['orderInfos'][0]['orderId'], waybillNumber='KY111222333')])

    monkeypatch.setattr(kye_api._Client, '_call', during_send)
    assert c.post(path, json=form).get_json()['data']['state'] == '待确认'
    with w.app.app_context():
        data.update(version=w.db.session.get(w.SalesShipment, key).version, correct_waybill=True, confirm_change=True)
    assert c.post(URL + '/save', json=dict(data, waybill='KY999888777')).status_code == 409
    assert c.post(URL + '/save', json=dict(data, waybill='KY111222333', confirm_change=False)).status_code == 409
    assert c.post(URL + '/save', json=dict(data, waybill='KY111222333')).status_code == 200
    with w.app.app_context():
        row = w.db.session.get(w.SalesShipment, key)
        assert row.waybill == 'KY111222333' and row.bookings[0].state == '人工核实'
        assert not row.signed and row.freight is None and row.bookings[0].active
        form.update(version=row.version)
    assert c.post(path, json=form).status_code == 409 and len(calls) == 1


def test_booking_source_guards(booking):
    c, _, path, form, data, key, calls = booking
    with w.app.app_context():
        row = w.db.session.get(w.SalesShipment, key)
        w.db.session.get(w.OutOrder, row.notes[0].source_id).status = 'pending'
        w.db.session.commit()
    assert c.post(path, json=form).status_code == 400
    assert not calls
    with w.app.app_context():
        row = w.db.session.get(w.SalesShipment, key)
        assert row.version == 1 and not row.bookings


def test_booking_delivery_and_payment(booking):
    c, _, path, form, data, key, calls = booking
    data.update(id=key, version=1, payment='到付')
    data['notes'].append(dict(customer='其他客户', destination='另一个地址', phone='13800000003', number='TEST2'))
    assert c.post(URL + '/save', json=data).status_code == 200
    form.update(version=2, receipt=30)
    assert c.post(path, json=form).status_code == 400 and not calls
    data.update(version=2, notes=data['notes'][:1])
    assert c.post(URL + '/save', json=data).status_code == 200
    assert c.post(path, json=dict(form, version=3)).status_code == 200
    item = calls[0]['orderInfos'][0]
    assert item['payMode'] == 20 and 'paymentCustomer' not in item and item['receiptFlag'] == 30


def test_inflight_prevents_manual_override(booking, monkeypatch):
    from services import kye_api
    c, clients, path, form, data, key, calls = booking
    second = clients('sales')

    def delayed(self, method, payload):
        with w.app.app_context():
            row = w.db.session.get(w.SalesShipment, key)
            data.update(id=key, version=row.version, correct_waybill=True,
                        confirm_change=True, waybill='KY888111222')
        calls.append(second.post(URL + '/save', json=data).status_code)
        return dict(success=[dict(orderId=payload['orderInfos'][0]['orderId'], waybillNumber='KY999888777')])

    monkeypatch.setattr(kye_api._Client, '_call', delayed)
    assert c.post(path, json=form).status_code == 200
    assert calls == [409]
    with w.app.app_context():
        row = w.db.session.get(w.SalesShipment, key)
        assert row.waybill == row.bookings[0].waybill == 'KY999888777'


def _pending(self, method, payload):
    return dict(unconfirm=[dict(orderId=payload['orderInfos'][0]['orderId'], waybillNumber='KY888111222')])


def test_pending_exclusive(booking, monkeypatch):
    from services import kye_api
    c, _, path, form, data, key, _ = booking
    monkeypatch.setattr(kye_api._Client, '_call', _pending)
    assert c.post(path, json=form).json['data']['state'] == '待确认'
    duplicate = dict(data, key=uuid4().hex, carrier='跨越', waybill='ky888111222',
                     notes=[dict(number='OTHER', customer='其他客户', destination='收货路')])
    assert c.post(URL + '/save', json=duplicate).status_code == 409
    with w.app.app_context():
        data.update(id=key, version=w.db.session.get(w.SalesShipment, key).version,
                    correct_waybill=True, confirm_change=True, waybill='KY888111222')
    assert c.post(URL + '/save', json=data).status_code == 200


def _dispatch_info(c, booking):
    from models import KyeDispatch
    req = direct_request(booking)
    result = c.post(DIRECT, json=req)
    assert result.status_code == 200
    with w.app.app_context():
        parcel = KyeDispatch.query.one()
        note = booking[4]['notes'][0]
        body = dict(order_no=parcel.order_no, customer=note['customer'], split=True,
                    sources=[{k: note[k] for k in ('source_id', 'number')}])
        return f'{URL}/kye/dispatch/{parcel.id}/bind', body, req


def test_sales_logistics_verify(booking, monkeypatch):
    from services import kye_api
    c, clients, _, _, _, _, _ = booking
    monkeypatch.setattr(kye_api._Client, '_call', _pending)
    bind, body, _ = _dispatch_info(c, booking)
    page = BeautifulSoup(c.get(TRACK).data, 'html.parser')
    action = page.select_one('#localOrders [data-verify]')
    assert action
    path = action['data-verify']
    proof = dict(order_no=body['order_no'], state='待确认', waybill='KY888111222',
                 outcome='effective', evidence='carrier', confirm=True)
    assert clients('finance').post(path, json=proof).status_code in (302, 403)
    assert c.post(path, json=dict(proof, waybill='KY111111111')).status_code == 409
    assert c.post(path, json=dict(proof, confirm=False)).status_code == 400
    assert c.post(path, json=proof).status_code == 200
    assert c.post(path, json=proof).status_code == 409
    assert bind in c.get(TRACK).text
    assert 'KY888111222' not in c.get(URL).text


def test_linked_contact_restore():
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
let select;
const f = {};
for (const name of ['customer','origin','destination','recipient','phone','sender','sender_phone',
 'contact_name','contact_phone','split','receipt_count']) f[name]={value:name};
const controls = {kyeBooking:{elements:f,dataset:{}},reviewBooking:{querySelector:()=>({})},
 sourceInfo:{},clearSource:{},splitPanel:{},contactHint:{}};
global.document={getElementById:k=>controls[k]};
global.window={initShipmentSources:(a,b)=>{select=b;},addEventListener(){},confirm:()=>true};
const src = require('fs').readFileSync('app/static/js/pages/kye-booking.js','utf8').split('f.receipt.onchange')[0];
require('vm').runInThisContext(src+'})();');
select([{customer:'乙公司',number:'N1',source_id:1,destination:'乙地址'}]);
f.recipient.value='李四'; f.phone.value='13800000004'; f.contact_name.value='模拟取货';
controls.clearSource.onclick();
for (const k of ['recipient','phone','contact_name','receipt_count','customer','destination']) assert.equal(f[k].value,k);
"""], cwd=Path(__file__).resolve().parents[1], check=True)


def test_binding_requires_difference_review(booking):
    c = booking[0]
    bind, body, _ = _dispatch_info(c, booking)
    assert c.post(bind, json=body).status_code == 409


def test_binding_preserves_customer(booking):
    c = booking[0]
    bind, body, req = _dispatch_info(c, booking)
    review = c.post(bind, json=body)
    assert review.status_code == 409
    body['review'] = c.post(bind, json=dict(body, preview=True)).json['data']['review']
    body['confirmed'] = True
    assert c.post(bind, json=dict(body, review='0'*64)).status_code == 409
    assert c.post(bind, json=body).status_code == 200
    for q in [req['customer'], body['customer'], body['order_no'], 'KY1234567890']:
        rows = BeautifulSoup(c.get(TRACK, query_string=dict(q=q)).data, 'html.parser')
        assert len(rows.select('#localOrders [data-track]')) == 1
        assert req['customer'] in rows.select_one('#localOrders tbody').text
    assert len(booking[-1]) == 1


def test_failed_retry_receipt_counts(booking, monkeypatch):
    from services import kye_api
    c, _, path, form, data, key, calls = booking

    def reply(self, method, payload):
        item = dict(orderId=payload['orderInfos'][0]['orderId'])
        calls.append(item)
        return dict(failure=[item]) if len(calls) == 1 else dict(success=[dict(item, waybillNumber='KY999888777')])

    monkeypatch.setattr(kye_api._Client, '_call', reply)
    assert c.post(path, json=form).json['data']['state'] == '下单失败'
    with w.app.app_context():
        form['version'] = w.db.session.get(w.SalesShipment, key).version
    assert c.post(path, json=form).json['data']['state'] == '已下单'
    assert c.get(TRACK + '?receipt=pending').text.count('已签回 0/1') == 1
    with w.app.app_context():
        data.update(id=key, version=w.db.session.get(w.SalesShipment, key).version, waybill='KY999888777')
    data['notes'][0]['returned_on'] = data['shipped_on']
    assert c.post(URL + '/save', json=data).status_code == 200
    assert c.get(TRACK + '?receipt=returned').text.count('已签回 1/1') == 1
    assert c.get(TRACK).text.count('已签回 1/1') == 1
    assert calls[0]['orderId'] in c.get(TRACK).text


def test_bill_preview_without_page_total(booking, monkeypatch):
    from services import kye_api
    c = booking[0]
    bill = 'KY111222333'

    def send(self, method, payload, **kw):
        row = dict(waybillNumber=bill, operateEndTime='2026-12-20 11:00:00', receivableAmount='85.00')
        if method.endswith('queryPublicRoute'):
            return dict(esWaybill=[dict(waybillNumber=bill, exteriorRouteList=[])])
        if method.endswith('reconciliation'):
            return dict(rowTotal=1, esWaybills=[row])
        return dict(rowTotal=1, pageTotal=1, esWaybills=[row])

    monkeypatch.setattr(kye_api._Client, '_call', send)
    result = c.post(URL + '/kye', json=dict(action='lookup', waybill=bill)).json['data']
    preview = c.post(URL + '/kye', json=dict(action='bill', waybill=bill)).json['data']
    assert preview['amount'] == '85.00'
    assert result.get('preview_amount') == preview['amount'] and 'freight' not in result


@pytest.mark.parametrize('label', ['CUSTOMER_CODE', 'APP_KEY', 'PLATFORM_FLAG', 'ENV'])
def test_scope_change(booking, monkeypatch, label):
    c = booking[0]
    bind, body, _ = _dispatch_info(c, booking)
    monkeypatch.setenv('WMS_KYE_' + label, 'production' if label == 'ENV' else 'other')
    if label == 'ENV':
        monkeypatch.setenv('WMS_KYE_ORDER_ENV', 'production')
    assert c.post(CONTACTS, json=dict(side='receive', action='history')).json['data']['total'] == 0
    assert c.get(SEND + '?repeat=' + body['order_no']).status_code == 404
    assert bind not in c.get(TRACK).text
    assert c.post(bind, json=body).status_code == 409
    assert c.post(URL + '/kye', json=dict(action='lookup', waybill='KY1234567890')).status_code == 409
    assert len(booking[-1]) == 1


def test_parse_company_before_name():
    subprocess.run(['node', '-e', r"""
global.window={};
require('./app/static/js/pages/kye-input.js');
const parse=window.kyeInput.parse, assert=require('node:assert/strict');
const address='广东省测试市甲区合成路8号';
assert.deepEqual(parse('示例科技 '+address+' 王小明 13800000001'),
 {company:'示例科技',person:'王小明',address,phone:'13800000001'});
assert.equal(parse('张三 李四 '+address+' 13800000001').person,'');
assert.equal(parse('王小明 '+address+' 13800000001 13800000002'),null);
"""], cwd=Path(__file__).resolve().parents[1], check=True)


def test_finish(booking, monkeypatch):
    """外部仅一次，落盘第一次失败允许本地重试，重复成功响应不加版本。"""
    from services import kye_booking
    from sqlalchemy.exc import SQLAlchemyError
    c, _, path, form, _, key, calls = booking
    commit = w.db.session.commit
    failures = []

    def flaky():
        if calls and not failures:
            failures.append(1)
            raise SQLAlchemyError('synthetic')
        commit()

    monkeypatch.setattr(w.db.session, 'commit', flaky)
    assert c.post(path, json=form).json['data']['state'] == '已下单'
    assert len(calls) == len(failures) == 1
    with w.app.app_context():
        row = w.db.session.get(w.SalesShipment, key)
        order = row.bookings[0]
        version = row.version
        assert kye_booking._finish(order, row, '已下单', row.waybill, ['跨越速运'], version) == '已下单'
        assert row.version == version
        assert kye_booking._finish(order, row, '已下单', 'KY999000011', ['跨越速运'], version) == '单号冲突'
        assert order.details['_response']['bill'] == 'KY999000011'
        assert order.waybill == row.waybill == 'KY1234567890'
        for number in (row.waybill, 'KY999000011'):
            assert kye_booking._blocked_bill(number)
            assert kye_booking._bill_taken(number, ['跨越速运'])


def test_recoverable(booking, monkeypatch):
    from services import kye_api
    c, _, path, form, _, key, calls = booking
    def interrupted(self, method, payload):
        calls.append(payload)
        raise kye_api.KyeTimeout('test')

    monkeypatch.setattr(kye_api._Client, '_call', interrupted)
    assert c.post(path, json=form).json['data']['state'] == '结果待核'
    with w.app.app_context():
        row = w.db.session.get(w.SalesShipment, key)
        order = row.bookings[0]
        order.state = '发送中'
        url = f'{URL}/kye/verify/booking/{order.id}'
        proof = dict(state=order.state, order_no=order.order_no, confirm=True,
                     outcome='rejected', evidence='service')
        w.db.session.commit()
    assert c.post(url, json=proof).status_code == 409
    with w.app.app_context():
        order = w.db.session.get(w.SalesShipment, key).bookings[0]
        order.created_at -= timedelta(minutes=6)
        w.db.session.commit()
    assert c.post(url, json=dict(proof, evidence='timeout')).status_code == 400
    assert c.post(url, json=proof).status_code == 200
    assert c.post(url, json=proof).status_code == 409
    with w.app.app_context():
        row = w.db.session.get(w.SalesShipment, key)
        assert row.bookings[0].state == '下单失败' and not row.bookings[0].active
        assert row.bookings[0].details['_evidence'] == 'service'
        assert not row.waybill
    assert len(calls) == 1


def test_same_scope(booking):
    from models import KyeDispatch
    c = booking[0]
    bind, body, _ = _dispatch_info(c, booking)
    with w.app.app_context():
        parcel = KyeDispatch.query.one()
        parcel.details = {k:v for k,v in parcel.details.items() if k != '_scope'}
        w.db.session.commit()
    assert c.post(bind, json=dict(body, preview=True)).status_code == 409
    assert c.get(SEND + '?repeat=' + body['order_no']).status_code == 404
    assert body['order_no'] not in c.get(TRACK).text
    for action in ('lookup', 'bill', 'receipt', 'paper'):
        assert c.post(URL + '/kye', json=dict(action=action, waybill='KY1234567890')).status_code == 409
    assert len(booking[-1]) == 1


def test_local_details(booking, monkeypatch):
    """已打开页面切换应用后不可用原资料下单。"""
    c, _, path, form, _, key, calls = booking
    account = BeautifulSoup(c.get(SEND).data, 'html.parser').select_one('#kyeBooking')['data-account']
    assert len(account) == 64 and 'fixture' not in account
    monkeypatch.setenv('WMS_KYE_APP_KEY', 'different')
    assert c.post(path, json=dict(form, account=account)).status_code == 400
    assert not calls
    monkeypatch.setenv('WMS_KYE_APP_KEY', 'fixture')
    assert c.post(path, json=dict(form, account=account)).status_code == 200
    with w.app.app_context():
        record = w.db.session.get(w.SalesShipment, key).bookings[0]
        assert record.details['_scope'] == account
        assert 'paymentCustomer' not in record.details
        assert '_scope' not in calls[0]['orderInfos'][0]


def test_matches_bill(booking, monkeypatch):
    from services import kye_booking, kye_api
    from models import KyeBooking
    c, _, path, form, _, _, _ = booking
    monkeypatch.setattr(kye_api._Client, '_call', _pending)
    assert c.post(path, json=form).json['data']['state'] == '待确认'
    with w.app.app_context():
        assert KyeBooking.query.filter(kye_booking._matches_bill(KyeBooking, 'KY888111222')).count() == 1
        assert not KyeBooking.query.filter(kye_booking._matches_bill(KyeBooking, 'KY888111223')).first()


def test_bill_taken(booking, monkeypatch):
    from services import kye_booking, kye_api
    c = booking[0]
    monkeypatch.setattr(kye_api._Client, '_call', _pending)
    _, body, _ = _dispatch_info(c, booking)
    with w.app.app_context():
        assert kye_booking._bill_taken('KY888111222', ['跨越速运'])
        assert not kye_booking._bill_taken('KY888111222', ['跨越速运'], order_no=body['order_no'])


def test_blocked_bill(booking, monkeypatch):
    from services import kye_booking
    c = booking[0]
    _dispatch_info(c, booking)
    with w.app.app_context():
        assert not kye_booking._blocked_bill('KY1234567890')
        monkeypatch.setenv('WMS_KYE_PLATFORM_FLAG', 'changed')
        assert kye_booking._blocked_bill('KY1234567890')


def test_single_booking_attempt(monkeypatch):
    from services import kye_api
    for k in ('APP_KEY', 'APP_SECRET', 'CUSTOMER_CODE', 'PLATFORM_FLAG'):
        monkeypatch.setenv('WMS_KYE_' + k, 'fixture')
    monkeypatch.setenv('WMS_KYE_ENV', 'sandbox')
    monkeypatch.setattr(kye_api._Client, '_token', lambda *a: 'fixture')
    calls = []

    def reply(path, headers, body, limit):
        calls.append(headers['method'])
        return dict(code='6000' if len(calls) == 1 else '10107', message='sensitive')

    monkeypatch.setattr(kye_api, '_post', reply)
    with pytest.raises(kye_api.KyeError):
        kye_api._Client()._call('open.api.openCommon.batchOrder', {})
    assert calls == ['open.api.openCommon.batchOrder']
    with pytest.raises(kye_api.KyeError, match='reconciliation V1.1.*10107') as info:
        kye_api.query_kye_bill('KY111222333')
    assert 'sensitive' not in str(info.value)


def test_blocked_bills(booking):
    from models import KyeWaybill
    from services import kye_booking, kye_enterprise
    with w.app.app_context():
        scope = kye_enterprise._settings()[0]
        current, shared, other = 'KY999000005', 'KY999000006', 'KY999000007'
        for key, number in [(scope, current), (scope, shared), ('other', shared), ('other', other)]:
            w.db.session.add(KyeWaybill(waybill=number, scope=key, pickup=datetime.now(), sender='测试',
                recipient='合成', origin='测试', destination='合成', phone='', channel='10', transport=''))
        w.db.session.commit()
        assert kye_booking._blocked_bills([current, shared, other]) == {other}


def test_original_customer_after_previous_binding(booking):
    from models import KyeDispatch, KyeBooking
    c, _, _, _, _, key, _ = booking
    _, body, req = _dispatch_info(c, booking)
    with w.app.app_context():
        parcel = KyeDispatch.query.one()
        row = w.db.session.get(w.SalesShipment, key)
        parcel.shipment_id = key
        row.waybill = parcel.waybill
        w.db.session.add(KyeBooking(shipment_id=key, order_no=parcel.order_no, waybill=parcel.waybill,
            active=True, environment=parcel.environment, operator_id=parcel.operator_id,
            state=parcel.state, details=parcel.details))
        w.db.session.commit()
    page = BeautifulSoup(c.get(TRACK, query_string=dict(q=req['customer'])).data, 'html.parser')
    assert len(page.select('#localOrders [data-track]')) == 1
    assert body['customer'] in page.select_one('#localOrders tbody').text


@pytest.mark.parametrize('code', ['10010', '10107', '10108'])
def test_business_code(booking, monkeypatch, code):
    from services import kye_api
    c = booking[0]

    def refused(*args, **kwargs):
        raise kye_api.KyePermissionError(code + ' sensitive')

    monkeypatch.setattr(kye_api._Client, '_call', refused)
    today = str(datetime.now().date())
    result = c.post(URL + '/kye/bills', json=dict(start=today, end=today))
    assert result.status_code == 502 and code in result.json['msg']
    assert 'reconciliation V1.1' in result.json['msg'] and 'sensitive' not in result.text
