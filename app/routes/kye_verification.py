"""跨越预约核实入口，查询和人工确认分开办理。"""
from datetime import datetime
from typing import Literal

from flask import abort, jsonify, request
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from db import db
from models import KyeBooking, KyeDispatch, OperationLog, SalesShipment
from services import kye_api, kye_booking, kye_proof
from utils import require_role


class BookingCheck(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    order_no: str = Field(pattern=r'^[0-9a-f]{32}$')
    state: Literal['发送中', '结果待核', '待确认']


class VerifyBooking(BookingCheck):
    waybill: str = Field('', pattern=r'^(?:(?:KY)?[0-9]{6,30})?$')
    outcome: Literal['effective', 'rejected']
    evidence: Literal['carrier', 'service', 'online']
    confirm: bool = Field(strict=True)


def register_kye_verification_routes(app, carriers):
    @app.route('/sales/shipments/kye/proof/<string:kind>/<int:id>', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_logistics_proof(kind, id):
        from pydantic import ValidationError
        model = {'dispatch': KyeDispatch, 'booking': KyeBooking}.get(kind)
        if not model:
            abort(404)
        try:
            data = BookingCheck.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请核对原预约'), 400
        try:
            result = kye_proof.booking_proof(model, id, data, carriers)
            kye_proof.check_current(model, id, data, carriers, *result)
        except (PermissionError, ValueError, kye_api.KyeError, SQLAlchemyError) as exc:
            return _proof_error(exc)
        response = jsonify(status='success', data=result[0])
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    def _proof_error(exc):
        db.session.rollback()
        app.logger.warning('跨越预约查证未完成，原因=%s', type(exc).__name__)
        if isinstance(exc, SQLAlchemyError):
            return jsonify(status='error', msg='记录已变化，请刷新核对'), 409
        status = 403 if isinstance(exc, PermissionError) else 502 if isinstance(exc, kye_api.KyeError) else 409
        return jsonify(status='error', msg=str(exc)), status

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
        proof = None
        if data.evidence == 'online':
            if not effective:
                return jsonify(status='error', msg='不能根据查询结果认定下单失败'), 400
            try:
                proof = kye_proof.booking_proof(model, id, data, carriers)
                if proof[0]['waybill'] != data.waybill:
                    raise ValueError('运输凭证与所确认的运单不符，请重新核实')
            except (PermissionError, ValueError, kye_api.KyeError, SQLAlchemyError) as exc:
                return _proof_error(exc)
        try:
            # 只更新本地凭证，不调用确认、调价或预约接口。
            claim = model.query.filter_by(id=id, state=data.state, order_no=data.order_no)
            if claim.update({model.state: model.state}, synchronize_session=False) != 1:
                raise ValueError('预约状态已改变，请刷新查件')
            if proof:
                kye_proof.check_current(model, id, data, carriers, *proof)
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
                        kye_booking._bill_taken(data.waybill, carriers, order_no=order.order_no)):
                    raise ValueError('该号码已被其他运单占用，请核实')
            order.details = dict(order.details, _prior_state=order.state, _candidate=order.waybill, _verified_by=current_user.id,
                                 _verified_at=datetime.now().isoformat(), _evidence=data.evidence)
            if proof:
                order.details['_proof'] = proof[0]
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
