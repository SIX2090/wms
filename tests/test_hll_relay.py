"""A single local operator serves ordinary WMS users. No real account or network."""
from io import BytesIO
from pathlib import Path
import subprocess

import pytest

from tests.test_hll_enterprise import (  # noqa: F401
    COMPANY, VIEW, _file, _row, _commit, hll, menu_documents, shipped, soup, w,
)

URL = VIEW + '/relay'


@pytest.fixture
def relay(hll, monkeypatch):
    from routes import hll_enterprise
    monkeypatch.setattr(hll_enterprise, 'external_operations_paused', lambda: False)
    monkeypatch.setitem(w.app.extensions, 'hll_relay', None)
    users = {role: hll[0](role) for role in ('sales', 'admin', 'warehouse', 'finance')}
    profiles = {k: v.get(VIEW + '/session').json['data']['profile'] for k, v in users.items() if k != 'finance'}

    def send(action, role='admin', **fields):
        file = fields.pop('file', None)
        info = dict(action=action, scope=COMPANY, profile=profiles.get(role, '')) | fields
        if role == 'admin':
            info.setdefault('agent', 'a' * 32)
        if file:
            info['file'] = (BytesIO(file), 'orders.xlsx')
        return users[role].post(URL, data=info, headers={'X-Requested-With': 'XMLHttpRequest'})

    return send, users, hll[1]['users']


DAYS = dict(start='2026-12-01', end='2026-12-30')
ROWS = [_row(), _row(1, 订单状态='已取消')]
CHECK = dict(expected=','.join(row['订单号'] for row in ROWS), completed=ROWS[0]['订单号'] + ':19922',
             prior='0')


def _stage(send, job, action, **values):
    assert send(action, **job, **values).json['data']['state'] == 'waiting'
    assert send(action, **job, **values).json['data']['state'] == 'waiting'
    assert send('status', 'sales', **job).status_code == 200
    return send(action, **job, **values)


def _begin(send):
    assert send('poll').status_code == 200
    job = send('start', 'sales', **DAYS).json['data']['job']
    assert send('claim').json['data']['job'] == job
    return dict(job=job)


def test_hll_relay(relay):
    from models import HllImport, HllWaybill
    send, users, ids = relay
    assert send('start', 'sales', **DAYS).status_code == 409
    job = _begin(send)
    assert send('start', 'warehouse', **DAYS).status_code == 409
    assert send('status', 'warehouse', **job).status_code == 403
    assert send('claim').json['data'].get('job') is None
    assert send('authorize', agent='b' * 32, **job, **CHECK).status_code == 403
    assert _stage(send, job, 'authorize', **CHECK).json['data']['state'] == 'export'
    assert send('authorize', **job, **CHECK).status_code == 409
    assert _stage(send, job, 'download').status_code == 200
    assert send('file', file=_file(ROWS), **job).status_code == 200
    with w.app.app_context():
        assert HllWaybill.query.count() == 0
    assert send('finish', 'warehouse', **job).status_code == 403
    result = send('finish', 'sales', **job).json['data']
    assert result['added'] == 1 and result['paid_cents'] == 19922 and result['excluded'] == 1
    assert send('finish', 'sales', **job).status_code == 409
    with w.app.app_context():
        assert HllWaybill.query.one().status == '已完成'
        assert HllImport.query.one().operator_id == ids['sales']
    new = _begin(send)
    assert _stage(send, new, 'authorize', **dict(CHECK, prior='2')).json['data']['state'] == 'current'
    assert send('status', 'sales', **new).json['data']['paid_cents'] == 19922
    with w.app.app_context():
        assert HllImport.query.count() == 1


@pytest.mark.parametrize('case', ['prior', 'amount', 'date', 'company', 'duplicate', 'missing', 'timeout',
                                  'account', 'pause', 'disabled', 'conflict', 'request_closed'])
def test_hll_relay_stop(relay, case, monkeypatch):
    from models import HllWaybill
    from routes import hll_enterprise
    send, users, ids = relay
    job = _begin(send)
    if case == 'prior':
        assert _stage(send, job, 'authorize', **dict(CHECK, prior='1')).json['data']['state'] == 'history'
    elif case == 'request_closed':
        assert send('cancel', 'sales', **job).status_code == 200
        assert send('authorize', **job, **CHECK).status_code == 409
    else:
        assert _stage(send, job, 'authorize', **CHECK).status_code == 200
        assert _stage(send, job, 'download').status_code == 200
        rows = [dict(row) for row in ROWS]
        if case == 'amount':
            rows[0]['实付金额(元)'] = 99
        if case == 'date':
            rows[0]['用车时间'] = '2026-11-30 23:59:59'
        if case == 'company':
            rows[1]['企业ID'] = '678'
        if case == 'duplicate':
            rows.append(rows[0])
        if case == 'missing':
            rows.pop()
        assert send('file', file=_file(rows), **job).status_code == 200
        if case == 'pause':
            monkeypatch.setattr(hll_enterprise, 'external_operations_paused', lambda: True)
        if case == 'disabled':
            monkeypatch.setattr(hll_enterprise, '_shipment_freight_enabled', lambda: False)
        if case == 'timeout':
            import services.hll_relay as module
            monkeypatch.setattr(module, 'monotonic', lambda: 10**12)
        if case == 'conflict':
            _commit(users['warehouse'], _file([_row(**{'实付金额(元)': 91})]))
        if case == 'account':
            job['profile'] = 'different'
        assert send('finish', 'sales', **job).status_code in (400, 403, 409)
    with w.app.app_context():
        if case == 'conflict':
            assert HllWaybill.query.one().paid == 91
        else:
            assert not HllWaybill.query.count()


def test_hll_relay_roles_and_dates(relay):
    send, users, _ = relay
    assert send('poll', 'sales', agent='a'*32).status_code == 403
    assert send('start', 'finance', **DAYS).status_code == 403
    assert send('poll').status_code == 200
    assert send('start', 'sales', start='2026-12-12', end='2026-12-01').status_code == 400
    assert send('start', 'sales', scope='other', **DAYS).status_code == 403
    assert 'hllRelay' in users['sales'].get(VIEW).text
    assert 'id="hllRelay"' not in users['finance'].get(VIEW).text

def test_relay_step(relay):
    from models import HllImport, User
    send, users, ids = relay
    job = _begin(send)
    with w.app.app_context():
        operator = w.db.session.get(User, ids['sales'])
        operator.session_version += 1
        w.db.session.commit()
    assert send('authorize', **job, **CHECK).status_code == 403
    with w.app.app_context():
        assert HllImport.query.count() == 0


def test_relay_restart_never_repeats_unresolved_export(relay, monkeypatch):
    from models import HllImport
    send, users, ids = relay
    job = _begin(send)
    assert _stage(send, job, 'authorize', **CHECK).json['data']['state'] == 'export'
    monkeypatch.setitem(w.app.extensions, 'hll_relay', None)
    again = _begin(send)
    assert _stage(send, again, 'authorize', **CHECK).json['data']['state'] == 'history'
    with w.app.app_context():
        assert HllImport.query.one().stats['outcome'] == '结果未知'


def test_relay_rejects_remote_agent(relay):
    send, users, _ = relay
    admin = users['admin']
    profile = admin.get(VIEW + '/session').json['data']['profile']
    assert admin.post(URL, data=dict(profile=profile, action='poll', scope=COMPANY, agent='a'*32),
                      environ_base={'REMOTE_ADDR': '192.0.2.10'}).status_code == 403


def test_relay_empty_list(relay):
    from models import HllImport
    send, users, _ = relay
    job = _begin(send)
    assert send('empty', **job).status_code == 200
    assert send('status', 'sales', **job).json['data']['state'] == 'empty'
    assert send('authorize', **job, **CHECK).status_code == 409
    with w.app.app_context():
        assert HllImport.query.count() == 0

def test_relay_browser_protocol():
    subprocess.run(['node', 'tests/hll_relay.cjs'], check=True, timeout=20, cwd=Path(__file__).resolve().parents[1])

def test_relay_heartbeat_same_clock_tick(relay, monkeypatch):
    import services.hll_relay as module
    monkeypatch.setattr(module, 'monotonic', lambda: 999)
    send, users, _ = relay
    job = _begin(send)
    assert _stage(send, job, 'authorize', **CHECK).json['data']['state'] == 'export'
    assert _stage(send, job, 'download').json['data']['state'] == 'download'
