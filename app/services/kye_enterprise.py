"""仅同步跨越企业寄件历史。历史数据不作为实际运费、签回或库存凭证。"""
import hashlib
import os
import threading
from datetime import date, datetime, timedelta

from flask import current_app
from sqlalchemy.exc import SQLAlchemyError

from db import db
from models import KyeSyncStatus, KyeWaybill
from services import kye_api, runtime_status

_sync_lock = threading.Lock()


def _scope(client):
    # 正式、沙盒和不同企业/应用之间不可共享快照。密钥轮换不影响已取记录。
    return hashlib.sha256('\0'.join((client.env, client.key, client.customer, client.flag)).encode()).hexdigest()


def _settings():
    try:
        client = kye_api._Client()
    except kye_api.KyeError:
        return None, '', False
    return _scope(client), client.env, os.getenv('WMS_KYE_SYNC_ENV') == client.env


def _fetch(client, start, end):
    rows = {}
    page = 1
    total = None
    while True:
        if runtime_status.external_operations_paused():
            raise kye_api.KyeError('暂停同步')
        data = kye_api.query_kye_history(start, end, page, sync_client=client, show_price=True)
        if total is not None and data['total'] != total:
            raise kye_api.KyeError('分页期间数据变化')
        total = data['total']
        for item in data['rows']:
            rows[item['waybill']] = item
        if page >= data['total_pages']:
            break
        page += 1
    if len(rows) != total:
        raise kye_api.KyeError('跨页重复')
    # 账单按报单日期返回，仅合并同票且签收证据一致的金额。失败仍保存有效寄件资料。
    signed = {bill: item for bill, item in rows.items() if item.get('delivered_at')}
    if signed and client.flag:
        try:
            amounts = {}
            for bill, row in kye_api._bill_records(client, start, end):
                if bill in signed:
                    order = dict(signed=True, signed_at=signed[bill]['delivered_at'])
                    amount, _ = kye_api._bill_amount(row, order)
                    if amount:
                        amounts[bill] = amount
            for bill, amount in amounts.items():
                rows[bill]['billed'] = amount
        except kye_api.KyeError:
            for item in signed.values():
                item['bill_unavailable'] = True
    return rows


def sync_kye_waybills(start, end, *, automatic_scope=None, expected_scope=None):
    if not start <= end <= date.today() or (end - start).days >= 7:
        return None, '请选不晚于今天的寄件日期，每次最多七天', 400
    if runtime_status.external_operations_paused():
        return None, '当前已暂停外部接口', 503
    if not _sync_lock.acquire(blocking=False):
        return None, '企业运单正在同步，请稍后刷新', 409
    try:
        try:
            client = kye_api._Client()
        except kye_api.KyeError:
            return None, '跨越接口尚未配置', 503
        scope = _scope(client)
        if expected_scope is not None and scope != expected_scope:
            return None, '企业配置已切换，请刷新后重新选择日期', 409
        if automatic_scope and (scope != automatic_scope or not _settings()[2]):
            return None, '同步配置已变', 409
        # 所有分页核对成功后再开启写事务。权限、超时、重复页均保留上次快照。
        try:
            rows = _fetch(client, start, end)
            error = ''
        except kye_api.KyePermissionError as exc:
            code = exc.business_code
            error = f'queryWaybillInfo V1.0 查询未成功（{code}），请核对应用、客户编码与运单渠道授权'
        except kye_api.KyeError:
            error = '跨越未返回完整的运单列表，请稍后重试或缩短日期范围'
        if runtime_status.external_operations_paused() or _settings()[0] != scope:
            return None, '接口已暂停或配置已变，请刷新', 503
        status = db.session.get(KyeSyncStatus, scope)
        if not status:
            status = KyeSyncStatus(scope=scope)
            db.session.add(status)
        status.error = error
        if error:
            db.session.commit()
            return None, error, 502
        added = 0
        bills = list(rows)
        for i in range(0, len(bills), 500):
            chunk = bills[i:i+500]
            existing = {r.waybill: r for r in KyeWaybill.query.filter_by(scope=scope).filter(
                KyeWaybill.waybill.in_(chunk))}
            for bill in chunk:
                item = rows[bill]
                record = existing.get(bill)
                if not record:
                    record = KyeWaybill(scope=scope, waybill=bill)
                    db.session.add(record)
                    added += 1
                record.pickup = datetime.fromisoformat(item['pickup'])
                for field in ('origin', 'destination', 'phone', 'sender', 'recipient', 'channel', 'transport'):
                    setattr(record, field, item.get(field, ''))
                record.tracking = {key: item[key] for key in (
                    'mobile', 'pay', 'delivered_at', 'receipt_type', 'reference_freight',
                    'waybill_total', 'billed', 'bill_unavailable') if key in item}
        if automatic_scope:
            # 成功保存整段才推进连续覆盖范围。手动同步的零散区间不能越过缺口。
            if (status.history_from and status.history_through
                    and end >= status.history_from - timedelta(days=1)
                    and start <= status.history_through + timedelta(days=1)):
                status.history_from = min(start, status.history_from)
                status.history_through = max(end, status.history_through)
            else:
                status.history_from, status.history_through = start, end
        status.last_success = datetime.now()
        status.range_start, status.range_end = start, end
        db.session.commit()
        return dict(added=added, total=len(rows)), '', 200
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.warning('企业运单事务未完成，已回滚')
        return None, '同步未保存，请稍后重试', 503
    finally:
        _sync_lock.release()


def register_kye_sync(scheduler, app):
    if not _settings()[2]:
        return

    def backfill_kye_year():
        with app.app_context():
            scope, _, enabled = _settings()
            today = date.today()
            first = today.replace(month=1, day=1)
            while enabled and not runtime_status.external_operations_paused():
                status = db.session.get(KyeSyncStatus, scope)
                if (not status or not status.history_from or not status.history_through
                        or status.history_through < today or status.history_from <= first):
                    return
                end = status.history_from - timedelta(days=1)
                db.session.remove()
                _, message, code = sync_kye_waybills(max(first, end - timedelta(days=6)), end,
                                                     automatic_scope=scope)
                if code != 200:
                    app.logger.warning('跨越历史补齐中断 %s', message)
                    return

    def scheduled_sync():
        with app.app_context():
            scope, _, enabled = _settings()
            if not enabled or runtime_status.external_operations_paused():
                return
            today = date.today()
            _, message, code = sync_kye_waybills(today - timedelta(days=6), today, automatic_scope=scope)
            if code != 200:
                app.logger.warning('跨越企业运单同步未完成 %s', message)

    scheduler.add_job(backfill_kye_year, 'interval', minutes=30, next_run_time=datetime.now()+timedelta(minutes=2),
                      id='kye_history_backfill', replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(scheduled_sync, 'interval', minutes=30, next_run_time=datetime.now()+timedelta(minutes=1),
                      id='kye_enterprise_sync', replace_existing=True, coalesce=True, max_instances=1)
