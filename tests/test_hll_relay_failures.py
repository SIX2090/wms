"""Isolated HLL review probes using synthetic orders and the real WMS relay routes."""
from datetime import datetime, timedelta
from decimal import Decimal
import json

import pytest

from tests.test_hll_relay import (  # noqa: F401
    COMPANY, VIEW, _begin, _commit, _file, _row, _stage,
    hll, menu_documents, relay, shipped, w,
)


DAY = '2026-12-14'


def _snapshot(rows):
    orders, completed = [], []
    for row in rows:
        number = row['订单号']
        status = row['订单状态']
        paid = row['实付金额(元)']
        cents = '' if paid is None else str(int(Decimal(str(paid)) * 100))
        orders.append(f"{number}|{status}|{cents}|{row['用车时间']}")
        if status == '已完成':
            completed.append(f'{number}:{cents}')
    return dict(expected=','.join(r['订单号'] for r in rows),
                completed=','.join(completed), orders=','.join(orders))


def _auto_download(send, rows, monkeypatch):
    import services.hll_relay as mod

    elapsed = [0]
    midnight = datetime(2026, 12, 15, 0, 0, 2)
    monkeypatch.setattr(mod, '_now_dt', lambda: midnight + timedelta(seconds=elapsed[0]))
    monkeypatch.setattr(mod, 'monotonic', lambda: 100.0 + elapsed[0])
    job = send('claim').json['data']
    assert job['state'] == 'reading' and job['start'] == job['end'] == DAY
    fields = dict(job=job['job'], **_snapshot(rows))
    assert send('compare', **fields).json['data']['state'] == 'missing'
    assert send('authorize', prior='0', **fields).json['data']['state'] == 'export'
    assert send('download', job=job['job']).json['data']['state'] == 'download'
    return job['job'], elapsed


@pytest.mark.parametrize('fail_at', [2, 50])
def test_auto_file_runtime_error_leaves_zero_rows_and_sanitized_batch(relay, monkeypatch, fail_at):
    """No sales finish request here. The automatic file endpoint owns the transaction."""
    from models import HllImport, HllWaybill

    send, users, _ = relay
    rows = [_row(i) for i in range(60)]
    job_id, _ = _auto_download(send, rows, monkeypatch)
    previous_add = w.db.session.add
    marker = 'HLL_SYNTHETIC_PRIVATE_FAILURE_9C74'
    seen = []

    def fail_on_nth_waybill(obj, *args, **kwargs):
        if isinstance(obj, HllWaybill):
            seen.append(obj)
            if len(seen) == fail_at:
                raise RuntimeError(marker)
        return previous_add(obj, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(w.db.session, 'add', fail_on_nth_waybill)
        response = send('file', job=job_id, file=_file(rows))
    assert len(seen) == fail_at
    with w.app.app_context():
        assert HllWaybill.query.filter_by(scope=COMPANY).count() == 0
        batch = HllImport.query.filter_by(scope=COMPANY, source='浏览器同步').one()
        assert batch.stats['outcome'] == '同步失败'
        assert marker not in json.dumps(batch.stats, ensure_ascii=False)
    assert response.status_code == 503
    assert marker not in response.get_data(as_text=True)
    assert send('inspect', 'sales').json['data']['state'] == 'online'
    history = users['sales'].get(VIEW + '/history')
    assert history.status_code == 200
    assert marker not in history.get_data(as_text=True)


def test_rejected_auto_file_cannot_trigger_new_export_after_cooldown(relay, monkeypatch):
    from models import HllImport, HllWaybill

    send, _, _ = relay
    row = _row(60, **{'实付金额(元)': 50.00})
    job_id, elapsed = _auto_download(send, [row], monkeypatch)
    different = dict(row, **{'实付金额(元)': 50.01})
    rejected = send('file', job=job_id, file=_file([different]))
    assert rejected.status_code == 409
    elapsed[0] = 600
    next_task = send('claim').json['data']
    if 'job' in next_task:
        assert not (next_task['start'] <= DAY <= next_task['end'])
        assert send('empty', job=next_task['job']).status_code == 200
    else:
        assert next_task['state'] == 'online'

    assert send('poll').status_code == 200
    manual = send('start', 'sales', start=DAY, end=DAY).json['data']
    assert send('claim').json['data']['job'] == manual['job']
    job = dict(job=manual['job'])
    fields = _snapshot([row])
    assert _stage(send, job, 'compare', **fields).json['data']['state'] == 'missing'
    assert _stage(send, job, 'authorize', prior='0', **fields).json['data']['state'] == 'history'
    with w.app.app_context():
        assert HllWaybill.query.filter_by(scope=COMPANY).count() == 0
        assert HllImport.query.filter_by(scope=COMPANY, source='浏览器同步').count() == 1


@pytest.mark.parametrize('change', ['status', 'pickup'])
def test_unrelated_import_cannot_clear_an_unknown_changed_order(relay, change):
    from models import HllImport

    send, users, _ = relay
    old = _row(70)
    assert _commit(users['warehouse'], _file([old]))['added'] == 1
    if change == 'status':
        current = dict(old, 订单状态='已取消', 完成时间='', **{'实付金额(元)': None})
    else:
        current = dict(old, 用车时间='2026-12-15 10:00:00', 完成时间='2026-12-15 11:00:00')
    fields = _snapshot([current])
    job = _begin(send)
    assert _stage(send, job, 'compare', **fields).json['data']['state'] == 'missing'
    assert _stage(send, job, 'authorize', prior='0', **fields).json['data']['state'] == 'export'
    assert send('stop', reason='unknown', **job).status_code == 200

    unrelated = [
        _row(71, 用车时间='2026-12-01 10:00:00', 完成时间='2026-12-01 11:00:00'),
        _row(72, 用车时间='2026-12-30 10:00:00', 完成时间='2026-12-30 11:00:00'),
    ]
    assert _commit(users['warehouse'], _file(unrelated))['added'] == 2
    with w.app.app_context():
        original = HllImport.query.filter_by(scope=COMPANY, source='浏览器同步').one()
        assert original.stats['outcome'] == '结果未知'
        assert not original.stats.get('resolved_by_batch')
    retry = _begin(send)
    assert _stage(send, retry, 'compare', **fields).json['data']['state'] == 'missing'
    assert _stage(send, retry, 'authorize', prior='0', **fields).json['data']['state'] == 'history'


def test_admin_cannot_resolve_active_export_before_file_return(relay):
    from models import HllImport, HllWaybill

    send, users, _ = relay
    rows = [_row(80)]
    fields = _snapshot(rows)
    job = _begin(send)
    assert _stage(send, job, 'compare', **fields).json['data']['state'] == 'missing'
    assert _stage(send, job, 'authorize', prior='0', **fields).json['data']['state'] == 'export'
    with w.app.app_context():
        batch_id = HllImport.query.filter_by(scope=COMPANY, source='浏览器同步').one().id
    attempt = users['admin'].post(
        f'{VIEW}/history/{batch_id}/resolve', json={'reason': '模拟另一窗口在官方文件尚未回传时试图解除'})
    assert attempt.status_code == 409
    assert _stage(send, job, 'download').json['data']['state'] == 'download'
    assert send('file', file=_file(rows), **job).status_code == 200
    assert send('finish', 'sales', **job).json['data']['added'] == 1
    with w.app.app_context():
        assert HllWaybill.query.filter_by(scope=COMPANY).one().waybill == rows[0]['订单号']
        assert HllImport.query.filter_by(scope=COMPANY, source='浏览器同步').one().stats['outcome'] == '同步成功'
