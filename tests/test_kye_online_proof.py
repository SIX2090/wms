"""原预约只读查证及确认，绝不借核实重发寄件。"""
from datetime import datetime, timedelta

import pytest
from bs4 import BeautifulSoup

from tests.test_kye_booking import (  # noqa: F401
    DIRECT, TRACK, URL, booking, direct_request, menu_documents, shipped, w,
)

BILL = 'KY9990007777'
SEND = 'open.api.openCommon.batchOrder'
FEE = 'open.api.standard.reconciliation'
ROUTE = 'open.api.openCommon.queryPublicRoute'


def _setup(booking, monkeypatch, *, linked=False, candidate=False):
    from models import KyeBooking, KyeDispatch
    from services import kye_api
    c, clients, path, form, _, _, calls = booking
    ref = {}
    row = dict(waybillNumber=BILL, waybillSource=10, receivableAmount='9876.54', sendMobile='13800000000')
    node = dict(id=3, uploadDate=datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    route = dict(waybillNumber=BILL, exteriorRouteList=[node])
    results = {FEE: dict(esWaybills=[row], rowTotal=1, pageTotal=1, page=1, pageSize=100),
               ROUTE: dict(esWaybill=[route], resultCount=1)}

    def transport(self, method, payload):
        calls.append(method)
        assert self.env == 'sandbox'
        if method == SEND:
            value = payload['orderInfos'][0]['orderId']
            row['orderId'] = route['orderNumber'] = ref['order_no'] = value
            node['uploadDate'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            if candidate:
                return dict(unconfirm=[dict(orderId=value, waybillNumber=BILL)])
            raise kye_api.KyeTimeout('模拟断开')
        if method == ROUTE:
            assert payload == dict(platformFlag='fixture', waybillNumbers=[BILL])
        else:
            assert method == FEE and payload['pageSize'] == 100 and payload['platformFlag'] == 'fixture'
        data = results[method]
        if callable(data):
            return data(payload)
        if isinstance(data, Exception):
            raise data
        return data

    monkeypatch.setattr(kye_api._Client, '_call', transport)
    body = form if linked else direct_request(booking)
    response = c.post(path if linked else DIRECT, json=body)
    assert response.status_code == 200
    ref['state'] = '待确认' if candidate else '结果待核'
    assert response.json['data']['state'] == ref['state'] and calls == [SEND]
    kind, model = ('booking', KyeBooking) if linked else ('dispatch', KyeDispatch)
    with w.app.app_context():
        order = model.query.filter_by(order_no=ref['order_no']).one()
        suffix = f'/{kind}/{order.id}'
    return (c, ref, URL+'/kye/proof'+suffix, URL+'/kye/verify'+suffix, calls, results, row, route)


@pytest.mark.parametrize('linked,candidate', [(False, False), (True, False), (True, True), (False, True)])
def test_sales_logistics_proof(booking, monkeypatch, linked, candidate):
    from models import KyeDispatch, KyeBooking
    c, ref, url, save, calls, _, _, _ = _setup(booking, monkeypatch, linked=linked, candidate=candidate)
    action = BeautifulSoup(c.get(TRACK).data, 'html.parser').select_one('[data-verify]')
    assert action.get('data-proof') == url
    result = c.post(url, json=ref)
    assert result.status_code == 200 and 'no-store' in result.headers['Cache-Control']
    data = result.json['data']
    assert data['waybill'] == BILL and data['step'] == '揽件完毕' and data['order_no'] == ref['order_no']
    assert data['occurred_at'] and '9876' not in result.text and '13800000000' not in result.text
    assert calls == ([SEND, ROUTE] if candidate else [SEND, FEE, ROUTE])
    model = KyeBooking if linked else KyeDispatch
    with w.app.app_context():
        order = model.query.one()
        assert order.state == ref['state']
        shipment = w.db.session.get(w.SalesShipment, booking[5])
        assert not shipment.waybill and not shipment.signed and shipment.freight is None
    body = dict(ref, outcome='effective', evidence='online', waybill=BILL, confirm=True)
    assert c.post(save, json=dict(body, confirm=False)).status_code == 400
    assert c.post(save, json=dict(body, outcome='rejected', waybill='')).status_code == 400
    assert c.post(save, json=dict(body, waybill='KY0000000000')).status_code == 409
    assert c.post(save, json=body).status_code == 200
    assert c.post(save, json=body).status_code == 409
    assert c.post(url, json=ref).status_code == 409
    assert calls.count(SEND) == 1
    with w.app.app_context():
        order = model.query.one()
        assert order.state == '人工核实' and order.waybill == BILL
        assert order.details['_evidence'] == 'online' and order.details['_proof']['step'] == '揽件完毕'
        shipment = w.db.session.get(w.SalesShipment, booking[5])
        assert (shipment.waybill or '') == (BILL if linked else '')
        assert not shipment.signed and not shipment.freight and not shipment.notes[0].returned_on


def test_online_proof_does_not_guess(booking, monkeypatch):
    from services import kye_api
    from models import KyeDispatch
    c, ref, url, save, calls, results, row, route = _setup(booking, monkeypatch)
    body = dict(ref, outcome='effective', evidence='online', waybill=BILL, confirm=True)
    assert c.post(url, json=ref).status_code == 200
    # 预览后改为调度节点，不能凭旧证据入账。
    route['exteriorRouteList'][0]['id'] = 220
    assert c.post(save, json=body).status_code == 409
    route['exteriorRouteList'][0]['id'] = 100
    assert c.post(url, json=ref).json['data']['step'] == '签收完毕'
    route['exteriorRouteList'][0]['routeStep'] = '签收完毕'
    assert c.post(url, json=ref).json['data']['step'] == '签收完毕'
    for source, key, value in [
        (route['exteriorRouteList'][0], 'routeStep', '取货签到'),
        (row, 'orderId', 'b'*32), (row, 'waybillSource', 20), (row, 'returnFlag', 10),
        (row, 'waybillNumber', 'bad'), (route, 'orderNumber', 'different'), (route, 'returnFlag', 10),
        (route, 'waybillNumber', 'KY9990009999'), (route, 'exteriorRouteList', []),
        (route, 'exteriorRouteList', [{'id': 3, 'uploadDate': '2025-02-01 02:00:00'}]),
        (route, 'exteriorRouteList', [{'id': 100, 'uploadDate': 'not-a-date'}]),
        (results[ROUTE], 'notFindWaybillNumbers', [BILL]), (results[ROUTE], 'resultCount', 2),
        (results[ROUTE], 'notFindWaybillNumbers', 1),
        (results, FEE, dict(rowTotal=0, esWaybills=[])),
        (results, FEE, dict(rowTotal=2, esWaybills=[row, dict(row, waybillNumber='KY888000111')])),
        (results, FEE, dict(rowTotal=2, esWaybills=[row])),
        (results, FEE, kye_api.KyePermissionError('权限不足 10107')),
        (results, ROUTE, kye_api.KyeTimeout('查询超时')),
    ]:
        with monkeypatch.context() as m:
            m.setitem(source, key, value)
            resp = c.post(url, json=ref)
            assert resp.status_code in (409, 502), (key, resp.text)
            assert '9876' not in resp.text and '13800000000' not in resp.text
    assert calls.count(SEND) == 1
    with w.app.app_context():
        assert KyeDispatch.query.one().state == '结果待核' and not KyeDispatch.query.one().waybill


def test_booking_proof(booking, monkeypatch):
    from services import runtime_status
    c, ref, url, save, calls, *_ = _setup(booking, monkeypatch)
    assert w.app.test_client().post(url, json=ref).status_code in (302, 401, 403)
    assert booking[1]('finance').post(url, json=ref).status_code in (302, 403)
    assert c.post(url, json=dict(ref, waybill=BILL)).status_code == 400
    assert c.post(url, json=dict(ref, order_no='a'*32)).status_code == 409
    with monkeypatch.context() as m:
        m.setenv('WMS_KYE_CUSTOMER_CODE', 'another')
        assert c.post(url, json=ref).status_code == 409
    with monkeypatch.context() as m:
        m.setattr(runtime_status, 'external_operations_paused', lambda: True)
        assert c.post(url, json=ref).status_code in (409, 503)
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    assert c.post(url, json=ref).status_code == 403
    assert c.post(save, json=dict(ref, outcome='effective', evidence='online', waybill=BILL, confirm=True)).status_code == 403
    assert calls == [SEND]


def test_check_current(booking, monkeypatch):
    from models import KyeDispatch
    c, ref, url, save, calls, results, _, route = _setup(booking, monkeypatch, candidate=True)
    other = booking[1]('sales')
    body = dict(ref, outcome='effective', evidence='online', waybill=BILL, confirm=True)

    def during(_):
        assert other.post(save, json=dict(body, evidence='carrier')).status_code == 200
        return dict(esWaybill=[route])
    results[ROUTE] = during
    assert c.post(save, json=body).status_code == 409
    assert calls == [SEND, ROUTE]
    with w.app.app_context():
        assert KyeDispatch.query.one().details['_evidence'] == 'carrier'


def test_register_kye_verification_routes(booking, monkeypatch):
    c, ref, url, save, calls, results, row, _ = _setup(booking, monkeypatch)
    assert c.get(url).status_code == 405
    assert c.get(save).status_code == 405
    assert c.post(url.replace('/dispatch/', '/unknown/'), json=ref).status_code == 404
    assert c.post(save.replace('/dispatch/', '/unknown/'), json=ref).status_code == 404

    def close_prices(_):
        with w.app.test_request_context('/'):
            w.set_system_setting('price_dimension_enabled', '0')
            w.db.session.commit()
        return dict(rowTotal=1, esWaybills=[row])

    results[FEE] = close_prices
    assert c.post(url, json=ref).status_code == 403
    assert calls == [SEND, FEE]


def test_online_proof_checks_all_pages_before_accepting(booking, monkeypatch):
    from models import KyeDispatch
    c, ref, url, _, calls, results, row, _ = _setup(booking, monkeypatch)
    with w.app.app_context():
        order = KyeDispatch.query.one()
        order.created_at -= timedelta(days=8)
        start = order.created_at.date()
        w.db.session.commit()
    pages = []
    extra = []

    def history(payload):
        page = payload['page']
        pages.append((payload['beginTime'][:10], payload['endTime'][:10], page))
        if payload['beginTime'][:10] == str(start):
            batch = [dict(waybillNumber=f'KY888000{i:04d}') for i in range(100)] if page == 1 else [row]
            return dict(rowTotal=101, pageTotal=2, pageSize=100, page=page, esWaybills=batch)
        return dict(rowTotal=len(extra), esWaybills=extra)

    results[FEE] = history
    assert c.post(url, json=ref).status_code == 200
    first = (str(start), str(start + timedelta(days=6)))
    assert pages == [(*first, 1), (*first, 2), (str(start + timedelta(days=7)), str(datetime.now().date()), 1)]
    extra.append(dict(row, waybillNumber='KY9990007778'))
    assert c.post(url, json=ref).status_code == 409
    extra[0] = dict(row, orderId='another', returnFlag=10)
    assert c.post(url, json=ref).status_code == 409
    assert calls == [SEND, FEE, FEE, FEE, ROUTE] + [FEE] * 6
