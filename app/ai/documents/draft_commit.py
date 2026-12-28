"""草稿和幂等回执同事务完成，失去租约时回滚。"""
# AI_TASK: AI-R01
from ai.draft_idempotency import get_ai_draft_idempotency_service as _ai_draft_idempotency
from db import db


def _ai_commit_draft_with_idempotency(slot, *, draft_type, draft_id, draft_no, response):
    """将业务草稿与幂等完成回执在同一次数据库事务中原子提交（AUD-006）。

    若租约在建单期间被新请求接管，立即回滚本请求草稿并返回新请求的 replay（若已完成）。
    """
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
        return replay, None
    return None, '该草稿请求已被新请求接管，请勿重复提交'
