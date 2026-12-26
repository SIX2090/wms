"""AI-R01、AI-R08-F02 已有草稿的来源、归属和单号校验。"""
import logging
import json
from ai.contracts import _ai_normalize_source_text
from ai.documents.review_evidence import _ai_document_generated_type
from db import db
from flask import url_for
from models import AdjustmentOrder, InOrder, InventoryCheck, OutOrder, PurchaseRequest, TransferOrder
from models.ai import AIDocumentJob, AIDraftIdempotency


_AI_DRAFT_MODELS = {
    'in_order': (InOrder, 'order_no', 'in_order_detail'),
    'out_order': (OutOrder, 'order_no', 'out_order_detail'),
    'sales_out_order': (OutOrder, 'order_no', 'out_order_detail'),
    'transfer': (TransferOrder, 'transfer_no', 'transfer_detail'),
    'check': (InventoryCheck, 'check_no', 'check_detail'),
    'adjustment': (AdjustmentOrder, 'adjustment_no', 'adjustment_detail'),
    'purchase_request': (PurchaseRequest, 'request_no', 'purchase_request_detail'),
}


def _ai_draft_url_if_exists(draft_type, draft_id, expected_no=None):
    """校验业务草稿在库中仍存在，并返回其详情 URL。"""
    if not draft_id:
        return None, None
    entry = _AI_DRAFT_MODELS.get(draft_type)
    if not entry:
        return None, None
    model, no_attr, endpoint = entry
    obj = db.session.get(model, int(draft_id))
    if not obj:
        return None, None
    order_no = getattr(obj, no_attr, None) or ''
    # 旧单删除后相同主键可能已分配给另一张单，不能返回错误的链接。
    if expected_no and expected_no != order_no:
        return None, None
    return order_no, url_for(endpoint, id=obj.id)


def _ai_find_completed_draft_by_external_message_id(user_id, external_message_id):
    """按原消息 ID 查找跨天稳定复用的已完成草稿（AUD-006）。"""
    ext_id = str(external_message_id or '').strip()
    if not ext_id:
        return None
    records = (
        AIDraftIdempotency.query
        .filter_by(user_id=int(user_id or 0), status='completed')
        .order_by(AIDraftIdempotency.id.desc())
        .limit(100)
        .all()
    )
    for rec in records:
        try:
            bk = json.loads(rec.business_key or '{}')
        except (TypeError, ValueError):
            bk = {}
        if str(bk.get('external_message_id') or '').strip() != ext_id:
            continue
        order_no, url = _ai_draft_url_if_exists(rec.draft_type, rec.draft_id, rec.draft_no)
        if not url:
            continue
        replay = None
        try:
            replay = json.loads(rec.response_snapshot or 'null')
        except (TypeError, ValueError):
            replay = None
        if isinstance(replay, dict) and replay.get('order_no'):
            return replay
        return {'order_no': order_no or rec.draft_no or '', 'url': url, 'items': []}
    return None


def _ai_find_same_content_draft(user_id, doc_type, source_text, exclude_document_job_id=None):
    """纯粘贴文字（无可靠消息 ID）场景下，查找最近已有相同内容的有效草稿（AUD-006）。"""
    norm_text = _ai_normalize_source_text(source_text)
    if not norm_text:
        return None
    target_doc_type = 'sales_out_order' if doc_type == 'sales_out' else (doc_type or '')
    jobs = (
        AIDocumentJob.query
        .filter_by(user_id=int(user_id or 0), status='draft_created')
        .order_by(AIDocumentJob.id.desc())
        .limit(50)
        .all()
    )
    for job in jobs:
        if exclude_document_job_id and job.id == int(exclude_document_job_id):
            continue
        jtype = 'sales_out_order' if job.document_type == 'sales_out' else (job.document_type or '')
        if target_doc_type and jtype and jtype != target_doc_type:
            continue
        if _ai_normalize_source_text(job.source_text_summary) != norm_text:
            continue
        order_no, url = _ai_draft_url_if_exists(
            job.generated_document_type or jtype, job.generated_document_id, job.generated_document_no)
        if url:
            return {
                'order_no': order_no,
                'draft_id': job.generated_document_id,
                'url': url,
                'created_at': job.created_at.strftime('%Y-%m-%d %H:%M') if job.created_at else '',
                'document_job_id': job.id,
            }
    return None


def _ai_generated_document_ref(doc_type, draft):
    if not draft:
        return '', None, ''
    order_no = draft.get('order_no') or ''
    generated_type = _ai_document_generated_type(doc_type)
    entry = _AI_DRAFT_MODELS.get(generated_type)
    if not entry or not order_no:
        return generated_type, None, order_no
    model, number_field, _ = entry
    row = model.query.filter_by(**{number_field: order_no}).first()
    return generated_type, row.id if row else None, order_no


def _ai_dc_query_existing_drafts(source_hash, business_key):
    """AI-R08 文档确认台注入回调：按 source_hash/business_key 查已存在的草稿。

    用于重复风险检测（验收：重复风险可阻止建单）。
    返回字典列表：[{draft_type, draft_id, draft_no, status, created_at,
                    match_reason, similarity}, ...]
    """
    if not source_hash and not business_key:
        return []
    try:
        # 查 AIDraftIdempotency 表，按 source_hash 或 business_key（idempotency_key）匹配
        from sqlalchemy import or_ as sa_or
        query = AIDraftIdempotency.query
        conditions = []
        if source_hash:
            # source_hash 是 idempotency_key 前 32 位，用 like 匹配
            conditions.append(AIDraftIdempotency.source_hash.ilike(f'{source_hash}%'))
        if business_key:
            conditions.append(AIDraftIdempotency.idempotency_key == business_key)
        if not conditions:
            return []
        records = query.filter(sa_or(*conditions)).order_by(
            AIDraftIdempotency.created_at.desc()
        ).limit(10).all()

        result = []
        for r in records:
            # 相似度判定：idempotency_key 完全匹配=1.0，source_hash 前缀匹配=0.90
            similarity = 0.90
            match_reason = 'source_hash'
            if business_key and r.idempotency_key == business_key:
                similarity = 1.0
                match_reason = 'business_key'
            elif source_hash and business_key and (
                r.idempotency_key == business_key
                and (r.source_hash or '').startswith(source_hash)
            ):
                similarity = 1.0
                match_reason = 'both'
            result.append({
                'draft_type': r.draft_type or '',
                'draft_id': int(r.draft_id or 0),
                'draft_no': r.draft_no or '',
                'status': r.status or '',
                'created_at': r.created_at.isoformat() if r.created_at else '',
                'match_reason': match_reason,
                'similarity': similarity,
            })
        return result
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'查询已存在草稿异常: {exc}')
        return []


def _ai_document_job_url(job):
    if not job:
        return ''
    if job.generated_document_type and job.generated_document_id:
        endpoint = {
            'in_order': 'in_order_detail',
            'out_order': 'out_order_detail',
            'transfer': 'transfer_detail',
            'adjustment': 'adjustment_detail',
            'check': 'check_detail',
        }.get(job.generated_document_type)
        if endpoint:
            return url_for(endpoint, id=job.generated_document_id)
    if job.confirmation_token:
        return url_for('ai_document_confirm', token=job.confirmation_token)
    return ''
