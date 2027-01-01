"""Single Windows WMS process. The operator's browser owns the portal session."""
from datetime import date, datetime, timedelta
import os
import re
from secrets import token_hex
from threading import Lock
from time import monotonic
from typing import Literal

from flask import abort, current_app, request
from flask_login import current_user
from pydantic import BaseModel, ConfigDict, Field

from core.settings import get_system_setting, get_system_setting_bool, set_system_setting
from db import db
from models import HllImport, HllWaybill, User
from services.hll_import import LIMIT

_LOCK = Lock()
_AGENT = {'release', 'poll', 'claim', 'compare', 'authorize', 'download', 'file', 'stop', 'empty'}
_AUTO_WINDOW_MINUTES = 15


def _now_dt():
    return datetime.now()


def _auto_sync_enabled():
    raw = os.getenv('WMS_HLL_AUTO_SYNC')
    if raw is not None and raw.strip() != '':
        return raw.strip().lower() not in ('0', 'false', 'no', 'off')
    return get_system_setting_bool('hll_auto_sync_enabled', default=True)


def _maybe_schedule_daily(state, now):
    """At 00:00-00:14, dispatch yesterday once when the relay agent is idle.

    The relay extension always queries the portal for yesterday first and
    stops with ``empty`` / ``current`` when there are no new completed orders.
    """
    if not _auto_sync_enabled():
        return None
    current_dt = _now_dt()
    if current_dt.hour != 0 or current_dt.minute >= _AUTO_WINDOW_MINUTES:
        return None
    target = current_dt.date() - timedelta(days=1)
    target_str = str(target)
    if state.get('auto_date') == target_str:
        return None
    done_key = f"hll_auto_sync_done:{state['scope']}"
    if get_system_setting(done_key, '') == target_str:
        state['auto_date'] = target_str
        return None
    stats = HllImport.stats
    if HllImport.query.filter_by(scope=state['scope'], source='浏览器同步').filter(
            stats['outcome'].as_string() == '结果未知',
            stats['start'].as_string() <= target_str,
            stats['end'].as_string() >= target_str).first():
        state['auto_date'] = target_str
        set_system_setting(done_key, target_str)
        db.session.commit()
        state['last'] = (current_dt, 'history')
        return None
    # Mark today's run before dispatch so login expiry or portal errors never loop every 5s.
    state['auto_date'] = target_str
    set_system_setting(done_key, target_str)
    db.session.commit()
    operator_id, version = state['operator']
    job = dict(id=token_hex(16), user=operator_id, version=version, state='reading',
               started=now, seen=now, start=target, end=target, auto=True)
    state['task'] = job
    return job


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
    prior: int | None = Field(None, ge=0)
    reason: Literal['unknown', 'login', 'company', 'query', 'owner', 'failed',
                    'verify_orders', 'history_open', 'history_read', 'history_close', 'history_changed'] = 'unknown'


def _authorize(job, form):
    ids = form.expected.split(',')
    pairs = form.completed.split(',')
    if (not all(re.fullmatch('[0-9]{19}', v) for v in ids) or len(set(ids)) != len(ids)
            or not all(re.fullmatch('[0-9]{19}:[0-9]{1,12}', v) for v in pairs)):
        abort(400)
    paid = {v[:19]: int(v[20:]) for v in pairs}
    if len(paid) != len(pairs) or not paid.keys() <= set(ids):
        abort(400)
    # Serialize with manual imports and other processes before granting a single click.
    if form.action == 'authorize':
        if job.get('auto') and 'compared' not in job:
            abort(409)
        if 'compared' in job and job['compared'] != (form.expected, form.completed):
            return 'conflict'
        db.session.execute(db.update(HllImport).where(db.false()).values(scope=form.scope))
    bills = {}
    numbers = list(paid)
    for i in range(0, len(numbers), 400):
        bills.update((b.waybill, b) for b in HllWaybill.query.filter_by(scope=form.scope).filter(
            HllWaybill.waybill.in_(numbers[i:i+400])))
    if any(b.status != '已完成' or b.paid is None or int(b.paid * 100) != paid[k]
           or not job['start'] <= b.pickup.date() <= job['end']
           or b.details.get('_hll_review') or b.details.get('_hll_price_review') for k, b in bills.items()):
        return 'conflict'
    if len(bills) == len(paid):
        job['summary'] = dict(skipped=len(paid), paid_cents=sum(paid.values()))
        return 'current'
    if form.action == 'compare':
        job['compared'] = (form.expected, form.completed)
        return 'missing'
    start, end = str(job['start']), str(job['end'])
    stats = HllImport.stats
    if form.prior != 0 or HllImport.query.filter_by(scope=form.scope, source='浏览器同步').filter(
            stats['outcome'].as_string() == '结果未知', stats['start'].as_string() <= end,
            stats['end'].as_string() >= start).first():
        return 'history'
    # A lost response, browser crash or server restart must not allow a blind retry.
    batch = HllImport(scope=form.scope, operator_id=job['user'], created=datetime.now(), source='浏览器同步',
                      stats=dict(start=start, end=end, total=len(ids), added=0, updated=0, skipped=0,
                                 errors=0, review=0, ms=0, outcome='结果未知', error='已授权导出，等待回传，勿重复提交'))
    db.session.add(batch)
    db.session.flush()
    job.update(batch=batch.id, expected=form.expected, completed=form.completed)
    db.session.commit()
    return 'export'


def _connection(state, job, online, now):
    # Never expose agent/job tokens, account names or file contents to observers.
    stamp = '%Y-%m-%d %H:%M:%S'
    outcome = HllImport.stats['outcome'].as_string()
    history = HllImport.query.filter_by(scope=state['scope'], source='浏览器同步')
    latest = history.with_entities(HllImport.created, outcome).order_by(HllImport.id.desc()).first()
    success = history.filter(outcome == '同步成功').with_entities(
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
    return dict(state=status, last_seen=state.get('last_seen', ''),
                last_result=result, last_success=success[0].strftime(stamp) if success else '',
                phase=job['state'] if job else '', start=str(job['start']) if job else '',
                end=str(job['end']) if job else '', auto_sync=_auto_sync_enabled())


def relay_step(form, finish):
    action = form.action
    if action in _AGENT and (current_user.role != 'admin' or not form.agent
                             or request.remote_addr != '127.0.0.1'
                             or request.host.split(':')[0] not in ('127.0.0.1', 'localhost')
                             or request.headers.get('X-Forwarded-For')):
        abort(403)
    with _LOCK:
        now = monotonic()
        state = current_app.extensions.get('hll_relay')
        if not state or state['scope'] != form.scope:
            state = current_app.extensions['hll_relay'] = dict(scope=form.scope, seen=0, agent='', task=None)
        job = state['task']
        online = state['agent'] and now - state['seen'] < 75
        if online and action in ('inspect', 'start'):
            operator_id, version = state['operator']
            operator = db.session.get(User, operator_id)
            if (not operator or operator.status != 'normal' or operator.role != 'admin'
                    or operator.session_version != version):
                online = False
                state['agent'] = ''
        if job and (now - job['started'] > 600 or now - job['seen'] > 75 or not online):
            state['last'] = (datetime.now(), 'unknown' if 'batch' in job else 'timeout')
            state['task'] = job = None
        # A closed or suspended initiating tab must not hold the single relay.
        # Keep only the result, never the upload, order list or export approval.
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
                state['last'] = (datetime.now(), 'unknown' if 'batch' in job else 'cancelled')
            state.update(agent='', task=None)
            return dict(state='offline')
        if action in ('poll', 'claim'):
            if (online or job) and state['agent'] != form.agent:
                abort(409)
            if (online or job) and state['operator'] != (current_user.id, current_user.session_version):
                abort(403)
            state['last_seen'] = _now_dt().strftime('%Y-%m-%d %H:%M:%S')
            state.update(agent=form.agent, seen=now, operator=(current_user.id, current_user.session_version))
            if action == 'poll' and job and job.get('auto'):
                job['seen'] = now
            if action == 'claim' and not job:
                job = _maybe_schedule_daily(state, now)
                if job:
                    return dict(state='reading', job=job['id'], start=str(job['start']), end=str(job['end']))
            if action == 'claim' and job and job['state'] == 'queued':
                job['state'] = 'reading'
                return dict(state='reading', job=job['id'], start=str(job['start']), end=str(job['end']))
            return dict(state='online')
        if action == 'start':
            if not form.start or not form.end or not form.start <= form.end <= date.today():
                abort(400)
            if not online:
                raise ValueError('同步服务器离线，请检查接单连接。本次未提交。')
            if job:
                raise ValueError('服务器正在同步，请等待当前任务结束。本次未提交。')
            state['task'] = job = dict(id=token_hex(16), user=current_user.id, version=current_user.session_version,
                                       state='queued',
                                       started=now, seen=now, start=form.start, end=form.end)
            return dict(state='queued', job=job['id'])
        if not job or job['id'] != form.job:
            abort(409)
        if action in _AGENT:
            if (state['agent'] != form.agent or state['operator'] != (current_user.id, current_user.session_version)):
                abort(403)
            state['seen'] = now
            state['last_seen'] = _now_dt().strftime('%Y-%m-%d %H:%M:%S')
            if job.get('auto'):
                job['seen'] = now
        elif current_user.id != job['user'] or current_user.session_version != job['version']:
            abort(403)
        if action in ('compare', 'authorize', 'download', 'file', 'finish'):
            user = db.session.get(User, job['user'])
            actor = db.session.get(User, state['operator'][0])
            if (not user or user.session_version != job['version'] or user.status != 'normal'
                    or user.role not in ('admin', 'warehouse', 'sales') or not actor or actor.role != 'admin'
                    or actor.status != 'normal' or actor.session_version != state['operator'][1]):
                abort(403)
        phase = job['state']
        if action == 'status':
            job['seen'] = now
            if 'ack' in job:
                job['ack'] = True
            return dict(state=phase)
        if action == 'cancel':
            state['last'] = (datetime.now(), 'unknown' if 'batch' in job else 'cancelled')
            state['task'] = None
            return dict(state='cancelled')
        if action == 'compare' and ('compared' in job or form.prior is not None):
            abort(409)
        # The initiating page must still be polling under the same account after
        # the agent asks for each irreversible step. Never retry an authorized click.
        if not job.get('auto') and (action, phase) in (
                ('compare', 'reading'), ('authorize', 'reading'), ('download', 'export')):
            if not job.setdefault('ack', False) or now - job['seen'] > 10:
                return dict(state='waiting')
            del job['ack']
        if action in ('compare', 'authorize') and phase == 'reading':
            outcome = _authorize(job, form)
            if outcome == 'missing':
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
                    state['last'] = (_now_dt(), 'unknown')
                    state['task'] = None
                    raise
                state['last'] = (_now_dt(), result['outcome'])
                state['task'] = None
                return dict(result, state='done')
        elif action == 'finish' and phase == 'ready':
            state['task'] = None
            return finish(job)
        elif action == 'empty' and phase == 'reading':
            job['state'] = 'empty'
        elif action == 'stop' and phase in ('reading', 'export', 'download'):
            job['state'] = form.reason if phase == 'reading' else 'unknown'
        else:
            abort(409)
        if job['state'] not in ('reading', 'export', 'download', 'ready'):
            if len(receipts) >= 64:
                del receipts[next(iter(receipts))]
            receipts[job['id']] = dict(at=now, user=job['user'], version=job['version'],
                                       result=dict(state=job['state'], **job.get('summary', {})))
            state['last'] = (datetime.now(), job['state'])
            state['task'] = None
        return dict(state=job['state'])
