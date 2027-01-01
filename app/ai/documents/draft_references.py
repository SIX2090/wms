"""AI-R01、AI-R08-F02 已有草稿的来源、归属和单号校验。"""
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101
import logging
import json
from urllib.parse import parse_qs, urlsplit
from ai.contracts import _ai_normalize_source_text
from ai.documents.review_evidence import _ai_document_generated_type, _source_text_digest
from db import db
from flask import url_for
from models import AdjustmentOrder, InOrder, InventoryCheck, OutOrder, PurchaseRequest, TransferOrder
from models.ai import AIDocumentFieldConfirmation, AIDocumentJob, AIDraftIdempotency
from services.document_result_links import _document_marker


_AI_DRAFT_MODELS = {
    'in_order': (InOrder, 'order_no', 'in_order_detail'),
    'out_order': (OutOrder, 'order_no', 'out_order_detail'),
    'sales_out_order': (OutOrder, 'order_no', 'out_order_detail'),
    'transfer': (TransferOrder, 'transfer_no', 'transfer_detail'),
    'check': (InventoryCheck, 'check_no', 'check_detail'),
    'adjustment': (AdjustmentOrder, 'adjustment_no', 'adjustment_detail'),
    'purchase_request': (PurchaseRequest, 'request_no', 'purchase_request_detail'),
}


# AI_TASK: AI-R01-FIX-LINK-20261228-001
_AI_REVIEW_DRAFT = '原草稿已删除或不能确定是同一张，请从来源单核对。未重复建单。'


def _ai_draft_url_if_exists(draft_type, draft_id, expected_no=None, *, completed_at=None):
    """必须有原单号。读取时再次核对单据身份，避免点击时原单已删除。"""
    entry = _AI_DRAFT_MODELS.get(draft_type)
    if not entry or not draft_id or not str(expected_no or '').strip():
        return None, None
    model, no_attr, endpoint = entry
    obj = db.session.get(model, int(draft_id))
    if not obj or obj.status == 'deleted' or getattr(obj, no_attr) != expected_no:
        return None, None
    if completed_at and obj.created_at and obj.created_at > completed_at:
        return None, None
    marker = _document_marker(obj)
    if not marker:
        return None, None
    return expected_no, url_for(endpoint, id=obj.id, from_result=marker)


def _ai_receipt_result(record):
    """用回执的业务字段重建链接。旧地址不能覆盖单据身份，已保存的创建标记也须相符。"""
    if not record or record.status != 'completed':
        return None
    try:
        data = json.loads(record.response_snapshot or '{}')
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or ('order_no' in data and data['order_no'] != record.draft_no):
        return None
    try:
        previous = parse_qs(urlsplit(data.get('url') or '').query, keep_blank_values=True)
    except (AttributeError, TypeError, ValueError):
        return None
    # 新回执直接核对原创建标记。旧回执只能使用业务字段和当时的记录时间。
    marker = previous.get('from_result')
    deadline = None if marker is not None else (record.completed_at or record.updated_at)
    number, url = _ai_draft_url_if_exists(record.draft_type, record.draft_id, record.draft_no,
                                           completed_at=deadline)
    if not url or (marker is not None and marker != parse_qs(urlsplit(url).query)['from_result']):
        return None
    return {'items': [], **data, 'order_no': number, 'url': url}


def _ai_find_completed_draft_by_external_message_id(user_id, external_message_id, *, on_unavailable=None):
    """同一账号和原消息只能复用它的原结果，不能从失效记录退到另一张单。"""
    ext_id = str(external_message_id or '').strip()
    if not ext_id:
        return None
    records = (
        AIDraftIdempotency.query
        .filter_by(user_id=int(user_id or 0), status='completed')
        .filter(AIDraftIdempotency.business_key.contains('"external_message_id"'))
        .order_by(AIDraftIdempotency.id.desc())
        .yield_per(100)
    )
    for rec in records:
        try:
            bk = json.loads(rec.business_key or '{}')
        except (TypeError, ValueError):
            continue
        if isinstance(bk, dict) and str(bk.get('external_message_id') or '').strip() == ext_id:
            return _ai_receipt_result(rec) or on_unavailable
    return None


def _ai_job_draft(job):
    """未建单返回 None。已建单但无法确认身份时返回空单号和空链接。"""
    if not job:
        return None
    recorded = (job.status == 'draft_created' or job.generated_document_type
                or job.generated_document_id or job.generated_document_no)
    # 只需区分零、一、多份回执。回执与草稿一起提交，任务字段可能稍后才更新。
    receipts = (AIDraftIdempotency.query
                .filter_by(document_job_id=job.id, status='completed')
                .limit(2).all())
    if len(receipts) > 1 or (receipts and receipts[0].user_id != job.user_id):
        return None, None
    if not receipts:
        if not recorded:
            return None
        entry = job.generated_document_type or _ai_document_generated_type(job.document_type)
        return _ai_draft_url_if_exists(entry, job.generated_document_id, job.generated_document_no,
                                       completed_at=job.completed_at or job.updated_at)

    receipt = receipts[0]
    if recorded:
        entry = job.generated_document_type or _ai_document_generated_type(job.document_type)
        if (_AI_DRAFT_MODELS.get(entry) != _AI_DRAFT_MODELS.get(receipt.draft_type)
                or job.generated_document_id != receipt.draft_id or job.generated_document_no != receipt.draft_no):
            return None, None
    draft = _ai_receipt_result(receipt)
    return (draft['order_no'], draft['url']) if draft else (None, None)


def _ai_find_same_content_draft(user_id, doc_type, source_text, exclude_document_job_id=None):
    """纯粘贴文字（无可靠消息 ID）场景下，查找最近已有相同内容的有效草稿（AUD-006）。"""
    norm_text = _ai_normalize_source_text(source_text)
    if not norm_text:
        return None
    # 旧任务只留摘要，不能仅凭相同前缀判定两条长消息相同。重开时回读原任务的完整校验值。
    field = AIDocumentFieldConfirmation
    digest = _source_text_digest(norm_text)
    if exclude_document_job_id and len(source_text) == 500:
        saved = field.query.filter_by(job_id=exclude_document_job_id, field_name='source_text_sha256').first()
        if saved:
            digest = saved.original_value
    target_doc_type = 'sales_out_order' if doc_type == 'sales_out' else (doc_type or '')
    jobs = (
        AIDocumentJob.query
        .filter_by(user_id=int(user_id or 0), status='draft_created')
        .add_columns(field.original_value)
        .outerjoin(field, db.and_(field.job_id == AIDocumentJob.id, field.field_name == 'source_text_sha256'))
        .order_by(AIDocumentJob.id.desc())
        .yield_per(50)
    )
    for job, saved_digest in jobs:
        if exclude_document_job_id and job.id == int(exclude_document_job_id):
            continue
        jtype = 'sales_out_order' if job.document_type == 'sales_out' else (job.document_type or '')
        if target_doc_type and jtype and jtype != target_doc_type:
            continue
        if (saved_digest or _source_text_digest(job.source_text_summary)) != digest:
            continue
        order_no, url = _ai_job_draft(job)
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
    result = _ai_job_draft(job)
    if result is not None:
        return result[1] or ''
    if job and job.confirmation_token:
        return url_for('ai_document_confirm', token=job.confirmation_token)
    return ''
