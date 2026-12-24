"""普通速运预约，合成发货单，断网验证。"""
from datetime import datetime, timedelta

import pytest
from tests.test_sales_shipments import URL, shipped, menu_documents, w  # noqa: F401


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
