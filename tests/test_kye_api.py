"""Synthetic carrier responses only. No live keys or network."""
import hashlib
import json

import pytest
import requests

BILL = 'KY1234567890123'
BASE = 'open.api.openCommon.queryWaybillInfo'
ROUTE = 'open.api.openCommon.queryPublicRoute'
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
        BASE: dict(code=10000, success=True, data=dict(rowTotal=1, pageTotal=1, esWaybills=[dict(waybillNumber=BILL, receiptFlag='10',
            address='寄件路', mobile='sensitive', collectAddress='收件路')])),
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
                assert body['waybillNumber'] == BILL
                if method == BASE:
                    assert body['page'] == 1 and body['pageSize'] == 10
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


def test_waybill_reference_is_not_receivable(carrier):
    api, calls, replies = carrier
    row = replies[BASE]['data']['esWaybills'][0]
    row.update(totalFreightAmount='0', totalAmount='98.7')
    data = api.query_kye_shipment(BILL, show_price=True)
    assert data['reference_freight'] == '0.00' and data['waybill_total'] == '98.70'
    assert data['freight'] == '106.75'
    route = replies[ROUTE]['data']['esWaybill'][0]
    route['exteriorRouteList'].pop(0)
    row.update(totalFreightAmount='52.1', totalAmount='NaN')
    pending = api.query_kye_shipment(BILL, show_price=True)
    assert pending['reference_freight'] == '52.10' and 'freight' not in pending
    assert 'waybill_total' not in pending and calls.count(FEE) == 1
    for value in (None, '-1', '0.005', 'Infinity', '未知', '10000000000'):
        row['totalFreightAmount'] = value
        assert 'reference_freight' not in api.query_kye_shipment(BILL, show_price=True)
    row.update(totalFreightAmount='42', totalAmount='43')
    hidden = api.query_kye_shipment(BILL, show_price=False)
    assert not {'reference_freight', 'waybill_total', 'freight'}.intersection(hidden)
    row['returnFlag'] = 10
    conflict = api.query_kye_shipment(BILL, show_price=True)
    assert conflict['delivery_issue'] and not {'reference_freight', 'waybill_total', 'freight'}.intersection(conflict)


def test_kye_no_flag_or_auth(carrier, monkeypatch):
    api, calls, replies = carrier
    monkeypatch.delenv('WMS_KYE_PLATFORM_FLAG')
    replies[BASE]['data']['esWaybills'][0]['operateEndTime'] = '2026-12-12 14:22:20'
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
    replies[BASE]['data']['esWaybills'][0]['operateEndTime'] = '2026-12-12 11:11:12'
    replies[ROUTE] = requests.Timeout('sensitive')
    replies[FEE]['data']['esWaybills'][0]['waybillNumber'] = 'KY000000'
    data = api.query_kye_shipment(BILL, show_price=True)
    assert len(data['warnings']) == 2 and 'freight' not in data and 'sensitive' not in str(data)
    replies[BASE]['data']['esWaybills'][0]['waybillNumber'] = 'KY000000'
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
    replies[BASE]['data']['esWaybills'][0]['address'] = '广东＊＊'
    assert 'origin' not in api.query_kye_shipment(BILL, show_price=False)
    for bad in (None, {'success': False, 'code': 10000, 'data': replies[BASE]['data']}, requests.Timeout()):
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

def test_query_kye_history(carrier, monkeypatch):
    from datetime import date
    api, _, replies = carrier
    base = replies[BASE]['data']
    base.update(page=1,pageSize=20)
    base['esWaybills'][0].update(pickupTime='2026-12-12 15:00:00', collectMobile='138****0000', freight=123)
    def call(self, method, payload):
        assert method == BASE and payload == dict(beginTime='2026-12-12 00:00:00',
            endTime='2026-12-12 23:59:59',page=1,pageSize=20)
        return base
    monkeypatch.setattr(api._Client, '_call', call)
    day = date(2026,12,12)
    result = api.query_kye_history(day,day,1)
    assert result['total_pages'] == 1 and result['rows'][0]['waybill'] == BILL
    assert 'phone' not in result['rows'][0] and 'freight' not in result['rows'][0]
    base['esWaybills'][0].update(sendMobile='13900007777', payMode='10', collectPerson='测试收件人',
                                operateEndTime='2026-12-13 11:00:00')
    base['esWaybills'][0].update(totalFreightAmount='13', totalAmount='14')
    priced = api.query_kye_history(day, day, 1, show_price=True)['rows'][0]
    assert priced['reference_freight'] == '13.00' and priced['waybill_total'] == '14.00'
    assert priced['receipt_type'] == '纸质原件' and 'freight' not in priced
    outbound = api.query_kye_history(day, day, 1)['rows'][0]
    assert not {'reference_freight', 'waybill_total'}.intersection(outbound)
    assert outbound['pay'] == '寄付' and outbound['mobile'] == '13900007777'
    assert outbound['recipient'] == '测试收件人' and outbound['delivered_at'] == '2026-12-13 11:00:00'
    base['esWaybills'][0]['returnFlag'] = 10
    returned = api.query_kye_history(day, day, 1, show_price=True)['rows'][0]
    assert not {'reference_freight', 'waybill_total'}.intersection(returned)
    assert returned['returned'] and not returned['delivered_at']
    base['esWaybills'][0].update(sendMobile='139****7777', payMode='unknown')
    unknown = api.query_kye_history(day, day, 1)['rows'][0]
    assert unknown['pay'] == '待核实' and not unknown['mobile']
    base.update(rowTotal=50)
    with pytest.raises(api.KyeError):
        api.query_kye_history(day,day,1)


def test_kye_public_permission_fallback(carrier):
    api, calls, replies = carrier
    replies[BASE] = dict(code=10108)
    replies[ROUTE] = dict(code=10010)
    result = api.query_kye_shipment(BILL,show_price=True)
    assert '10108' in str(result['warnings']) and '10010' in str(result['warnings'])
    assert not result.get('signed') and FEE not in calls
    assert api.query_kye_shipment(BILL,show_price=True,confirmed=True)['freight'] == '106.75'
    assert 'freight' not in api.query_kye_shipment(BILL,show_price=False,confirmed=True)
    assert calls.count(FEE) == 1
    replies[PIC]['data']['filePictureInfoRes'] = [
        {'bizType':k,'url':'https://api.ky-express.com/test.jpg'} for k in ['10','20','99']]
    result = api.query_kye_receipts(BILL)
    assert [x['kind'] for x in result['entries']] == ['photo','electronic']
    assert result['skipped']==1


def test_kye_recheck_freight_before_paper_return(carrier):
    api, calls, replies = carrier
    row = replies[FEE]['data']['esWaybills'][0]
    assert api.query_kye_shipment(BILL, show_price=True)['freight'] == '106.75'
    row['receivableAmount'] = '112.30'
    assert api.query_kye_shipment(BILL, show_price=True)['freight'] == '112.30'
    del row['receivableAmount']
    assert 'freight' not in api.query_kye_shipment(BILL, show_price=True)
    assert calls.count(FEE) == 3


@pytest.mark.parametrize('mode', ['history', 'route_error', 'time', 'node_time', 'no_flag'])
def test_kye_contradiction_blocks_fee(carrier, monkeypatch, mode):
    api, calls, replies = carrier
    base = replies[BASE]['data']['esWaybills'][0]
    base.update(operateEndTime='2026-12-12 11:11:12')
    if mode in ('time', 'node_time'):
        base.update(operateEndTime='2026-12-10 11:11:12')
        if mode == 'time':
            replies[ROUTE]['data']['esWaybill'][0]['receiveDate'] = '2026-12-12 11:11:12'
    else:
        base.update(ecWaybillNumber='KY7777777')
    if mode == 'route_error':
        replies[ROUTE] = dict(code=10010)
    if mode == 'no_flag':
        monkeypatch.delenv('WMS_KYE_PLATFORM_FLAG')
    result = api.query_kye_shipment(BILL, show_price=True, confirmed=True)
    assert not {'signed', 'signed_at', 'freight'}.intersection(result)
    assert FEE not in calls and '核实' in ''.join(result['warnings'])


def test_kye_empty_history_tracking_only(carrier):
    api, calls, replies = carrier
    replies[BASE]['data'].update(rowTotal=0, pageTotal=0, esWaybills=[])
    result = api.query_kye_shipment(BILL, show_price=True)
    assert result['tracking'] and 'signed' not in result and FEE not in calls
    replies[BASE]['data'].update(rowTotal=2, pageTotal=1)
    with pytest.raises(api.KyeError):
        api.query_kye_shipment(BILL, show_price=True)
    assert calls.count(ROUTE) == 1


def test_kye_route_diagnostics(carrier):
    api, calls, replies = carrier
    replies[ROUTE] = dict(code=10010, msg='sensitive')
    warnings = str(api.query_kye_shipment(BILL, show_price=False)['warnings'])
    assert '10010' in warnings and '无查询权限' not in warnings and 'sensitive' not in warnings
    replies[ROUTE] = dict(code=10000, data=dict(notFindWaybillNumbers=[BILL]))
    assert '没有轨迹' in str(api.query_kye_shipment(BILL, show_price=False)['warnings'])


def test_query_kye_tracking(carrier):
    api, calls, replies = carrier
    replies[ROUTE]['data']['esWaybill'][0]['returnFlag'] = '10'
    data = api.query_kye_tracking(BILL)
    assert calls == ['token', ROUTE] and data['tracking']
    assert '退回' in str(data['warnings']) and not {'signed', 'signed_at', 'freight'}.intersection(data)
    replies[ROUTE]['data']['esWaybill'][0]['waybillNumber'] = 'KY7654321'
    assert not api.query_kye_tracking(BILL)['tracking']


@pytest.mark.parametrize('kind,reason', [
    ('empty', '暂无账单'), ('multiple', '多条'), ('ambiguous', '不完整'),
    ('wrong', '单号不匹配'), ('timeout', '超时'), ('skew', '签收时间不一致'),
    ('returned', '退回'), ('bad_date', '时间格式'), ('missing', '实收费用'),
    ('denied', '10107'),
])
def test_bill_status_messages(carrier, kind, reason):
    api, calls, replies = carrier
    invoice = replies[FEE]['data']
    row = invoice['esWaybills'][0]
    if kind == 'empty':
        invoice.update(rowTotal=0, pageTotal=0, esWaybills=[])
    elif kind == 'multiple':
        invoice.update(rowTotal=2, esWaybills=[row, row.copy()])
    elif kind == 'ambiguous':
        invoice.update(rowTotal=0)
    elif kind == 'wrong':
        row.update(waybillNumber='KY999999999')
    elif kind == 'timeout':
        replies[FEE] = requests.Timeout('sensitive')
    elif kind == 'skew':
        row.update(operateEndTime='2026-12-12 11:11:13')
    elif kind == 'returned':
        row.update(returnFlag=10)
    elif kind == 'bad_date':
        row.update(operateEndTime='not-a-time')
    elif kind == 'missing':
        del row['receivableAmount']
    else:
        replies[FEE] = dict(code=10107, message='sensitive')
    result = api.query_kye_shipment(BILL, show_price=True)
    assert result['tracking'] and not result.get('freight')
    assert reason in ''.join(result['warnings']) and 'sensitive' not in str(result)
    try:
        checked = api.query_kye_bill(BILL)
    except api.KyeError as error:
        assert reason in str(error) and 'sensitive' not in str(error)
    else:
        assert not checked['amount'] and reason in checked['fee_notice']
    assert calls.count(FEE) == 2


@pytest.mark.parametrize('case', ['match', 'missing_time', 'zero', 'route_conflict', 'return', 'partial'])
def test_checked_bill(carrier, case):
    api, calls, replies = carrier
    invoice = replies[FEE]['data']
    row = invoice['esWaybills'][0]
    if case != 'missing_time':
        row.update(operateEndTime='2026-12-12 11:11:12')
    if case == 'zero':
        row.update(receivableAmount=0)
    if case == 'return':
        replies[BASE]['data']['esWaybills'][0]['returnFlag'] = 10
    if case == 'route_conflict':
        replies[BASE]['data']['esWaybills'][0]['operateEndTime'] = '2026-12-12 11:11:11'
    if case == 'partial':
        del invoice['pageTotal']
    lookup = api.query_kye_shipment(BILL, show_price=True)
    checked = api.query_kye_bill(BILL)
    if case in ('return', 'route_conflict'):
        assert not checked['amount'] and not lookup.get('freight')
        assert ('退回' if case == 'return' else '签收时间不一致') in checked['fee_notice']
    elif case == 'partial':
        assert checked['preview_only'] and checked['amount'] == lookup['preview_amount'] == '106.75'
        assert 'freight' not in lookup
    else:
        assert checked['amount'] == lookup['freight'] == ('0.00' if case == 'zero' else '106.75')
        if case == 'missing_time':
            assert '运输签收' in checked['fee_notice'] and not checked['delivered_at']


def test_bill_keeps_transport_failure_reason(carrier):
    api, _, replies = carrier
    replies[BASE] = requests.Timeout('sensitive')
    row = replies[FEE]['data']['esWaybills'][0]
    for stamp in ('', '2026-12-12 11:11:12'):
        row.update(operateEndTime=stamp)
        checked = api.query_kye_bill(BILL)
        assert '超时' in checked['fee_notice'] and 'sensitive' not in str(checked)
        assert checked['amount'] == ('106.75' if stamp else '')


def test_empty_history_first_page(carrier, monkeypatch):
    from datetime import date
    api, _, _ = carrier
    day = date(2026, 12, 12)
    data = dict(page=1, pageSize=20, rowTotal=0, esWaybills=[])
    monkeypatch.setattr(api._Client, '_call', lambda *args: data)
    for pages in (0, 1):
        data.update(pageTotal=pages)
        result = api.query_kye_history(day, day, 1)
        assert result['total_pages'] == result['total'] == 0 and result['rows'] == []
    for changes in (dict(pageTotal=2), dict(pageTotal=1, esWaybills=[{}])):
        data.update(changes)
        with pytest.raises(api.KyeError):
            api.query_kye_history(day, day, 1)
