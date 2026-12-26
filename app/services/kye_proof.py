"""只读核对寄件凭证。预约状态只能由原有人工确认事务修改。"""
from datetime import date, datetime, timedelta
import re
import time

from core.setting_record import SystemSetting
from core.settings import price_dimension_enabled
from db import db
from models import KyeBooking, KyeDispatch, SalesShipment
from services import kye_api, kye_booking, kye_enterprise, runtime_status


def _find_waybill(client, number, start, guard):
    # 跨越费用明细 V1.1 返回客户 orderId。报单时间与寄件时间可能不同。
    # 查完整个时间范围才判断唯一性。查不到不能推定失败。
    today = date.today()
    match = None
    seen = set()
    while start <= today:
        end = min(start + timedelta(days=6), today)
        for bill, row in kye_api._bill_records(client, start, end, before_page=guard):
            if bill in seen:
                raise ValueError('跨日期段出现重复的账单运单号，请核实原单')
            seen.add(bill)
            if row.get('orderId') != number:
                continue
            if match or str(row.get('waybillSource')) != '10' or kye_api._returned(row):
                raise ValueError('原订单的账单不唯一、渠道有误或货物已退回，请核对原单')
            match = bill
        start = end + timedelta(days=1)
    if not match:
        raise ValueError('暂无本次预约的已出账记录，请稍后重查，勿重复预约')
    return match


def _transport(client, bill, number, created):
    route = kye_api._waybill_route(client, bill)
    if (kye_api._returned(route) or route.get('orderNumber') != number or
            not isinstance(route.get('exteriorRouteList'), list)):
        raise ValueError('运输凭证与原预约不符、不完整或已有退回记录，请核实原单')
    # 仅使用路由 V1.2 中证明已实际承运的节点。调度、签到、候选号均不够。
    steps = {'3': '揽件完毕', '100': '签收完毕'}
    valid = []
    now = datetime.now()
    for event in route['exteriorRouteList']:
        event = kye_api._object(event)
        step = steps.get(str(event.get('id')))
        if step and event.get('routeStep') and event['routeStep'] != step:
            raise ValueError('运输节点名称与状态不符，请核实原单')
        stamp = kye_api._date(event.get('uploadDate'))
        if step and stamp and created.replace(microsecond=0) <= datetime.fromisoformat(stamp) <= now:
            valid.append((stamp, step))
    if not valid:
        raise ValueError('尚无本次预约的揽件或签收凭证，请稍后重查，勿重复预约')
    stamp, step = max(valid)
    return dict(order_no=number, waybill=bill, step=step, occurred_at=stamp)


def _snapshot(model, record_id, data, scope):
    order = db.session.get(model, record_id, populate_existing=True)
    if (not order or order.order_no != data.order_no or order.state != data.state
            or order.details.get('orderId') != data.order_no or order.details.get('_scope') != scope
            or not kye_booking._same_scope(order) or not kye_booking._recoverable(order)):
        raise ValueError('预约已变化、仍在发送或归属待核，请刷新查件')
    version = None
    if model is KyeBooking:
        row = db.session.get(SalesShipment, order.shipment_id, populate_existing=True)
        if not order.active or not row or row.waybill:
            raise ValueError('发货记录已改变，请刷新核对')
        version = row.version
    elif order.shipment_id:
        raise ValueError('已绑定，请在原发货记录核对')
    other = KyeBooking if model is KyeDispatch else KyeDispatch
    if other.query.filter_by(order_no=data.order_no).first():
        raise ValueError('客户订单号对应多个预约，请核实原单')
    return order.created_at, order.waybill, order.shipment_id, version


def _check_number(bill, number, carriers):
    if (not re.fullmatch(r'(?:KY)?[0-9]{6,30}', bill) or kye_booking._blocked_bill(bill) or
            kye_booking._bill_taken(bill, carriers, order_no=number)):
        raise ValueError('该运单号无效、归属待核或已占用，请核实原单')


def _allow_bill_lookup():
    # 请求级设置缓存可能早于上一次跨越响应。长查询每页前及入账前复读开关。
    if not price_dimension_enabled():
        return False
    value = db.session.query(SystemSetting.value).filter(SystemSetting.key == 'price_dimension_enabled').scalar()
    return (value or '').strip().lower() in ('1', 'true', 'yes', 'on')


def booking_proof(model, record_id, data, carriers):
    """核对时不持有写锁。保存前重新取证，持锁后再检查本地快照。"""
    client = kye_api._Client()
    scope = kye_enterprise._scope(client)
    snapshot = _snapshot(model, record_id, data, scope)
    created, candidate, _, _ = snapshot
    deadline = time.monotonic() + 20

    def _guard():
        if not client.flag or runtime_status.external_operations_paused() or kye_enterprise._settings()[0] != scope:
            raise ValueError('跨越接口暂停或配置已变，请刷新查件')
        if not candidate and not _allow_bill_lookup():
            raise PermissionError('价格维度已关闭，无法通过账单查找原单')
        if time.monotonic() > deadline:
            raise ValueError('核对超时，请稍后重查或按平台原单核实')
        db.session.rollback()  # 释放只读查询事务，避免在跨越请求期间阻塞经办人。

    _guard()
    bill = candidate or _find_waybill(client, data.order_no, created.date(), _guard)
    _check_number(bill, data.order_no, carriers)
    _guard()
    proof = _transport(client, bill, data.order_no, created)
    _guard()
    return proof, scope, snapshot


def check_current(model, record_id, data, carriers, proof, scope, snapshot):
    if (_snapshot(model, record_id, data, scope) != snapshot or runtime_status.external_operations_paused()
            or (not snapshot[1] and not _allow_bill_lookup())):
        raise ValueError('预约、发货或配置已变化，请重新核实')
    _check_number(proof['waybill'], data.order_no, carriers)
