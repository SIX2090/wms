"""发货登记独立于库存，签收货物和签回纸质送货单分别记录。"""
import hashlib
import hmac
import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from flask import abort, current_app, jsonify, render_template, request, url_for
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.orm.exc import StaleDataError

from core.settings import price_dimension_enabled
from db import db
from models import Customer, KyeBooking, OperationLog, OutOrder, OutOrderItem, SalesShipment, ShipmentNote, User
from models import KyeAddress, KyeDispatch, KyeSyncStatus, KyeWaybill, ShipmentReceipt
from services import kye_booking, kye_enterprise, runtime_status
from services.document_contracts import line_terms
from services.kye_booking import BookingInput, SERVICES, book_dispatch, book_shipment, booking_environment
from services.shipment_receipts import active_receipt_files
from services.warehouse_identity import resolve_warehouse_text
from utils import require_role


KYE_NAMES = ('跨越速运', '跨越', '跨越物流')


def _carrier_name(value):
    return KYE_NAMES[0] if value in KYE_NAMES else value


class SyncRange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    start: date
    end: date


class HistoryQuery(SyncRange):
    page: int = Field(1, gt=0, le=100000)


class BillQuery(SyncRange):
    mobile: str = Field('', pattern=r'^(?:[0-9]{4}|1[0-9]{10})?$')


class DeliverySource(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    source_id: int = Field(gt=0, le=2147483647, strict=True)
    number: str = Field(min_length=1, max_length=80)


class BindDispatch(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    order_no: str = Field(pattern=r'^[0-9a-f]{32}$')
    sources: list[DeliverySource] = Field(min_length=1, max_length=200)
    customer: str = Field(min_length=1, max_length=100)
    split: bool = Field(False, strict=True)
    preview: bool = Field(False, strict=True)
    confirmed: bool = Field(False, strict=True)
    review: str = Field('', max_length=64)


class VerifyBooking(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    order_no: str = Field(pattern=r'^[0-9a-f]{32}$')
    state: Literal['发送中', '结果待核', '待确认']
    waybill: str = Field('', pattern=r'^(?:(?:KY)?[0-9]{6,30})?$')
    outcome: Literal['effective', 'rejected']
    evidence: Literal['carrier', 'service']
    confirm: bool = Field(strict=True)


class AddressRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    action: Literal['list', 'history', 'save', 'remove']
    side: Literal['send', 'receive']
    id: int | None = Field(None, strict=True, ge=1, le=2147483647)
    person: str = Field('', max_length=50)
    phone: str = Field('', max_length=40)
    address: str = Field('', max_length=200)
    company: str = Field('', max_length=100)
    q: str = Field('', max_length=100)
    page: int = Field(1, strict=True, ge=1, le=1000000)


class DirectBooking(BookingInput):
    key: str = Field(pattern=r'^[0-9a-f]{32}$')
    origin: str = Field(min_length=1, max_length=200)
    destination: str = Field(min_length=1, max_length=200)
    phone: str = Field(min_length=6, max_length=40)
    payment: str = Field(max_length=30)
    customer: str = Field('', max_length=100)
    sources: list[DeliverySource] = Field(max_length=200)
    split: bool = Field(False, strict=True)


class ShipmentNoteInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    source_id: int | None = Field(None, gt=0, le=2147483647)
    number: str = Field('', max_length=80)
    customer: str = Field(min_length=1, max_length=100)
    contract_no: str = Field('', max_length=50)
    project_name: str = Field('', max_length=200)
    destination: str = Field(min_length=1, max_length=200)
    phone: str = Field("", max_length=40)
    returned_on: date | None = None


class ShipmentInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    kye_id: int | None = Field(None, gt=0, le=2147483647, strict=True)
    id: int | None = Field(None, gt=0, le=2147483647)
    version: int | None = Field(None, gt=0)
    key: str = Field(pattern=r'^[0-9a-f]{32}$')
    shipped_on: date
    carrier: str = Field(min_length=1, max_length=80)
    waybill: str = Field('', max_length=100)
    origin: str = Field(min_length=1, max_length=200)
    freight: Decimal | None = Field(None, ge=0, max_digits=12, decimal_places=2, allow_inf_nan=False)
    payment: str = Field('', max_length=30)
    signed: bool = False
    signed_at: datetime | None = None
    confirm_change: bool = False
    correct_waybill: bool = False
    remark: str = Field('', max_length=500)
    notes: list[ShipmentNoteInput] = Field(min_length=1, max_length=200)


def _sources():
    return OutOrder.query.filter_by(business_type='销售出库', status='completed')


def _shipment_terms(order):
    # 按送货单行保留配对顺序。相同合同、工程只显示一次，缺值不借用另一行。
    pairs = list(dict.fromkeys(line_terms(item, order)[1:] for item in order.items or [None]))
    if len(pairs) == 1:
        return pairs[0]
    return tuple('、'.join(value or '—' for value in column) for column in zip(*pairs))


def _delivery_customer_references(orders):
    # 同名客户按销售来源核对；无来源只认唯一同名档案，避免取错联系方式。
    customers = {}
    for customer in Customer.query.filter(Customer.name.in_({o.customer for o in orders if o.customer})):
        customers.setdefault(customer.name, {})[customer.id] = customer
    references = {}
    for order in orders:
        candidates = customers.get(order.customer, {})
        if not candidates:
            continue
        sources = [order.source_sales_order] if order.source_sales_order else []
        sources.extend(item.source_sales_order_item.sales_order for item in order.items
                       if item.source_sales_order_item and item.source_sales_order_item.sales_order)
        customer_ids = {source.customer_id for source in sources} or set(candidates)
        if len(customer_ids) != 1:
            continue
        customer = candidates.get(next(iter(customer_ids)))
        if customer:
            references[order.id] = {
                'destination': customer.address or '',
                'contact_hint': ' · '.join(v for v in (customer.contact, customer.phone) if v),
            }
    return references


def _source_rows(orders):
    customers = _delivery_customer_references(orders)
    origins = {}
    for name in {o.warehouse for o in orders}:
        warehouse = resolve_warehouse_text(name)
        origins[name] = (warehouse.location if warehouse else None) or name or ''
    linked = {n.source_id: n.number for n in ShipmentNote.query.filter(
        ShipmentNote.source_id.in_([o.id for o in orders])).all()}
    rows = []
    for o in orders:
        number, project = _shipment_terms(o)
        rows.append(dict(source_id=o.id, number=o.order_no, customer=o.customer or '',
                         contract_no=number, project_name=project,
                         **customers.get(o.id, {'destination': '', 'contact_hint': ''}), warehouse=o.warehouse or '',
                         origin=origins[o.warehouse], day=str(o.date or ''), linked=linked.get(o.id) == o.order_no))
    return rows


def _checked_notes(notes, previous):
    saved = {(n.source_id, n.number): (n.contract_no, n.project_name) for n in previous
             if n.source_id and n.contract_no is not None and n.project_name is not None}
    sources = {o.id: o for o in _sources().options(selectinload(OutOrder.items)).filter(
        OutOrder.id.in_([n.source_id for n in notes if n.source_id])).all()}
    numbers = set()
    phones = {(n.source_id, n.number, n.customer): n.phone or '' for n in previous if n.source_id or n.number}
    for note in notes:
        if 'phone' not in note.model_fields_set:
            note.phone = phones.get((note.source_id, note.number, note.customer), '')
        if '*' in note.phone or '＊' in note.phone:
            raise ValueError('不能保存脱敏号码，请核对收货人电话')
        if note.source_id:
            order = sources.get(note.source_id)
            if not order or order.order_no != note.number or (order.customer or '') != note.customer:
                raise ValueError('送货单状态、单号或客户已变更，请重新选取已完成的销售出库单')
            # 签回时保留发货时的合同、工程，新增来源从原单取值，不信任浏览器传值。
            note.contract_no, note.project_name = saved.get((note.source_id, note.number)) or _shipment_terms(order)
        if note.number and note.number in numbers:
            raise ValueError('同一次发货不能重复选择同一张送货单')
        numbers.add(note.number)
    return [ShipmentNote(**n.model_dump()) for n in notes]


def _registered_bills():
    return SalesShipment.query.filter(SalesShipment.carrier.in_(KYE_NAMES),
                                      SalesShipment.waybill.isnot(None))


def _create_booking_shipment(data, *, key, origin, destination, phone, payment, shipped_on):
    row = SalesShipment(request_key=key, origin=origin, shipped_on=shipped_on,
                        operator_id=current_user.id, carrier=KYE_NAMES[0], signed=False,
                        payment=payment, remark='')
    db.session.add(row)
    db.session.flush()
    if not data.customer:
        raise ValueError('请选择同一客户的送货单')
    notes = [ShipmentNoteInput(**s.model_dump(), customer=data.customer, destination=destination,
                               phone=phone) for s in data.sources]
    if not data.split and ShipmentNote.query.filter(
            ShipmentNote.source_id.in_([s.source_id for s in data.sources])).first():
        raise ValueError('送货单已有登记，请重新选单核对分批发货')
    row.notes = _checked_notes(notes, [])
    db.session.add(OperationLog(user_id=current_user.id, target_type='sales_shipment', target_id=row.id,
                                operation_type='新增', operation_content=f'物流寄件关联 {len(notes)} 张送货单'))
    return row


def _enterprise_bill(key):
    scope, env, _ = kye_enterprise._settings()
    if env == 'production' and key and 0 < key <= 2147483647:
        return KyeWaybill.query.filter_by(scope=scope, id=key).first()
    return None


def _local_orders():
    from sqlalchemy import union_all
    scope, env, _ = kye_enterprise._settings()
    original = db.select(KyeDispatch.customer).where(
        KyeDispatch.shipment_id == KyeBooking.shipment_id, KyeDispatch.order_no == KyeBooking.order_no,
        KyeDispatch.environment == KyeBooking.environment, KyeDispatch.details['_scope'].as_string() == scope
    ).scalar_subquery()
    # 独立预约绑定后只读取发货预约，保留原始下单人和时间。
    return union_all(*[db.select(model.order_no, model.waybill, model.state, model.environment,
        (model.customer if model is KyeDispatch else db.func.coalesce(original, '')).label('customer'),
        model.details, model.created_at, model.operator_id, model.shipment_id, model.id.label('record_id')).where(
            condition, model.environment == env, model.details['_scope'].as_string() == scope if scope else False)
        for model, condition in ((KyeDispatch, KyeDispatch.shipment_id.is_(None)), (KyeBooking, True))]).subquery()


def _track_records(bill):
    """按原运单查本地凭证。不同来源分列，不推测签收或改写登记。"""
    scope, env, _ = kye_enterprise._settings()
    snapshot = KyeWaybill.query.filter_by(scope=scope, waybill=bill).first() if scope else None
    enterprise = None
    if snapshot:
        enterprise = dict(sandbox=env == 'sandbox', sender=snapshot.sender, recipient=snapshot.recipient,
                          origin=snapshot.origin, destination=snapshot.destination, phone=snapshot.phone,
                          pickup=snapshot.pickup.isoformat(' '), transport=snapshot.transport)
    show_price = price_dimension_enabled()
    appointments = []
    orders = _local_orders()
    if kye_booking._blocked_bill(bill):
        return dict(waybill=bill, shipments=[], orders=[], enterprise=None, restricted=True)
    for order in db.session.query(orders).filter(orders.c.waybill == bill).order_by(orders.c.created_at.desc()):
        sender = order.details.get('preWaybillDelivery') or {}
        recipient = order.details.get('preWaybillPickup') or {}
        appointments.append(dict(customer=order.customer, sandbox=order.environment == 'sandbox', state=order.state,
            created=order.created_at.strftime('%Y-%m-%d %H:%M'), sender=sender.get('person'),
            origin=sender.get('address'), recipient=recipient.get('person'), destination=recipient.get('address'),
            phone=recipient.get('mobile') or recipient.get('phone'), goods=order.details.get('goodsType'),
            count=order.details.get('count'), order_no=order.order_no))
        if show_price and order.details.get('insuranceValue'):
            appointments[-1]['insurance_value'] = f"{order.details['insuranceValue']:.2f}"
    shipments = []
    for row in SalesShipment.query.options(selectinload(SalesShipment.notes), selectinload(SalesShipment.receipts)).filter(
            SalesShipment.carrier.in_(KYE_NAMES), db.func.upper(db.func.trim(SalesShipment.waybill)) == bill):
        item = dict(date=str(row.shipped_on), signed=row.signed, origin=row.origin,
                    signed_at=row.signed_at.isoformat(' ') if row.signed_at else '',
                    url=url_for('sales_shipment_form', id=row.id, mode='edit'),
                    files=active_receipt_files(row),
                    notes=[dict(number=n.number, customer=n.customer, destination=n.destination,
                                phone=n.phone, returned=str(n.returned_on or '')) for n in row.notes])
        if show_price and row.freight is not None:
            item['freight'] = str(row.freight)
        shipments.append(item)
    return dict(waybill=bill, shipments=shipments, orders=appointments, enterprise=enterprise)


def _history_addresses(side, env, scope):
    orders = _local_orders()
    sending = side == 'send'
    party = orders.c.details['preWaybillDelivery' if sending else 'preWaybillPickup']
    local = db.select(party['person'].as_string().label('person'),
                      db.func.coalesce(party['mobile'].as_string(), party['phone'].as_string()).label('phone'),
                      party['address'].as_string().label('address'), orders.c.created_at.label('used_at')).where(
        orders.c.environment == env, orders.c.state.in_(['已下单', '人工核实']), orders.c.waybill.isnot(None))
    if not sending:
        # 企业历史只保存了收件电话，不能把它带入寄件人。
        local = local.union_all(db.select(KyeWaybill.recipient, KyeWaybill.phone, KyeWaybill.destination,
                                         KyeWaybill.pickup).where(KyeWaybill.scope == scope))
    h = local.subquery().c
    return db.session.query(h.person, h.phone, h.address, db.literal('').label('company'),
                            db.literal(None).label('id'), db.func.max(h.used_at).label('last_used')).filter(
        h.address != '', h.person != '', h.phone != '').group_by(h.person, h.phone, h.address).subquery()


def register_sales_shipment_routes(app):
    from routes.shipment_receipts import register_shipment_receipts
    register_shipment_receipts(app)

    @app.route('/sales/shipments')
    @login_required
    @require_role('warehouse', 'sales', 'finance')
    def sales_shipment_list(*, navigation=False):
        q = request.args.get('q', '').strip()
        receipt = request.args.get('receipt', '')
        query = SalesShipment.query
        source_id = request.args.get('source_id', type=int)
        if 'source_id' in request.args:
            if not source_id:
                abort(400)
            source = _sources().filter_by(id=source_id).first_or_404()
            query = query.filter(SalesShipment.notes.any(db.and_(
                ShipmentNote.source_id == source.id, ShipmentNote.number == source.order_no)))
        if q:
            query = query.filter(db.or_(
                SalesShipment.waybill.icontains(q, autoescape=True),
                SalesShipment.bookings.any(KyeBooking.order_no == q),
                SalesShipment.carrier.icontains(q, autoescape=True),
                SalesShipment.origin.icontains(q, autoescape=True),
                SalesShipment.notes.any(db.or_(
                    ShipmentNote.number.icontains(q, autoescape=True),
                    ShipmentNote.contract_no.icontains(q, autoescape=True),
                    ShipmentNote.project_name.icontains(q, autoescape=True),
                    ShipmentNote.customer.icontains(q, autoescape=True),
                    ShipmentNote.destination.icontains(q, autoescape=True)))))
        show_price = price_dimension_enabled()
        pending_fee = show_price and request.args.get('pending_fee') == '1'
        if pending_fee:
            query = query.filter(SalesShipment.freight.is_(None))
        missing = SalesShipment.notes.any(ShipmentNote.returned_on.is_(None))
        if receipt in ('pending', 'returned'):
            query = query.filter(missing if receipt == 'pending' else ~missing)
        start, end = (request.args.get(k, '') for k in ('start', 'end'))
        try:
            if start:
                query = query.filter(SalesShipment.shipped_on >= date.fromisoformat(start))
            if end:
                query = query.filter(SalesShipment.shipped_on <= date.fromisoformat(end))
        except ValueError:
            abort(400)
        if navigation:
            return query.options(selectinload(SalesShipment.notes), joinedload(SalesShipment.operator)).order_by(
            SalesShipment.shipped_on.desc(), SalesShipment.id.desc())
        page = query.options(selectinload(SalesShipment.bookings), selectinload(SalesShipment.notes), selectinload(SalesShipment.receipts),
                             joinedload(SalesShipment.operator)).order_by(
            SalesShipment.shipped_on.desc(), SalesShipment.id.desc()).paginate(
                page=max(1, request.args.get('page', 1, type=int)), per_page=30, error_out=False)
        ids = {n.source_id for row in page.items for n in row.notes if n.source_id}
        live = {(o.id, o.order_no, o.customer) for o in _sources().filter(OutOrder.id.in_(ids))}
        return render_template('sales_shipments.html', pagination=page, live=live, today=date.today(),
                               booking_env=booking_environment(), services=SERVICES,
                               show_price=show_price, can_write=current_user.role in ('admin', 'warehouse', 'sales'),
                               source_number=source.order_no if source_id else '',
                               filters=dict(q=q, receipt=receipt, start=start, end=end, pending_fee='1' if pending_fee else None,
                                            source_id=source_id, embedded=request.args.get('embedded')))

    @app.route('/sales/shipments/kye/enterprise')
    @login_required
    @require_role('warehouse', 'sales', 'finance')
    def sales_shipment_enterprise():
        scope, env, automatic = kye_enterprise._settings()
        status = db.session.get(KyeSyncStatus, scope) if scope else None
        query = KyeWaybill.query.filter_by(scope=scope)
        q = request.args.get('q', '').strip()
        if q:
            query = query.filter(db.or_(*(field.icontains(q, autoescape=True) for field in (
                KyeWaybill.waybill, KyeWaybill.sender, KyeWaybill.recipient, KyeWaybill.destination))))
        pending = request.args.get('pending') == '1'
        normalized = db.func.upper(db.func.trim(SalesShipment.waybill))
        if pending and env == 'production':
            query = query.filter(~_registered_bills().filter(normalized == KyeWaybill.waybill).exists())
        page = query.order_by(KyeWaybill.pickup.desc(), KyeWaybill.id.desc()).paginate(
            page=max(1, request.args.get('page', 1, type=int)), per_page=30, error_out=False)
        linked = {}
        bills = [r.waybill for r in page.items] if env == 'production' else []
        restricted = kye_booking._blocked_bills(bills)
        independent = {r.waybill for r in KyeDispatch.query.filter(KyeDispatch.shipment_id.is_(None),
                       KyeDispatch.environment == 'production', KyeDispatch.state.in_(kye_booking.EFFECTIVE),
                       KyeDispatch.details['_scope'].as_string() == scope, KyeDispatch.waybill.in_(bills))} if bills else set()
        for model in (KyeBooking, KyeDispatch):
            restricted.update(r.waybill for r in model.query.filter(
                model.state.in_(kye_booking.PENDING), model.waybill.in_(bills)))
        for row in _registered_bills().filter(normalized.in_(bills)).options(
                selectinload(SalesShipment.notes), selectinload(SalesShipment.receipts)):
            linked.setdefault(row.waybill.strip().upper(), []).append(row)
        today = date.today()
        response = app.make_response(render_template('kye_enterprise.html', pagination=page, linked=linked,
            independent=independent, restricted=restricted,
            q=q, pending=pending, automatic=automatic, env=env, status=status, today=today,
            start=today - timedelta(days=6), paused=runtime_status.external_operations_paused(),
            can_write=current_user.role in ('admin', 'warehouse', 'sales'), show_price=price_dimension_enabled()))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/kye/enterprise/sync', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_shipment_enterprise_sync():
        from pydantic import ValidationError
        try:
            period = SyncRange.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请核对寄件日期'), 400
        result, error, code = kye_enterprise.sync_kye_waybills(period.start, period.end)
        if error:
            return jsonify(status='error', msg=error), code
        return jsonify(status='success', data=result)

    @app.route('/sales/shipments/sources')
    @login_required
    @require_role('warehouse', 'sales')
    def sales_shipment_sources():
        query = _sources().options(selectinload(OutOrder.items))
        q = request.args.get('q', '').strip()
        if q:
            query = query.filter(db.or_(
                OutOrder.order_no.icontains(q, autoescape=True),
                OutOrder.customer.icontains(q, autoescape=True),
                OutOrder.warehouse.icontains(q, autoescape=True),
                OutOrder.contract_no.icontains(q, autoescape=True),
                OutOrder.project_name.icontains(q, autoescape=True),
                OutOrder.items.any(db.or_(OutOrderItem.contract_no.icontains(q, autoescape=True),
                                          OutOrderItem.project_name.icontains(q, autoescape=True)))))
        if request.args.get('unlinked') == '1':
            query = query.filter(~ShipmentNote.query.filter(
                ShipmentNote.source_id == OutOrder.id, ShipmentNote.number == OutOrder.order_no).exists())
        page = query.order_by(OutOrder.date.desc(), OutOrder.id.desc()).paginate(
            page=max(1, request.args.get('page', 1, type=int)), per_page=20, error_out=False)
        return jsonify(status='success', data=_source_rows(page.items), total=page.total,
                       page=page.page, page_size=page.per_page, total_pages=page.pages)

    @app.route('/sales/shipments/new')
    @app.route('/sales/shipments/<int:id>')
    @login_required
    @require_role('sales', 'warehouse')
    def sales_shipment_form(id=None):
        if current_user.role not in ('admin', 'warehouse', 'sales'):
            abort(403)
        row = SalesShipment.query.get_or_404(id) if id is not None else None
        notes = []
        enterprise = None
        if 'kye_id' in request.args:
            enterprise = _enterprise_bill(request.args.get('kye_id', type=int))
            if row or not enterprise or 'source_id' in request.args:
                abort(400, '请重新选择企业运单')
            if kye_booking._bill_taken(enterprise.waybill, KYE_NAMES) or kye_booking._blocked_bill(enterprise.waybill):
                abort(409, '该运单已登记，请回到发货信息查看原记录')
        if row:
            notes = [dict(source_id=n.source_id, number=n.number, customer=n.customer,
                          contract_no=n.contract_no or '', project_name=n.project_name or '',
                          destination=n.destination, phone=n.phone or '', returned_on=str(n.returned_on or '')) for n in row.notes]
        elif 'source_id' in request.args:
            order = _sources().filter_by(id=request.args.get('source_id', type=int)).first()
            if not order:
                abort(400, '请选取已完成的销售出库单')
            notes = _source_rows([order])
        # Keep local carrier profiles separate across WMS accounts. Never send carrier cookies to WMS.
        profile = hmac.digest(app.secret_key.encode(), f'shipment:{current_user.id}'.encode(), 'sha256').hex()
        return render_template('sales_shipment_form.html', row=row, notes=notes, enterprise=enterprise,
                               today=date.today(), profile=profile,
                               booking_enabled=bool(booking_environment()),
                               show_price=price_dimension_enabled(), key=row.request_key if row else uuid4().hex)

    @app.route('/sales/shipments/kye/addresses', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_logistics_addresses():
        from pydantic import ValidationError
        from services.kye_booking import _party
        if current_user.role not in ('admin', 'warehouse', 'sales'):
            abort(403)
        scope, env, _ = kye_enterprise._settings()
        if not scope:
            return jsonify(status='error', msg='请先配置跨越账号'), 400
        try:
            data = AddressRequest.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请核对地址资料或查询条件'), 400
        owner = dict(operator_id=current_user.id, scope=scope, side=data.side)
        saved = KyeAddress.query.filter_by(**owner)
        if data.action in ('save', 'remove'):
            try:
                if data.action == 'save':
                    if not data.person or not data.address:
                        raise ValueError('请填写联系人和详细地址')
                    party = _party(data.person, data.address, data.phone)
                    db.session.add(KyeAddress(**owner, person=data.person, company=data.company,
                        phone=party.get('mobile') or party['phone'], address=data.address))
                else:
                    entry = saved.filter_by(id=data.id).first_or_404()
                    db.session.delete(entry)
                db.session.commit()
                return jsonify(status='success', data=dict(saved=data.action == 'save'))
            except ValueError as exc:
                return jsonify(status='error', msg=str(exc)), 400
            except IntegrityError:
                db.session.rollback()
                return jsonify(status='error', msg='此地址已保存，请在常用地址中选择'), 409
            except SQLAlchemyError:
                db.session.rollback()
                return jsonify(status='error', msg='暂时无法更新地址簿，请刷新核对'), 409
        if data.action == 'history':
            history = _history_addresses(data.side, env, scope)
            cols = history.c
            query = db.session.query(history).order_by(cols.last_used.desc(), cols.person, cols.phone, cols.address)
        else:
            cols = KyeAddress
            query = saved.order_by(cols.id.desc())
        if data.q:
            query = query.filter(db.or_(*(field.contains(data.q, autoescape=True)
                for field in (cols.person, cols.phone, cols.address, cols.company))))
        page = query.paginate(page=data.page, per_page=10, error_out=False)
        rows = [dict(id=r.id, person=r.person, phone=r.phone, address=r.address, company=r.company)
                for r in page.items]
        response = jsonify(status='success', data=dict(rows=rows, total=page.total, page=page.page,
                                                      page_size=page.per_page, total_pages=page.pages))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/kye/booking')
    @app.route('/sales/shipments/<int:id>/kye/booking')
    @login_required
    @require_role('warehouse', 'sales')
    def sales_logistics_booking(id=None):
        if current_user.role not in ('admin', 'warehouse', 'sales'):
            abort(403)
        row = db.get_or_404(SalesShipment, id) if id is not None else None
        if row and (row.carrier not in KYE_NAMES or row.waybill or row.signed or row.freight is not None
                    or any(b.active or b.state == '单号冲突' for b in row.bookings) or any(n.returned_on for n in row.notes)
                    or any(r.active for r in row.receipts) or not row.notes):
            abort(409, '请回发货信息核对当前运单及预约状态')
        env = booking_environment()
        problem = ''
        if row and (row.payment not in ('月结', '到付') or not row.notes[0].phone or
                    len({(n.customer, n.destination, n.phone) for n in row.notes}) != 1):
            problem = '请先编辑发货信息，核对月结或到付，并确保所有送货单的客户、地址及收件电话完整且相同。'
        repeat = None
        if 'repeat' in request.args:
            key = request.args['repeat']
            if row or not re.fullmatch('[0-9a-f]{32}', key):
                abort(400)
            orders = _local_orders()
            repeat = db.session.query(orders).filter(orders.c.order_no == key, orders.c.environment == env,
                orders.c.waybill.isnot(None), orders.c.state.in_(['已下单', '人工核实'])).first_or_404().details
        response = app.make_response(render_template('kye_booking.html', row=row, services=SERVICES, repeat=repeat,
            booking_env=env, account=kye_enterprise._settings()[0] or '', key=uuid4().hex, problem=problem))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/kye/track')
    @login_required
    @require_role('warehouse', 'sales')
    def sales_logistics_track():
        if current_user.role not in ('admin', 'warehouse', 'sales'):
            abort(403)
        orders = _local_orders()
        q = request.args.get('q', '').strip()
        query = db.session.query(orders)
        today = date.today()
        period = request.args.get('period', '30')
        end = today
        if period == 'custom':
            try:
                start = date.fromisoformat(request.args.get('start', ''))
                end = date.fromisoformat(request.args.get('end', ''))
            except ValueError:
                abort(400, '请选择完整的下单日期')
            if not start <= end <= today:
                abort(400, '请核对下单日期，结束日期不能晚于今天')
            query = query.filter(orders.c.created_at < datetime.combine(end + timedelta(days=1), datetime.min.time()))
        elif period in ('7', '30', '60', '180'):
            start = today - timedelta(days=int(period) - 1)
        elif period == 'year':
            start = today.replace(year=today.year - 1, day=28 if today.month == 2 and today.day == 29 else today.day)
        elif period == 'ytd':
            start = today.replace(month=1, day=1)
        elif period == 'all':
            start = None
        else:
            abort(400, '请核对下单时间范围')
        if start:
            query = query.filter(orders.c.created_at >= datetime.combine(start, datetime.min.time()))
        role = request.args.get('role', 'auto')
        pay = request.args.get('pay', '')
        scope = request.args.get('scope', 'all')
        receipt = request.args.get('receipt', '')
        states = ('发送中', '单号冲突', '已下单', '待确认', '结果待核', '人工核实', '下单失败')
        state = request.args.get('state', '')
        if state:
            if state not in states:
                abort(400)
            query = query.filter(orders.c.state == state)
        if receipt in ('pending', 'returned', 'archived', 'missing'):
            query = query.filter(orders.c.state.in_(kye_booking.EFFECTIVE), orders.c.waybill.isnot(None))
        if receipt == 'unbound':
            query = query.filter(orders.c.shipment_id.is_(None))
        elif receipt in ('archived', 'missing'):
            archived = db.exists().where(ShipmentReceipt.shipment_id == orders.c.shipment_id,
                                         ShipmentReceipt.active.is_(True))
            if receipt == 'missing':
                query = query.filter(orders.c.shipment_id.isnot(None), ~archived,
                    orders.c.state.in_(['已下单', '人工核实']), orders.c.details['receiptFlag'].as_integer().in_([10, 30]))
            else:
                query = query.filter(archived)
        elif receipt in ('pending', 'returned'):
            missing = db.exists().where(ShipmentNote.shipment_id == orders.c.shipment_id,
                                        ShipmentNote.returned_on.is_(None))
            query = query.filter(missing if receipt == 'pending' else db.and_(~missing,
                db.exists().where(ShipmentNote.shipment_id == orders.c.shipment_id)))
        elif receipt:
            abort(400)
        phones = {'order': 'orderMobile', 'contact': 'contactPhone', 'sender': 'mobile', 'recipient': 'mobile'}
        if role not in ('auto', *phones) or pay not in ('', '10', '20') or scope not in ('all', 'mine'):
            abort(400)
        if scope == 'mine':
            query = query.filter(orders.c.operator_id == current_user.id)
        if pay:
            query = query.filter(orders.c.details['payMode'].as_integer() == int(pay))
        if q:
            if role in phones or re.fullmatch('[0-9]{4}', q):
                party = 'preWaybillPickup' if role == 'recipient' else 'preWaybillDelivery'
                mobile = orders.c.details[party][phones.get(role, 'mobile')].as_string()
                query = query.filter(db.func.substr(mobile, -4) == q if len(q) == 4 else mobile == q)
            else:
                sender = orders.c.details['preWaybillDelivery']
                recipient = orders.c.details['preWaybillPickup']
                fields = [party[key].as_string() for party in (sender, recipient)
                          for key in ('person', 'address', 'mobile', 'phone')]
                source = db.exists().where(ShipmentNote.shipment_id == orders.c.shipment_id, db.or_(
                    ShipmentNote.number.icontains(q, autoescape=True), ShipmentNote.customer.icontains(q, autoescape=True)))
                fields.extend([sender['orderName'].as_string(), sender['contactName'].as_string(),
                               orders.c.details['goodsType'].as_string()])
                query = query.filter(db.or_(orders.c.order_no == q, orders.c.waybill == q.upper(), source,
                    orders.c.details['_response']['bill'].as_string() == q.upper(),
                    orders.c.customer.icontains(q, autoescape=True),
                    *(field.icontains(q, autoescape=True) for field in fields)))
        page = query.order_by(orders.c.created_at.desc(), orders.c.order_no.desc()).paginate(
            page=max(1, request.args.get('page', 1, type=int)), per_page=20, error_out=False)
        ids = [r.shipment_id for r in page.items if r.shipment_id]
        progress = {s.id: (sum(n.returned_on is not None for n in s.notes), len(s.notes),
                           sum(bool(r.active) for r in s.receipts))
                    for s in SalesShipment.query.options(selectinload(SalesShipment.notes),
                        selectinload(SalesShipment.receipts)).filter(SalesShipment.id.in_(ids))} if ids else {}
        names = {u.id: u.username for u in User.query.filter(User.id.in_({o.operator_id for o in page.items}))}
        customers = {n.shipment_id: n.customer for n in ShipmentNote.query.filter(ShipmentNote.shipment_id.in_(ids))}
        response = app.make_response(render_template('kye_track.html', operators=names,
            note_customers=customers, recoverable=kye_booking._recoverable, pagination=page, q=q, today=today, period=period,
            start=start or today, end=end, states=states, state=state, services=SERVICES,
            role_filter=role, pay=pay, scope=scope, receipt=receipt, progress=progress, booking_env=booking_environment(),
            show_price=price_dimension_enabled(), inline_bills=True))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/kye/verify/<string:kind>/<int:id>', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_logistics_verify(kind, id):
        from pydantic import ValidationError
        model = {'dispatch': KyeDispatch, 'booking': KyeBooking}.get(kind)
        if not model:
            abort(404)
        try:
            data = VerifyBooking.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请核对订单号、核实依据和处理结果'), 400
        effective = data.outcome == 'effective'
        if not data.confirm or bool(data.waybill) != effective:
            return jsonify(status='error', msg='请按跨越已明确的结果确认，生效时必须填运单号'), 400
        try:
            # 只更新本地凭证，不调用确认、调价或预约接口。
            claim = model.query.filter_by(id=id, state=data.state, order_no=data.order_no)
            if claim.update({model.state: model.state}, synchronize_session=False) != 1:
                raise ValueError('预约状态已改变，请刷新查件')
            order = db.session.get(model, id)
            if not kye_booking._same_scope(order) or not kye_booking._recoverable(order):
                raise ValueError('仍在发送或归属待核，暂不能处理')
            if kind == 'dispatch' and order.shipment_id:
                raise ValueError('已绑定，请在原发货记录核对')
            row = db.session.get(SalesShipment, order.shipment_id) if kind == 'booking' else None
            if kind == 'booking' and (not order.active or not row or row.waybill):
                raise ValueError('发货记录已改变，请刷新核对')
            if effective:
                if order.waybill and order.waybill != data.waybill:
                    raise ValueError('必须与原候选单号一致')
                if (kye_booking._blocked_bill(data.waybill) or
                        kye_booking._bill_taken(data.waybill, KYE_NAMES, order_no=order.order_no)):
                    raise ValueError('该号码已被其他运单占用，请核实')
            order.details = dict(order.details, _prior_state=order.state, _candidate=order.waybill, _verified_by=current_user.id,
                                 _verified_at=datetime.now().isoformat(), _evidence=data.evidence)
            order.state = '人工核实' if effective else '下单失败'
            order.waybill = data.waybill or None
            if row:
                row.version += 1
                row.waybill = order.waybill
                order.active = True if effective else None
            db.session.add(OperationLog(user_id=current_user.id, target_type=model.__tablename__,
                target_id=id, operation_type='跨越核实', operation_content=(
                    f'{order.order_no} {data.state} → {order.state}，依据 {data.evidence}')))
            db.session.commit()
            return jsonify(status='success', data=dict(state=order.state))
        except (ValueError, SQLAlchemyError) as exc:
            db.session.rollback()
            return jsonify(status='error', msg=str(exc) if isinstance(exc, ValueError) else '数据已变化，请刷新核对'), 409

    @app.route('/sales/shipments/kye/dispatch/<int:id>/bind', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_logistics_bind(id):
        from pydantic import ValidationError
        try:
            data = BindDispatch.model_validate(request.get_json(silent=True))
            # 先取得写锁，核对时和最终提交时均重新读取来源与当前登记情况。
            KyeDispatch.query.filter_by(id=id).update({KyeDispatch.state: KyeDispatch.state},
                                                       synchronize_session=False)
            parcel = db.get_or_404(KyeDispatch, id)
            if (parcel.shipment_id or parcel.order_no != data.order_no or not parcel.waybill
                    or parcel.state not in kye_booking.EFFECTIVE or not kye_booking._same_scope(parcel)):
                return jsonify(status='error', msg='请刷新核对运单状态，不可重复绑定'), 409
            item = parcel.details
            recipient = item['preWaybillPickup']
            ids = [s.source_id for s in data.sources]
            refs = {r['source_id']: r for r in _source_rows(_sources().filter(OutOrder.id.in_(ids)).all())}
            if len(refs) != len(ids) or any(s.source_id not in refs or refs[s.source_id]['number'] != s.number
                    or refs[s.source_id]['customer'] != data.customer or
                    (refs[s.source_id]['linked'] and not data.split) for s in data.sources):
                raise ValueError('送货单已变化，请重新选择并核对客户和分批发货')
            targets = [refs[i] for i in ids]
            snapshot = json.dumps([current_user.id, parcel.order_no, parcel.customer, parcel.waybill,
                                   recipient, targets, data.split], sort_keys=True).encode()
            token = hmac.new(current_app.secret_key.encode() if isinstance(current_app.secret_key, str)
                             else current_app.secret_key, snapshot, hashlib.sha256).hexdigest()
            if data.preview:
                db.session.rollback()
                return jsonify(status='success', data=dict(review=token, targets=targets))
            if not data.confirmed or not hmac.compare_digest(data.review.encode(), token.encode()):
                db.session.rollback()
                return jsonify(status='error', msg='请重新核对原寄件和送货单资料'), 409
            row = _create_booking_shipment(data, key=parcel.request_key,
                origin=item['preWaybillDelivery']['address'], destination=recipient['address'],
                phone=recipient.get('mobile') or recipient.get('phone'),
                payment='月结' if item['payMode'] == 10 else '到付',
                shipped_on=datetime.fromisoformat(item['goodsTime']).date())
            if (kye_booking._blocked_bill(parcel.waybill) or
                    kye_booking._bill_taken(parcel.waybill, KYE_NAMES, order_no=parcel.order_no)):
                db.session.rollback()
                return jsonify(status='error', msg='该运单已登记，请核对发货信息'), 409
            difference = '客户不同' if parcel.customer != data.customer else '同客户'
            db.session.add(OperationLog(user_id=current_user.id, target_type='kye_dispatch',
                target_id=id, operation_type='跨越绑定', operation_content=f'已复核寄收资料（{difference}），发货 #{row.id}'))
            parcel.shipment_id = row.id
            row.waybill = parcel.waybill
            db.session.add(KyeBooking(shipment_id=row.id, order_no=parcel.order_no, state=parcel.state,
                active=True, environment=parcel.environment, waybill=parcel.waybill, details=item,
                operator_id=parcel.operator_id, created_at=parcel.created_at))
            db.session.commit()
            return jsonify(status='success', data=dict(url=url_for('sales_shipment_list', q=data.order_no)))
        except (ValidationError, ValueError) as exc:
            db.session.rollback()
            return jsonify(status='error', msg='请核对送货单' if isinstance(exc, ValidationError) else str(exc)), 400
        except SQLAlchemyError:
            db.session.rollback()
            return jsonify(status='error', msg='记录已变化，请刷新物流查件核对绑定结果'), 409

    @app.route('/sales/shipments/kye/order', methods=['POST'])
    @app.route('/sales/shipments/<int:id>/kye/order', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_shipment_order(id=None):
        from pydantic import ValidationError
        from services.kye_api import KyeError
        try:
            data = (BookingInput if id is not None else DirectBooking).model_validate(request.get_json(silent=True))
        except ValidationError as exc:
            if any(e['loc'][:1] in (('insured',), ('insurance_value',)) for e in exc.errors()):
                return jsonify(status='error', msg='请核对物品保价，申报金额须大于零且最多两位小数'), 400
            return jsonify(status='error', msg='请检查件数、重量、体积、货好时间和回单要求'), 400
        if data.environment != booking_environment():
            return jsonify(status='error', msg='当前环境未启用跨越下单，请刷新后核对'), 403
        if id is None:
            if data.version != 1 or not data.confirm:
                return jsonify(status='error', msg='请先核对并确认寄件信息'), 400
            try:
                if data.sources:
                    row = _create_booking_shipment(data, key=data.key, origin=data.origin,
                        destination=data.destination, phone=data.phone, payment=data.payment,
                        shipped_on=datetime.fromisoformat(data.pickup).date())
                    if KyeDispatch.query.filter_by(request_key=data.key).first():
                        raise ValueError('已提交，请到物流查件核对')
                    book_shipment(row, data, current_user.id, KYE_NAMES)
                    order = row.bookings[0]
                else:
                    order = book_dispatch(data, current_user.id, KYE_NAMES)
                return jsonify(status='success', data=dict(state=order.state, waybill=order.waybill,
                    url=url_for('sales_logistics_track', q=order.order_no)))
            except (ValueError, KyeError) as exc:
                db.session.rollback()
                return jsonify(status='error', msg=str(exc)), 400
            except SQLAlchemyError:
                db.session.rollback()
                return jsonify(status='error', msg='记录已变化或发送结果待核，请先查件，勿重复下单'), 409
        row = db.session.get(SalesShipment, id)
        if not row or data.version != row.version or any(b.active or b.state == '单号冲突' for b in row.bookings):
            return jsonify(status='error', msg='记录已更新或已经发起下单，请刷新核对，勿重复预约'), 409
        if (row.carrier not in KYE_NAMES or row.waybill or row.signed or row.freight is not None
                or any(n.returned_on for n in row.notes) or any(r.active for r in row.receipts)):
            return jsonify(status='error', msg='请使用尚未填写单号、费用及签收回单的跨越发货记录'), 409
        try:
            state = book_shipment(row, data, current_user.id, KYE_NAMES)
        except (ValueError, KyeError) as exc:
            db.session.rollback()
            return jsonify(status='error', msg=str(exc)), 400
        except SQLAlchemyError:
            db.session.rollback()
            return jsonify(status='error', msg='记录发生变化或结果未能保存，请先核对跨越订单，勿重复预约'), 409
        return jsonify(status='success', data=dict(state=state, waybill=row.waybill,
                       url=url_for('sales_logistics_track', q=max(row.bookings, key=lambda b: b.id).order_no)))

    @app.route('/sales/shipments/kye/bills', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_shipment_bills():
        from pydantic import ValidationError
        from services import kye_api
        if not price_dimension_enabled():
            return jsonify(status='error', msg='价格维度已关闭，不能查询账单'), 403
        if runtime_status.external_operations_paused():
            return jsonify(status='error', msg='当前已暂停外部接口'), 503
        try:
            query = BillQuery.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请核对报单日期，寄件手机可填完整手机号或后四位'), 400
        if not query.start <= query.end <= date.today() or (query.end - query.start).days >= 7:
            return jsonify(status='error', msg='单次请求限七天，截止日期不能晚于今天'), 400
        try:
            data = kye_api.query_kye_bills(query.start, query.end, query.mobile)
        except kye_api.KyePermissionError as exc:
            code = exc.business_code
            return jsonify(status='error', msg=f'open.api.standard.reconciliation V1.1 账单查询未成功（{code}），请核对账单权限及范围'), 502
        except kye_api.KyeError as exc:
            return jsonify(status='error', msg=str(exc)), 502
        response = jsonify(status='success', data=data)
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/kye/history', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_shipment_history():
        from pydantic import ValidationError
        from services import kye_api, runtime_status
        if runtime_status.external_operations_paused():
            return jsonify(status='error', msg='当前已暂停外部接口'), 503
        try:
            query = HistoryQuery.model_validate(request.get_json(silent=True))
            result = kye_api.query_kye_history(query.start, query.end, query.page)
        except ValidationError:
            return jsonify(status='error', msg='请核对寄件日期及页码'), 400
        except kye_api.KyeDateError as exc:
            return jsonify(status='error', msg=str(exc)), 400
        except kye_api.KyeError as exc:
            return jsonify(status='error', msg=str(exc)), 502
        response = jsonify(status='success', data=result)
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/kye', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_shipment_kye():
        from pydantic import ValidationError
        from services import kye_api, runtime_status

        try:
            query = kye_api.KyeQuery.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请输入一张跨越运单的完整单号'), 400
        if query.action == 'records':
            response = jsonify(status='success', data=_track_records(query.waybill.upper()))
            response.headers['Cache-Control'] = 'private, no-store'
            return response
        if runtime_status.external_operations_paused():
            return jsonify(status='error', msg='当前已暂停外部接口，请手工登记'), 503
        bill = query.waybill.upper()
        if kye_booking._blocked_bill(bill):
            return jsonify(status='error', msg='该单归属或单号待核，不能使用当前跨越账号查询'), 409
        try:
            if query.action == 'bill':
                if not price_dimension_enabled():
                    return jsonify(status='error', msg='价格维度已关闭，不能查询账单'), 403
                result = kye_api.query_kye_bill(bill)
            elif query.action == 'paper':
                result = kye_api.query_kye_paper(bill)
            elif query.action == 'receipt':
                result = kye_api.query_kye_receipts(bill)
            else:
                saved = db.session.get(SalesShipment, query.shipment_id) if query.shipment_id else None
                confirmed = saved and saved.signed and saved.waybill == bill and saved.carrier in KYE_NAMES
                try:
                    result = kye_api.query_kye_shipment(bill, show_price=price_dimension_enabled(),
                                                        **({'confirmed': True} if confirmed else {}))
                except kye_api.KyeTimeout:
                    result = kye_api.query_kye_tracking(bill)
        except kye_api.KyeError as exc:
            app.logger.warning('跨越速运查询失败，操作类型=%s', query.action)
            return jsonify(status='error', msg=str(exc)), 502
        response = jsonify(status='success', data=result)
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/save', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_shipment_save():
        from pydantic import ValidationError
        try:
            data = ShipmentInput.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请核对发货日期、承运方、起终点、客户、运费和回单信息'), 400
        if 'freight' in data.model_fields_set and not price_dimension_enabled():
            return jsonify(status='error', msg='价格显示已关闭，请刷新页面'), 403
        try:
            if data.kye_id:
                snapshot = _enterprise_bill(data.kye_id)
                if (data.id or not snapshot or _carrier_name(data.carrier) != KYE_NAMES[0]
                        or data.waybill.upper() != snapshot.waybill):
                    return jsonify(status='error', msg='企业运单已变化，请重新选择'), 409
            if data.id:
                row = db.session.get(SalesShipment, data.id)
                if not row or row.version != data.version or row.request_key != data.key:
                    return jsonify(status='error', msg='该记录已变更，请刷新后核对'), 409
            else:
                row = SalesShipment(request_key=data.key)
                db.session.add(row)
            carrier = _carrier_name(data.carrier)
            bill = data.waybill.upper() or None
            same_carrier = _carrier_name(row.carrier) == carrier
            changed = data.id and (not same_carrier or (row.waybill or '').upper() != (bill or ''))
            booking = next((b for b in row.bookings if b.active), None) if data.id else None
            if data.id and any(b.state == '单号冲突' for b in row.bookings):
                return jsonify(status='error', msg='原单存在冲突，请先核实两方单号'), 409
            if booking:
                if not kye_booking._same_scope(booking) or booking.state in ('发送中', '单号冲突'):
                    return jsonify(status='error', msg='预约在途、冲突或归属待核，请先到查件核实'), 409
                reconcile = (changed and not row.waybill and same_carrier and data.correct_waybill
                             and data.confirm_change and booking.state in ('待确认', '结果待核')
                             and re.fullmatch(r'(?:KY)?[0-9]{6,30}', bill or '')
                             and booking.waybill == bill)
                if booking.state in kye_booking.PENDING and not reconcile:
                    return jsonify(status='error', msg='请先到查件核实预约结果，不能提前办理签回或费用'), 409
                current = [(n.source_id, n.number, n.customer, n.destination, n.phone or '') for n in row.notes]
                proposed = [(n.source_id, n.number, n.customer, n.destination, n.phone or '') for n in data.notes]
                if ((changed and not reconcile) or data.origin != row.origin
                        or data.payment != row.payment or current != proposed):
                    db.session.rollback()
                    return jsonify(status='error', msg='已发起跨越预约，不可直接修改运单、付款、寄收信息或送货单'), 409
            if data.id:
                row.version += 1  # 校验关联信息后再递增，避免懒加载提前刷新整单版本
            if changed:
                if data.correct_waybill and (not same_carrier or not bill):
                    raise ValueError('仅同一承运方补录或更正单号时可保留原单信息')
                if not data.correct_waybill:
                    if not price_dimension_enabled():
                        raise ValueError('价格关闭时不能替换原运单，请另建发货记录或联系管理员核对')
                    # 旧客户端也可能提交原单的完整表头。新票保存后再独立核对签收与费用。
                    data.signed = False
                    data.signed_at = None
                    data.freight = None
                linked = [f for f in row.receipts if f.active]
                if linked and not data.confirm_change:
                    db.session.rollback()
                    return jsonify(status='error', msg='更换运单前请确认保留原附件为历史记录'), 409
                for attachment in linked:
                    attachment.active = None
            row.operator_id = current_user.id
            row.shipped_on = data.shipped_on
            if not data.id or changed:
                row.carrier = carrier
                row.waybill = bill
            row.origin = data.origin
            if 'freight' in data.model_fields_set:
                row.freight = data.freight
            row.payment = data.payment
            if not data.signed or 'signed_at' in data.model_fields_set:
                row.signed_at = data.signed_at
            row.signed = data.signed
            stamp = row.signed_at
            if stamp and (stamp.tzinfo or stamp > datetime.now()
                          or stamp.date() < row.shipped_on or not row.signed):
                raise ValueError('请核对物流签收状态和时间，签收不能早于发货或晚于当前时间')
            row.remark = data.remark
            db.session.flush()  # 先取得 SQLite 写锁，再核实来源，错误时整体回滚
            if any(n.returned_on and not data.shipped_on <= n.returned_on <= date.today() for n in data.notes):
                raise ValueError('签回日期不能早于发货日期或晚于今天')
            # 新写入使用统一名称，旧票不自动改名。拿到写锁后再检查历史别名。
            if bill and carrier in KYE_NAMES and (not data.id or changed):
                if (kye_booking._blocked_bill(bill) or kye_booking._bill_taken(
                        bill, KYE_NAMES, shipment_id=row.id, order_no=booking.order_no if booking else None)):
                    db.session.rollback()
                    return jsonify(status='error', msg='该跨越运单已登记，请在物流查件或发货信息核对原记录'), 409
            if changed and booking:
                booking.details = dict(booking.details, _prior_state=booking.state)
                booking.waybill = bill
                booking.state = '人工核实'
                booking.details = dict(booking.details, _verified_by=current_user.id, _evidence='发货补录',
                                       _verified_at=datetime.now().isoformat())
            row.notes = _checked_notes(data.notes, row.notes)
            action = '修改' if data.id else '新增'
            db.session.add(OperationLog(user_id=current_user.id, target_type='sales_shipment',
                target_id=row.id, operation_type=action, ip_address=request.remote_addr,
                operation_content=f'{action}发货信息 #{row.id}，{len(row.notes)} 张送货单，'
                                  f'已签回 {sum(bool(n.returned_on) for n in row.notes)} 张'
                                  + (('，更正单号' if data.correct_waybill else '，更换运单') if changed else '')
                                  + (f'，换单保留 {len(linked)} 份原附件' if changed else '')))
            saved_id = row.id
            db.session.commit()
        except ValueError as error:
            db.session.rollback()
            return jsonify(status='error', msg=str(error)), 400
        except (IntegrityError, StaleDataError):
            db.session.rollback()
            return jsonify(status='error', msg='重复提交、运单已登记或记录已更新，请回到发货信息核对原记录'), 409
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception('发货登记失败')
            return jsonify(status='error', msg='发货信息未保存，请稍后重试'), 503
        return jsonify(status='success', data=dict(id=saved_id, url=url_for('sales_shipment_list')))
