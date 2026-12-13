"""Synthetic carrier responses only. No live keys or network."""
import hashlib
import json

import pytest
import requests

BILL = 'KY1234567890123'
BASE = 'open.api.openCommon.getWaybillBaseInfo'
ROUTE = 'open.api.openCommon.queryRoute'
FEE = 'open.api.standard.reconciliation'
PIC = 'open.api.openCommon.queryWaybillPicture'


@pytest.fixture
def carrier(monkeypatch):
    from services import kye_api as api
    for key, value in dict(ENV='sandbox', APP_KEY='fixture', APP_SECRET='fixture-secret',
                           CUSTOMER_CODE='00123', PLATFORM_FLAG='fixture-flag').items():
        monkeypatch.setenv('WMS_KYE_' + key, value)
    monkeypatch.setattr(api, '_cached', None)
    calls = []
    replies = {
        'token': dict(code=0, success=True, data={'token': 'temporary', 'expire_time': 3600}),
        BASE: dict(code=0, success=True, data=[dict(waybillNumber=BILL, receiptFlag='10',
            waybillDelivery={'address': '寄件路', 'mobile': 'sensitive'}, waybillPickup={'address': '收件路'})]),
        ROUTE: dict(code=10000, success=True, data={'esWaybill': [dict(waybillNumber=BILL,
            totalFreightAmount='250', exteriorRouteList=[
                dict(id=100, routeStep='签收完毕', routeDescription='sensitive', uploadDate='2026-12-12 11:11:12'),
                dict(id=14, routeStep='派送签到', uploadDate='2026-12-12 10:11:12')])]}),
        FEE: dict(code=10000, success=True, data=dict(rowTotal=1, pageTotal=1,
            esWaybills=[dict(waybillNumber=BILL, totalFreightAmount='215', receivableAmount='106.75')])),
        PIC: dict(code=10000, success=True, data=dict(waybillNumber=BILL, filePictureInfoRes=[
            {'url': 'https://photo.ky-express.com/test.jpg'}, {'url': 'https://ky-express.com.evil.invalid/'}]))
    }

    def post(session, url, *, headers, data, timeout, allow_redirects, stream):
        assert not session.trust_env and not allow_redirects and stream and max(timeout) <= 15
        method = headers.get('method', 'token')
        suffix = ('/security/sandbox/accessToken' if method == 'token' else '/sandbox/router/rest')
        if api.os.environ['WMS_KYE_ENV'] == 'production':
            suffix = '/security/token' if method == 'token' else '/router/rest'
        assert url == 'https://open.ky-express.com' + suffix
        body = json.loads(data)
        calls.append(method)
        if method == 'token':
            assert headers['X-from'] == 'openapi_app'
            assert body == {'appkey': 'fixture', 'appsecret': 'fixture-secret'}
        else:
            assert headers['appkey'] == 'fixture' and headers['token'] == 'temporary'
            assert len(headers['timestamp']) == 13 and headers['timestamp'].isdigit()
            expected = hashlib.md5(('fixture-secret' + headers['timestamp']).encode() + data).hexdigest().upper()
            assert headers['sign'] == expected
            assert body['customerCode'] == '00123'
            if method == ROUTE:
                assert body['waybillNumbers'] == [BILL]
            else:
                assert body['waybillNumber'] == ([BILL] if method == BASE else BILL)
            if method in (ROUTE, FEE):
                assert body['platformFlag'] == 'fixture-flag'
            if method == PIC:
                assert body['pictureType'] == '30'
        item = replies[method]
        if isinstance(item, list):
            item = item.pop(0)
        if isinstance(item, Exception):
            raise item
        r = requests.Response()
        r.status_code = 200
        r._content = json.dumps(item).encode()
        r._content_consumed = True
        return r

    monkeypatch.setattr(requests.Session, 'post', post)
    return api, calls, replies


def test_query_kye_shipment(carrier):
    api, calls, replies = carrier
    data = api.query_kye_shipment(BILL, show_price=True)
    assert calls == ['token', BASE, ROUTE, FEE]
    assert data['sandbox'] and data['waybill'] == BILL and data['signed'] == '1'
    assert data['origin'] == '寄件路' and data['destination'] == '收件路'
    assert data['freight'] == '106.75' and '签收完毕' in data['tracking'][0]
    assert not any(key in str(data) for key in ('sensitive', 'fixture', 'temporary', 'returned_on'))
    replies[ROUTE]['data']['esWaybill'][0]['exteriorRouteList'].pop(0)
    hidden = api.query_kye_shipment(BILL, show_price=False)
    assert not hidden.get('signed') and 'freight' not in hidden and '250' not in str(hidden)
    assert calls.count('token') == calls.count(FEE) == 1


def test_kye_no_flag_or_auth(carrier, monkeypatch):
    api, calls, replies = carrier
    monkeypatch.delenv('WMS_KYE_PLATFORM_FLAG')
    replies[BASE]['data'][0]['operateEndTime'] = '2026-12-12 14:22:20'
    data = api.query_kye_shipment(BILL, show_price=True)
    assert calls == ['token', BASE] and data['warnings'] and data['signed'] == '1'
    assert 'freight' not in data
    monkeypatch.delenv('WMS_KYE_APP_SECRET')
    with pytest.raises(api.KyeError):
        api.query_kye_shipment(BILL, show_price=True)
    assert calls == ['token', BASE]


def test_kye_refresh_once_and_fail_closed(carrier, monkeypatch):
    api, calls, replies = carrier
    monkeypatch.setenv('WMS_KYE_ENV', 'production')
    replies[BASE] = [dict(code=6001), replies[BASE]]
    assert not api.query_kye_shipment(BILL, show_price=True)['sandbox']
    assert calls[:4] == ['token', BASE, 'token', BASE]
    replies[BASE] = dict(code=6002, msg='sensitive')
    with pytest.raises(api.KyeError) as err:
        api.query_kye_shipment(BILL, show_price=True)
    assert calls[-3:] == [BASE, 'token', BASE] and 'sensitive' not in str(err.value)


@pytest.mark.parametrize('amt', [None, 'NaN', '1.999', '-10', '10000000000', False])
def test_kye_no_estimates(carrier, amt):
    api, calls, replies = carrier
    replies[FEE]['data']['esWaybills'][0]['receivableAmount'] = amt
    data = api.query_kye_shipment(BILL, show_price=True)
    assert 'freight' not in data and data['warnings']


def test_kye_mismatch_and_partial(carrier):
    api, calls, replies = carrier
    replies[BASE]['data'][0]['operateEndTime'] = '2026-12-12 11:11:12'
    replies[ROUTE] = requests.Timeout('sensitive')
    replies[FEE]['data']['esWaybills'][0]['waybillNumber'] = 'KY000000'
    data = api.query_kye_shipment(BILL, show_price=True)
    assert len(data['warnings']) == 2 and 'freight' not in data and 'sensitive' not in str(data)
    replies[BASE]['data'][0]['waybillNumber'] = 'KY000000'
    with pytest.raises(api.KyeError):
        api.query_kye_shipment(BILL, show_price=True)


def test_kye_hold_freight_until_delivery(carrier):
    api, calls, replies = carrier
    route = replies[ROUTE]['data']['esWaybill'][0]
    route['exteriorRouteList'].pop(0)
    data = api.query_kye_shipment(BILL, show_price=True)
    assert FEE not in calls and 'freight' not in data and 'signed' not in data
    assert '待补' in ''.join(data['warnings'])
    route['receiveDate'] = '2026-12-12 12:13:14'
    assert api.query_kye_shipment(BILL, show_price=True)['freight'] == '106.75'
    route['returnFlag'] = '10'
    assert 'freight' not in api.query_kye_shipment(BILL, show_price=True)
    assert calls.count(FEE) == 1


def test_kye_confirmed_zero_and_nonunique_fee(carrier):
    api, _, replies = carrier
    invoice = replies[FEE]['data']
    invoice['esWaybills'][0]['receivableAmount'] = 0
    assert api.query_kye_shipment(BILL, show_price=True)['freight'] == '0.00'
    invoice.update(rowTotal=101, pageTotal=2)
    assert 'freight' not in api.query_kye_shipment(BILL, show_price=True)


def test_kye_failed_platform_and_masked_address(carrier):
    api, _, replies = carrier
    replies[BASE]['data'][0]['waybillDelivery']['address'] = '广东＊＊'
    assert 'origin' not in api.query_kye_shipment(BILL, show_price=False)
    for bad in (None, {'success': False, 'code': 0, 'data': replies[BASE]['data']}, requests.Timeout()):
        replies[BASE] = bad
        with pytest.raises(api.KyeError):
            api.query_kye_shipment(BILL, show_price=True)


def test_query_kye_receipts(carrier):
    api, calls, replies = carrier
    data = api.query_kye_receipts(BILL)
    assert calls == ['token', PIC] and data['files'] == ['https://photo.ky-express.com/test.jpg']
    replies[PIC]['data']['filePictureInfoRes'] = [
        {'url': 'http://photo.ky-express.com/a'}, {'url': 'https://evil.invalid/'},
        {'url': 'javascript:bad'}, {'picture': 'PHN2Zz4='}, {'picture': '/9j/4AA='}]
    assert api.query_kye_receipts(BILL)['files'] == ['data:image/jpeg;base64,/9j/4AA=']
    replies[PIC]['data']['waybillNumber'] = 'KY000000'
    with pytest.raises(api.KyeError):
        api.query_kye_receipts(BILL)
