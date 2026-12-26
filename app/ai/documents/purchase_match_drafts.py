"""确认后按采购订单匹配来源行，使用原有下推服务。"""
# AI_TASK: AI-R01
import re
from ai.documents.delivery_queries import (
    _ai_find_purchase_order_candidates_for_matches,
    _ai_purchase_match_qty_map,
)
from ai.documents.draft_keys import _ai_draft_identity_extra
from ai.draft_idempotency import get_ai_draft_idempotency_service as _ai_draft_idempotency
from flask import url_for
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
    business_items = sorted(
        ((int(k), round(float(v or 0), 6)) for k, v in candidate['submitted_qty_by_id'].items()),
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
        source='purchase_order_match',
        business_fields=business_key,
        draft_type='in_order',
        request_snapshot={'po_id': int(order.id), 'source_text': (source_text or '')[:200]},
        confirmation_token=confirmation_token,
        document_job_id=document_job_id,
    )
    if slot.is_replay and slot.replay:
        return slot.replay, None
    if not slot.acquired:
        return None, slot.conflict_reason
    in_order, error = _create_in_order_from_purchase_order_core(
        order,
        remark=(source_text or f'AI识别送货单并匹配采购订单 {order.order_no}')[:200],
        receipt_date=confirmed_date,
        submitted_qty_by_id=candidate['submitted_qty_by_id'],
    )
    if error:
        _ai_draft_idempotency().fail(slot.record, error)
        return None, error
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
    _ai_draft_idempotency().complete(
        slot.record,
        draft_type='in_order',
        draft_id=in_order.id,
        draft_no=in_order.order_no,
        response=response,
        expected_updated_at=slot.claim_stamp,
    )
    return response, None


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
        source='context_purchase_order',
        business_fields=business_key,
        draft_type='in_order',
        request_snapshot={'po_id': int(order.id), 'source_text': (source_text or '')[:200]},
        confirmation_token=confirmation_token,
        document_job_id=document_job_id,
    )
    if slot.is_replay and slot.replay:
        return slot.replay, None
    if not slot.acquired:
        return None, slot.conflict_reason
    in_order, error = _create_in_order_from_purchase_order_core(
        order,
        remark=(source_text or f'AI识别送货单并按当前采购订单 {order.order_no} 下推')[:200],
        receipt_date=confirmed_date,
        submitted_qty_by_id=submitted,
    )
    if error:
        _ai_draft_idempotency().fail(slot.record, error)
        return None, error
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
    _ai_draft_idempotency().complete(
        slot.record,
        draft_type='in_order',
        draft_id=in_order.id,
        draft_no=in_order.order_no,
        response=response,
        expected_updated_at=slot.claim_stamp,
    )
    return response, None
