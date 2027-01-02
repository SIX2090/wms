#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 移动端出库（生产领料 / 其他出库）微信扫码确认路由域。
# 独立模块，通过 register_outbound_qr_confirm_routes(app) 注册，保持 app/app.py 零行号偏移。
from __future__ import annotations

from services.native_api_bindings import NativeApiBindings

from datetime import datetime
import hmac
import math

from flask import current_app, jsonify, make_response, render_template, request
from flask_login import current_user, login_required
from sqlalchemy.exc import OperationalError

from db import db
from utils import require_role


def _resolve_preset_employee(payload: dict):
    from models.master_data import Employee

    raw_emp_id = payload.get('employee_id')
    emp = None
    if raw_emp_id not in (None, ''):
        try:
            emp_id = int(raw_emp_id)
        except (TypeError, ValueError):
            return None, None, '无效的领用人 ID'
        emp = db.session.get(Employee, emp_id)
        if emp is None:
            return None, None, '所选领用人不存在'
        return emp, emp.name, None

    picker_text = (payload.get('picker') or '').strip()
    if not picker_text:
        return None, None, None
    matches = Employee.query.filter(
        db.or_(Employee.name == picker_text, Employee.code == picker_text)
    ).order_by(Employee.id.asc()).all()
    if len(matches) == 1:
        return matches[0], matches[0].name, None
    return None, picker_text[:50], None


def _resolve_department_and_customer(payload: dict, business_type: str, preset_emp):
    from models.master_data import Department

    department = None
    raw_dept_id = payload.get('department_id')
    if raw_dept_id not in (None, ''):
        try:
            dept_id = int(raw_dept_id)
        except (TypeError, ValueError):
            dept_id = None
        if dept_id:
            department = db.session.get(Department, dept_id)
    if department is None:
        dept_text = (payload.get('department') or '').strip()
        if dept_text:
            department = Department.query.filter(
                db.or_(Department.code == dept_text, Department.name == dept_text)
            ).first()
    if department is None and preset_emp is not None and preset_emp.department_id:
        department = db.session.get(Department, preset_emp.department_id)
    receiver_text = (payload.get('receiver') or '').strip() or None
    if business_type == '其他出库':
        customer_text = receiver_text or (department.name if department else None)
    else:
        customer_text = (department.name if department else receiver_text) or None
    return department, customer_text


def _build_confirm_page_headers(response):
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response


# no-test:reason=路由注册辅助函数，能力由 outbound_qr_confirm_* 路由测试完整覆盖
def register_outbound_qr_confirm_routes(app, *, bindings: NativeApiBindings):
    api_role_required = bindings.api_role_required
    csrf = bindings.csrf
    mobile_api_idempotent = bindings.mobile_api_idempotent

    @app.route('/api/mobile/outbound_qr_config', methods=['GET'])
    @api_role_required('warehouse', 'admin')
    def native_api_outbound_qr_config(user):
        from services.mobile_payloads import api_json_success
        from services.outbound_qr_confirm import (
            MOBILE_OTHER_OUT_PURPOSES,
            OTHER_OUT_DIRECT_REASONS,
            REQUISITION_DIRECT_REASONS,
            get_outbound_qr_config,
        )

        cfg = get_outbound_qr_config()
        cfg['other_out_purposes'] = list(MOBILE_OTHER_OUT_PURPOSES)
        cfg['requisition_direct_reasons'] = list(REQUISITION_DIRECT_REASONS)
        cfg['other_out_direct_reasons'] = list(OTHER_OUT_DIRECT_REASONS)
        return api_json_success(cfg, '获取成功')

    @app.route('/api/outbound/qr_draft', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    @mobile_api_idempotent('outbound_qr_draft')
    def native_api_outbound_qr_draft(user):
        from pydantic import BaseModel, ConfigDict, Field, ValidationError

        class OutboundQrDraftLineInput(BaseModel):
            model_config = ConfigDict(extra='allow')
            material_code: str = Field(min_length=1, max_length=100)
            quantity: float = Field(gt=0)
            price: float | None = None
            location_code: str | None = None
            location: str | None = None
            remark: str | None = None

        class OutboundQrDraftInput(BaseModel):
            model_config = ConfigDict(extra='allow')
            lines: list[OutboundQrDraftLineInput] = Field(min_length=1)
            business_type: str | None = '领料单'
            purpose: str | None = None
            warehouse: str | None = None
            warehouse_code: str | None = None
            warehouse_id: int | None = None
            department_id: int | None = None
            department: str | None = None
            receiver: str | None = None
            picker: str | None = None
            employee_id: int | None = None
            contract_no: str | None = None
            remark: str | None = None
            evidence: list[str] | None = None

        payload = request.get_json(silent=True) or {}
        try:
            req = OutboundQrDraftInput.model_validate(payload)
        except ValidationError as exc:
            from core.responses import api_json_error
            return api_json_error(f'参数校验失败：{exc.errors()[0].get("msg", "参数无效")}', 400)

        from datetime import date
        from document_evidence import _decode_evidence, _save_evidence
        from models import Contract, OutOrder, OutOrderItem
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success, parse_api_lines
        from services.order_numbering import generate_order_no
        from core.settings import location_management_enabled, location_required_on_save
        from services.stock_primitives import resolve_request_warehouse
        from utils import round_to_2_decimals
        from routes.native_api import (
            _native_document_location,
            _native_outbound_stock_error,
        )
        from services.native_request_idempotency import activate_native_business_transaction
        from services.web_document_idempotency import stage_document_response
        from services.outbound_qr_confirm import (
            MOBILE_OUTBOUND_PREFIX_MAP,
            create_qr_token_for_order,
            get_outbound_qr_config,
            normalize_mobile_outbound_type,
            render_qr_png_base64,
            resolve_public_confirm_base_url,
        )
        from utils import round_money_product

        business_type, bt_err = normalize_mobile_outbound_type(req.business_type)
        if bt_err:
            return api_json_error(bt_err, 400)

        parsed, error = parse_api_lines(payload)
        if error:
            return api_json_error(error, 400)

        from services.entry_precision import review_mobile_decimals
        review_rows = [(line.get('quantity'), line.get('price')) for _, _, line in parsed]
        review = review_mobile_decimals('扫码确认出库', review_rows, {'quantity': 0, 'price': 1}, action='提交')
        if review is not None:
            return review

        warehouse, warehouse_error = resolve_request_warehouse(payload)
        if warehouse_error:
            return api_json_error(warehouse_error, 400)

        evidence, evidence_error = _decode_evidence(payload)
        if evidence_error:
            return api_json_error(evidence_error, 400)

        document_location, location_error = _native_document_location(parsed)
        if location_error:
            return api_json_error(location_error, 400)

        if location_management_enabled() and location_required_on_save():
            for _material, _quantity, line in parsed:
                loc = (line.get('location_code') or line.get('location') or '').strip()
                if not loc:
                    return api_json_error('启用库位管理后，出库必须填写库位', 400)

        stock_error = _native_outbound_stock_error(parsed, warehouse)
        if stock_error:
            return api_json_error(stock_error, 400)

        preset_emp, preset_picker_name, emp_err = _resolve_preset_employee(payload)
        if emp_err:
            return api_json_error(emp_err, 400)

        department, customer_text = _resolve_department_and_customer(payload, business_type, preset_emp)

        contract_no_input = (req.contract_no or '').strip()
        contract = None
        if contract_no_input:
            contract = Contract.query.filter(
                db.func.lower(Contract.contract_no) == contract_no_input.lower()
            ).first()
        order_contract_id = contract.id if contract else None
        order_contract_no = (contract.contract_no if contract else contract_no_input) or None
        order_project_name = (contract.project_name if contract else None) or None

        purpose_input = (req.purpose or '').strip()[:200]
        if not purpose_input:
            purpose_input = '其他出库' if business_type == '其他出库' else 'Android扫码领料'
        remark_input = (req.remark or '').strip()[:200]

        cfg = get_outbound_qr_config()
        ttl_seconds = cfg['outbound_qr_ttl_seconds']
        prefix = MOBILE_OUTBOUND_PREFIX_MAP[business_type]
        try:
            base_url = resolve_public_confirm_base_url(request.url_root)
        except ValueError as host_err:
            return api_json_error(str(host_err), 400)

        try:
            activate_native_business_transaction()
            order = OutOrder(
                order_no=generate_order_no(prefix),
                date=date.today(),
                customer=customer_text,
                business_type=business_type,
                warehouse=warehouse.name,
                department_id=department.id if department else None,
                picker=preset_picker_name,
                purpose=purpose_input,
                location=document_location,
                remark=remark_input,
                status='pending',
                operator_id=user.id,
                contract_id=order_contract_id,
                contract_no=order_contract_no,
                project_name=order_project_name,
                total_amount=0,
            )
            db.session.add(order)
            db.session.flush()

            total_amount = 0.0
            for material, quantity, line in parsed:
                raw_price = line.get('price')
                if raw_price in (None, ''):
                    price = round_to_2_decimals(max(0.0, float(material.price or 0)))
                else:
                    try:
                        parsed_price = float(raw_price)
                    except (TypeError, ValueError):
                        db.session.rollback()
                        return api_json_error('单价必须是大于等于0的有效数字', 400)
                    if not math.isfinite(parsed_price) or parsed_price < 0:
                        db.session.rollback()
                        return api_json_error('单价不能小于0', 400)
                    price = round_to_2_decimals(parsed_price)
                amount = round_money_product(quantity, price)
                total_amount += amount
                db.session.add(OutOrderItem(
                    out_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=amount,
                    remark=(line.get('remark') or '').strip()[:200] or None,
                    contract_id=order_contract_id,
                    contract_no=order_contract_no,
                    project_name=order_project_name,
                ))
            order.total_amount = round_to_2_decimals(total_amount)
            _save_evidence(evidence, 'out_order', order.id, user.id)

            token_record, plaintext_token = create_qr_token_for_order(
                order,
                user_id=user.id,
                ttl_seconds=ttl_seconds,
                preset_employee_id=preset_emp.id if preset_emp else None,
                preset_picker_name=preset_picker_name,
            )
            db.session.flush()

            confirm_url = f'{base_url}/m/pick-confirm/{plaintext_token}'
            qr_png_base64 = render_qr_png_base64(confirm_url, size=280)

            response = api_json_success({
                'order_id': order.id,
                'order_no': order.order_no,
                'business_type': order.business_type,
                'purpose': order.purpose or '',
                'confirm_url': confirm_url,
                'qr_png_base64': qr_png_base64,
                'expires_at': token_record.expires_at.strftime('%Y-%m-%d %H:%M:%S'),
                'ttl_seconds': ttl_seconds,
                'preset_picker_name': preset_picker_name or '',
                'preset_employee_id': preset_emp.id if preset_emp else None,
            }, '扫码确认草稿已生成')
            stage_document_response(response.get_json())
            db.session.commit()
            return response
        except Exception:
            db.session.rollback()
            app.logger.exception('Android outbound qr_draft failed')
            return api_json_error('生成扫码确认失败', 500)

    @app.route('/api/outbound/qr_status/<int:order_id>', methods=['GET'])
    @api_role_required('warehouse')
    def native_api_outbound_qr_status(user, order_id):
        from models import OutOrder
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from models.documents import OutboundConfirmToken

        order = db.session.get(OutOrder, order_id)
        if order is None:
            return api_json_error('出库单不存在', 404)
        token_record = (
            OutboundConfirmToken.query
            .filter_by(out_order_id=order.id, confirm_mode='wechat_qr')
            .order_by(OutboundConfirmToken.id.desc())
            .first()
        )
        if token_record is None:
            return api_json_error('该出库单未生成扫码确认码', 404)

        now = datetime.now()
        status = token_record.status
        remaining = 0
        if status == 'pending':
            if token_record.expires_at and token_record.expires_at <= now:
                status = 'expired'
            elif token_record.expires_at:
                remaining = max(0, int((token_record.expires_at - now).total_seconds()))

        return api_json_success({
            'order_id': order.id,
            'order_no': order.order_no,
            'business_type': order.business_type or '领料单',
            'order_status': order.status,
            'status': status,
            'confirmed_by': token_record.confirmed_by or '',
            'confirmed_at': token_record.confirmed_at.strftime('%Y-%m-%d %H:%M:%S') if token_record.confirmed_at else '',
            'expires_at': token_record.expires_at.strftime('%Y-%m-%d %H:%M:%S') if token_record.expires_at else '',
            'remaining_seconds': remaining,
        }, '查询成功')

    @app.route('/api/outbound/qr_refresh/<int:order_id>', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    def native_api_outbound_qr_refresh(user, order_id):
        from pydantic import BaseModel, ConfigDict

        class OutboundQrRefreshInput(BaseModel):
            model_config = ConfigDict(extra='ignore')

        OutboundQrRefreshInput.model_validate(request.get_json(silent=True) or {})
        from models import OutOrder
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from models.documents import OutboundConfirmToken
        from services.web_document_idempotency import begin_native_document_write
        from services.outbound_qr_confirm import (
            create_qr_token_for_order,
            get_outbound_qr_config,
            render_qr_png_base64,
            resolve_public_confirm_base_url,
        )

        try:
            base_url = resolve_public_confirm_base_url(request.url_root)
        except ValueError as host_err:
            return api_json_error(str(host_err), 400)

        if db.engine.dialect.name == 'sqlite':
            begin_native_document_write()
        try:
            order = db.session.get(OutOrder, order_id)
            if order is None:
                db.session.rollback()
                return api_json_error('出库单不存在', 404)
            if order.status != 'pending':
                db.session.rollback()
                return api_json_error('该出库单已完成，无需刷新二维码', 409)

            latest = (
                OutboundConfirmToken.query
                .filter_by(out_order_id=order.id, confirm_mode='wechat_qr')
                .order_by(OutboundConfirmToken.id.desc())
                .first()
            )
            preset_emp_id = latest.preset_employee_id if latest else None
            preset_name = (latest.preset_picker_name if latest else order.picker) or None

            OutboundConfirmToken.query.filter_by(
                out_order_id=order.id,
                confirm_mode='wechat_qr',
                status='pending',
            ).update({'status': 'cancelled'}, synchronize_session=False)

            cfg = get_outbound_qr_config()
            ttl_seconds = cfg['outbound_qr_ttl_seconds']
            new_record, plaintext_token = create_qr_token_for_order(
                order,
                user_id=user.id,
                ttl_seconds=ttl_seconds,
                preset_employee_id=preset_emp_id,
                preset_picker_name=preset_name,
            )
            db.session.flush()
            confirm_url = f'{base_url}/m/pick-confirm/{plaintext_token}'
            qr_png_base64 = render_qr_png_base64(confirm_url, size=280)
            db.session.commit()
            return api_json_success({
                'order_id': order.id,
                'order_no': order.order_no,
                'business_type': order.business_type or '领料单',
                'purpose': order.purpose or '',
                'confirm_url': confirm_url,
                'qr_png_base64': qr_png_base64,
                'expires_at': new_record.expires_at.strftime('%Y-%m-%d %H:%M:%S'),
                'ttl_seconds': ttl_seconds,
                'preset_picker_name': preset_name or '',
            }, '二维码已刷新')
        except OperationalError:
            db.session.rollback()
            return api_json_error('当前有其他操作正在处理，请稍后重试', 409)
        except Exception:
            db.session.rollback()
            app.logger.exception('Android outbound qr_refresh failed')
            return api_json_error('刷新二维码失败', 500)

    @app.route('/api/outbound/qr_cancel/<int:order_id>', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    def native_api_outbound_qr_cancel(user, order_id):
        from pydantic import BaseModel, ConfigDict

        class OutboundQrCancelInput(BaseModel):
            model_config = ConfigDict(extra='ignore')

        OutboundQrCancelInput.model_validate(request.get_json(silent=True) or {})
        from models import OutOrder, OutOrderItem
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from document_evidence import DocumentEvidence
        from models.documents import OutboundConfirmToken
        from services.web_document_idempotency import begin_native_document_write

        if db.engine.dialect.name == 'sqlite':
            begin_native_document_write()
        try:
            order = db.session.get(OutOrder, order_id)
            if order is None:
                db.session.rollback()
                return api_json_error('出库单不存在', 404)
            if order.status != 'pending':
                db.session.rollback()
                return api_json_error('领料人刚刚已确认出库，无法取消；如需回退请到电脑端反提交', 409)

            confirmed_exists = OutboundConfirmToken.query.filter_by(
                out_order_id=order.id,
                status='confirmed',
            ).first()
            if confirmed_exists is not None:
                db.session.rollback()
                return api_json_error('该单已确认出库，无法取消', 409)

            order_no = order.order_no
            OutboundConfirmToken.query.filter_by(out_order_id=order.id).delete(synchronize_session=False)
            DocumentEvidence.query.filter_by(
                out_order_id=order.id
            ).delete(synchronize_session=False)
            OutOrderItem.query.filter_by(out_order_id=order.id).delete(synchronize_session=False)
            db.session.delete(order)
            db.session.commit()
            return api_json_success({'order_id': order_id, 'order_no': order_no, 'status': 'cancelled'}, '已取消扫码确认并删除未确认草稿')
        except OperationalError:
            db.session.rollback()
            return api_json_error('当前有其他操作正在处理，请稍后重试', 409)
        except Exception:
            db.session.rollback()
            app.logger.exception('Android outbound qr_cancel failed')
            return api_json_error('取消失败', 500)

    @app.route('/m/pick-confirm/<token>', methods=['GET', 'POST'])
    @csrf.exempt
    def mobile_pick_confirm_page(token):
        from pydantic import BaseModel, ConfigDict, ValidationError

        class PickConfirmFormInput(BaseModel):
            model_config = ConfigDict(extra='ignore')
            confirm_csrf: str = ''
            csrf_token: str = ''
            accept_mismatch: str | None = None

        from models import Material, OutOrder, OutOrderItem, User
        from core.audit import get_request_ip
        from core.settings import location_management_enabled
        from services.warehouse_validation import validate_inventory_warehouse
        from models.documents import OutboundConfirmToken
        from rate_limit import is_rate_limited, record_failure
        from services.print_dispatch import enqueue_auto_print_job
        from services.document_stock_audit import stage_stock_document_snapshot
        from services.web_document_idempotency import begin_native_document_write
        from services.outbound_qr_confirm import (
            PICKER_DEVICE_COOKIE_MAX_AGE,
            PICKER_DEVICE_COOKIE_NAME,
            _safe_confirm_csrf_token,
            _sha256_hex,
            bind_picker_device_for_employee,
            evaluate_wechat_confirm_identity,
            resolve_picker_device_binding,
        )
        from services.warehouse_stock_service import apply_stock_delta
        from sqlalchemy.orm import joinedload

        req_ip = get_request_ip()
        raw_token = (token or '').strip()
        if not raw_token or len(raw_token) > 128:
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='invalid',
                error_msg='二维码链接无效，请让仓管重新生成二维码。',
            ), 404)
            return _build_confirm_page_headers(resp)

        token_hash = _sha256_hex(raw_token)
        ip_rate_key = f'pick_confirm_ip:{req_ip}'
        tok_rate_key = f'pick_confirm_tok:{token_hash[:16]}'
        if is_rate_limited(ip_rate_key, 40, 60) or is_rate_limited(tok_rate_key, 20, 60):
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='error',
                error_msg='请求过于频繁，请稍后再试。',
            ), 429)
            return _build_confirm_page_headers(resp)

        token_record = OutboundConfirmToken.query.filter_by(
            token_hash=token_hash,
            confirm_mode='wechat_qr',
        ).first()
        if token_record is None:
            record_failure(ip_rate_key, 60)
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='invalid',
                error_msg='二维码不存在或已失效，请让仓管重新生成二维码。',
            ), 404)
            return _build_confirm_page_headers(resp)

        if request.method == 'POST':
            record_failure(tok_rate_key, 60)

        order = OutOrder.query.options(
            joinedload(OutOrder.department),
            joinedload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit),
        ).filter_by(id=token_record.out_order_id).first()
        if order is None:
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='invalid',
                error_msg='关联出库单已不存在或已被仓管取消。',
            ), 404)
            return _build_confirm_page_headers(resp)

        is_other_out = (order.business_type == '其他出库')
        page_title = '其他出库确认' if is_other_out else '生产领料确认'
        action_label = '确认出库' if is_other_out else '确认领料'
        total_qty = sum(float(item.quantity or 0) for item in order.items)

        # 已反提交状态：明确提示原确认已失效，不得展示绿色已完成回执
        if token_record.status == 'reverted':
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='expired',
                page_title=page_title,
                order=order,
                error_msg='该出库单已被仓管反提交回草稿，原确认已失效；如需重新确认请让仓管重新生成二维码。',
            ))
            return _build_confirm_page_headers(resp)

        # 已确认状态（GET 或 重复 POST）：仅当单据仍为 completed 时幂等展示绿色回执，绝不重复扣库
        if token_record.status == 'confirmed' and order.status == 'completed':
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='confirmed',
                page_title=page_title,
                action_label=action_label,
                order=order,
                token_record=token_record,
                total_qty=total_qty,
                confirmed_by=token_record.confirmed_by or order.picker or '',
                confirmed_at=token_record.confirmed_at.strftime('%Y-%m-%d %H:%M:%S') if token_record.confirmed_at else '',
            ))
            return _build_confirm_page_headers(resp)
        if order.status == 'completed':
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='expired',
                page_title=page_title,
                order=order,
                error_msg='该出库单已通过其他方式完成过账，本二维码已失效。',
            ))
            return _build_confirm_page_headers(resp)

        now = datetime.now()
        if token_record.status != 'pending' or (token_record.expires_at and token_record.expires_at < now):
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='expired',
                page_title=page_title,
                order=order,
                error_msg='二维码已过期或已取消，请让仓管在 App 点击「刷新二维码」后重新扫码。',
            ))
            return _build_confirm_page_headers(resp)

        raw_cookie = request.cookies.get(PICKER_DEVICE_COOKIE_NAME)
        binding = resolve_picker_device_binding(raw_cookie)
        csrf_value = _safe_confirm_csrf_token(token_hash, current_app.config.get('SECRET_KEY', ''))

        if request.method == 'GET':
            identity = evaluate_wechat_confirm_identity(token_record, binding, accept_mismatch=False)
            remaining = max(0, int((token_record.expires_at - now).total_seconds())) if token_record.expires_at else 0
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='pending',
                page_title=page_title,
                action_label=action_label,
                order=order,
                token_record=token_record,
                identity=identity,
                total_qty=total_qty,
                remaining_seconds=remaining,
                confirm_csrf=csrf_value,
                form_error='',
            ))
            return _build_confirm_page_headers(resp)

        # POST：校验表单与身份并执行原子扣库
        try:
            form_input = PickConfirmFormInput.model_validate({
                'confirm_csrf': (request.form.get('confirm_csrf') or '').strip(),
                'csrf_token': (request.form.get('csrf_token') or '').strip(),
                'accept_mismatch': request.form.get('accept_mismatch'),
            })
        except ValidationError:
            record_failure(ip_rate_key, 60)
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='error',
                page_title=page_title,
                error_msg='提交参数无效，请重新扫码后再确认。',
            ), 400)
            return _build_confirm_page_headers(resp)
        submitted_csrf = (form_input.confirm_csrf or form_input.csrf_token or '').strip()
        if not submitted_csrf or not hmac.compare_digest(submitted_csrf, csrf_value):
            record_failure(ip_rate_key, 60)
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='error',
                page_title=page_title,
                error_msg='页面确认令牌已失效，请重新扫码后再确认。',
            ), 400)
            return _build_confirm_page_headers(resp)

        accept_mismatch = form_input.accept_mismatch == '1'
        identity = evaluate_wechat_confirm_identity(token_record, binding, accept_mismatch=accept_mismatch)
        if not identity['allowed']:
            record_failure(ip_rate_key, 60)
            remaining = max(0, int((token_record.expires_at - now).total_seconds())) if token_record.expires_at else 0
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='pending',
                page_title=page_title,
                action_label=action_label,
                order=order,
                token_record=token_record,
                identity=identity,
                total_qty=total_qty,
                remaining_seconds=remaining,
                confirm_csrf=csrf_value,
                form_error=identity['message'],
            ), 400)
            return _build_confirm_page_headers(resp)

        if db.engine.dialect.name == 'sqlite':
            begin_native_document_write()
        try:
            locked_token = OutboundConfirmToken.query.filter_by(
                token_hash=token_hash,
                confirm_mode='wechat_qr',
            ).first()
            locked_order = OutOrder.query.options(
                joinedload(OutOrder.department),
                joinedload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit),
            ).filter_by(id=token_record.out_order_id).first()

            if locked_token is None or locked_order is None:
                db.session.rollback()
                resp = make_response(render_template(
                    'mobile_pick_confirm.html',
                    page_state='invalid',
                    page_title=page_title,
                    error_msg='出库单已被取消，请向仓管确认。',
                ), 404)
                return _build_confirm_page_headers(resp)

            # 写锁内二次检查：已反提交或已确认分支处理
            if locked_token.status == 'reverted':
                db.session.rollback()
                resp = make_response(render_template(
                    'mobile_pick_confirm.html',
                    page_state='expired',
                    page_title=page_title,
                    order=locked_order,
                    error_msg='该出库单已被仓管反提交回草稿，原确认已失效；如需重新确认请让仓管重新生成二维码。',
                ))
                return _build_confirm_page_headers(resp)

            if locked_token.status == 'confirmed' and locked_order.status == 'completed':
                db.session.rollback()
                resp = make_response(render_template(
                    'mobile_pick_confirm.html',
                    page_state='confirmed',
                    page_title=page_title,
                    action_label=action_label,
                    order=locked_order,
                    token_record=locked_token,
                    total_qty=sum(float(i.quantity or 0) for i in locked_order.items),
                    confirmed_by=locked_token.confirmed_by or locked_order.picker or '',
                    confirmed_at=locked_token.confirmed_at.strftime('%Y-%m-%d %H:%M:%S') if locked_token.confirmed_at else '',
                ))
                return _build_confirm_page_headers(resp)
            if locked_order.status == 'completed':
                db.session.rollback()
                resp = make_response(render_template(
                    'mobile_pick_confirm.html',
                    page_state='expired',
                    page_title=page_title,
                    order=locked_order,
                    error_msg='该出库单已通过其他方式完成过账，本二维码已失效。',
                ))
                return _build_confirm_page_headers(resp)

            confirm_now = datetime.now()
            if locked_token.status != 'pending' or (locked_token.expires_at and locked_token.expires_at < confirm_now):
                db.session.rollback()
                resp = make_response(render_template(
                    'mobile_pick_confirm.html',
                    page_state='expired',
                    page_title=page_title,
                    order=locked_order,
                    error_msg='二维码已过期或已取消，请让仓管刷新二维码后重新扫码。',
                ))
                return _build_confirm_page_headers(resp)

            # 复核仓库启用与多仓实时库存（R2 严格隔离）
            warehouse, wh_err = validate_inventory_warehouse(locked_order.warehouse or '')
            if wh_err or warehouse is None:
                db.session.rollback()
                resp = make_response(render_template(
                    'mobile_pick_confirm.html',
                    page_state='error',
                    page_title=page_title,
                    error_msg=wh_err or '出库仓库无效或已停用',
                ), 400)
                return _build_confirm_page_headers(resp)

            if location_management_enabled() and not (locked_order.location or '').strip():
                db.session.rollback()
                resp = make_response(render_template(
                    'mobile_pick_confirm.html',
                    page_state='error',
                    page_title=page_title,
                    error_msg='系统已启用库位管理，该出库单未填写库位，请联系仓管取消后重新选库位出单。',
                ), 409)
                return _build_confirm_page_headers(resp)

            from routes.out_order import _out_order_stock_error
            stock_err = _out_order_stock_error(locked_order)
            if stock_err:
                db.session.rollback()
                resp = make_response(render_template(
                    'mobile_pick_confirm.html',
                    page_state='error',
                    page_title=page_title,
                    error_msg=f'库存校验未通过：{stock_err}',
                ), 409)
                return _build_confirm_page_headers(resp)

            # 逐行通过唯一库存入口 apply_stock_delta 扣减库存（三账一致）
            for item in locked_order.items:
                if not item.material_id or not item.material:
                    continue
                ok, err = apply_stock_delta(
                    item.material,
                    -float(item.quantity or 0),
                    transaction_type='out',
                    reference_type='out_order',
                    reference_id=locked_order.id, line=item,
                    remark=f'微信扫码确认出库 {locked_order.order_no}',
                    warehouse=locked_order.warehouse,
                    location=locked_order.location or '',
                    operator_id=locked_order.operator_id,
                )
                if not ok:
                    db.session.rollback()
                    resp = make_response(render_template(
                        'mobile_pick_confirm.html',
                        page_state='error',
                        page_title=page_title,
                        error_msg=err or '库存扣减失败，请联系仓管核对库存',
                    ), 409)
                    return _build_confirm_page_headers(resp)

            emp = identity['employee']
            ua_text = (request.headers.get('User-Agent') or '').strip()[:300]
            new_cookie_plaintext = None
            active_binding = binding

            if identity['will_bind'] and emp is not None:
                active_binding, new_cookie_plaintext = bind_picker_device_for_employee(
                    emp,
                    bound_by_user_id=locked_token.created_by,
                    first_bound_order_id=locked_order.id,
                    user_agent=ua_text,
                )
            elif active_binding is not None:
                active_binding.last_confirmed_at = confirm_now

            # 回填领料人 / 部门 / 单据状态
            locked_order.status = 'completed'
            if emp is not None:
                locked_order.picker = emp.name[:50]
                if emp.department_id and (not locked_order.department_id or identity['mode'] == 'mismatch'):
                    locked_order.department_id = emp.department_id
                    if not is_other_out or not (locked_order.customer or '').strip():
                        locked_order.customer = emp.department.name if emp.department else locked_order.customer

            locked_token.status = 'confirmed'
            locked_token.confirmed_employee_id = emp.id if emp else None
            locked_token.confirmed_by = (emp.name if emp else identity['employee_name'])[:50] or None
            locked_token.confirmed_department_id = emp.department_id if emp else locked_order.department_id
            locked_token.device_binding_id = active_binding.id if active_binding else None
            locked_token.client_ip = (req_ip or '')[:64] or None
            locked_token.user_agent = ua_text or None
            locked_token.confirmed_at = confirm_now

            audit_reason = f'微信扫码确认出库（确认人：{locked_token.confirmed_by or "-"}）'
            if identity['mode'] == 'mismatch':
                audit_reason = (
                    f'微信扫码确认出库（预设：{identity["preset_name"]}，实际已绑定手机确认人：{locked_token.confirmed_by}）'
                )
            actor_user = db.session.get(User, locked_order.operator_id) if locked_order.operator_id else None
            stage_stock_document_snapshot(
                locked_order,
                deleting=False,
                actor=actor_user,
                operation='wechat_qr_confirm_outbound',
                reason=audit_reason,
            )
            enqueue_auto_print_job(
                'out_order',
                locked_order.id,
                locked_order.warehouse,
                created_by=locked_order.operator_id,
                source_event='wechat_qr_outbound',
            )
            db.session.commit()

            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='confirmed',
                page_title=page_title,
                action_label=action_label,
                order=locked_order,
                token_record=locked_token,
                total_qty=sum(float(i.quantity or 0) for i in locked_order.items),
                confirmed_by=locked_token.confirmed_by or locked_order.picker or '',
                confirmed_at=confirm_now.strftime('%Y-%m-%d %H:%M:%S'),
                just_bound=bool(new_cookie_plaintext),
            ))
            if new_cookie_plaintext:
                forwarded_proto = (request.headers.get('X-Forwarded-Proto') or '').split(',')[0].strip().lower()
                is_https = bool(request.is_secure or forwarded_proto == 'https')
                resp.set_cookie(
                    PICKER_DEVICE_COOKIE_NAME,
                    new_cookie_plaintext,
                    max_age=PICKER_DEVICE_COOKIE_MAX_AGE,
                    httponly=True,
                    samesite='Lax',
                    secure=is_https,
                )
            return _build_confirm_page_headers(resp)
        except OperationalError:
            db.session.rollback()
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='error',
                page_title=page_title,
                error_msg='当前仓库正在处理其他出库请求，请点击返回并稍后重试。',
            ), 409)
            return _build_confirm_page_headers(resp)
        except Exception:
            db.session.rollback()
            app.logger.exception('WeChat pick confirm failed')
            resp = make_response(render_template(
                'mobile_pick_confirm.html',
                page_state='error',
                page_title=page_title,
                error_msg='确认出库失败，请稍后重试或联系仓管。',
            ), 500)
            return _build_confirm_page_headers(resp)

    @app.route('/employee/<int:employee_id>/unbind_picker_device', methods=['POST'])
    @login_required
    @require_role('admin', 'warehouse')
    def unbind_employee_picker_device(employee_id):
        from pydantic import BaseModel, ConfigDict

        class UnbindPickerDeviceInput(BaseModel):
            model_config = ConfigDict(extra='ignore')

        UnbindPickerDeviceInput.model_validate(request.get_json(silent=True) or {})
        from models import Employee
        from core.audit import log_operation
        from models.documents import PickerDeviceBinding

        emp = db.session.get(Employee, employee_id)
        if emp is None:
            return jsonify({'status': 'error', 'msg': '员工不存在'}), 404
        try:
            updated = PickerDeviceBinding.query.filter_by(
                employee_id=emp.id,
                is_active=True,
            ).update({'is_active': False}, synchronize_session=False)
            db.session.commit()
            if updated:
                log_operation(
                    '解绑员工微信领料设备',
                    f'员工：{emp.name}（解绑 {updated} 台设备，操作人：{current_user.username}）',
                    'employee',
                    emp.id,
                )
            return jsonify({
                'status': 'success',
                'msg': f'已解绑 {emp.name} 的 {updated} 台微信领料设备' if updated else f'{emp.name} 当前无活跃绑定设备',
                'unbound_count': updated,
            })
        except Exception:
            db.session.rollback()
            app.logger.exception('Unbind employee picker device failed')
            return jsonify({'status': 'error', 'msg': '解绑失败，请稍后重试'}), 500
