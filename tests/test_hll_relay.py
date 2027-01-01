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
    from datetime import datetime as _dt
    import json as _json
    from core.settings import set_system_setting
    from routes import hll_enterprise
    import services.hll_relay as relay_mod
    monkeypatch.setattr(hll_enterprise, 'external_operations_paused', lambda: False)
    monkeypatch.setattr(relay_mod, '_now_dt', lambda: _dt(2026, 12, 31, 12, 0, 0))
    monkeypatch.setitem(w.app.extensions, 'hll_relay', None)
    with w.app.app_context():
        set_system_setting(
            f'hll_auto_state:{COMPANY}',
            _json.dumps({'checked_days': ['2026-12-30'], 'last_backfill_day': '2026-12-31'}),
        )
        w.db.session.commit()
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

def test_relay_connection_states(relay, monkeypatch):
    import services.hll_relay as module
    send, users, _ = relay
    clock = [100]
    monkeypatch.setattr(module, 'monotonic', lambda: clock[0])

    def view():
        response = send('inspect', 'sales')
        assert response.status_code == 200
        data = response.json['data']
        assert not {'job', 'agent', 'operator', 'profile', 'scope'} & data.keys()
        return data

    assert view()['state'] == 'offline'
    assert '离线' in send('start', 'sales', **DAYS).json['msg']
    assert send('inspect', 'finance').status_code == 403
    assert send('poll').status_code == 200
    assert view()['state'] == 'online' and view()['last_seen']
    clock[0] += 75
    assert view()['state'] == 'reconnecting'
    assert send('start', 'sales', **DAYS).status_code == 409
    clock[0] += 75
    assert view()['state'] == 'offline'
    job = _begin(send)
    assert view()['state'] == 'busy' and view()['start'] == DAYS['start']
    assert '正在同步' in send('start', 'warehouse', **DAYS).json['msg']
    assert send('release', agent='b'*32).status_code == 409
    assert send('release', 'sales', agent='a'*32).status_code == 403
    assert send('release').status_code == 200
    assert view()['state'] == 'offline'
    assert send('authorize', **job, **CHECK).status_code == 409
    assert send('claim', agent='b'*32).json['data'] == {'state':'online'}
    assert view()['state'] == 'online'


@pytest.mark.parametrize('outcome', ['history_close', 'empty', 'history', 'unknown'])
def test_terminal_result_frees_agent_before_owner_polls(relay, outcome):
    send, _, _ = relay
    old = _begin(send)
    if outcome == 'empty':
        result = send('empty', **old)
    elif outcome == 'history':
        result = _stage(send, old, 'authorize', **dict(CHECK, prior='1'))
    else:
        if outcome == 'unknown':
            assert _stage(send, old, 'authorize', **CHECK).json['data']['state'] == 'export'
        result = send('stop', reason='history_close', **old)
    assert result.json['data']['state'] == outcome
    view = send('inspect', 'warehouse').json['data']
    assert view['state'] == 'online' and not view['phase'] and not view['start']
    if outcome != 'unknown':
        assert view['last_result'] == outcome
    assert send('status', 'warehouse', **old).status_code == 403
    new = _begin(send)
    assert send('status', 'sales', **old).json['data']['state'] == outcome
    assert send('status', 'sales', **old).status_code == 409
    assert send('cancel', 'sales', **old).status_code == 409
    assert send('status', 'sales', **new).json['data']['state'] == 'reading'
    if outcome == 'unknown':
        assert _stage(send, new, 'authorize', **CHECK).json['data']['state'] == 'history'


def test_relay_loss_and_restart(relay, monkeypatch):
    import services.hll_relay as module
    send, users, _ = relay
    job = _begin(send)
    assert send('stop', reason='company', **job).status_code == 200
    assert send('status', 'sales', **job).json['data']['state'] == 'company'
    assert send('inspect', 'warehouse').json['data']['last_result'] == 'company'
    job = _begin(send)
    assert _stage(send, job, 'authorize', **CHECK).json['data']['state'] == 'export'
    monkeypatch.setitem(w.app.extensions, 'hll_relay', None)
    assert send('inspect', 'sales').json['data']['state'] == 'offline'
    assert send('claim').json['data'] == {'state':'online'}
    assert send('status', 'sales', **job).status_code == 409
    assert send('inspect', 'sales').json['data']['last_result'] == '结果未知'


def test_relay_success_summary(relay):
    send, users, _ = relay
    job = _begin(send)
    assert _stage(send, job, 'authorize', **CHECK).json['data']['state'] == 'export'
    assert _stage(send, job, 'download').status_code == 200
    assert send('file', file=_file(ROWS), **job).status_code == 200
    assert send('finish', 'sales', **job).status_code == 200
    data = send('inspect', 'warehouse').json['data']
    assert data['last_success'] and data['last_result'] == '同步成功'
    assert data['state'] == 'online'


def test_relay_disallows_stale_operator(relay):
    from models import User
    send, _, ids = relay
    assert send('claim').status_code == 200
    with w.app.app_context():
        operator = w.db.session.get(User, ids['admin'])
        operator.session_version += 1
        w.db.session.commit()
    assert send('inspect', 'warehouse').json['data']['state'] == 'offline'
    assert send('start', 'sales', **DAYS).status_code == 409


def test_relay_expired_lease_cannot_resume_export(relay, monkeypatch):
    import services.hll_relay as module
    send, _, _ = relay
    clock = [500]
    monkeypatch.setattr(module, 'monotonic', lambda: clock[0])
    job = _begin(send)
    assert _stage(send, job, 'authorize', **CHECK).json['data']['state'] == 'export'
    clock[0] += 60
    assert send('status', 'sales', **job).status_code == 200
    clock[0] += 16
    assert send('claim').json['data'] == {'state': 'online'}
    assert send('download', **job).status_code == 409
    retry = _begin(send)
    assert _stage(send, retry, 'authorize', **CHECK).json['data']['state'] == 'history'


def test_relay_compare_does_not_authorize(relay):
    from models import HllImport, HllWaybill
    send, _, _ = relay
    job = _begin(send)
    checks = dict(expected=CHECK['expected'], completed=CHECK['completed'])
    assert send('compare', 'sales', **job, **checks).status_code == 403
    assert send('compare', agent='c' * 32, **job, **checks).status_code == 403
    assert _stage(send, job, 'compare', **checks).json['data']['state'] == 'missing'
    assert send('download', **job).status_code == 409
    assert send('status', 'sales', **job).json['data']['state'] == 'reading'
    with w.app.app_context():
        assert not HllImport.query.count() and not HllWaybill.query.count()
    drift = dict(CHECK, completed=ROWS[0]['订单号'] + ':19923')
    assert _stage(send, job, 'authorize', **drift).json['data']['state'] == 'conflict'
    assert send('status', 'sales', **job).json['data']['state'] == 'conflict'
    job = _begin(send)
    assert _stage(send, job, 'compare', **checks).json['data']['state'] == 'missing'
    assert _stage(send, job, 'authorize', **dict(CHECK, prior='1')).json['data']['state'] == 'history'
    assert send('status', 'sales', **job).json['data']['state'] == 'history'
    job = _begin(send)
    assert send('stop', reason='history_close', **job).json['data']['state'] == 'history_close'
    assert send('status', 'sales', **job).json['data']['state'] == 'history_close'
    with w.app.app_context():
        assert not HllImport.query.count()


def test_relay_compare_saved_orders(relay):
    from models import HllImport
    send, _, _ = relay
    job = _begin(send)
    assert _stage(send, job, 'authorize', **CHECK).json['data']['state'] == 'export'
    assert _stage(send, job, 'download').status_code == 200
    assert send('file', file=_file(ROWS), **job).status_code == 200
    assert send('finish', 'sales', **job).json['data']['added'] == 1
    job = _begin(send)
    checks = dict(expected=CHECK['expected'], completed=CHECK['completed'])
    assert _stage(send, job, 'compare', **checks).json['data']['state'] == 'current'
    assert send('authorize', **job, **CHECK).status_code == 409
    assert send('status', 'sales', **job).json['data']['paid_cents'] == 19922
    with w.app.app_context():
        assert HllImport.query.count() == 1


def test_relay_same_day_multiple_dates(relay):
    """Completed historical exports do not block syncing another date range on the same day."""
    from models import HllImport, HllWaybill
    send, _, _ = relay
    assert send('poll').status_code == 200
    row_a = _row(10, 用车时间='2026-12-10 09:00:00', **{'实付金额(元)': 88.50})
    job_a = dict(job=send('start', 'sales', start='2026-12-10', end='2026-12-10').json['data']['job'])
    assert send('claim').json['data']['job'] == job_a['job']
    check_a = dict(expected=row_a['订单号'], completed=row_a['订单号'] + ':8850', prior='0')
    assert _stage(send, job_a, 'authorize', **check_a).json['data']['state'] == 'export'
    assert _stage(send, job_a, 'download').status_code == 200
    assert send('file', file=_file([row_a]), **job_a).status_code == 200
    assert send('finish', 'sales', **job_a).json['data']['added'] == 1
    # Same day, second different date range: portal only has completed prior exports -> prior='0'
    row_b = _row(11, 用车时间='2026-12-11 10:00:00', **{'实付金额(元)': 120.00})
    job_b = dict(job=send('start', 'sales', start='2026-12-11', end='2026-12-11').json['data']['job'])
    assert send('claim').json['data']['job'] == job_b['job']
    check_b = dict(expected=row_b['订单号'], completed=row_b['订单号'] + ':12000', prior='0')
    assert _stage(send, job_b, 'authorize', **check_b).json['data']['state'] == 'export'
    assert _stage(send, job_b, 'download').status_code == 200
    assert send('file', file=_file([row_b]), **job_b).status_code == 200
    assert send('finish', 'sales', **job_b).json['data']['added'] == 1
    # Pending/unknown prior export still blocks
    row_c = _row(12, 用车时间='2026-12-12 11:00:00', **{'实付金额(元)': 60.00})
    job_c = dict(job=send('start', 'sales', start='2026-12-12', end='2026-12-12').json['data']['job'])
    assert send('claim').json['data']['job'] == job_c['job']
    check_c = dict(expected=row_c['订单号'], completed=row_c['订单号'] + ':6000', prior='1')
    assert _stage(send, job_c, 'authorize', **check_c).json['data']['state'] == 'history'
    with w.app.app_context():
        assert HllWaybill.query.count() == 2
        assert HllImport.query.count() == 2


def test_daily_export_requires_missing_compare(relay, monkeypatch):
    from datetime import datetime
    from models import HllImport
    import services.hll_relay as relay_mod
    send, _, _ = relay
    monkeypatch.setattr(relay_mod, '_now_dt', lambda: datetime(2027, 1, 1, 0, 0, 1))
    claim = send('claim').json['data']
    assert claim['start'] == claim['end'] == '2026-12-31'
    # A valid-looking payload alone must never authorize an unattended export.
    job = dict(job=claim['job'])
    assert send('authorize', **job, **CHECK).status_code == 409
    with w.app.app_context():
        assert HllImport.query.count() == 0
    assert send('empty', **job).json['data']['state'] == 'empty'
    assert send('claim').json['data'] == {'state': 'online'}


def test_relay_daily_midnight_auto_sync(relay, monkeypatch):
    """At 00:00, auto-sync checks yesterday first: no export on empty/current, full save on missing."""
    from datetime import datetime as _dt
    from core.settings import set_system_setting
    from models import HllImport, HllWaybill
    import services.hll_relay as relay_mod

    send, _, ids = relay
    now_clock = [100.0]
    wall = [_dt(2026, 12, 31, 12, 0, 0)]
    monkeypatch.setattr(relay_mod, 'monotonic', lambda: now_clock[0])
    monkeypatch.setattr(relay_mod, '_now_dt', lambda: wall[0])

    # 1. Already completed today's check & backfill -> claim stays online
    assert send('claim').json['data'] == {'state': 'online'}
    assert send('inspect', 'sales').json['data']['auto_sync'] is True

    # 2. 00:00, yesterday (2027-01-01) has NO orders -> empty, 0 exports, 0 batches, no repeat after restart
    wall[0] = _dt(2027, 1, 2, 0, 0, 3)
    claimed = send('claim').json['data']
    assert claimed['state'] == 'reading' and claimed['start'] == '2027-01-01' and claimed['end'] == '2027-01-01'
    assert send('empty', job=claimed['job']).json['data']['state'] == 'empty'
    assert send('inspect', 'sales').json['data']['state'] == 'online'
    assert send('claim').json['data'] == {'state': 'online'}
    # Even after in-memory restart inside cooldown, persisted state prevents duplicate daily dispatch
    monkeypatch.setitem(w.app.extensions, 'hll_relay', None)
    assert send('claim').json['data'] == {'state': 'online'}
    with w.app.app_context():
        assert HllWaybill.query.count() == 0 and HllImport.query.count() == 0

    # 3. Next day 00:00, yesterday (2027-01-02) has missing completed order -> full auto save without manual finish
    wall[0] = _dt(2027, 1, 3, 0, 0, 2)
    claimed2 = send('claim').json['data']
    assert claimed2['state'] == 'reading' and claimed2['start'] == '2027-01-02' and claimed2['end'] == '2027-01-02'
    job2 = dict(job=claimed2['job'])
    row2 = _row(21, 用车时间='2027-01-02 10:20:00', 完成时间='2027-01-02 11:00:00', **{'实付金额(元)': 156.80})
    chk2 = dict(expected=row2['订单号'], completed=row2['订单号'] + ':15680')
    # Agent poll keeps auto job alive past 75s without a manual initiating tab
    now_clock[0] += 60
    assert send('poll').json['data']['state'] == 'online'
    now_clock[0] += 40
    assert send('compare', **job2, **chk2).json['data']['state'] == 'missing'
    assert send('authorize', **job2, **chk2, prior='0').json['data']['state'] == 'export'
    assert send('download', **job2).json['data']['state'] == 'download'
    saved = send('file', file=_file([row2]), **job2)
    assert saved.status_code == 200
    assert saved.json['data']['state'] == 'done' and saved.json['data']['added'] == 1
    assert saved.json['data']['paid_cents'] == 15680
    assert send('inspect', 'sales').json['data']['state'] == 'online'
    with w.app.app_context():
        assert HllWaybill.query.count() == 1
        assert HllImport.query.one().operator_id == ids['admin']
        assert HllImport.query.one().stats['outcome'] == '同步成功'

    # 4. Next day 00:00, yesterday (2027-01-03) already saved -> compare returns current, 0 export
    row3 = _row(22, 用车时间='2027-01-03 11:00:00', 完成时间='2027-01-03 12:00:00', **{'实付金额(元)': 90.00})
    _commit(relay[1]['warehouse'], _file([row3]))
    wall[0] = _dt(2027, 1, 4, 0, 1, 0)
    claimed3 = send('claim').json['data']
    assert claimed3['start'] == '2027-01-03' and claimed3['end'] == '2027-01-03'
    job3 = dict(job=claimed3['job'])
    assert send('compare', **job3, expected=row3['订单号'], completed=row3['订单号'] + ':9000').json['data']['state'] == 'current'
    assert send('authorize', **job3, expected=row3['订单号'], completed=row3['订单号'] + ':9000', prior='0').status_code == 409
    assert send('inspect', 'sales').json['data']['state'] == 'online'

    # 5. Next day 00:00, amount mismatch in uploaded file rolls back and frees relay, preserving unknown batch
    wall[0] = _dt(2027, 1, 5, 0, 0, 5)
    claimed4 = send('claim').json['data']
    job4 = dict(job=claimed4['job'])
    row4 = _row(23, 用车时间='2027-01-04 14:00:00', 完成时间='2027-01-04 15:00:00', **{'实付金额(元)': 50.00})
    bad_row4 = dict(row4, **{'实付金额(元)': 99.00})
    chk4 = dict(expected=row4['订单号'], completed=row4['订单号'] + ':5000')
    assert send('compare', **job4, **chk4).json['data']['state'] == 'missing'
    assert send('authorize', **job4, **chk4, prior='0').json['data']['state'] == 'export'
    assert send('download', **job4).json['data']['state'] == 'download'
    assert send('file', file=_file([bad_row4]), **job4).status_code == 409
    assert send('inspect', 'sales').json['data']['state'] == 'online'

    # 6. Disabled via system_setting -> never dispatches
    with w.app.app_context():
        set_system_setting('hll_auto_sync_enabled', '0')
        w.db.session.commit()
    wall[0] = _dt(2027, 1, 6, 0, 0, 5)
    assert send('claim').json['data'] == {'state': 'online'}
    assert send('inspect', 'sales').json['data']['auto_sync'] is False
