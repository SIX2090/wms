"""货拉拉每日自动核查、7 天滚动回查与超 7 天在途追踪状态机（持久化在 system_setting，零新表列）。"""
from datetime import date, datetime, timedelta
import json
import os

from core.settings import get_system_setting, get_system_setting_bool, set_system_setting
from db import db
from models import HllImport, HllWaybill

_UNFINISHED_STATUSES = ('待接单', '已接单', '运输中', '待确认回单')
# 浏览器批次在导出获准后才建立。即便文件已拒收，也不能再盲目导出。
_BLOCKING_OUTCOMES = ('结果未知', '待核对', '同步失败')
_MAX_DAILY_RETRIES = 6
_LOGIN_RETRY_SECONDS = 300
_COOLDOWN_SECONDS = 60
_BACKFILL_DAYS = 7
_OVERDUE_MAX_DAYS = 60
_PORTAL_LOGIN_TTL_SECONDS = 1800


def _state_key(scope):
    return f'hll_auto_state:{scope}'


def _default_record():
    return dict(
        checked_days=[],
        last_backfill_day='',
        last_overdue_day='',
        auto_state='idle',
        daily_day='',
        daily_state='',
        daily_summary='',
        backfill_day='',
        backfill_state='',
        backfill_summary='',
        review_day='',
        review_kind='',
        review_start='',
        review_end='',
        tracked_unfinished={},
        portal_login='unverified',
        portal_checked_at='',
        company_state='unverified',
        retry_day='',
        retry_count=0,
        next_retry_at='',
        last_finished_at='',
        last_error='',
        last_summary='',
    )


def auto_sync_enabled():
    raw = os.getenv('WMS_HLL_AUTO_SYNC')
    if raw is not None and raw.strip() != '':
        return raw.strip().lower() not in ('0', 'false', 'no', 'off')
    return get_system_setting_bool('hll_auto_sync_enabled', default=True)


def load_auto_state(scope):
    raw = get_system_setting(_state_key(scope), '')
    base = _default_record()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                base.update(parsed)
        except ValueError:
            pass
    if not isinstance(base.get('checked_days'), list):
        base['checked_days'] = []
    if not isinstance(base.get('tracked_unfinished'), dict):
        base['tracked_unfinished'] = {}
    return base


def save_auto_state(scope, record):
    # 仅保留最近 30 天核查记录与最多 500 条在途追踪，避免 system_setting 膨胀。
    days = sorted({str(d) for d in record.get('checked_days', []) if d})[-30:]
    record['checked_days'] = days
    tracked = record.get('tracked_unfinished') or {}
    if len(tracked) > 500:
        keep = sorted(tracked.items(), key=lambda kv: str(kv[1].get('pickup_day', '')))[-500:]
        record['tracked_unfinished'] = dict(keep)
    set_system_setting(_state_key(scope), json.dumps(record, ensure_ascii=False))
    db.session.commit()


def _parse_iso(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _parse_stamp(value):
    if not value:
        return None
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return _parse_iso(value)


def effective_portal_login(record, current_dt):
    """官网登录态超过有效期（30 分钟未重新核验）时自动降级为待核验，不沿用过期绿灯。"""
    state = record.get('portal_login', 'unverified')
    if state != 'logged_in':
        return state
    checked = _parse_stamp(record.get('portal_checked_at', ''))
    if not checked:
        return 'unverified'
    age = (current_dt - checked).total_seconds()
    if age < -60 or age > _PORTAL_LOGIN_TTL_SECONDS:
        return 'unverified'
    return 'logged_in'


def has_unresolved_unknown(scope, start_str, end_str):
    """检查指定日期范围是否存在未解除的阻塞批次（结果未知或待核对）。"""
    stats = HllImport.stats
    return bool(HllImport.query.filter_by(scope=scope, source='浏览器同步').filter(
        db.or_(stats['deleted'].as_boolean().is_(None), stats['deleted'].as_boolean().is_(False)),
        stats['outcome'].as_string().in_(_BLOCKING_OUTCOMES),
        stats['start'].as_string() <= end_str,
        stats['end'].as_string() >= start_str,
    ).first())


def _has_any_unresolved_blocker(scope):
    stats = HllImport.stats
    return bool(HllImport.query.filter_by(scope=scope, source='浏览器同步').filter(
        db.or_(stats['deleted'].as_boolean().is_(None), stats['deleted'].as_boolean().is_(False)),
        stats['outcome'].as_string().in_(_BLOCKING_OUTCOMES),
    ).first())


def _overdue_unfinished_days(scope, today):
    """收集超过 7 天仍未完成的订单单号与用车日期（合并已入库未完成单 + 从未入库的在途追踪单）。"""
    cutoff_day = today - timedelta(days=_BACKFILL_DAYS)
    cutoff_dt = datetime.combine(cutoff_day, datetime.min.time())
    cutoff_str = str(cutoff_day)
    min_track_day = str(today - timedelta(days=_OVERDUE_MAX_DAYS))

    bill_map = {}
    for row in HllWaybill.query.filter(
        HllWaybill.scope == scope,
        HllWaybill.status.in_(_UNFINISHED_STATUSES),
        HllWaybill.pickup < cutoff_dt,
    ).all():
        bill_map[row.waybill] = str(row.pickup.date())

    rec = load_auto_state(scope)
    tracked = rec.get('tracked_unfinished') or {}
    for num, info in tracked.items():
        if not isinstance(info, dict):
            continue
        pday = str(info.get('pickup_day', ''))
        if pday and pday < cutoff_str and num not in bill_map:
            bill_map[num] = pday

    active_days = sorted({d for d in bill_map.values() if d >= min_track_day})
    return bill_map, active_days


def overdue_unfinished_count(scope, today):
    bill_map, _ = _overdue_unfinished_days(scope, today)
    return len(bill_map)


def update_tracked_unfinished(scope, start_str, end_str, parsed_orders, current_dt):
    """按官网当前查询区间更新未入库在途订单追踪表，确保超过 7 天仍可被持续回查。"""
    rec = load_auto_state(scope)
    tracked = dict(rec.get('tracked_unfinished') or {})
    today_str = str(current_dt.date())
    changed = False

    # 完单可能在导出前中断。只有确认取消或已核对入库才可撤销追踪。
    for num in list(tracked.keys()):
        info = tracked.get(num) or {}
        pday = str(info.get('pickup_day', ''))
        if start_str <= pday <= end_str:
            entry = (parsed_orders or {}).get(num)
            if entry and entry[0] == '已取消':
                del tracked[num]
                changed = True

    # 登记本次官网查到的全部在途/未完成单（无论是否已入库）
    for num, (status, _cents, pickup) in (parsed_orders or {}).items():
        if status in _UNFINISHED_STATUSES and pickup and len(pickup) >= 10:
            pday = pickup[:10]
            prev = tracked.get(num)
            if not prev or prev.get('status') != status or prev.get('pickup_day') != pday:
                tracked[num] = dict(
                    pickup_day=pday, status=status,
                    first_seen=(prev or {}).get('first_seen', today_str),
                    last_seen=today_str,
                )
                changed = True

    if changed:
        rec['tracked_unfinished'] = tracked
        save_auto_state(scope, rec)
    return len(tracked)


def pick_next_auto_range(scope, current_dt):
    """决定当前是否应派发自动任务。

    规则：
    - 每日 00:00 起任意时刻上线均补偿昨日未完成任务（不限 00:00-00:14）；
    - 昨日完成后按限速冷却自动执行 1 次最近 7 天滚动回查（捕获跨夜/多日后完成单）；
    - 若存在超过 7 天（60 天内）的在途/未完成单（含从未入库在途单），每日定向跟踪回查 1 次；
    - 导出前登录失效/网络错误按退避重试且不消耗当日；结果未知/待核对/外部历史阻塞严禁自动重试或重复导出。
    """
    if not auto_sync_enabled():
        return None, None
    rec = load_auto_state(scope)
    today = current_dt.date()
    today_str = str(today)
    yesterday = today - timedelta(days=1)
    yesterday_str = str(yesterday)

    if rec.get('auto_state') == 'needs_review':
        # 官网未结束的任务阻止当日重试；本地异常批次仅保护重叠日期。
        if has_unresolved_unknown(scope, yesterday_str, yesterday_str):
            return None, None
        if rec.get('review_kind') == 'history' and rec.get('review_day') == today_str:
            return None, None
        rec['auto_state'] = 'idle'
        rec['review_kind'] = ''
        rec['review_day'] = ''
        save_auto_state(scope, rec)

    next_retry = _parse_iso(rec.get('next_retry_at', ''))
    if next_retry and current_dt < next_retry:
        return None, None

    if rec.get('retry_day') == today_str and int(rec.get('retry_count') or 0) >= _MAX_DAILY_RETRIES:
        return None, None

    last_finished = _parse_iso(rec.get('last_finished_at', ''))
    if last_finished and (current_dt - last_finished).total_seconds() < _COOLDOWN_SECONDS:
        return None, None

    # 1. 优先核查前一天（未完成核查时无论 00:00、00:16、01:00 或 08:00 均补偿）
    if yesterday_str not in rec['checked_days']:
        if has_unresolved_unknown(scope, yesterday_str, yesterday_str):
            rec['auto_state'] = 'needs_review'
            rec['review_kind'] = 'batch'
            rec['review_day'] = today_str
            rec['last_error'] = '前一天存在结果未知或待核对批次，请先核对解除'
            save_auto_state(scope, rec)
            return None, None
        return (yesterday, yesterday), 'daily'

    # 2. 前一天核查完成后，每日执行一次最近 7 天滚动回查（合并区间，减少官网访问）
    if rec.get('last_backfill_day') != today_str:
        bf_start = today - timedelta(days=_BACKFILL_DAYS)
        bf_end = today - timedelta(days=2)
        if bf_start <= bf_end:
            if not has_unresolved_unknown(scope, str(bf_start), str(bf_end)):
                return (bf_start, bf_end), 'backfill'
            # 遇到锁定日期，分段补查其余日期，不跨过异常批次导出。
            completed = set(rec.get('backfill_checked', [])) if rec.get('backfill_day') == today_str else set()
            available = [day for i in range(_BACKFILL_DAYS - 1)
                         if str(day := bf_start + timedelta(days=i)) not in completed
                         and not has_unresolved_unknown(scope, str(day), str(day))]
            if available:
                end = available[0]
                for day in available[1:]:
                    if day != end + timedelta(days=1):
                        break
                    end = day
                return (available[0], end), 'backfill'

    # 3. 超过 7 天仍未完成的在途单（含从未入库单）每日定向追踪一次（单次最多合并 31 天跨度）
    if rec.get('last_overdue_day') != today_str:
        _, active_days = _overdue_unfinished_days(scope, today)
        if active_days:
            start_d = date.fromisoformat(active_days[0])
            cap_end = start_d + timedelta(days=30)
            end_d = min(date.fromisoformat(active_days[-1]), cap_end)
            if not has_unresolved_unknown(scope, str(start_d), str(end_d)):
                return (start_d, end_d), 'overdue'

    return None, None


def mark_auto_dispatched(scope, current_dt):
    rec = load_auto_state(scope)
    rec['auto_state'] = 'running'
    rec['next_retry_at'] = ''
    save_auto_state(scope, rec)


def record_portal_check(scope, current_dt, *, login_state=None, company_state=None):
    rec = load_auto_state(scope)
    stamp = current_dt.strftime('%Y-%m-%d %H:%M:%S')
    if login_state:
        rec['portal_login'] = login_state
        rec['portal_checked_at'] = stamp
        if login_state == 'logged_in' and rec.get('auto_state') == 'waiting_login':
            rec['auto_state'] = 'idle'
            rec['next_retry_at'] = ''
            rec['retry_count'] = 0
    if company_state:
        rec['company_state'] = company_state
    save_auto_state(scope, rec)


def record_auto_outcome(scope, job, outcome, current_dt, *, detail=''):
    """仅终态推进完成标记；区分昨日结果与历史回查结果；结果未知/待核对严禁自动重试。"""
    rec = load_auto_state(scope)
    today_str = str(current_dt.date())
    stamp = current_dt.strftime('%Y-%m-%d %H:%M:%S')
    kind = job.get('auto_kind', 'daily')

    if outcome in ('empty', 'current', 'done', '同步成功', '部分完成'):
        rec['portal_login'] = 'logged_in'
        rec['portal_checked_at'] = stamp
        rec['company_state'] = 'verified'
        rec['retry_count'] = 0
        rec['next_retry_at'] = ''
        rec['last_error'] = ''
        rec['last_finished_at'] = current_dt.isoformat(timespec='seconds')
        if kind == 'daily':
            day = str(job['start'])
            if day not in rec['checked_days']:
                rec['checked_days'].append(day)
            rec['daily_day'] = day
            rec['daily_state'] = 'empty' if outcome == 'empty' else 'current' if outcome == 'current' else 'done'
            rec['daily_summary'] = detail or outcome
            rec['auto_state'] = rec['daily_state']
        elif kind == 'backfill':
            checked = set(rec.get('backfill_checked', [])) if rec.get('backfill_day') == today_str else set()
            checked.update(str(job['start'] + timedelta(days=i))
                           for i in range((job['end'] - job['start']).days + 1))
            rec['backfill_checked'] = sorted(checked)
            if len(checked) == _BACKFILL_DAYS - 1:
                rec['last_backfill_day'] = today_str
            rec['backfill_day'] = today_str
            rec['backfill_state'] = 'empty' if outcome == 'empty' else 'current' if outcome == 'current' else 'done'
            rec['backfill_summary'] = detail or outcome
            # 历史滚动回查完成不覆盖昨日核查状态（避免显示“昨日无订单”）
            rec['auto_state'] = 'done' if rec.get('daily_state') == 'done' else (rec.get('daily_state') or 'done')
        else:
            rec['last_overdue_day'] = today_str
            rec['backfill_summary'] = detail or outcome
            rec['auto_state'] = 'done' if rec.get('daily_state') == 'done' else (rec.get('daily_state') or 'done')
        rec['last_summary'] = detail or outcome
    elif outcome == 'login':
        rec['retry_count'] = 1 + (int(rec.get('retry_count') or 0) if rec.get('retry_day') == today_str else 0)
        rec['retry_day'] = today_str
        rec['portal_login'] = 'expired'
        rec['portal_checked_at'] = stamp
        rec['auto_state'] = 'waiting_login'
        rec['next_retry_at'] = ((current_dt + timedelta(seconds=_LOGIN_RETRY_SECONDS)).isoformat(timespec='seconds')
                                if rec['retry_count'] < _MAX_DAILY_RETRIES else '')
        rec['last_error'] = '货拉拉官网登录已失效，等待管理员重新登录'
    elif outcome in ('unknown', 'history', '待核对'):
        rec['auto_state'] = 'needs_review'
        rec['review_day'] = today_str
        rec['review_kind'] = 'history' if outcome == 'history' else 'batch'
        rec['review_start'] = str(job.get('start', ''))
        rec['review_end'] = str(job.get('end', ''))
        rec['next_retry_at'] = ''
        rec['last_error'] = detail or '存在待核对或结果未知批次，已暂停自动重试'
    else:
        if outcome == 'company':
            rec['company_state'] = 'mismatch'
        if rec.get('retry_day') != today_str:
            rec['retry_day'] = today_str
            rec['retry_count'] = 0
        rec['retry_count'] = int(rec.get('retry_count') or 0) + 1
        backoff = min(1800, 300 * rec['retry_count'])
        rec['auto_state'] = 'retry_wait'
        rec['next_retry_at'] = (current_dt + timedelta(seconds=backoff)).isoformat(timespec='seconds')
        rec['last_error'] = detail or outcome
    save_auto_state(scope, rec)


def _pickup_matches(saved_pickup, portal_pickup):
    if not portal_pickup:
        return True
    if saved_pickup is None:
        return False
    if len(portal_pickup) == 10:
        return str(saved_pickup.date()) == portal_pickup
    if len(portal_pickup) == 16:
        return saved_pickup.strftime('%Y-%m-%d %H:%M') == portal_pickup
    return saved_pickup.strftime('%Y-%m-%d %H:%M:%S') == portal_pickup


def _forget_saved(scope, numbers):
    """在调用方的事务内移除已核实入库的在途追踪。"""
    rec = load_auto_state(scope)
    tracked = rec['tracked_unfinished']
    settled = tracked.keys() & numbers
    if settled:
        for num in settled:
            del tracked[num]
        set_system_setting(_state_key(scope), json.dumps(rec, ensure_ascii=False))


def _batch_fully_reconciled(scope, item, imported_ids):
    """严格核对原未知批次的原始企业、日期、订单号全集与已完成实付金额，缺一不可。"""
    st = item.stats or {}
    expected_ids = st.get('expected_ids')
    completed_cents = st.get('completed_cents')
    orig_start = st.get('start', '')
    orig_end = st.get('end', '')
    # 无原始订单清单的历史未知批次禁止自动核销，必须走管理员人工核对解除
    if not isinstance(expected_ids, list) or not expected_ids or not isinstance(completed_cents, dict):
        return False
    expected_set = {str(x) for x in expected_ids if x}
    if not expected_set:
        return False

    saved = {}
    id_list = sorted(expected_set)
    for i in range(0, len(id_list), 400):
        for bill in HllWaybill.query.filter_by(scope=scope).filter(
            HllWaybill.waybill.in_(id_list[i:i + 400])
        ).all():
            saved[bill.waybill] = bill

    # 库内旧值不能证明本次导入涵盖原批次。
    if not expected_set <= set(imported_ids or ()):
        return False
    snapshot = st.get('expected_orders') or {}
    if snapshot and set(snapshot) != expected_set:
        return False
    for num, (status, _, pickup) in snapshot.items():
        bill = saved.get(num)
        if (not bill or bill.status != status or not _pickup_matches(bill.pickup, pickup)
                or bill.details.get('_hll_review') or bill.details.get('_hll_price_review')):
            return False

    # 原批次全部已完成订单必须已落库，且状态、用车日期范围及实付金额（分）逐单完全一致
    for num, cents in completed_cents.items():
        bill = saved.get(num)
        if not bill or bill.status != '已完成' or bill.paid is None:
            return False
        if int(bill.paid * 100) != int(cents):
            return False
        if orig_start and orig_end and bill.pickup is not None:
            pday = str(bill.pickup.date())
            if not (orig_start <= pday <= orig_end):
                return False
    return True


def resolve_covered_unknown_batches(scope, start_str, end_str, *, actor_name, reason,
                                    by_batch_id=None, imported_ids=None, active_id=None):
    """人工/自动导入覆盖原结果未知批次且核对原始订单全集与金额完全一致后，保留原批次并核销阻塞。"""
    if not start_str or not end_str or start_str == '—' or end_str == '—':
        return 0
    stats_col = HllImport.stats
    candidates = HllImport.query.filter_by(scope=scope, source='浏览器同步').filter(
        stats_col['outcome'].as_string() == '结果未知',
        stats_col['start'].as_string() >= start_str,
        stats_col['end'].as_string() <= end_str,
    ).all()
    if not candidates:
        return 0
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    count = 0
    for item in candidates:
        if item.id in (by_batch_id, active_id):
            continue
        if not _batch_fully_reconciled(scope, item, imported_ids):
            continue
        updated = dict(item.stats or {})
        updated['original_outcome'] = updated.get('outcome')
        updated['outcome'] = '已核对解除'
        updated['resolved_at'] = now_str
        updated['resolved_by'] = actor_name
        updated['resolved_reason'] = reason
        if by_batch_id is not None:
            updated['resolved_by_batch'] = by_batch_id
        item.stats = updated
        count += 1
    if count:
        rec = load_auto_state(scope)
        if rec.get('auto_state') == 'needs_review' and not _has_any_unresolved_blocker(scope):
            rec['auto_state'] = 'idle'
            rec['review_kind'] = ''
            rec['last_error'] = ''
            set_system_setting(_state_key(scope), json.dumps(rec, ensure_ascii=False))
    return count
