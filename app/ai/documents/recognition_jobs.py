"""识别任务、明细及尝试记录。读取本次调用的模型设置。"""
# AI_TASK: AI-R08-F01
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101
import json
from ai.documents.confirmation_payloads import _ai_context_purchase_order_id
from ai.documents.constants import _recognized_adjustment_type
from ai.documents.document_confirmation_status import ALL_EVIDENCE_SOURCES
from ai.documents.ocr_fields import _ai_ocr_confidence
from ai.documents.review_evidence import _ai_document_summary_text, _ai_low_confidence_field_names, _source_text_digest
from datetime import datetime
from db import db
from flask import g, has_request_context
from flask_login import current_user
from models.ai import AIDocumentAttempt, AIDocumentFieldConfirmation, AIDocumentItem, AIDocumentJob


# AI document job status flow: uploading -> recognizing -> recognized -> pending_confirmation -> draft_created / failed
AI_DOCUMENT_JOB_STATUSES = ('uploading', 'recognizing', 'recognized', 'pending_confirmation', 'draft_created', 'failed', 'cancelled')
AI_DOCUMENT_JOB_STATUS_LABELS = {
    'uploading': '上传中',
    'recognizing': '识别中',
    'recognized': '已识别',
    'pending_confirmation': '待确认',
    'draft_created': '已生成草稿',
    'failed': '失败',
    'cancelled': '已取消',
}


def _bind_recognition_jobs(*,
        _ai_llm_configured,
        _ai_llm_model):
    def _ai_record_document_job(extracted, source, status, context=None, matched=None, unmatched=None, error_message='', image_path=None, commit_now=True):
        if not has_request_context() or not current_user.is_authenticated:
            return None
        extracted = extracted or {}
        doc_type = str(extracted.get('document_type') or '').strip().lower()
        if doc_type == 'sales_out':
            doc_type = 'sales_out_order'
        job = AIDocumentJob(
            ai_run_id=getattr(g, 'ai_run_id', None),
            user_id=current_user.id,
            source=(source or 'unknown')[:30],
            document_type=doc_type[:40],
            status=(status or 'recognized')[:30],
            supplier=str(extracted.get('supplier') or '')[:100],
            customer=str(extracted.get('customer') or '')[:100],
            order_no=str(extracted.get('order_no') or '')[:100],
            source_text_summary=_ai_document_summary_text(extracted),
            source_purchase_order_id=_ai_context_purchase_order_id(context),
            error_message=(error_message or '')[:500] or None,
            image_path=(image_path or '')[:500] or None,
        )
        db.session.add(job)
        db.session.flush()
        # 任务摘要只保留前 500 字。另存整段原文的校验值和方向，重开确认台不靠截断内容猜测。
        full_text = str(extracted.get('source_text') or extracted.get('ocr_text') or '').strip()
        fields = {}
        if len(full_text) > 500:
            fields['source_text_sha256'] = _source_text_digest(full_text)
        if doc_type == 'adjustment':
            fields['adjustment_type'] = _recognized_adjustment_type(full_text, extracted.get('adjustment_type'))
        for name, value in fields.items():
            db.session.add(AIDocumentFieldConfirmation(
                job_id=job.id, field_name=name, original_value=value, confirmation_status='pending',
                evidence_source=source if source in ALL_EVIDENCE_SOURCES else 'manual',
            ))
        g.ai_document_created = True
        matched_count = len(matched or [])
        unmatched_count = len(unmatched or [])
        db.session.add(AIDocumentAttempt(
            job_id=job.id,
            attempt_no=1,
            source=(source or 'unknown')[:30],
            model=_ai_llm_model(purpose='vision' if source in ('vision', 'image', 'ocr') else 'document')[:100] if _ai_llm_configured() else 'local-rules',
            prompt_version='legacy-v1',
            status=(status or 'recognized')[:30],
            item_count=matched_count + unmatched_count,
            matched_count=matched_count,
            unmatched_count=unmatched_count,
            error_message=(error_message or '')[:500] or None,
            completed_at=datetime.now(),
        ))

        line_no = 1
        for row in matched or []:
            material = row.get('material')
            item = row.get('item') or {}
            db.session.add(AIDocumentItem(
                job_id=job.id,
                line_no=line_no,
                material_id=material.id if material else None,
                raw_text=str(item.get('raw_text') or row.get('raw') or '')[:500],
                code=str(item.get('code') or (material.code if material else ''))[:100],
                name=str(item.get('name') or (material.name if material else ''))[:200],
                spec=str(item.get('spec') or row.get('spec') or '')[:200],
                unit=str(item.get('unit') or (material.unit.name if material and material.unit else ''))[:50],
                quantity=row.get('quantity') or 0,
                confidence=_ai_ocr_confidence(item.get('confidence')),
                match_status='matched',
                match_reason=str(row.get('match_type') or '')[:300],
            ))
            line_no += 1
        for row in unmatched or []:
            item = row.get('item') or {}
            db.session.add(AIDocumentItem(
                job_id=job.id,
                line_no=line_no,
                raw_text=str(item.get('raw_text') or row.get('title') or '')[:500],
                code=str(item.get('code') or '')[:100],
                name=str(item.get('name') or '')[:200],
                spec=str(item.get('spec') or row.get('spec') or '')[:200],
                unit=str(item.get('unit') or '')[:50],
                quantity=row.get('quantity') or 0,
                confidence=_ai_ocr_confidence(item.get('confidence')),
                match_status='unmatched',
                match_reason=str(row.get('meta') or '')[:300],
            ))
            line_no += 1
        # BUG-2026-10-17-011-F05：把低置信度字段写回 job，供 _ai_check_draft_creation_gate 判定
        low_names = _ai_low_confidence_field_names(list(matched or []) + list(unmatched or []))
        job.low_confidence_fields = json.dumps(low_names) if low_names else '[]'
        if commit_now:
            db.session.commit()
        return job


    def _ai_record_document_attempt(job, source, status, matched=None, unmatched=None, error_message=''):
        if not job:
            return None
        attempt_no = (len(job.attempts or []) + 1) if job.id else 1
        matched_count = len(matched or [])
        unmatched_count = len(unmatched or [])
        attempt = AIDocumentAttempt(
            job_id=job.id,
            attempt_no=attempt_no,
            source=(source or job.source or 'unknown')[:30],
            model=_ai_llm_model(purpose='vision' if source in ('vision', 'image', 'ocr') else 'document')[:100] if _ai_llm_configured() else 'local-rules',
            prompt_version='legacy-v1',
            status=(status or 'recognized')[:30],
            item_count=matched_count + unmatched_count,
            matched_count=matched_count,
            unmatched_count=unmatched_count,
            error_message=(error_message or '')[:500] or None,
            completed_at=datetime.now(),
        )
        db.session.add(attempt)
        db.session.commit()
        return attempt

    return _ai_record_document_job, _ai_record_document_attempt
