"""一趟发货只预约一次普通速运。调用前提交占位，网络异常不得自动重发。"""
import os
import re
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from db import db
from models import KyeBooking, KyeDispatch, OperationLog, OutOrder, SalesShipment
from services import kye_api, runtime_status


SERVICES = {10: '当天达', 20: '次日达', 30: '隔日达', 40: '陆运件', 50: '同城次日',
            70: '同城即日', 160: '省内次日', 170: '省内即日', 210: '空运', 220: '专运'}


class BookingInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, allow_inf_nan=False)
    version: int = Field(gt=0, strict=True)
    environment: Literal['sandbox', 'production']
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
    if not isinstance(bill, str) or not re.fullmatch(r'(?:KY)?[0-9]{6,30}', bill):
        return unknown
    return ('已下单' if key == 'success' else '待确认', bill)


def _log(row, booking, user_id):
    db.session.add(OperationLog(user_id=user_id, target_type='sales_shipment', target_id=row.id,
                                operation_type='跨越下单',
                                operation_content=f'发货 #{row.id} 跨越 {booking.order_no} {booking.state}'))


def _submit_order(client, payload):
    item = payload['orderInfos'][0]
    try:
        result = client._call('open.api.openCommon.batchOrder', payload)
    except kye_api.KyeError:
        return '结果待核', None
    return _outcome(result, item['orderId'])


def book_dispatch(data, user_id, carriers):
    client = kye_api._Client()
    if not client.flag or client.env != data.environment:
        raise ValueError('请核对跨越平台标识和下单环境')
    order_id = uuid4().hex
    payload = _payload(None, data, client, order_id)
    details = payload['orderInfos'][0].copy()
    details.pop('paymentCustomer', None)
    parcel = KyeDispatch(order_no=order_id, request_key=data.key, customer=data.customer,
                         state='结果待核', environment=client.env, operator_id=user_id, details=details)
    db.session.add(parcel)
    db.session.flush()
    if SalesShipment.query.filter_by(request_key=data.key).first():
        raise ValueError('已提交，请到物流查件核对')
    db.session.add(OperationLog(user_id=user_id, target_type='kye_dispatch', target_id=parcel.id,
                                operation_type='跨越下单', operation_content=f'独立寄件 {order_id}'))
    db.session.commit()
    state, bill = _submit_order(client, payload)
    if state != '结果待核':
        parcel.state, parcel.waybill = state, bill
        db.session.flush()
        if bill and SalesShipment.query.filter(SalesShipment.carrier.in_(carriers),
                db.func.upper(db.func.trim(SalesShipment.waybill)) == bill).first():
            db.session.rollback()
            return parcel
        db.session.commit()
    return parcel


def book_shipment(row, data, user_id, carriers):
    client = kye_api._Client()
    if not client.flag or client.env != data.environment:
        raise ValueError('请核对跨越平台标识和下单环境')
    order_id = uuid4().hex
    payload = _payload(row, data, client, order_id)
    booking = KyeBooking(shipment_id=row.id, order_no=order_id, state='结果待核', active=True,
                         environment=client.env, operator_id=user_id, details=payload['orderInfos'][0].copy())
    # 不在业务表保存客户账号、平台标识或鉴权信息。
    booking.details.pop('paymentCustomer', None)
    row.version += 1
    db.session.flush()
    ids = [n.source_id for n in row.notes if n.source_id]
    if ids:
        valid = {(o.id, o.order_no, o.customer or '') for o in OutOrder.query.filter_by(
            business_type='销售出库', status='completed').filter(OutOrder.id.in_(ids))}
        if any(n.source_id and (n.source_id, n.number, n.customer) not in valid for n in row.notes):
            raise ValueError('原送货单已发生变化，请重新核对')
    db.session.add(booking)
    _log(row, booking, user_id)
    db.session.commit()
    state, bill = _submit_order(client, payload)
    if state == '结果待核':
        return state
    # 网络调用期间不持有数据库锁。旧页提交和重复请求均由整单版本、唯一占位拦截。
    db.session.refresh(row)
    db.session.refresh(booking)
    if booking.state != '结果待核' or row.waybill:
        return booking.state
    row.version += 1
    db.session.flush()
    if state == '已下单':
        duplicate = SalesShipment.query.filter(
            SalesShipment.id != row.id, SalesShipment.carrier.in_(carriers),
            db.func.upper(db.func.trim(SalesShipment.waybill)) == bill).first()
        if duplicate or KyeDispatch.query.filter_by(waybill=bill).first():
            state = '结果待核'
        else:
            row.waybill = bill
            row.operator_id = user_id
    booking.state = state
    booking.waybill = bill
    if state == '下单失败':
        booking.active = None
    _log(row, booking, user_id)
    db.session.commit()
    return state
