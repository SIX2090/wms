"""AI-R14 到期数据查询、清理日志及清理事务"""
import logging
import os
from ai.ops.quality_queries import _parse_iso_cutoff
from datetime import datetime
from db import db
from models import User
from models.ai import (
    AICleanupLog,
    AIDocumentAttempt,
    AIDocumentJob,
    AIDraftIdempotency,
    AIFieldFeedback,
    AIRun,
    AIToolCall,
)
from ai.models import AIConfirmation, AIFeedback, AIMessage
from models.ai import (
    AIAgentTask, AIDocumentFeedback, AIDocumentFieldConfirmation, AIDocumentItem,
    AIRequestIdempotency,
)

_logger = logging.getLogger('app')


# AI-R14: AI 数据保留、脱敏和清理任务
AI_CLEANUP_LOG_CATEGORIES = ('conversations', 'images', 'tasks', 'feedback', 'audit')


def _ai_dr_query_expired(category: str, cutoff_iso: str):
    """AI-R14 查询过期记录。返回 list[DataRecord]。

    按类别查询创建时间早于 cutoff 的记录，并判断业务关联和关键标记。
    验收1：不得误删业务草稿、确认记录和必要审计。
    """
    from ai.ops.data_retention import DataRecord
    try:
        cutoff = _parse_iso_cutoff(cutoff_iso)
        if cutoff is None:
            return []
        records: list[DataRecord] = []

        if category == 'conversations':
            # AI 对话/运行记录（AIRun）
            rows = AIRun.query.filter(AIRun.started_at < cutoff).all()
            for row in rows:
                # 业务关联：是否关联已完成的草稿幂等记录
                has_link = AIDraftIdempotency.query.filter_by(
                    ai_run_id=row.id, status='completed'
                ).first() is not None
                records.append(DataRecord(
                    id=row.id, category=category,
                    created_at=row.started_at.isoformat() if row.started_at else '',
                    is_critical=False,
                    content_preview=(row.endpoint or '')[:80],
                    has_business_link=has_link,
                ))
        elif category == 'images':
            # AI 图片识别尝试（AIDocumentAttempt）
            rows = AIDocumentAttempt.query.filter(AIDocumentAttempt.created_at < cutoff).all()
            for row in rows:
                # 业务关联：所属文档任务是否已生成草稿
                has_link = False
                if row.job_id:
                    job = AIDocumentJob.query.get(row.job_id)
                    if job and job.status == 'draft_created':
                        has_link = True
                records.append(DataRecord(
                    id=row.id, category=category,
                    created_at=row.created_at.isoformat() if row.created_at else '',
                    is_critical=False,
                    content_preview=(row.source or '')[:80],
                    has_business_link=has_link,
                ))
        elif category == 'tasks':
            # AI 文档任务（AIDocumentJob）
            rows = AIDocumentJob.query.filter(AIDocumentJob.created_at < cutoff).all()
            for row in rows:
                # 业务关联：已生成草稿的任务不清理
                has_link = row.status == 'draft_created'
                records.append(DataRecord(
                    id=row.id, category=category,
                    created_at=row.created_at.isoformat() if row.created_at else '',
                    is_critical=False,
                    content_preview=(row.source or '')[:80],
                    has_business_link=has_link,
                ))
        elif category == 'feedback':
            # AI 字段反馈（AIFieldFeedback）
            rows = AIFieldFeedback.query.filter(AIFieldFeedback.created_at < cutoff).all()
            for row in rows:
                records.append(DataRecord(
                    id=row.id, category=category,
                    created_at=row.created_at.isoformat() if row.created_at else '',
                    is_critical=False,
                    content_preview=(row.field_name or '')[:80],
                    has_business_link=False,
                ))
        elif category == 'audit':
            # AI 审计日志（AIToolCall）
            rows = AIToolCall.query.filter(AIToolCall.created_at < cutoff).all()
            for row in rows:
                # 关键审计：写操作（risk_level != read）或关联草稿幂等记录
                is_critical = (row.risk_level or 'read') != 'read'
                if not is_critical and row.ai_run_id:
                    is_critical = AIDraftIdempotency.query.filter_by(
                        ai_run_id=row.ai_run_id
                    ).first() is not None
                records.append(DataRecord(
                    id=row.id, category=category,
                    created_at=row.created_at.isoformat() if row.created_at else '',
                    is_critical=is_critical,
                    content_preview=(row.tool_name or '')[:80],
                    has_business_link=False,
                ))
        return records
    except Exception as exc:  # noqa: BLE001
        _logger.warning(f'AI-R14 查询过期记录异常: {exc}')
        return []


def _ai_dr_resolve_system_executor_id():
    """返回系统自动任务的归属执行人 id（BUG-2026-09-04-001）。

    每日自动清理预览等后台任务没有真实登录用户；历史实现写 executed_by=0，
    而 ai_cleanup_log.executed_by 是 user.id 的非空外键，0 无对应行 →
    sqlite3.IntegrityError FOREIGN KEY constraint failed（日志每日 02:00 复现）。
    归属规则：优先 WMS_BOOTSTRAP_USERNAME/admin 账号（固定系统管理人），
    不存在时取最小 id 用户；库中无任何用户时返回 None（调用方跳过落库并告警）。
    """
    username = (os.environ.get('WMS_BOOTSTRAP_USERNAME') or 'admin').strip() or 'admin'
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User.query.order_by(User.id.asc()).first()
    return user.id if user is not None else None


def _ai_dr_save_log(log_entry) -> 'CleanupLogEntry':
    """AI-R14 保存清理日志。

    BUG-2026-09-04-001：executed_by 必须指向真实 user.id。入参为 0/负数/不存在的
    用户时（系统自动任务易误传 0）解析系统归属账号兜底；无账号可归时跳过落库并
    告警，不再让外键异常刷日志。
    """
    executor_id = int(log_entry.executed_by or 0)
    if executor_id <= 0 or db.session.get(User, executor_id) is None:
        executor_id = _ai_dr_resolve_system_executor_id()
        if executor_id is None:
            _logger.warning(
                'AI-R14 保存清理日志跳过：无可用执行人（log_id=%s, executed_by=%s）',
                log_entry.log_id, log_entry.executed_by)
            return log_entry
    try:
        row = AICleanupLog(
            log_id=log_entry.log_id,
            executed_by=executor_id,
            categories=','.join(log_entry.categories),
            dry_run=log_entry.dry_run,
            deleted_count=log_entry.deleted_count,
            kept_count=log_entry.kept_count,
            exempt_count=log_entry.exempt_count,
            protected_count=log_entry.protected_count,
            failed_count=log_entry.failed_count,
            cutoff_date=log_entry.cutoff_date,
            executed_at=datetime.now(),
            notes=log_entry.notes or '',
        )
        db.session.add(row)
        db.session.commit()
        return log_entry
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        _logger.warning(f'AI-R14 保存清理日志异常: {exc}')
        return log_entry


def _ai_dr_query_logs(limit: int = 50):
    """AI-R14 查询清理日志历史。返回 list[CleanupLogEntry]。"""
    from ai.ops.data_retention import CleanupLogEntry
    try:
        rows = AICleanupLog.query.order_by(
            AICleanupLog.executed_at.desc()
        ).limit(max(1, min(int(limit or 50), 500))).all()
        return [
            CleanupLogEntry(
                log_id=row.log_id,
                executed_by=row.executed_by,
                categories=tuple(c.strip() for c in (row.categories or '').split(',') if c.strip()),
                dry_run=bool(row.dry_run),
                deleted_count=row.deleted_count or 0,
                kept_count=row.kept_count or 0,
                exempt_count=row.exempt_count or 0,
                protected_count=row.protected_count or 0,
                failed_count=row.failed_count or 0,
                cutoff_date=row.cutoff_date or '',
                executed_at=row.executed_at.isoformat() if row.executed_at else '',
                notes=row.notes or '',
            )
            for row in rows
        ]
    except Exception as exc:  # noqa: BLE001
        _logger.warning(f'AI-R14 查询清理日志异常: {exc}')
        return []


def _ai_dr_delete_records(category: str, ids: list) -> int:
    """AI-R14 删除记录（PC-P1-18：先清理/解绑子表外键，避免 SQLite/PG 外键约束失败与孤儿行）。"""
    if not ids:
        return 0
    try:
        deleted = 0
        if category == 'conversations':
            tc_ids = [
                row[0] for row in db.session.query(AIToolCall.id)
                .filter(AIToolCall.ai_run_id.in_(ids)).all()
            ]
            if tc_ids:
                AIDraftIdempotency.query.filter(
                    AIDraftIdempotency.ai_tool_call_id.in_(tc_ids)
                ).update({AIDraftIdempotency.ai_tool_call_id: None}, synchronize_session=False)
            AIToolCall.query.filter(AIToolCall.ai_run_id.in_(ids)).delete(synchronize_session=False)
            AIFeedback.query.filter(AIFeedback.ai_run_id.in_(ids)).delete(synchronize_session=False)
            for ref_cls in (AIMessage, AIConfirmation):
                ref_cls.query.filter(ref_cls.ai_run_id.in_(ids)).update(
                    {ref_cls.ai_run_id: None}, synchronize_session=False
                )
            for ref_model in (AIRequestIdempotency, AIDraftIdempotency, AIFieldFeedback, AIDocumentJob, AIAgentTask):
                ref_model.query.filter(ref_model.ai_run_id.in_(ids)).update(
                    {ref_model.ai_run_id: None}, synchronize_session=False
                )
            deleted = AIRun.query.filter(AIRun.id.in_(ids)).delete(synchronize_session=False)
        elif category == 'images':
            deleted = AIDocumentAttempt.query.filter(AIDocumentAttempt.id.in_(ids)).delete(synchronize_session=False)
        elif category == 'tasks':
            for child_model in (AIDocumentFieldConfirmation, AIDocumentItem, AIDocumentAttempt, AIDocumentFeedback):
                child_model.query.filter(child_model.job_id.in_(ids)).delete(synchronize_session=False)
            deleted = AIDocumentJob.query.filter(AIDocumentJob.id.in_(ids)).delete(synchronize_session=False)
        elif category == 'feedback':
            deleted = AIFieldFeedback.query.filter(AIFieldFeedback.id.in_(ids)).delete(synchronize_session=False)
        elif category == 'audit':
            AIDraftIdempotency.query.filter(
                AIDraftIdempotency.ai_tool_call_id.in_(ids)
            ).update({AIDraftIdempotency.ai_tool_call_id: None}, synchronize_session=False)
            deleted = AIToolCall.query.filter(AIToolCall.id.in_(ids)).delete(synchronize_session=False)
        db.session.commit()
        return int(deleted or 0)
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        logging.getLogger('app').warning(f'AI-R14 删除记录异常: {exc}')
        return 0
