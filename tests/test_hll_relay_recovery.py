"""历史订单接单恢复和防重。仅使用隔离 WMS、合成官网响应及内存文件。"""
from datetime import datetime, timedelta
from decimal import Decimal

from tests.test_hll_relay import (  # noqa: F401
    _begin, _commit, _file, _row, _stage, hll, menu_documents, relay, shipped, w,
)


def _set_time(monkeypatch, wall):
    import services.hll_relay as mod

    monkeypatch.setattr(mod, '_now_dt', lambda: wall)
    monkeypatch.setattr(mod, 'monotonic', lambda: (wall - datetime(2026, 1, 1)).total_seconds())


def _portal(row):
    num, paid = row['订单号'], row['实付金额(元)']
    cents = '' if paid is None else str(int(Decimal(str(paid)) * 100))
    return dict(expected=num, completed=f'{num}:{cents}' if row['订单状态'] == '已完成' else '',
                orders=f"{num}|{row['订单状态']}|{cents}|{row['用车时间']}")


def test_overdue_completion_survives_interrupted_compare_and_restart(relay, monkeypatch):
    """第十天查到已完成后，授权前查询失败，不得丢掉唯一的在途跟踪。"""
    from models import HllImport, HllWaybill

    send = relay[0]
    _set_time(monkeypatch, datetime(2027, 1, 1, 0, 0, 5))
    daily = send('claim').json['data']
    assert daily['start'] == daily['end'] == '2026-12-31'
    transit = _row(551, 用车时间='2026-12-31 18:00:00', 完成时间='', 订单状态='运输中',
                   **{'实付金额(元)': None})
    assert send('compare', job=daily['job'], **_portal(transit)).json['data']['state'] == 'empty'

    _set_time(monkeypatch, datetime(2027, 1, 10, 0, 0, 5))
    daily = send('claim').json['data']
    assert daily['start'] == daily['end'] == '2027-01-09'
    assert send('empty', job=daily['job']).status_code == 200
    _set_time(monkeypatch, datetime(2027, 1, 10, 0, 2, 5))
    rolling = send('claim').json['data']
    assert (rolling['start'], rolling['end']) == ('2027-01-03', '2027-01-08')
    assert send('empty', job=rolling['job']).status_code == 200

    now = datetime(2027, 1, 10, 0, 4, 5)
    _set_time(monkeypatch, now)
    first = send('claim').json['data']
    assert first['start'] <= '2026-12-31' <= first['end']
    done = dict(transit, 完成时间='2027-01-09 21:00:00', 订单状态='已完成', **{'实付金额(元)': 266.00})
    assert send('compare', job=first['job'], **_portal(done)).json['data']['state'] == 'missing'
    assert send('stop', job=first['job'], reason='query').status_code == 200
    with w.app.app_context():
        assert HllWaybill.query.count() == 0
        assert HllImport.query.filter_by(source='浏览器同步').count() == 0

    monkeypatch.setitem(w.app.extensions, 'hll_relay', None)
    _set_time(monkeypatch, now + timedelta(seconds=30))
    assert send('claim').json['data'] == {'state': 'online'}
    _set_time(monkeypatch, now + timedelta(seconds=301))
    retry = send('claim').json['data']
    assert retry['state'] == 'reading', '授权前中断后丢失超期完单，退避结束仍未派发'
    assert retry['start'] <= '2026-12-31' <= retry['end']
    job = retry['job']
    assert send('compare', job=job, **_portal(done)).json['data']['state'] == 'missing'
    assert send('authorize', job=job, prior='0', **_portal(done)).json['data']['state'] == 'export'
    assert send('download', job=job).json['data']['state'] == 'download'
    assert send('file', job=job, file=_file([done])).json['data']['added'] == 1
    with w.app.app_context():
        saved = HllWaybill.query.one()
        assert (saved.waybill, saved.status, saved.paid) == (done['订单号'], '已完成', Decimal('266.00'))
        assert HllImport.query.filter_by(source='浏览器同步').one().stats['outcome'] == '同步成功'
    _set_time(monkeypatch, now + timedelta(seconds=430))
    assert send('claim').json['data'] == {'state': 'online'}


def test_review_blocks_only_overlapping_dates_after_midnight(relay, monkeypatch):
    """待核对日保持防重保护，不影响次日新的昨日任务。"""
    from models import HllImport

    send, users, _ = relay
    old = _row(552, 用车时间='2026-12-14 09:00:00', 完成时间='2026-12-14 10:00:00', 车牌号='粤B11111')
    assert _commit(users['warehouse'], _file([old]))['added'] == 1
    _set_time(monkeypatch, datetime(2026, 12, 15, 0, 0, 2))
    first = send('claim').json['data']
    protected = '2026-12-14'
    assert first['start'] == first['end'] == protected
    diff = dict(old, 用车时间='2026-12-14 09:05:00', 车牌号='粤B22222')
    job = first['job']
    assert send('compare', job=job, **_portal(diff)).json['data']['state'] == 'missing'
    assert send('authorize', job=job, prior='0', **_portal(diff)).json['data']['state'] == 'export'
    assert send('download', job=job).json['data']['state'] == 'download'
    assert send('file', job=job, file=_file([diff])).status_code == 409
    assert send('inspect', 'sales').json['data']['auto_sync_state'] == 'needs_review'
    with w.app.app_context():
        assert HllImport.query.filter_by(source='浏览器同步').one().stats['outcome'] == '待核对'

    _set_time(monkeypatch, datetime(2026, 12, 16, 0, 0, 2))
    next_daily = send('claim').json['data']
    assert next_daily['state'] == 'reading', '旧批次不应暂停全企业无重叠的昨日任务'
    assert next_daily['start'] == next_daily['end'] == '2026-12-15'
    assert send('empty', job=next_daily['job']).status_code == 200
    # 无论遇阻跳过整段，还是拆成安全的子区间，待核对日期均不得再派。
    for minute in (2, 4, 6):
        _set_time(monkeypatch, datetime(2026, 12, 16, 0, minute, 2))
        candidate = send('claim').json['data']
        if candidate['state'] == 'reading':
            assert not candidate['start'] <= protected <= candidate['end']
            assert send('empty', job=candidate['job']).status_code == 200
        else:
            assert candidate == {'state': 'online'}
    with w.app.app_context():
        assert HllImport.query.filter_by(source='浏览器同步').one().stats['outcome'] == '待核对'


def test_saved_in_transit_to_cancelled_requires_reconciliation(relay):
    send, users, _ = relay
    transit = _row(553, 订单状态='运输中', 完成时间='', **{'实付金额(元)': None})
    assert _commit(users['warehouse'], _file([transit]))['added'] == 1
    cancelled = dict(transit, 订单状态='已取消', **{'实付金额(元)': 0})
    reply = _stage(send, _begin(send), 'compare', **_portal(cancelled))
    assert reply.json['data']['state'] == 'missing', '已存运输中变为已取消，不应按无单或一致处理'


def test_saved_completed_order_absent_from_portal_is_conflict(relay):
    from models import HllImport

    send, users, _ = relay
    a, b = _row(554), _row(555)
    assert _commit(users['warehouse'], _file([a, b]))['added'] == 2
    job = _begin(send)
    reply = _stage(send, job, 'compare', **_portal(b))
    assert reply.json['data']['state'] == 'conflict', '官网缺少已存已完成单，不能盲目申请导出'
    assert send('authorize', **job, prior='0', **_portal(b)).status_code == 409
    with w.app.app_context():
        assert HllImport.query.filter_by(source='浏览器同步').count() == 0


def test_six_login_failures_pause_until_operator_recovers(relay, monkeypatch):
    from models import HllImport

    send = relay[0]
    start = datetime(2026, 12, 15, 0, 0, 2)
    # 间隔超过最长退避时长，验证每日上限，避免将短暂冷却误判为停止派发。
    for attempt in range(6):
        _set_time(monkeypatch, start + timedelta(seconds=attempt * 1801))
        claim = send('claim').json['data']
        assert claim['state'] == 'reading' and claim['start'] == claim['end'] == '2026-12-14'
        assert send('stop', job=claim['job'], reason='login').status_code == 200
    monkeypatch.setitem(w.app.extensions, 'hll_relay', None)
    _set_time(monkeypatch, start + timedelta(hours=4))
    assert send('claim').json['data'] == {'state': 'online'}, '同日连续六次登录失效，等待本人恢复，不能继续派单'
    info = send('inspect', 'sales').json['data']
    assert info['portal_login'] == 'expired'
    assert info['retry_count'] == info['max_retries'] == 6
    with w.app.app_context():
        assert HllImport.query.filter_by(source='浏览器同步').count() == 0
