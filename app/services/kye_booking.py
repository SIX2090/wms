"""一趟发货只预约一次普通速运。调用前提交占位，网络异常不得自动重发。"""
import os
import re
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from sqlalchemy.exc import SQLAlchemyError

from db import db
from models import KyeBooking, KyeDispatch, KyeWaybill, OperationLog, OutOrder, SalesShipment
from services import kye_api, kye_enterprise, runtime_status
from services.shipment_identity import _carrier_shipments, _shipment_number


SERVICES = {10: '当天达', 20: '次日达', 30: '隔日达', 40: '陆运件', 50: '同城次日',
            70: '同城即日', 160: '省内次日', 170: '省内即日', 210: '空运', 220: '专运'}


class BookingResult(BaseModel):
    model_config = ConfigDict(extra='forbid')
    key: str = Field(pattern=r'^[0-9a-f]{32}$')


class BookingInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, allow_inf_nan=False)
    # 旧版从已登记发货预约时没有页面键。独立寄件和选单寄件仍由 DirectBooking 强制提供。
    key: str = Field('', pattern=r'^[0-9a-f]{32}$')
    version: int = Field(gt=0, strict=True)
    environment: Literal['sandbox', 'production']
    account: str = Field('', pattern=r'^(?:[0-9a-f]{64})?$')
    confirm: bool = Field(strict=True)
    sender: str = Field(min_length=1, max_length=50)
    sender_phone: str = Field(min_length=6, max_length=40)
    order_name: str = Field('', max_length=50)
    order_mobile: str = Field('', max_length=11)
    contact_name: str = Field('', max_length=50)
    contact_phone: str = Field('', max_length=40)
    driver_remark: str = Field('', max_length=150)
    provider: Literal['10', '20'] = '20'
    recipient: str = Field(min_length=1, max_length=50)
    service: int = Field(strict=True)
    goods: str = Field(min_length=1, max_length=64)
    packages: int = Field(gt=0, le=3000, strict=True)
    weight: Decimal | None = Field(None, gt=0, max_digits=10, decimal_places=2)
    volume: Decimal | None = Field(None, gt=0, max_digits=10, decimal_places=2)
    insured: bool = Field(False, strict=True)
    insurance_value: Decimal | None = Field(None, gt=0, max_digits=12, decimal_places=2)
    pickup: str = Field(pattern=r'^\d{4}-\d\d-\d\dT\d\d:\d\d$')
    receipt: Literal[10, 20, 30]
    receipt_count: int = Field(ge=1, le=200, strict=True)
    requirements: list[Literal['10', '20', '30']] = Field(max_length=3)

    @field_validator('insurance_value', mode='before')
    @classmethod
    def _check_insurance_value(cls, value):
        if value is not None and not re.fullmatch(r'[0-9]{1,10}(?:\.[0-9]{1,2})?', str(value).strip()):
            raise ValueError('请核对保价申报金额')
        return value


def booking_environment():
    env = os.getenv('WMS_KYE_ENV', '').strip()
    if (env in ('sandbox', 'production') and env == os.getenv('WMS_KYE_ORDER_ENV')
            and not runtime_status.external_operations_paused()):
        return env
    return ''


def _party(person, address, phone):
    phone = re.sub(r'\s', '', phone or '')
    party = dict(person=person, address=address)
    if re.fullmatch(r'1[3-9]\d{9}', phone):
        party['mobile'] = phone
    elif re.fullmatch(r'0\d{2,3}-?\d{7,8}(-\d{1,6})?', phone):
        party['phone'] = phone
    else:
        raise ValueError('请核对联系人手机或带区号的固定电话')
    return party


def _payload(row, data, client, order_id):
    if data.account and data.account != kye_enterprise._scope(client):
        raise ValueError('跨越应用或企业已切换，请刷新并重新核对寄件资料')
    if not data.confirm or data.service not in SERVICES:
        raise ValueError('请选择服务方式并确认预约上门')
    if datetime.fromisoformat(data.pickup) <= datetime.now():
        raise ValueError('请选择未来的货好时间')
    payment = row.payment if row else data.payment
    if payment not in ('月结', '到付'):
        raise ValueError('请先在发货信息中核对付款方式，选择月结或到付')
    destinations = {(n.customer, n.destination, n.phone) for n in row.notes} if row else {
        (data.customer, data.destination, data.phone)}
    if len(destinations) != 1:
        raise ValueError('一票只能送往同一客户、地址和电话，请分开发货')
    _, address, phone = destinations.pop()
    item = dict(orderId=order_id, serviceMode=data.service, payMode=10 if payment == '月结' else 20,
                preWaybillDelivery=_party(data.sender, row.origin if row else data.origin, data.sender_phone),
                preWaybillPickup=_party(data.recipient, address, phone),
                goodsType=data.goods, count=data.packages, receiptFlag=data.receipt,
                dismantling=10, goodsTime=data.pickup.replace('T', ' '), pickupMode='20')
    sender = item['preWaybillDelivery']
    if data.order_name or data.order_mobile:
        if not data.order_name or not re.fullmatch(r'1[3-9][0-9]{9}', data.order_mobile):
            raise ValueError('请同时填写下单人姓名和正确的手机号码')
        sender.update(orderName=data.order_name, orderMobile=data.order_mobile)
    if data.contact_name or data.contact_phone:
        if not data.contact_name or not data.contact_phone:
            raise ValueError('请同时填写取货联系人和电话')
        contact = _party(data.contact_name, '', data.contact_phone)
        sender.update(contactName=data.contact_name, contactPhone=contact.get('mobile') or contact['phone'])
    if data.driver_remark:
        item['driverRemark'] = data.driver_remark
    if payment == '月结':
        item['paymentCustomer'] = client.customer
    if data.receipt != 20:
        item.update(receiptCount=data.receipt_count, receiptRequirements=list(dict.fromkeys(data.requirements)))
        if data.receipt == 10:
            item['receiptProvider'] = data.provider
    if data.weight is not None:
        item['actualWeight'] = float(data.weight)
    if data.volume is not None:
        item['volume'] = float(data.volume)
    if data.insured != (data.insurance_value is not None):
        raise ValueError('请核对物品保价选项和申报金额')
    if data.insured:
        item['insuranceValue'] = float(data.insurance_value)
    return dict(platformFlag=client.flag, repeatCheck='10', orderInfos=[item])


def _outcome(result, order_id):
    unknown = ('结果待核', None)
    if not isinstance(result, dict):
        return unknown
    groups = ('success', 'failure', 'unconfirm')
    entries = []
    for key in groups:
        rows = result.get(key, [])
        if not isinstance(rows, list):
            return unknown
        entries.extend((key, r) for r in rows)
    total = result.get('total')
    if total is not None:
        if not isinstance(total, dict):
            return unknown
        for group in groups:
            count = total.get(group + 'Total')
            if count is not None and str(count) != str(len(result.get(group, []))):
                return unknown
    if len(entries) != 1:
        return unknown
    key, item = entries[0]
    if not isinstance(item, dict) or item.get('orderId') != order_id:
        return unknown
    bill = item.get('waybillNumber')
    if key == 'failure':
        return unknown if bill else ('下单失败', None)
    if key == 'unconfirm' and not bill:
        return '待确认', None
    if not isinstance(bill, str) or not re.fullmatch(r'(?:KY)?[0-9]{6,30}', bill):
        return unknown
    return ('已下单' if key == 'success' else '待确认', bill)


def _log(row, booking, user_id):
    db.session.add(OperationLog(user_id=user_id, target_type='sales_shipment', target_id=row.id,
                                operation_type='跨越下单',
                                operation_content=f'发货 #{row.id} 跨越 {booking.order_no} {booking.state}'))


def _submit_order(client, payload, *, evidence=None):
    item = payload['orderInfos'][0]
    try:
        result = client._call('open.api.openCommon.batchOrder', payload)
    except kye_api.KyeOrderNotSent:
        if evidence is not None:
            evidence['not_sent'] = 'token'
        return '下单失败', None
    except kye_api.KyeError:
        return '结果待核', None
    return _outcome(result, item['orderId'])


SENDING = '发送中'
PENDING = ('结果待核', '待确认')
EFFECTIVE = ('已下单', '人工核实')


def _local_details(client, payload, key):
    # 元数据仅保存在本地副本，不进入跨越请求。历史缺失时不推测归属。
    details = payload['orderInfos'][0].copy()
    details.pop('paymentCustomer', None)
    details['_scope'] = kye_enterprise._scope(client)
    if key:
        details['_request_key'] = key
    return details


def booking_result(key, user_id):
    """仅向原经办人恢复本次请求已落盘的结果，不能用相似地址、手机号或时间推断。"""
    scope, env, _ = kye_enterprise._settings()
    if not scope or not key:
        return None
    matches = []
    for model, condition in (
        (KyeDispatch, db.and_(KyeDispatch.request_key == key, KyeDispatch.shipment_id.is_(None))),
        (KyeBooking, KyeBooking.details['_request_key'].as_string() == key),
    ):
        # 绑定后的独立寄件只读取对应的发货预约。两条即不能唯一确认，停止取数。
        matches.extend(model.query.filter(condition, model.operator_id == user_id, model.environment == env,
            model.details['_scope'].as_string() == scope).limit(2).all())
    return matches[0] if len(matches) == 1 else None


def _check_booking_key(key):
    # 在占位写锁内检查，原发货记录重开新预约时须重新取得页面键。
    if key and KyeBooking.query.filter(KyeBooking.details['_request_key'].as_string() == key).first():
        raise ValueError('已提交，请到物流查件核对')


def _same_scope(order):
    scope, env, _ = kye_enterprise._settings()
    return bool(scope and order.environment == env and order.details.get('_scope') == scope)


def _recoverable(order):
    return order.state in PENDING or (
        order.state == SENDING and order.created_at <= datetime.now() - timedelta(minutes=5))


def _matches_bill(model, bill):
    return db.or_(db.func.upper(db.func.trim(model.waybill)) == bill,
                  db.and_(model.state == '单号冲突', model.details['_response']['bill'].as_string() == bill))


def _bill_taken(bill, carriers, *, shipment_id=None, order_no=None):
    """须在取得写锁后复查。绑定产生的两条预约记录属于同一订单。"""
    sales = _carrier_shipments(carriers).filter(_shipment_number() == bill)
    if shipment_id is not None:
        sales = sales.filter(SalesShipment.id != shipment_id)
    if sales.first():
        return True
    for model in (KyeBooking, KyeDispatch):
        q = model.query.filter(model.state != '下单失败', _matches_bill(model, bill))
        if order_no:
            q = q.filter(model.order_no != order_no)
        if q.first():
            return True
    return False


def _blocked_bills(bills):
    """其他范围的快照不替代当前范围的同号快照。预约冲突不能靠快照解除。"""
    if not bills:
        return set()
    scope, env, _ = kye_enterprise._settings()
    snapshots = db.session.query(KyeWaybill.waybill, KyeWaybill.scope).filter(
        KyeWaybill.waybill.in_(bills)).all()
    blocked = {bill for bill, _ in snapshots} - {bill for bill, owner in snapshots if owner == scope}
    for model in (KyeBooking, KyeDispatch):
        candidate = db.func.upper(db.func.trim(model.waybill))
        returned = model.details['_response']['bill'].as_string()
        for order in model.query.filter(model.state != '下单失败', db.or_(
                candidate.in_(bills), db.and_(model.state == '单号冲突', returned.in_(bills)))):
            if (not scope or order.environment != env or order.details.get('_scope') != scope
                    or order.state == '单号冲突'):
                if order.waybill:
                    blocked.add(order.waybill.strip().upper())
                if order.state == '单号冲突':
                    blocked.add(order.details.get('_response', {}).get('bill'))
    return blocked.intersection(bills)


def _blocked_bill(bill):
    return bill in _blocked_bills([bill])


def _finish(order, row, state, bill, carriers, version=None, *, not_sent=None):
    model, order_id, number = type(order), order.id, order.order_no
    # 只重试本地落盘，绝不重发物流请求。
    for attempt in range(2):
        try:
            locked = model.query.filter_by(id=order_id, order_no=number).update(
                {model.state: model.state}, synchronize_session=False)
            if locked != 1:
                raise ValueError('原预约已变更，请按客户订单号核对')
            db.session.refresh(order)
            if row:
                db.session.refresh(row)
            if ((order.waybill == bill and (order.state == state or (
                    order.state in EFFECTIVE and state == '已下单'))) or (
                    order.state == '单号冲突' and order.details.get('_response') == dict(state=state, bill=bill))):
                db.session.rollback()
                return order.state
            unchanged = order.state == SENDING and (not row or (
                order.active and row.version == version and not row.waybill))
            conflict = bill and _bill_taken(bill, carriers, shipment_id=row.id if row else None, order_no=number)
            if not unchanged or conflict:
                # 迟到响应、人工补录和已占用单号不能互相覆盖。
                order.details = dict(order.details, _response=dict(state=state, bill=bill),
                                     _previous=dict(state=order.state, bill=order.waybill))
                order.state = '单号冲突'
                if row and not KyeBooking.query.filter_by(shipment_id=row.id, active=True).first():
                    order.active = True
                if bill and not order.waybill and (row or not KyeDispatch.query.filter_by(waybill=bill).first()):
                    order.waybill = bill
            else:
                order.state, order.waybill = state, bill
                if not_sent == 'token' and state == '下单失败' and not bill:
                    order.details = dict(order.details, _not_sent='token')
                if row and state == '已下单':
                    row.waybill, row.operator_id = bill, order.operator_id
                if row and state == '下单失败':
                    order.active = None
            if row:
                row.version += 1
                _log(row, order, order.operator_id)
            db.session.commit()
            return order.state
        except SQLAlchemyError:
            db.session.rollback()
            if attempt:
                raise


def book_dispatch(data, user_id, carriers):
    client = kye_api._Client()
    if not client.flag or client.env != data.environment:
        raise ValueError('请核对跨越平台标识和下单环境')
    order_id = uuid4().hex
    payload = _payload(None, data, client, order_id)
    details = _local_details(client, payload, data.key)
    parcel = KyeDispatch(order_no=order_id, request_key=data.key, customer=data.customer,
                         state=SENDING, environment=client.env, operator_id=user_id, details=details)
    db.session.add(parcel)
    db.session.flush()
    _check_booking_key(data.key)
    if SalesShipment.query.filter_by(request_key=data.key).first():
        raise ValueError('已提交，请到物流查件核对')
    db.session.add(OperationLog(user_id=user_id, target_type='kye_dispatch', target_id=parcel.id,
                                operation_type='跨越下单', operation_content=f'独立寄件 {order_id}'))
    db.session.commit()
    evidence = {}
    state, bill = _submit_order(client, payload, evidence=evidence)
    _finish(parcel, None, state, bill, carriers, **evidence)
    return parcel


def book_shipment(row, data, user_id, carriers):
    client = kye_api._Client()
    if not client.flag or client.env != data.environment:
        raise ValueError('请核对跨越平台标识和下单环境')
    order_id = uuid4().hex
    payload = _payload(row, data, client, order_id)
    booking = KyeBooking(shipment_id=row.id, order_no=order_id, state=SENDING, active=True,
                         environment=client.env, operator_id=user_id, details=_local_details(client, payload, data.key))
    row.version += 1
    db.session.flush()
    _check_booking_key(data.key)
    if data.key and KyeDispatch.query.filter_by(request_key=data.key).first():
        raise ValueError('已提交，请到物流查件核对')
    ids = [n.source_id for n in row.notes if n.source_id]
    if ids:
        valid = {(o.id, o.order_no, o.customer or '') for o in OutOrder.query.filter_by(
            business_type='销售出库', status='completed').filter(OutOrder.id.in_(ids))}
        if any(n.source_id and (n.source_id, n.number, n.customer) not in valid for n in row.notes):
            raise ValueError('原送货单已发生变化，请重新核对')
    db.session.add(booking)
    _log(row, booking, user_id)
    version = row.version
    db.session.commit()
    evidence = {}
    state, bill = _submit_order(client, payload, evidence=evidence)
    return _finish(booking, row, state, bill, carriers, version, **evidence)
