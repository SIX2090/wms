"""AI-R08-F02 仅管理人工确认令牌和任务引用。"""
# AI_TASK: AI-R08-F02
import secrets

from flask import session, url_for

from ai.documents.confirmation_payloads import _ai_confirmation_payload
from ai.documents.draft_references import _ai_generated_document_ref
from ai.documents.field_confirmations import _ai_update_document_job


def _ai_mark_document_job_draft_created(job_id, doc_type, draft):
    generated_type, generated_id, generated_no = _ai_generated_document_ref(doc_type, draft)
    _ai_update_document_job(
        job_id,
        'draft_created',
        generated_document_type=generated_type,
        generated_document_id=generated_id,
        generated_document_no=generated_no,
    )


def _ai_store_document_confirmation(extracted, context=None, document_job_id=None):
    payload = _ai_confirmation_payload(extracted, context, document_job_id)
    token = secrets.token_urlsafe(12)
    pending = session.get('_ai_document_confirmations') or {}
    pending[token] = payload
    # Keep the session small and bounded.
    for key in list(pending.keys())[:-8]:
        pending.pop(key, None)
    session['_ai_document_confirmations'] = pending
    session.modified = True
    _ai_update_document_job(document_job_id, 'pending_confirmation', confirmation_token=token)
    return token, payload


def _ai_confirmation_action(extracted, context=None, document_job_id=None):
    token, payload = _ai_store_document_confirmation(extracted, context, document_job_id)
    return {
        'label': '确认识别结果',
        'url': url_for('ai_document_confirm', token=token),
        'payload': payload,
    }
