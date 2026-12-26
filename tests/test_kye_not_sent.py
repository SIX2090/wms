"""跨越寄件只在下单尚未发出时确认失败。模拟传输，禁止真实请求。"""
import json
from uuid import uuid4

import pytest

from tests.test_kye_booking import (  # noqa: F401
    DIRECT, URL, booking, direct_request, menu_documents, shipped, w,
)


@pytest.mark.parametrize('case', [
    'token_timeout', 'token_refused', 'token_missing', 'order_timeout',
    'order_refused', 'order_expired', 'pending', 'accepted',
])
def test_order_token_failure(monkeypatch, case):
    from services import kye_api, kye_booking

    for key in ('APP_KEY', 'APP_SECRET', 'CUSTOMER_CODE', 'PLATFORM_FLAG'):
        monkeypatch.setenv('WMS_KYE_' + key, 'test-only')
    monkeypatch.setenv('WMS_KYE_ENV', 'sandbox')
    monkeypatch.setattr(kye_api, '_cached', None)
    order_id = 'a' * 32
    payload = dict(orderInfos=[dict(orderId=order_id)], repeatCheck='10')
    calls = []

    def post(path, headers, body, limit):
        calls.append(path)
        if path == '/security/sandbox/accessToken':
            if case == 'token_timeout':
                raise kye_api.KyeTimeout('sensitive')
            if case == 'token_refused':
                return dict(code=1, msg='sensitive')
            if case == 'token_missing':
                return dict(code=0, data={})
            return dict(code=0, data=dict(token='test', expire_time=3600))
        assert path == '/sandbox/router/rest'
        assert headers['method'] == 'open.api.openCommon.batchOrder'
        assert json.loads(body)['orderInfos'] == payload['orderInfos']
        assert b'_not_sent' not in body
        if case == 'order_timeout':
            raise kye_api.KyeTimeout('sensitive')
        if case in ('order_expired', 'order_refused'):
            return dict(code='6000' if case == 'order_expired' else '10107', msg='sensitive')
        group = 'success' if case == 'accepted' else 'unconfirm'
        return dict(code=10000, data={group: [dict(orderId=order_id, waybillNumber='KY1234567890')]})

    monkeypatch.setattr(kye_api, '_post', post)
    result = kye_booking._submit_order(kye_api._Client(), payload)
    if case.startswith('token_'):
        assert calls == ['/security/sandbox/accessToken']
        assert result == ('下单失败', None)
    else:
        assert calls == ['/security/sandbox/accessToken', '/sandbox/router/rest']
        if case in ('accepted', 'pending'):
            assert result == ('已下单' if case == 'accepted' else '待确认', 'KY1234567890')
        else:
            assert result == ('结果待核', None)


def test_query_token_timeout_unchanged(monkeypatch):
    from services import kye_api

    for key in ('APP_KEY', 'APP_SECRET', 'CUSTOMER_CODE', 'PLATFORM_FLAG'):
        monkeypatch.setenv('WMS_KYE_' + key, 'test-only')
    monkeypatch.setenv('WMS_KYE_ENV', 'sandbox')
    monkeypatch.setattr(kye_api, '_cached', None)

    def timeout(path, headers, body, limit):
        assert path == '/security/sandbox/accessToken'
        raise kye_api.KyeTimeout('test')

    monkeypatch.setattr(kye_api, '_post', timeout)
    with pytest.raises(kye_api.KyeTimeout):
        kye_api._Client()._call('open.api.openCommon.queryWaybillInfo', {})


@pytest.fixture(scope='module')
def original_call():
    # 在 booking 夹具替换 _call 前保留真实客户端逻辑，只模拟底层传输。
    from services import kye_api
    return kye_api._Client._call


@pytest.mark.parametrize('mode', ['direct', 'sources', 'existing'])
@pytest.mark.parametrize('stage', ['token', 'order'])
def test_booking_token_failure_saved(booking, original_call, monkeypatch, mode, stage):
    from models import KyeBooking, KyeDispatch
    from services import kye_api

    client, _, existing, form, original, _, _ = booking
    path, body = DIRECT, direct_request(booking)
    if mode == 'existing':
        path, body = existing, dict(form, key=uuid4().hex)
    if mode == 'sources':
        note = original['notes'][0]
        body.update(sources=[dict(source_id=note['source_id'], number=note['number'])],
                    customer=note['customer'], split=True)
    calls = []

    def timeout(path, headers, body, limit):
        calls.append(path)
        if stage == 'order' and path == '/security/sandbox/accessToken':
            return dict(code=0, data=dict(token='test', expire_time=3600))
        raise kye_api.KyeTimeout('sensitive')

    monkeypatch.setattr(kye_api, '_cached', None)
    monkeypatch.setattr(kye_api, '_post', timeout)
    monkeypatch.setattr(kye_api._Client, '_call', original_call)
    expected = '下单失败' if stage == 'token' else '结果待核'
    response = client.post(path, json=body)
    assert response.status_code == 200 and response.json['data']['state'] == expected
    assert 'sensitive' not in response.text
    result = client.post(URL + '/kye/order-result', json=dict(key=body['key']))
    assert result.status_code == 200 and result.json['data']['state'] == expected
    assert client.post(path, json=body).status_code == 409
    assert calls == ['/security/sandbox/accessToken'] + (['/sandbox/router/rest'] if stage == 'order' else [])
    with w.app.app_context():
        order = (KyeDispatch if mode == 'direct' else KyeBooking).query.one()
        assert order.state == expected and not order.waybill
        assert order.details.get('_not_sent') == ('token' if stage == 'token' else None)
        assert 'sensitive' not in str(order.details)
        if mode != 'direct':
            assert order.active is (None if stage == 'token' else True)
