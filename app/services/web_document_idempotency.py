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
from services.document_result_links import _bind_result_links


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
            targets = _replay_targets(endpoint, saved['response'])
            if targets is not None and (not targets or targets != saved.get('targets')):
                return jsonify(status='error', msg='无法确认原单据，请返回来源单核对单号、仓库和数量，勿重复办理'), 409
            _bind_result_links(endpoint, saved['response'], targets)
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


def _replay_targets(endpoint, response):
    """Return immutable document identities in response order, or None for actions without a target."""
    from flask import url_for
    from models import (AdjustmentOrder, AfterSaleOutOrder, BOM, InOrder, InventoryCheck,
                        OpeningStockDoc, OutOrder, ProductionRequisition, PurchaseOrder,
                        PurchaseRequest, SalesOrder, SalesQuotation, SubcontractIssue,
                        SubcontractOrder, SubcontractReceive, TransferOrder, WorkOrder)

    action = endpoint.split(':', 1)[-1]
    data = response.get('data') if endpoint.startswith('mobile:') else response
    if not isinstance(data, dict):
        return None
    ids = [data.get('id')]
    number = 'order_no'
    if action in ('add_in_order', 'copy_in_order', 'create_in_order_from_purchase_order_selection',
                  'create_in_order_from_purchase_order', 'create_requisition_return_draft',
                  'create_subcontract_return_draft', 'create_return_in_from_work_order',
                  'create_finished_in_from_work_order', 'save_sales_return'):
        model = InOrder
    elif action in ('add_out_order', 'copy_out_order', 'create_sales_outbound_from_selection',
                    'create_sales_equipment_draft', 'copy_in_order_to_out'):
        model = OutOrder
        if action == 'copy_in_order_to_out':
            ids = [data.get('out_order_id')]
    elif action == 'mobile_scan_batch_draft':
        model = InOrder if data.get('order_type') == 'in' else OutOrder
        ids = [data.get('order_id')]
    elif action == 'mobile_scan_submit' and data.get('inventory_check_id'):
        model, number = InventoryCheck, 'check_no'
        ids = [data['inventory_check_id']]
    elif action in ('copy_after_sale_out_order', 'add_after_sale_out_order'):
        model = AfterSaleOutOrder
    elif action in ('copy_purchase_order', 'create_purchase_order_from_request', 'save_purchase_order'):
        model = PurchaseOrder
        if 'ids' in data:
            ids = data['ids']
    elif action in ('create_purchase_request_from_alert_route', 'create_project_purchase_request',
                    'mrp_push_purchase_request', 'add_purchase_request'):
        model, number = PurchaseRequest, 'request_no'
        if action == 'mrp_push_purchase_request':
            ids = [data.get('request_id')]
    elif action in ('create_requisition_from_work_order', 'create_project_requisition',
                    'create_requisition_from_bom', 'save_requisition_table', 'add_requisition',
                    'mobile_api_requisition_from_work_order', 'mobile_api_requisition_complete',
                    'mobile_api_requisition_quick_pick'):
        model, number = ProductionRequisition, 'req_no'
    elif action in ('copy_subcontract', 'mrp_push_subcontract', 'add_subcontract'):
        model = SubcontractOrder
        if action == 'mrp_push_subcontract':
            ids = [data.get('order_id')]
    elif action in ('copy_check', 'save_check_table', 'add_check'):
        model, number = InventoryCheck, 'check_no'
    elif action in ('copy_transfer', 'save_transfer_table', 'add_transfer'):
        model, number = TransferOrder, 'transfer_no'
    elif action == 'add_adjustment':
        model, number = AdjustmentOrder, 'adjustment_no'
    elif action in ('add_subcontract_receive', 'quick_receive_subcontract', 'api_subcontract_quick_receive'):
        model, number = SubcontractReceive, 'receive_no'
        ids = [data.get('receive_id', data.get('id'))]
    elif action in ('create_subcontract_bom_issue_draft', 'add_subcontract_issue', 'quick_issue_subcontract'):
        model, number = SubcontractIssue, 'issue_no'
        ids = [data.get('issue_id', data.get('id'))]
    elif action == 'save_bom_table':
        model, number = BOM, 'bom_no'
    elif action == 'save_opening_stock_doc':
        model, number = OpeningStockDoc, 'doc_no'
        ids = [data.get('doc_id')]
    elif action in ('work_order_add', 'create_work_order_from_sales', 'create_child_work_order',
                    'mrp_push_work_order'):
        model, number = WorkOrder, 'work_order_no'
        children = data.get('work_orders') or data.get('child_work_orders') or data.get('created')
        if children:
            ids = [child.get('id') for child in children]
    elif action in ('sales_order_add', 'copy_sales_order'):
        model = SalesOrder
    elif action in ('save_sales_quote', 'sales_quote_action'):
        model, number = SalesQuotation, 'quote_no'
    else:
        # Message-only actions and historical results without navigable document IDs.
        return None

    if not ids or not all(ids):
        return []
    # Do not include status or the edit revision. Both change during normal processing.
    with db.session.no_autoflush:
        if len(ids) == 1:
            docs = [db.session.get(model, ids[0])]
        else:
            by_id = {}
            for start in range(0, len(ids), 500):
                group = model.query.filter(model.id.in_(ids[start:start + 500])).all()
                by_id.update((doc.id, doc) for doc in group)
            docs = [by_id.get(key) for key in ids]
        if any(doc is None or not doc.created_at for doc in docs):
            return []
        identities = [[model.__name__, doc.id, getattr(doc, number), doc.created_at.isoformat()]
                      for doc in docs]
        # Converting a quote navigates to the sales order. Earlier saves still point to the quote.
        if model is SalesQuotation and action == 'sales_quote_action':
            quote = docs[0]
            if data.get('redirect_url') != url_for('sales_quote_detail', id=quote.id):
                if not quote.sales_order_id:
                    return []
                order = db.session.get(SalesOrder, quote.sales_order_id)
                if (not order or not order.created_at or
                        data.get('redirect_url') != url_for('sales_order_detail', id=order.id)):
                    return []
                identities.append(['SalesOrder', order.id, order.order_no, order.created_at.isoformat()])
        return identities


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
        if getattr(request, 'endpoint', None) and any(key in payload for key in (
                'redirect_url', 'detail_url', 'edit_url', 'url', 'work_orders', 'child_work_orders', 'created')):
            endpoint = 'web:' + request.endpoint
            _bind_result_links(endpoint, payload, _replay_targets(endpoint, payload))
        return
    receipt, fingerprint = pending
    receipt.status_code = 200
    saved = {'fingerprint': fingerprint, 'response': payload}
    if getattr(receipt, 'endpoint', None):
        targets = _replay_targets(receipt.endpoint, payload)
        if targets is not None:
            saved['targets'] = targets
            _bind_result_links(receipt.endpoint, payload, targets)
    receipt.response_json = json.dumps(saved, ensure_ascii=False)


def merge_staged_document_response(extra_fields, *, payload=None):
    """完成阶段只合入实际产生的领料结果，和库存一起提交。"""
    if payload is None:
        pending = getattr(g, 'web_document_receipt', None)
        if pending is None or not extra_fields:
            return
        receipt, _ = pending
        payload = json.loads(receipt.response_json or '{}').get('response')
        if not isinstance(payload, dict):
            return
    if extra_fields.get('auto_requisition_id') and extra_fields.get('auto_requisition_no'):
        payload.update({key: extra_fields[key] for key in (
            'auto_requisition_id', 'auto_requisition_no', 'msg',
        ) if key in extra_fields})
    stage_document_response(payload)


def prepare_saved_stock(document):
    """只在持有新单回执或编辑写锁时办理，强制读取本次更新的明细。"""
    if not (getattr(g, 'web_document_receipt', None) or getattr(g, 'document_edit_guard', False)):
        db.session.rollback()
        return jsonify(status='error', msg='请刷新页面，使用带请求编号或单据版本的整单保存'), 409
    db.session.flush()
    db.session.expire(document, ['items'])
    return None


def stage_saved_inbound_response(payload, result):
    """只在过账和自动领料都成功后写入原单和实际领料结果。"""
    payload.update(completed=True, msg='已保存并办理')
    merge_staged_document_response(result, payload=payload)


def web_document_save_result(view_name, model):
    """Read the caller's committed save, including the document's current state."""
    key = (request.headers.get('X-Idempotency-Key') or '').strip()
    if not key or len(key) > 120:
        return jsonify(status='error', msg='缺少原保存请求编号'), 400
    receipt = MobileApiRequest.query.filter_by(
        user_id=current_user.id, endpoint='web:' + view_name, request_key=key,
        status_code=200,
    ).first()
    record = json.loads(receipt.response_json) if receipt else {}
    saved = record.get('response')
    order = db.session.get(model, saved['id']) if saved and saved.get('id') else None
    # 删除草稿后 SQLite 可复用主键。旧请求只能回查原单据。
    if order is None or not saved.get('order_no') or order.order_no != saved['order_no']:
        return jsonify(status='success', data=None)
    targets = _replay_targets(receipt.endpoint, saved)
    if not targets or targets != record.get('targets'):
        return jsonify(status='error', msg='无法确认原单据，请返回列表核对单号、仓库和数量，勿重复办理'), 409
    data = {'id': order.id, 'order_no': order.order_no, 'order_status': order.status}
    if view_name == 'add_in_order' and saved.get('auto_requisition_id') and saved.get('auto_requisition_no'):
        # Historical receipt, not a claim about the current state of the linked order.
        data['saved_result'] = {key: saved[key] for key in ('auto_requisition_id', 'auto_requisition_no')}
        data.update(data['saved_result'])  # 兼容原回查接口的平铺字段。
    return jsonify(status='success', data=data)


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
