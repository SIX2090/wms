"""Single Windows WMS process. The operator's browser owns the portal session."""
from datetime import date, datetime, timedelta
import re
from secrets import token_hex
from threading import Lock
from time import monotonic
from typing import Literal

from flask import abort, current_app, request
from flask_login import current_user
from pydantic import BaseModel, ConfigDict, Field

from db import db
from models import HllImport, HllWaybill, User
from services.hll_auto_schedule import (
    auto_sync_enabled, effective_portal_login, has_unresolved_unknown, load_auto_state,
    mark_auto_dispatched, overdue_unfinished_count, pick_next_auto_range, record_auto_outcome,
    record_portal_check, update_tracked_unfinished, _pickup_matches, _forget_saved,
)
from services.hll_import import LIMIT

_LOCK = Lock()
_AGENT = {'release', 'poll', 'claim', 'compare', 'authorize', 'download', 'file', 'stop', 'empty'}
_PROGRESSABLE = {'待接单', '已接单', '运输中', '待确认回单'}
_PICKUP_RE = re.compile(r'^\d{4}-\d\d-\d\d(?: (?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)?$')


def _now_dt():
    return datetime.now()


class RelayForm(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['inspect', 'release', 'start', 'status', 'cancel', 'finish', 'poll', 'claim', 'compare', 'authorize',
                    'download', 'file', 'stop', 'empty']
    profile: str = Field(max_length=64)
    scope: str = Field(max_length=32)
    agent: str = Field('', pattern=r'^[0-9a-f]{32}$')
    job: str = Field('', pattern=r'^[0-9a-f]{32}$')
    start: date | None = None
    end: date | None = None
    expected: str = Field('', max_length=200000)
    completed: str = Field('', max_length=350000)
    orders: str = Field('', max_length=600000)
    prior: int | None = Field(None, ge=0)
    reason: Literal['unknown', 'login', 'company', 'query', 'owner', 'failed',
                    'verify_orders', 'history_open', 'history_read', 'history_close', 'history_changed'] = 'unknown'


def _parse_orders(raw):
    if not raw:
        return {}
    parsed = {}
    for item in raw.split(','):
        parts = item.split('|')
        if len(parts) != 4:
            abort(400)
        num, status, cents, pickup = parts
        if (not re.fullmatch('[0-9]{19}', num) or not status or len(status) > 32
                or (cents != '' and not re.fullmatch('[0-9]{1,12}', cents))
                or not _PICKUP_RE.fullmatch(pickup) or num in parsed):
            abort(400)
        parsed[num] = (status, int(cents) if cents != '' else None, pickup)
    return parsed


def _authorize(job, form):
    ids = form.expected.split(',') if form.expected else []
    pairs = form.completed.split(',') if form.completed else []
    parsed_orders = _parse_orders(form.orders)
    if (not ids or not all(re.fullmatch('[0-9]{19}', v) for v in ids) or len(set(ids)) != len(ids)
            or not all(re.fullmatch('[0-9]{19}:[0-9]{1,12}', v) for v in pairs)):
        abort(400)
    if not pairs and not parsed_orders:
        abort(400)
    paid = {v[:19]: int(v[20:]) for v in pairs}
    if len(paid) != len(pairs) or not paid.keys() <= set(ids):
        abort(400)
    if parsed_orders and set(parsed_orders) != set(ids):
        abort(400)
    # Serialize with manual imports and other processes before granting a single click.
    if form.action == 'authorize':
        if job.get('auto') and 'compared' not in job:
            abort(409)
        if 'compared' in job and job['compared'] != (form.expected, form.completed, form.orders):
            return 'conflict'
        db.session.execute(db.update(HllImport).where(db.false()).values(scope=form.scope))

    if parsed_orders and form.action == 'compare':
        update_tracked_unfinished(form.scope, str(job['start']), str(job['end']), parsed_orders, _now_dt())

    bills = {}
    for i in range(0, len(ids), 400):
        bills.update((b.waybill, b) for b in HllWaybill.query.filter_by(scope=form.scope).filter(
            HllWaybill.waybill.in_(ids[i:i+400])))
    range_start = datetime.combine(job['start'], datetime.min.time())
    range_end = datetime.combine(job['end'] + timedelta(days=1), datetime.min.time())
    in_range = HllWaybill.query.filter(
        HllWaybill.scope == form.scope, HllWaybill.pickup >= range_start, HllWaybill.pickup < range_end,
    ).all()

    has_new = any(k not in bills for k in paid)
    has_progress = any(k in bills and bills[k].status in _PROGRESSABLE for k in paid)
    # 官网未返回的旧单无法靠下载本次列表修正。防止为同一缺口反复导出。
    absent = any(b.status == '已完成' and b.waybill not in bills for b in in_range)
    has_status_change = any(
        k in bills and bills[k].status != value[0] for k, value in parsed_orders.items()
    ) or any(b.status == '已完成' and k not in paid for k, b in bills.items())
    # HLL-09：逐单核对精确用车日期/时间
    has_date_change = any(
        k in bills and not _pickup_matches(bills[k].pickup, parsed_orders[k][2])
        for k in parsed_orders
    )
    has_conflict = any(
        k in bills and bills[k].status not in _PROGRESSABLE and (
            bills[k].status != '已完成' or bills[k].paid is None or int(bills[k].paid * 100) != paid[k]
            or not job['start'] <= bills[k].pickup.date() <= job['end']
            or bills[k].details.get('_hll_review') or bills[k].details.get('_hll_price_review')
        )
        for k in paid
    )
    needs_sync = has_new or has_progress or has_status_change or has_date_change
    if (has_conflict or absent) and not needs_sync:
        return 'conflict'
    if not needs_sync:
        if not paid:
            return 'empty'
        _forget_saved(form.scope, paid.keys())
        job['summary'] = dict(skipped=len(paid), paid_cents=sum(paid.values()))
        return 'current'
    if form.action == 'compare':
        job['compared'] = (form.expected, form.completed, form.orders)
        return 'missing'
    start, end = str(job['start']), str(job['end'])
    if form.prior != 0 or has_unresolved_unknown(form.scope, start, end):
        return 'history'
    # A lost response, browser crash or server restart must not allow a blind retry.
    batch = HllImport(scope=form.scope, operator_id=job['user'], created=_now_dt(), source='浏览器同步',
                      stats=dict(start=start, end=end, total=len(ids), added=0, updated=0, skipped=0,
                                 errors=0, review=0, ms=0, outcome='结果未知',
                                 expected_ids=ids, completed_cents=paid,
                                 expected_orders={k: list(v) for k, v in parsed_orders.items()},
                                 error='已授权导出，等待回传，勿重复提交'))
    db.session.add(batch)
    db.session.flush()
    job.update(batch=batch.id, expected=form.expected, completed=form.completed, orders=parsed_orders)
    db.session.commit()
    return 'export'


def _connection(state, job, online, now):
    # Never expose agent/job tokens, account names or file contents to observers.
    stamp = '%Y-%m-%d %H:%M:%S'
    outcome = HllImport.stats['outcome'].as_string()
    history = HllImport.query.filter_by(scope=state['scope'], source='浏览器同步')
    latest = history.with_entities(HllImport.created, outcome).order_by(HllImport.id.desc()).first()
    success = history.filter(outcome.in_(('同步成功', '部分完成'))).with_entities(
        HllImport.created).order_by(HllImport.id.desc()).first()
    last = state.get('last')
    result = latest[1] if latest else ''
    if last and (not latest or last[0] > latest[0]):
        result = last[1]
    status = 'offline'
    if online:
        status = 'busy' if job else 'online'
    elif state['agent'] and now - state['seen'] < 150:
        status = 'reconnecting'
    auto_rec = load_auto_state(state['scope'])
    enabled = auto_sync_enabled()
    now_dt = _now_dt()
    today = now_dt.date()
    today_str = str(today)
    yesterday_str = str(today - timedelta(days=1))
    auto_state = 'disabled' if not enabled else ('running' if job and job.get('auto') else auto_rec.get('auto_state', 'idle'))
    portal_login = effective_portal_login(auto_rec, now_dt)
    retry_count = int(auto_rec.get('retry_count') or 0) if auto_rec.get('retry_day') == today_str else 0
    next_retry_at = auto_rec.get('next_retry_at', '').replace('T', ' ')[:16]
    if not enabled:
        next_run = ''
    elif auto_state == 'waiting_login' and not next_retry_at:
        next_run = '等待管理员重新登录并核验'
    elif auto_state == 'needs_review':
        next_run = '已暂停（待人工核对解除）'
    elif auto_state in ('waiting_login', 'retry_wait') and next_retry_at:
        next_run = next_retry_at
    elif yesterday_str not in auto_rec.get('checked_days', []):
        next_run = '待补偿昨日订单'
    elif auto_rec.get('last_backfill_day') != today_str:
        next_run = '待执行近 7 天回查'
    else:
        next_run = f'{today + timedelta(days=1)} 00:00'
    return dict(
        state=status, server_state=status, extension_state='normal' if online else 'offline',
        portal_login=portal_login,
        portal_checked_at=auto_rec.get('portal_checked_at', ''),
        company_state=auto_rec.get('company_state', 'unverified'),
        auto_sync=enabled, auto_sync_state=auto_state,
        daily_day=auto_rec.get('daily_day', ''),
        daily_state=auto_rec.get('daily_state', ''),
        backfill_day=auto_rec.get('backfill_day', ''),
        backfill_state=auto_rec.get('backfill_state', ''),
        retry_count=retry_count, max_retries=6, next_retry_at=next_retry_at,
        next_run=next_run,
        overdue_unfinished_count=overdue_unfinished_count(state['scope'], today),
        last_seen=state.get('last_seen', ''), last_result=result,
        last_success=success[0].strftime(stamp) if success else '',
        phase=job['state'] if job else '', start=str(job['start']) if job else '',
        end=str(job['end']) if job else '',
    )


def _finalize_terminal(state, receipts, job, now, now_dt):
    if len(receipts) >= 64:
        del receipts[next(iter(receipts))]
    receipts[job['id']] = dict(at=now, user=job['user'], version=job['version'],
                               result=dict(state=job['state'], **job.get('summary', {})))
    state['last'] = (now_dt, job['state'])
    state['task'] = None
    if job.get('auto'):
        record_auto_outcome(state['scope'], job, job['state'], now_dt)
    elif job['state'] == 'login':
        record_portal_check(state['scope'], now_dt, login_state='expired')
    elif job['state'] == 'company':
        record_portal_check(state['scope'], now_dt, company_state='mismatch')
    elif job['state'] in ('empty', 'current'):
        record_portal_check(state['scope'], now_dt, login_state='logged_in', company_state='verified')


def _handle_poll_or_claim(state, form, job, online, now, now_dt):
    if (online or job) and state['agent'] != form.agent:
        abort(409)
    if (online or job) and state['operator'] != (current_user.id, current_user.session_version):
        abort(403)
    state['last_seen'] = now_dt.strftime('%Y-%m-%d %H:%M:%S')
    state.update(agent=form.agent, seen=now, operator=(current_user.id, current_user.session_version))
    if form.action == 'poll' and job and job.get('auto'):
        job['seen'] = now
    if form.action == 'claim' and not job:
        picked, kind = pick_next_auto_range(state['scope'], now_dt)
        if picked:
            mark_auto_dispatched(state['scope'], now_dt)
            operator_id, version = state['operator']
            job = dict(id=token_hex(16), user=operator_id, version=version, state='reading',
                       started=now, seen=now, start=picked[0], end=picked[1], auto=True, auto_kind=kind)
            state['task'] = job
            return dict(state='reading', job=job['id'], start=str(job['start']), end=str(job['end']))
    if form.action == 'claim' and job and job['state'] == 'queued':
        job['state'] = 'reading'
        return dict(state='reading', job=job['id'], start=str(job['start']), end=str(job['end']))
    return dict(state='online')


def _verify_active_actors(state, job):
    user = db.session.get(User, job['user'])
    actor = db.session.get(User, state['operator'][0])
    if (not user or user.session_version != job['version'] or user.status != 'normal'
            or user.role not in ('admin', 'warehouse', 'sales') or not actor or actor.role != 'admin'
            or actor.status != 'normal' or actor.session_version != state['operator'][1]):
        abort(403)


def relay_step(form, finish):
    action = form.action
    if action in _AGENT and (current_user.role != 'admin' or not form.agent
                             or request.remote_addr != '127.0.0.1'
                             or request.host.split(':')[0] not in ('127.0.0.1', 'localhost')
                             or request.headers.get('X-Forwarded-For')):
        abort(403)
    with _LOCK:
        now, now_dt = monotonic(), _now_dt()
        state = current_app.extensions.get('hll_relay')
        if not state or state['scope'] != form.scope:
            state = current_app.extensions['hll_relay'] = dict(scope=form.scope, seen=0, agent='', task=None)
        job = state['task']
        online = state['agent'] and now - state['seen'] < 75
        if online and action in ('inspect', 'start'):
            operator = db.session.get(User, state['operator'][0])
            if (not operator or operator.status != 'normal' or operator.role != 'admin'
                    or operator.session_version != state['operator'][1]):
                online = False
                state['agent'] = ''
        if job and (now - job['started'] > 600 or now - job['seen'] > 75 or not online):
            expired_outcome = 'unknown' if 'batch' in job else 'timeout'
            state['last'] = (now_dt, expired_outcome)
            if job.get('auto'):
                record_auto_outcome(state['scope'], job, expired_outcome, now_dt)
            state['task'] = job = None
        receipts = state.setdefault('receipts', {})
        for key in [k for k, v in receipts.items() if now - v['at'] >= 75]:
            del receipts[key]
        if action == 'status' and form.job in receipts:
            receipt = receipts[form.job]
            if (receipt['user'], receipt['version']) != (current_user.id, current_user.session_version):
                abort(403)
            del receipts[form.job]
            return receipt['result']
        if action == 'inspect':
            return _connection(state, job, online, now)
        if action == 'release':
            if state['agent'] != form.agent:
                abort(409)
            if state['operator'] != (current_user.id, current_user.session_version):
                abort(403)
            if job:
                end_state = 'unknown' if 'batch' in job else 'cancelled'
                state['last'] = (now_dt, end_state)
                if job.get('auto'):
                    record_auto_outcome(state['scope'], job, end_state, now_dt)
            state.update(agent='', task=None)
            return dict(state='offline')
        if action in ('poll', 'claim'):
            return _handle_poll_or_claim(state, form, job, online, now, now_dt)
        if action == 'start':
            if not form.start or not form.end or not form.start <= form.end <= date.today():
                abort(400)
            if not online:
                raise ValueError('同步服务器离线，请检查接单连接。本次未提交。')
            if job:
                raise ValueError('服务器正在同步，请等待当前任务结束。本次未提交。')
            state['task'] = job = dict(id=token_hex(16), user=current_user.id, version=current_user.session_version,
                                       state='queued', started=now, seen=now, start=form.start, end=form.end)
            return dict(state='queued', job=job['id'])
        if not job or job['id'] != form.job:
            abort(409)
        if action in _AGENT:
            if state['agent'] != form.agent or state['operator'] != (current_user.id, current_user.session_version):
                abort(403)
            state['seen'] = now
            state['last_seen'] = now_dt.strftime('%Y-%m-%d %H:%M:%S')
            if job.get('auto'):
                job['seen'] = now
        elif current_user.id != job['user'] or current_user.session_version != job['version']:
            abort(403)
        if action in ('compare', 'authorize', 'download', 'file', 'finish'):
            _verify_active_actors(state, job)
        phase = job['state']
        if action == 'status':
            job['seen'] = now
            if 'ack' in job:
                job['ack'] = True
            return dict(state=phase)
        if action == 'cancel':
            state['last'] = (now_dt, 'unknown' if 'batch' in job else 'cancelled')
            state['task'] = None
            return dict(state='cancelled')
        if action == 'compare' and ('compared' in job or form.prior is not None):
            abort(409)
        if not job.get('auto') and (action, phase) in (
                ('compare', 'reading'), ('authorize', 'reading'), ('download', 'export')):
            if not job.setdefault('ack', False) or now - job['seen'] > 10:
                return dict(state='waiting')
            del job['ack']
        if action in ('compare', 'authorize') and phase == 'reading':
            outcome = _authorize(job, form)
            if outcome == 'missing':
                record_portal_check(state['scope'], now_dt, login_state='logged_in', company_state='verified')
                return dict(state=outcome)
            job['state'] = outcome
        elif action == 'download' and phase == 'export':
            job['state'] = 'download'
        elif action == 'file' and phase == 'download':
            files = request.files.getlist('file')
            if len(files) != 1 or not files[0].filename.lower().endswith('.xlsx'):
                abort(400)
            content = files[0].read(LIMIT + 1)
            if not content or len(content) > LIMIT:
                abort(400)
            job.update(content=content, state='ready')
            if job.get('auto'):
                try:
                    result = finish(job)
                except Exception:
                    # 保存调度结果会提交会话，必须先撤销所有尚未提交的业务写入。
                    db.session.rollback()
                    state['last'] = (now_dt, '待核对')
                    state['task'] = None
                    record_auto_outcome(state['scope'], job, '待核对', now_dt)
                    raise
                state['last'] = (now_dt, result['outcome'])
                state['task'] = None
                record_auto_outcome(state['scope'], job, result['outcome'], now_dt)
                return dict(result, state='done')
        elif action == 'finish' and phase == 'ready':
            state['task'] = None
            try:
                result = finish(job)
            except Exception:
                state['last'] = (now_dt, 'failed')
                raise
            state['last'] = (now_dt, result['outcome'])
            record_portal_check(state['scope'], now_dt, login_state='logged_in', company_state='verified')
            return result
        elif action == 'empty' and phase == 'reading':
            existing = HllWaybill.query.filter_by(scope=state['scope'], status='已完成').filter(
                HllWaybill.pickup >= job['start'], HllWaybill.pickup < job['end'] + timedelta(days=1))
            job['state'] = 'conflict' if existing.first() else 'empty'
        elif action == 'stop' and phase in ('reading', 'export', 'download'):
            job['state'] = form.reason if phase == 'reading' else 'unknown'
        else:
            abort(409)
        if job['state'] not in ('reading', 'export', 'download', 'ready'):
            _finalize_terminal(state, receipts, job, now, now_dt)
        return dict(state=job['state'])
