"""Confirm the presented operation, then replay a lost response through real handlers."""
import pytest

from tests.test_audit_batch1_auth_price_export_20261222 import batch1_env, _login_session
from tests.test_money_route_synthetic_20261109 import money_case
from tests.test_native_atomic_receipts_20261109 import target, snapshot


def _preview(response):
    assert response.status_code == 409, response.json
    assert response.headers.get('X-WMS-Decimal-Review') == '1'
    assert response.json['code'] == 'DECIMAL_REVIEW' and response.json['success'] is False
    assert '1.235' in response.json['msg'] and '1.24' in response.json['msg']
    return response.json['confirmation']


@pytest.mark.parametrize('changed', ['warehouse', 'material', 'account', 'expiry'])
def test_mobile_decimal_preview_cannot_authorize_another_operation(batch1_env, changed, monkeypatch):
    from itsdangerous import TimestampSigner
    env = batch1_env
    w = env['wms']
    url = '/mobile/api/scan_submit'
    body = dict(mode='in', code=env['mat_code'], warehouse='审计一仓', quantity='1.235', request_id='scan-1')
    with w.app.app_context():
        w.db.session.add_all([w.Warehouse(code='W2', name='二仓', status='active'),
                              w.Material(code='NEXT', name='第二条', stock=0, price=1)])
        w.db.session.commit()
        before = (w.InOrder.query.count(), w.StockTransaction.query.count())
    client = w.app.test_client()
    _login_session(client, env['users']['warehouse'])
    confirmation = _preview(client.post(url, json=body))
    if changed == 'account':
        client = w.app.test_client()
        _login_session(client, env['users']['admin'])
    elif changed == 'warehouse':
        body['warehouse'] = '二仓'
    elif changed == 'material':
        body['code'] = 'NEXT'
    else:
        clock = TimestampSigner.get_timestamp
        monkeypatch.setattr(TimestampSigner, 'get_timestamp', lambda signer: clock(signer) + 601)
    second = client.post(url, json=body, headers={'X-WMS-Decimal-Confirmation': confirmation})
    assert _preview(second) != confirmation
    with w.app.app_context():
        assert (w.InOrder.query.count(), w.StockTransaction.query.count()) == before
        assert w.MobileApiRequest.query.count() == 0


@pytest.mark.parametrize('kind', ['inbound', 'outbound', 'stocktake'])
def test_native_decimal_replay_and_changed_input(money_case, kind):
    c = money_case
    url, body, headers = target(c, kind)
    field = 'actual_stock' if kind == 'stocktake' else 'quantity'
    body['lines'][0][field] = 1.235
    before = snapshot(c)
    token = _preview(c.client.post(url, json=body, headers=headers))
    assert snapshot(c) == before
    confirmed = dict(headers, **{'X-WMS-Decimal-Confirmation': token})
    altered = dict(body, remark='changed after review')
    assert _preview(c.client.post(url, json=altered, headers=confirmed)) != token
    assert snapshot(c) == before
    posted = c.client.post(url, json=body, headers=confirmed)
    assert posted.status_code == 200 and posted.json['success'], posted.json
    after = snapshot(c)
    assert after != before
    replay = c.client.post(url, json=body, headers=headers)
    assert replay.status_code == 200 and replay.json == posted.json
    conflict = c.client.post(url, json=altered, headers=headers)
    assert conflict.status_code == 409 and 'X-WMS-Decimal-Review' not in conflict.headers
    assert snapshot(c) == after and c.w.MobileApiRequest.query.count() == 1
