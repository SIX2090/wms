"""AI-R13 分离并发锁、重试和人工确认记录的持久化"""
import logging
from datetime import datetime
from sqlalchemy.orm import Session
from db import db
from models.ai import AIAgentHumanConfirmation, AIAgentRetryRecord, AIAgentRunLock

_logger = logging.getLogger('app')


# AI-R13: Agent 预算、取消、熔断和并发控制
AI_AGENT_LOCK_STATUSES = ('held', 'released', 'expired')
AI_AGENT_HUMAN_CONFIRM_STATUSES = ('waiting_human', 'confirmed', 'rejected')


# AI_TASK: AI-R13  子修复 AI-R13-F01 本地验证中
def _ai_bc_acquire_lock(concurrency_key: str, run_id: str, locked_until_iso: str) -> bool:
    """AI-R13 获取并发互斥锁。"""
    try:
        locked_until = datetime.fromisoformat(locked_until_iso)
        # 单独拥有事务，SQLite 在查询前取得写锁，避免两个请求同时查到空集。
        with Session(db.engine) as session:
            connection = session.connection()
            if connection.dialect.name == 'sqlite':
                connection.exec_driver_sql('BEGIN IMMEDIATE')
            # 释放同 key 过期或同 run_id 的旧锁
            old_locks = session.query(AIAgentRunLock).filter_by(
                concurrency_key=concurrency_key, status='held'
            ).all()
            now = datetime.now()
            for old in old_locks:
                if old.holder_run_id == run_id or (old.locked_until and old.locked_until < now):
                    old.status = 'released'
                    old.released_at = now
            # 检查是否仍被其他 run 持有
            active = session.query(AIAgentRunLock).filter_by(
                concurrency_key=concurrency_key, status='held'
            ).filter(AIAgentRunLock.locked_until > now).first()
            if active is not None and active.holder_run_id != run_id:
                return False
            # 插入新锁
            lock = AIAgentRunLock(
                concurrency_key=concurrency_key,
                holder_run_id=run_id,
                locked_until=locked_until,
                acquired_at=now,
                status='held',
            )
            session.add(lock)
            session.commit()
            return True
    except Exception:
        _logger.warning('AI-R13 获取并发锁异常')
        return False


def _ai_bc_release_lock(concurrency_key: str, run_id: str) -> bool:
    """AI-R13 释放并发互斥锁。"""
    try:
        locks = AIAgentRunLock.query.filter_by(
            concurrency_key=concurrency_key, holder_run_id=run_id, status='held'
        ).all()
        now = datetime.now()
        for lock in locks:
            lock.status = 'released'
            lock.released_at = now
        db.session.commit()
        return True
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        _logger.warning(f'AI-R13 释放并发锁异常: {exc}')
        return False


def _ai_bc_query_lock(concurrency_key: str):
    """AI-R13 查询并发锁。返回 ConcurrencyLock 或 None。"""
    try:
        from ai.agents.budget_control import ConcurrencyLock
        now = datetime.now()
        lock = AIAgentRunLock.query.filter_by(
            concurrency_key=concurrency_key, status='held'
        ).filter(AIAgentRunLock.locked_until > now).first()
        if lock is None:
            return None
        return ConcurrencyLock(
            key=lock.concurrency_key,
            holder_run_id=lock.holder_run_id,
            locked_until=lock.locked_until.isoformat() if lock.locked_until else '',
            acquired_at=lock.acquired_at.isoformat() if lock.acquired_at else '',
        )
    except Exception as exc:  # noqa: BLE001
        _logger.warning(f'AI-R13 查询并发锁异常: {exc}')
        return None


def _ai_bc_save_retry_record(record) -> 'RetryRecord':
    """AI-R13 保存重试记录（保留原证据）。"""
    import json as _json
    try:
        row = AIAgentRetryRecord(
            retry_id=record.retry_id,
            original_run_id=record.original_run_id,
            retry_run_id=record.retry_run_id,
            retry_reason=record.retry_reason,
            original_evidence=_json.dumps(record.original_evidence, ensure_ascii=False),
            retry_count=record.retry_count,
            created_at=datetime.now(),
        )
        db.session.add(row)
        db.session.commit()
        return record
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        _logger.warning(f'AI-R13 保存重试记录异常: {exc}')
        return record


def _ai_bc_query_retry_records(original_run_id: str):
    """AI-R13 查询重试历史。返回 list[RetryRecord]。"""
    import json as _json
    from ai.agents.budget_control import RetryRecord
    try:
        rows = AIAgentRetryRecord.query.filter_by(
            original_run_id=original_run_id
        ).order_by(AIAgentRetryRecord.created_at.desc()).all()
        records = []
        for row in rows:
            try:
                evidence = _json.loads(row.original_evidence) if row.original_evidence else {}
            except Exception:
                evidence = {}
            records.append(RetryRecord(
                retry_id=row.retry_id,
                original_run_id=row.original_run_id,
                retry_run_id=row.retry_run_id,
                retry_reason=row.retry_reason or '',
                original_evidence=evidence,
                retry_count=row.retry_count or 1,
                created_at=row.created_at.isoformat() if row.created_at else '',
            ))
        return records
    except Exception as exc:  # noqa: BLE001
        _logger.warning(f'AI-R13 查询重试记录异常: {exc}')
        return []


def _ai_bc_save_human_confirmation(request) -> 'HumanConfirmationRequest':
    """AI-R13 保存人工确认请求。"""
    try:
        row = AIAgentHumanConfirmation(
            run_id=request.run_id,
            step_no=request.step_no,
            action=request.action,
            target_type=request.target_type,
            target_id=request.target_id,
            reason=request.reason,
            created_at=datetime.now(),
            status='waiting_human',
        )
        db.session.add(row)
        db.session.commit()
        return request
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        _logger.warning(f'AI-R13 保存人工确认请求异常: {exc}')
        return request


def _ai_bc_update_human_confirmation(run_id: str, decision: str):
    """AI-R13 更新人工确认请求状态。返回更新后的 HumanConfirmationRequest 或 None。"""
    from ai.agents.budget_control import HumanConfirmationRequest, STATUS_WAITING_HUMAN
    try:
        rows = AIAgentHumanConfirmation.query.filter_by(
            run_id=run_id, status='waiting_human'
        ).order_by(AIAgentHumanConfirmation.created_at.desc()).all()
        if not rows:
            return None
        row = rows[0]
        row.status = decision  # 'confirmed' 或 'rejected'
        row.decided_at = datetime.now()
        db.session.commit()
        return HumanConfirmationRequest(
            run_id=row.run_id,
            step_no=row.step_no,
            action=row.action,
            target_type=row.target_type,
            target_id=row.target_id,
            reason=row.reason or '',
            created_at=row.created_at.isoformat() if row.created_at else '',
            status=decision,
        )
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        _logger.warning(f'AI-R13 更新人工确认请求异常: {exc}')
        return None


def _ai_bc_query_human_confirmation(run_id: str):
    """AI-R13 查询人工确认请求。返回 HumanConfirmationRequest 或 None。"""
    from ai.agents.budget_control import HumanConfirmationRequest
    try:
        row = AIAgentHumanConfirmation.query.filter_by(
            run_id=run_id
        ).order_by(AIAgentHumanConfirmation.created_at.desc()).first()
        if row is None:
            return None
        return HumanConfirmationRequest(
            run_id=row.run_id,
            step_no=row.step_no,
            action=row.action,
            target_type=row.target_type,
            target_id=row.target_id,
            reason=row.reason or '',
            created_at=row.created_at.isoformat() if row.created_at else '',
            status=row.status or 'waiting_human',
        )
    except Exception as exc:  # noqa: BLE001
        _logger.warning(f'AI-R13 查询人工确认请求异常: {exc}')
        return None
