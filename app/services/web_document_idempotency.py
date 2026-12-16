"""Atomic replay for authenticated document saves; shares the existing receipt table."""
from functools import wraps
import hashlib
import json

from flask import g, jsonify, request
from flask_login import current_user
from sqlalchemy import event, inspect
from sqlalchemy.exc import IntegrityError, OperationalError

from db import db
from models.core import MobileApiRequest
from services.document_edit_guard import document_row_revision


def web_document_idempotent(view):
    return _document_idempotent(view, mobile=False)


def web_document_command_idempotent(view):
    """Replay one explicit copy/push intent; a new key remains a new command."""
    return _document_idempotent(view, mobile=False, command=True)


def mobile_document_idempotent(view):
    """H5 session/Bearer requests share atomic receipts with web saves."""
    return _document_idempotent(view, mobile=True)


# no-test:reason=Shared implementation exercised through both public decorators.
def _document_idempotent(view, *, mobile, command=False):
    """Claim a request before business writes; receipt commits with the document."""
    @wraps(view)
    def _wrapped(*args, **kwargs):
        key = (request.headers.get('X-Idempotency-Key') or '').strip()
        if mobile and not key:
            body = request.get_json(silent=True)
            key = body.get('request_id', '') if isinstance(body, dict) else ''
            if not isinstance(key, str):
                return jsonify(status='error', msg='保存请求编号必须为字符串'), 400
            key = key.strip()
        if not key:
            return view(*args, **kwargs)
        if len(key) > 120:
            return jsonify(status='error', msg='保存请求编号过长'), 400
        payload = request.get_json(silent=True) if request.is_json else request.form.to_dict(flat=False)
        if isinstance(payload, dict):
            header = payload.get('header') or {}
            identity = payload.get('order_id') or payload.get('id') or payload.get('request_id') or payload.get('doc_id')
            if not identity and isinstance(header, dict):
                identity = header.get('order_id') or header.get('id') or header.get('request_id') or header.get('doc_id')
            if isinstance(identity, list):
                identity = identity[0] if identity else None
            try:
                editing = int(identity or 0) > 0
            except (TypeError, ValueError):
                editing = False
            if editing and not mobile and not command:
                return view(*args, **kwargs)
            payload = {k: v for k, v in payload.items() if k != 'csrf_token'}
            if mobile:
                payload.pop('request_id', None)
                payload = {'payload': payload, 'path': request.path}
        if command:
            payload = {'payload': payload, 'path': request.path, 'view_args': request.view_args or {}}
        fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                                 separators=(',', ':')).encode()).hexdigest()
        if mobile and not current_user.is_authenticated:
            from core.auth import get_bearer_user
            user_id = get_bearer_user().id
        else:
            user_id = current_user.id
        endpoint_name = (request.endpoint or view.__name__) if command else view.__name__
        endpoint = ('mobile:' if mobile else 'web:') + endpoint_name
        # Authentication may have opened a read transaction. Start the claim without
        # upgrading a stale SQLite snapshot; this decorator runs before business writes.
        db.session.rollback()
        receipt = MobileApiRequest(user_id=user_id, endpoint=endpoint, request_key=key,
                                   status_code=0, response_json='')
        try:
            db.session.add(receipt)
            db.session.flush()
        except IntegrityError:
            db.session.rollback()
            existing = MobileApiRequest.query.filter_by(user_id=user_id, endpoint=endpoint,
                                                        request_key=key).first()
            if existing is None:
                return jsonify(status='error', msg='保存请求未能确认，请稍后重试'), 503
            saved = json.loads(existing.response_json or '{}')
            if saved.get('fingerprint') != fingerprint:
                return jsonify(status='error', msg='本次请求已保存其他内容，请打开原单据核对后再编辑'), 409
            return jsonify(saved['response']), existing.status_code
        except OperationalError:
            db.session.rollback()
            return jsonify(status='error', msg='保存暂时繁忙，请保留当前页面并重试'), 503
        g.web_document_receipt = (receipt, fingerprint)
        try:
            return view(*args, **kwargs)
        finally:
            # All error/validation exits release the claim. Committed receipts survive.
            db.session.rollback()
            g.pop('web_document_receipt', None)
    return _wrapped


def stage_document_response(payload, *, stock_family=None, stock_document=None):
    """Persist the exact success payload inside the caller's business transaction."""
    # 新建后立即过账只能使用本次保存的明细。已有单据的写锁守卫会在审计落库后签发响应头。
    if stock_family and not getattr(g, 'document_edit_guard', False):
        db.session.flush()
        db.session.refresh(stock_document)
        db.session.expire(stock_document, ['items'])
        payload['revision'] = document_row_revision(stock_family, stock_document)
    pending = getattr(g, 'web_document_receipt', None)
    if pending is None:
        return
    receipt, fingerprint = pending
    receipt.status_code = 200
    receipt.response_json = json.dumps({'fingerprint': fingerprint, 'response': payload},
                                      ensure_ascii=False)


def merge_staged_document_response(extra_fields):
    """在唯一业务事务提交前，把完成阶段产出的联动结果合入待落盘的幂等回执。"""
    if not extra_fields:
        return
    pending = getattr(g, 'web_document_receipt', None)
    if pending is None:
        return
    receipt, fingerprint = pending
    saved = json.loads(receipt.response_json or '{}')
    response = saved.get('response')
    if not isinstance(response, dict):
        return
    response.update(extra_fields)
    receipt.response_json = json.dumps({'fingerprint': fingerprint, 'response': response},
                                      ensure_ascii=False)


def _post_saved_stock(document, payload, complete_endpoint):
    """整单保存只 flush。办理入口按原角色和库存规则校验，唯一一次业务提交同时写入回执。"""
    from flask import current_app, make_response
    if not (getattr(g, 'web_document_receipt', None) or getattr(g, 'document_edit_guard', False)):
        db.session.rollback()
        return jsonify(status='error', msg='请刷新页面，使用带请求编号或单据版本的整单保存'), 409
    db.session.flush()
    db.session.expire(document, ['items'])
    payload.update(completed=True, msg='已保存并办理')
    stage_document_response(payload)
    # 使用服务端固定的办理入口，保留登录和角色装饰器。写锁沿用本次幂等请求或编辑守卫。
    result = make_response(current_app.view_functions[complete_endpoint](id=document.id))
    data = result.get_json(silent=True) or {}
    if result.status_code != 200 or data.get('status') != 'success':
        db.session.rollback()
        return result
    if data.get('auto_requisition_id'):
        auto_req_no = data.get('auto_requisition_no')
        merged = {
            'auto_requisition_id': data['auto_requisition_id'],
            'auto_requisition_no': auto_req_no,
            'msg': (
                f'已保存并办理，已自动下推并完成领料单 {auto_req_no}'
                if auto_req_no else (data.get('msg') or payload['msg'])
            ),
        }
        payload.update(merged)
        pending = getattr(g, 'web_document_receipt', None)
        if pending is not None:
            receipt, fingerprint = pending
            saved = json.loads(receipt.response_json or '{}')
            saved_resp = saved.get('response') if isinstance(saved, dict) else None
            if saved_resp != payload:
                receipt.response_json = json.dumps(
                    {'fingerprint': fingerprint, 'response': payload},
                    ensure_ascii=False,
                )
                db.session.commit()
    return jsonify(payload)


def web_document_save_result(view_name, model):
    """Read the caller's committed save, including the document's current state."""
    key = (request.headers.get('X-Idempotency-Key') or '').strip()
    if not key or len(key) > 120:
        return jsonify(status='error', msg='缺少原保存请求编号'), 400
    receipt = MobileApiRequest.query.filter_by(
        user_id=current_user.id, endpoint='web:' + view_name, request_key=key,
        status_code=200,
    ).first()
    saved = json.loads(receipt.response_json)['response'] if receipt else None
    order = db.session.get(model, saved['id']) if saved and saved.get('id') else None
    if order is None:
        return jsonify(status='success', data=None)
    result_data = {
        'id': order.id, 'order_no': order.order_no, 'order_status': order.status,
    }
    if saved.get('auto_requisition_id'):
        result_data['auto_requisition_id'] = saved['auto_requisition_id']
        result_data['auto_requisition_no'] = saved.get('auto_requisition_no')
    return jsonify(status='success', data=result_data)


def native_document_idempotent(endpoint):
    """Compatibility entrypoint for the unified fenced native request transaction."""
    from services.native_request_idempotency import native_request_idempotent
    return native_request_idempotent(endpoint)


def begin_native_document_write():
    """Keep a flushed native claim; otherwise obtain the existing SQLite write lock."""
    if db.session().info.get('native_request') is not None:
        from services.native_request_idempotency import activate_native_business_transaction
        activate_native_business_transaction()
        return
    active = getattr(g, 'native_document_session', None)
    if active is not None:
        pending = getattr(g, 'web_document_receipt', None)
        if (active is not db.session() or not pending or
                inspect(pending[0]).session is not active or not active.in_transaction()):
            raise RuntimeError('Native request lost its atomic write claim')
        return
    db.session.rollback()
    if db.engine.dialect.name == 'sqlite':
        db.session.connection().exec_driver_sql('BEGIN IMMEDIATE')
