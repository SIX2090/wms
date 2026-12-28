"""确认后按采购订单匹配来源行，使用原有下推服务。"""
# AI_TASK: AI-R01
# AI_TASK: AI-R01-FIX-RECEIPT-20261228-001 草稿、采购占用和办理回执必须一起生效。
import re
from ai.documents.delivery_queries import (
    _ai_find_purchase_order_candidates_for_matches,
    _ai_purchase_match_qty_map,
)
from ai.documents.draft_commit import _ai_commit_draft_with_idempotency, _ai_replay_draft, _ai_lost_draft_claim
from ai.documents.draft_keys import _ai_draft_identity_extra
from ai.draft_idempotency import get_ai_draft_idempotency_service as _ai_draft_idempotency
from db import db
from flask import current_app, url_for
from flask_login import current_user
from models import Material, PurchaseOrder, PurchaseOrderItem
from services.purchase_receipt_draft import _create_in_order_from_purchase_order_core
from sqlalchemy.orm import joinedload, selectinload
from utils import STOCK_COMPARE_EPSILON, normalize_stock_quantity, round_to_2_decimals


def _ai_try_create_in_order_from_purchase_order_matches(matched, source_text='', confirmation_token=None, document_job_id=None, external_message_id=None, confirmed_supplier_id=None, confirmed_date=None):
    if current_user.role not in ('admin', 'warehouse', 'purchase'):
        return None
    candidates = _ai_find_purchase_order_candidates_for_matches(matched, limit=2)
    if len(candidates) != 1:
        return None
    candidate = candidates[0]
    order = candidate['order']
    if confirmed_supplier_id and confirmed_supplier_id != order.supplier_id:
        return None
    return _receive_purchase_draft(
        order, candidate['submitted_qty_by_id'], 'purchase_order_match', source_text,
        source_text or f'AI识别送货单并匹配采购订单 {order.order_no}', confirmed_date,
        confirmation_token, document_job_id, external_message_id)


def _ai_try_create_in_order_from_context_purchase_order(matched, context=None, source_text='', confirmation_token=None, document_job_id=None, external_message_id=None, confirmed_supplier_id=None, confirmed_date=None):
    page_url = (context or {}).get('page_url') or ''
    po_match = re.search(r'/purchase_order/(\d+)(?:\D|$)', page_url)
    if not po_match or current_user.role not in ('admin', 'warehouse', 'purchase'):
        return None
    try:
        po_id = int(po_match.group(1))
    except ValueError:
        return None
    order = PurchaseOrder.query.options(
        joinedload(PurchaseOrder.supplier),
        selectinload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material),
    ).get(po_id)
    if not order:
        return None

    if confirmed_supplier_id and confirmed_supplier_id != order.supplier_id:
        return (None, '确认的供应商与来源采购订单不一致，请核对。')
    qty_by_material = _ai_purchase_match_qty_map(matched)
    if not qty_by_material:
        return None, '送货单没有识别到可匹配当前采购订单的物料数量'

    submitted = {}
    for material_id, need_qty in qty_by_material.items():
        remaining = []
        for item in order.items or []:
            if item.material_id != material_id:
                continue
            remain_qty = round_to_2_decimals((item.quantity or 0) - (item.received_quantity or 0))
            if remain_qty > 0:
                remaining.append((item, remain_qty))
        if not remaining:
            material = Material.query.get(material_id)
            code = material.code if material else material_id
            return None, f'送货单物料 {code} 不在当前采购订单 {order.order_no} 的未入库明细中'
        item, remain_qty = remaining[0]
        if need_qty - remain_qty > STOCK_COMPARE_EPSILON:
            material = item.material
            code = material.code if material else item.material_id
            return None, f'送货单物料 {code} 数量 {need_qty} 超过采购订单未入库数量 {normalize_stock_quantity(remain_qty)}'
        submitted[item.id] = need_qty
    return _receive_purchase_draft(
        order, submitted, 'context_purchase_order', source_text,
        source_text or f'AI识别送货单并按当前采购订单 {order.order_no} 下推', confirmed_date,
        confirmation_token, document_job_id, external_message_id)


def _receive_purchase_draft(order, submitted, source, source_text, remark, confirmed_date,
                            confirmation_token, document_job_id, external_message_id):
    business_items = sorted(
        ((int(k), round(float(v or 0), 6)) for k, v in submitted.items()),
        key=lambda row: (row[0], row[1]),
    )
    business_key = _ai_draft_identity_extra(
        extra={'po_id': int(order.id), 'po_items': business_items},
        external_message_id=external_message_id,
        document_job_id=document_job_id,
        confirmation_token=confirmation_token,
    )
    slot = _ai_draft_idempotency().acquire(
        capability='purchase_receive_draft',
        source=source,
        business_fields=business_key,
        draft_type='in_order',
        request_snapshot={'po_id': int(order.id), 'source_text': (source_text or '')[:200]},
        confirmation_token=confirmation_token,
        document_job_id=document_job_id,
    )
    if slot.is_replay:
        return _ai_replay_draft(slot.record)
    if not slot.acquired:
        return None, slot.conflict_reason
    try:
        in_order, error = _create_in_order_from_purchase_order_core(
            order, remark=remark[:200], receipt_date=confirmed_date,
            submitted_qty_by_id=submitted, commit=False,
        )
        if not error:
            response = {
                'order_no': in_order.order_no,
                'url': url_for('in_order_detail', id=in_order.id),
                'items': [
                    {
                        'code': item.material.code if item.material else '',
                        'name': item.material.name if item.material else '',
                        'quantity': item.quantity,
                    }
                    for item in in_order.items
                ],
                'source_purchase_order_no': order.order_no,
            }
            return _ai_commit_draft_with_idempotency(
                slot, draft_type='in_order', draft_id=in_order.id,
                draft_no=in_order.order_no, response=response,
            )
    except Exception:
        current_app.logger.exception('AI 生成采购收货草稿失败')
        error = '生成采购收货草稿失败，请核对采购单和已有草稿后重试。'
    db.session.rollback()
    if not _ai_draft_idempotency().fail(slot.record, error, expected_updated_at=slot.claim_stamp):
        return _ai_lost_draft_claim(slot)
    return None, error
