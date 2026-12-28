"""草稿和幂等回执同事务完成，失去租约时回滚。"""
# AI_TASK: AI-R01
from ai.documents.draft_references import _AI_REVIEW_DRAFT, _ai_draft_url_if_exists, _ai_receipt_result
from ai.draft_idempotency import get_ai_draft_idempotency_service as _ai_draft_idempotency
from db import db


def _ai_commit_draft_with_idempotency(slot, *, draft_type, draft_id, draft_no, response):
    """将业务草稿与幂等完成回执在同一次数据库事务中原子提交（AUD-006）。

    若租约在建单期间被新请求接管，立即回滚本请求草稿并返回新请求的 replay（若已完成）。
    """
    number, url = _ai_draft_url_if_exists(draft_type, draft_id, draft_no)
    if not url or number != response.get('order_no'):
        db.session.rollback()
        if not _ai_draft_idempotency().fail(slot.record, _AI_REVIEW_DRAFT, expected_updated_at=slot.claim_stamp):
            return _ai_lost_draft_claim(slot)
        return None, _AI_REVIEW_DRAFT
    response['url'] = url
    completed_ok = _ai_draft_idempotency().complete(
        slot.record,
        draft_type=draft_type,
        draft_id=draft_id,
        draft_no=draft_no,
        response=response,
        commit=False,
        expected_updated_at=slot.claim_stamp,
    )
    if not completed_ok:
        db.session.rollback()
        return _ai_lost_draft_claim(slot)
    db.session.commit()
    return response, None


def _ai_lost_draft_claim(slot):
    replay = _ai_draft_idempotency().load_completed_replay(slot.record.id if slot.record else None)
    if replay:
        return _ai_replay_draft(slot.record)
    return None, '该草稿请求已被新请求接管，请勿重复提交'


def _ai_replay_draft(receipt):
    result = _ai_receipt_result(receipt)
    return (result, None) if result else (None, _AI_REVIEW_DRAFT)
