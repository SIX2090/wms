"""核对识别结果、权限和同源回放。只出示人工确认入口。"""
# AI_TASK: AI-R08-F01
from ai.contracts import _ai_extract_external_message_id
from ai.documents.confirmation_payloads import _ai_context_purchase_order_id
from ai.documents.constants import AI_DOC_TYPE_LABELS, _document_draft_capability
from ai.documents.draft_references import (
    _AI_REVIEW_DRAFT,
    _ai_find_completed_draft_by_external_message_id,
    _ai_find_same_content_draft,
)
from ai.documents.matching import _ai_match_extracted_items
from ai.documents.review_evidence import _recognition_review_response
from ai.reply_cards import _ai_json_response, _ai_permission_denied_response
from flask_login import current_user


def _bind_extracted_draft(*,
        _ai_capability_allowed,
        _ai_record_document_job,
        _ai_confirmation_action):
    def _ai_create_draft_from_extracted(extracted, source='text', context=None):
        if not extracted or not isinstance(extracted, dict):
            return None
        doc_type = str(extracted.get('document_type') or '').strip().lower()
        if doc_type == 'sales_out':
            doc_type = 'sales_out_order'
        if doc_type not in AI_DOC_TYPE_LABELS:
            return None
        capability = _document_draft_capability(doc_type)
        if not capability or not _ai_capability_allowed(capability):
            return _ai_permission_denied_response(capability or 'document_draft')
        external_message_id = _ai_extract_external_message_id(context) or (extracted.get('external_message_id') or '').strip() or None
        if external_message_id:
            replayed = _ai_find_completed_draft_by_external_message_id(
                current_user.id, external_message_id, on_unavailable=_AI_REVIEW_DRAFT)
            if replayed == _AI_REVIEW_DRAFT:
                return _ai_json_response(_AI_REVIEW_DRAFT, [], [])
            if replayed:
                return _ai_json_response(
                    f'该通知（消息标识 {external_message_id}）此前已生成草稿 {replayed["order_no"]}，已为您返回原草稿，未重复建单。',
                    [{
                        'title': f'原草稿 {replayed["order_no"]}',
                        'meta': '同一条到货通知重复/补传，自动复用原草稿',
                        'url': replayed['url'],
                    }],
                    [{'label': f'查看原草稿（{replayed["order_no"]}）', 'url': replayed['url']}],
                )
        po_id = _ai_context_purchase_order_id(context)
        matched, unmatched = _ai_match_extracted_items(extracted.get('items') or [], purchase_order_id=po_id)
        document_status = 'pending_confirmation' if unmatched or not matched else 'recognized'
        document_job = _ai_record_document_job(
            extracted,
            source,
            document_status,
            context,
            matched=matched,
            unmatched=unmatched,
        )
        document_job_id = document_job.id if document_job else None
        same_content_draft = None
        if not external_message_id:
            same_content_draft = _ai_find_same_content_draft(
                current_user.id, doc_type, extracted.get('source_text') or '',
                exclude_document_job_id=document_job_id,
            )
        confirm_action = _ai_confirmation_action(extracted, context, document_job_id)
        return _recognition_review_response(extracted, source, matched, unmatched, confirm_action, same_content_draft)

    return _ai_create_draft_from_extracted
