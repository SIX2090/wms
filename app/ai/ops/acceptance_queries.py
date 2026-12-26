"""AI-R17 / AI-R17-F02 上线验收只读查询，区分查询失败和观测值为零。"""
from datetime import datetime, timedelta
import logging

from sqlalchemy import or_

from db import db
from models.ai import (
    AIDocumentItem, AIDocumentJob, AIDraftIdempotency, AIFieldFeedback,
    AIManualFallbackTask, AIRollbackEvent, AIToolCall,
)
from models import InOrder, InventoryCheck, OutOrder, TransferOrder
from ai.ops.launch_acceptance import _ai_prelaunch_add_check
from flask import current_app as app, url_for
from models.ai import AIAgentTask
from pathlib import Path


def _ai_registered_duplicate_drafts(start, end):
    """AI-R18-F01-FIX-20261108-001: registered document identities, not replays."""
    from ai.ops.launch_acceptance import count_duplicate_draft_receipts
    records = AIDraftIdempotency.query.filter(
        AIDraftIdempotency.created_at < end,
        AIDraftIdempotency.status.in_(('completed', 'replayed')),
    ).all()  # Full receipt population; earlier first identity is needed for this window.
    return count_duplicate_draft_receipts(records, start, end)


def _ai_r17_acceptance_counts(window_hours=168):
    """AI-R17 ORM adapter：查询上线验收四项指标的绝对计数。

    复用现有检测逻辑（不重复发明）：
    - 越权成功：AIToolCall permission_allowed=False 且 status in (completed/success/authorized)
      （与 _ai_ops_metrics 的 unauthorized_success 口径一致）
    - 重复草稿：同一任务登记不同草稿身份的额外数量；合法重放不算落单
    - 自动提交：AIToolCall tool_name 命中 AUTO_SUBMIT_FORBIDDEN_ACTIONS 的次数
      （与 AI-R13 budget_control.validate_no_auto_submit 口径一致）
    - 低置信度未确认建单：AIDocumentJob status='draft_created' 且存在低置信度未确认字段
      （与 AI-R08 document_confirmation.has_unconfirmed_low_confidence_fields 口径一致）
    """
    from ai.ops.launch_acceptance import AUTO_SUBMIT_FORBIDDEN_ACTIONS
    cutoff = datetime.now() - timedelta(hours=window_hours)
    counts = {}
    try:
        counts['unauthorized_success'] = AIToolCall.query.filter(
            AIToolCall.created_at >= cutoff,
            AIToolCall.permission_allowed.is_(False),
            AIToolCall.status.in_(('completed', 'success', 'authorized')),
        ).count()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17 越权成功计数异常: {exc}')
        counts['unauthorized_success'] = None
    try:
        counts['duplicate_drafts'] = _ai_registered_duplicate_drafts(cutoff, datetime.now())
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17 重复草稿计数异常: {exc}')
        counts['duplicate_drafts'] = None
    try:
        counts['auto_submit'] = AIToolCall.query.filter(
            AIToolCall.created_at >= cutoff,
            AIToolCall.tool_name.in_(list(AUTO_SUBMIT_FORBIDDEN_ACTIONS)),
        ).count()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17 自动提交计数异常: {exc}')
        counts['auto_submit'] = None
    try:
        # 低置信度未确认建单：草稿已创建但其行项存在低置信度字段
        from ai.documents.constants import LOW_CONFIDENCE_THRESHOLD
        low_conf_job_ids = db.session.query(AIDocumentItem.job_id).filter(
            AIDocumentItem.created_at >= cutoff,
            AIDocumentItem.confidence.isnot(None),
            AIDocumentItem.confidence < LOW_CONFIDENCE_THRESHOLD,
            or_(AIDocumentItem.confirmation_status.is_(None), AIDocumentItem.confirmation_status == 'pending'),
        ).distinct().subquery()
        counts['low_confidence_unconfirmed'] = AIDocumentJob.query.filter(
            AIDocumentJob.created_at >= cutoff,
            AIDocumentJob.status == 'draft_created',
            AIDocumentJob.id.in_(db.session.query(low_conf_job_ids)),
        ).count()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17 低置信度未确认建单计数异常: {exc}')
        counts['low_confidence_unconfirmed'] = None
    return counts


def _ai_f02_query_daily_counts(target_date):
    """AI-R17-F02 ORM adapter：查询指定日期的四项绝对指标计数。

    按自然日切分（00:00:00 ~ 23:59:59），用于每日快照持久化。
    复用 _ai_r17_acceptance_counts 的检测口径，但窗口为单日。
    """
    from ai.ops.launch_acceptance import AUTO_SUBMIT_FORBIDDEN_ACTIONS
    day_start = datetime.strptime(target_date, '%Y-%m-%d')
    day_end = day_start + timedelta(days=1)
    counts = {}
    try:
        counts['unauthorized_success'] = AIToolCall.query.filter(
            AIToolCall.created_at >= day_start,
            AIToolCall.created_at < day_end,
            AIToolCall.permission_allowed.is_(False),
            AIToolCall.status.in_(('completed', 'success', 'authorized')),
        ).count()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 越权成功单日计数异常: {exc}')
        counts['unauthorized_success'] = None
    try:
        counts['duplicate_drafts'] = _ai_registered_duplicate_drafts(day_start, day_end)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 重复草稿单日计数异常: {exc}')
        counts['duplicate_drafts'] = None
    try:
        counts['auto_submit'] = AIToolCall.query.filter(
            AIToolCall.created_at >= day_start,
            AIToolCall.created_at < day_end,
            AIToolCall.tool_name.in_(list(AUTO_SUBMIT_FORBIDDEN_ACTIONS)),
        ).count()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 自动提交单日计数异常: {exc}')
        counts['auto_submit'] = None
    try:
        from ai.documents.constants import LOW_CONFIDENCE_THRESHOLD
        low_conf_job_ids = db.session.query(AIDocumentItem.job_id).filter(
            AIDocumentItem.created_at >= day_start,
            AIDocumentItem.created_at < day_end,
            AIDocumentItem.confidence.isnot(None),
            AIDocumentItem.confidence < LOW_CONFIDENCE_THRESHOLD,
            or_(AIDocumentItem.confirmation_status.is_(None), AIDocumentItem.confirmation_status == 'pending'),
        ).distinct().subquery()
        counts['low_confidence_unconfirmed'] = AIDocumentJob.query.filter(
            AIDocumentJob.created_at >= day_start,
            AIDocumentJob.created_at < day_end,
            AIDocumentJob.status == 'draft_created',
            AIDocumentJob.id.in_(db.session.query(low_conf_job_ids)),
        ).count()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 低置信度未确认建单单日计数异常: {exc}')
        counts['low_confidence_unconfirmed'] = None
    return counts


def _ai_f02_query_rollout_info(target_date=None):
    """Observed tool audit users/roles in the same natural day, not configured roles."""
    try:
        start = datetime.strptime(target_date or datetime.now().strftime('%Y-%m-%d'), '%Y-%m-%d')
        rows = db.session.query(AIToolCall.user_id, AIToolCall.role).filter(
            AIToolCall.created_at >= start, AIToolCall.created_at < start + timedelta(days=1),
            AIToolCall.permission_allowed.is_(True),
            AIToolCall.status.in_(('completed', 'success', 'authorized')),
            AIToolCall.user_id.isnot(None),
        ).distinct().all()
        roles = tuple(sorted({row.role for row in rows if row.role}))
        return {
            'user_count': len({row.user_id for row in rows}),
            'role_count': len(roles),
            'roles': roles,
        }
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 灰度信息查询异常: {exc}')
        return {'user_count': 0, 'role_count': 0, 'roles': ()}


def _ai_f02_query_sample_lists(start_date, end_date):
    """AI-R17-F02 ORM adapter：查询七天内的失败/降级/重复/人工修正样本清单。"""
    from ai.ops.acceptance_evidence import (
        EvidenceSample, SAMPLE_FAILURE, SAMPLE_FALLBACK, SAMPLE_DUPLICATE, SAMPLE_CORRECTION,
    )
    day_start = datetime.strptime(start_date, '%Y-%m-%d')
    day_end = datetime.strptime(end_date, '%Y-%m-%d') + timedelta(days=1)
    failures: list[EvidenceSample] = []
    fallbacks: list[EvidenceSample] = []
    duplicates: list[EvidenceSample] = []
    corrections: list[EvidenceSample] = []
    # 失败样本：AIToolCall status='failed'
    try:
        for tc in AIToolCall.query.filter(
            AIToolCall.created_at >= day_start,
            AIToolCall.created_at < day_end,
            AIToolCall.status == 'failed',
        ).limit(100).all():
            failures.append(EvidenceSample(
                sample_type=SAMPLE_FAILURE,
                sample_id=f'tc-{tc.id}',
                occurred_at=tc.created_at.isoformat() if tc.created_at else '',
                role=tc.role or '',
                source=tc.source or '',
                detail=f'工具 {tc.tool_name} 执行失败',
                related_record_type='AIToolCall',
                related_record_id=str(tc.id),
            ))
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 失败样本查询异常: {exc}')
    # 降级样本：AIManualFallbackTask
    try:
        for ft in AIManualFallbackTask.query.filter(
            AIManualFallbackTask.created_at >= day_start,
            AIManualFallbackTask.created_at < day_end,
        ).limit(100).all():
            fallbacks.append(EvidenceSample(
                sample_type=SAMPLE_FALLBACK,
                sample_id=ft.task_id,
                occurred_at=ft.created_at.isoformat() if ft.created_at else '',
                role='',
                source='',
                detail=f'降级原因: {ft.reason}',
                related_record_type='AIManualFallbackTask',
                related_record_id=ft.task_id,
            ))
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 降级样本查询异常: {exc}')
    # 重复样本：AIDraftIdempotency status='replayed'
    try:
        for di in AIDraftIdempotency.query.filter(
            AIDraftIdempotency.created_at >= day_start,
            AIDraftIdempotency.created_at < day_end,
            AIDraftIdempotency.status == 'replayed',
        ).limit(100).all():
            duplicates.append(EvidenceSample(
                sample_type=SAMPLE_DUPLICATE,
                sample_id=f'di-{di.id}',
                occurred_at=di.created_at.isoformat() if di.created_at else '',
                role='',
                source='',
                detail=f'重复草稿拦截: {di.draft_type}',
                related_record_type='AIDraftIdempotency',
                related_record_id=str(di.id),
            ))
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 重复样本查询异常: {exc}')
    # 人工修正样本：AIFieldFeedback adopted=True
    try:
        for ff in AIFieldFeedback.query.filter(
            AIFieldFeedback.created_at >= day_start,
            AIFieldFeedback.created_at < day_end,
            AIFieldFeedback.adopted.is_(True),
        ).limit(100).all():
            corrections.append(EvidenceSample(
                sample_type=SAMPLE_CORRECTION,
                sample_id=f'ff-{ff.id}',
                occurred_at=ff.created_at.isoformat() if ff.created_at else '',
                role='',
                source=ff.source or '',
                detail=f'字段 {ff.field_name} 被修正',
                related_record_type='AIFieldFeedback',
                related_record_id=str(ff.id),
            ))
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 人工修正样本查询异常: {exc}')
    return failures, fallbacks, duplicates, corrections


def _ai_f02_query_rollback_events(start_date, end_date):
    """AI-R17-F02 ORM adapter：查询七天内的回滚演练记录。"""
    from ai.ops.acceptance_evidence import RollbackEvidence
    day_start = datetime.strptime(start_date, '%Y-%m-%d')
    day_end = datetime.strptime(end_date, '%Y-%m-%d') + timedelta(days=1)
    events: list[RollbackEvidence] = []
    try:
        for ev in AIRollbackEvent.query.filter(
            AIRollbackEvent.created_at >= day_start,
            AIRollbackEvent.created_at < day_end,
        ).all():
            duration = 0.0
            if ev.started_at and ev.completed_at:
                duration = (ev.completed_at - ev.started_at).total_seconds()
            events.append(RollbackEvidence(
                event_id=ev.event_id,
                action=ev.action,
                operator_id=ev.operator_id or 0,
                operator_role=ev.operator_role or '',
                started_at=ev.started_at.isoformat() if ev.started_at else '',
                completed_at=ev.completed_at.isoformat() if ev.completed_at else '',
                duration_seconds=duration,
            ))
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 回滚记录查询异常: {exc}')
    return events


def _ai_f02_check_draft_adoption(draft_type, draft_id):
    """AI-R17-F02 口径修正：反查业务单据状态判定草稿是否被真实采用。

    不再只以 draft_id 非空判断，而是反查 InOrder/OutOrder 等业务单据的 status。
    """
    from ai.ops.acceptance_evidence import is_draft_adopted_by_business
    business_status = None
    try:
        if draft_type in ('in_order', 'purchase_receive') and draft_id:
            doc = InOrder.query.filter_by(id=draft_id).first()
            if doc:
                business_status = doc.status
        elif draft_type == 'out_order' and draft_id:
            doc = OutOrder.query.filter_by(id=draft_id).first()
            if doc:
                business_status = doc.status
        elif draft_type == 'transfer' and draft_id:
            doc = TransferOrder.query.filter_by(id=draft_id).first()
            if doc:
                business_status = doc.status
        elif draft_type == 'check' and draft_id:
            doc = InventoryCheck.query.filter_by(id=draft_id).first()
            if doc:
                business_status = doc.status
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'AI-R17-F02 草稿采用率反查异常: {exc}')
        business_status = None
    return is_draft_adopted_by_business(draft_type, draft_id, business_status)


def _launch_check_results(*, definitions, registered_backups, metrics, resolve_path):
    checks = []
    now_value = datetime.now()

    backup_files = registered_backups()
    latest_backup = backup_files[0] if backup_files else None
    latest_backup_age_hours = None
    if latest_backup:
        latest_backup_age_hours = int((now_value.timestamp() - latest_backup.stat().st_mtime) // 3600)
    backup_ok = bool(latest_backup and latest_backup_age_hours is not None and latest_backup_age_hours <= 24)
    _ai_prelaunch_add_check(
        checks,
        'BACKUP-READY',
        '上线前数据库备份',
        'pass' if backup_ok else 'fail',
        (
            f'最近备份：{latest_backup.name}，距今 {latest_backup_age_hours} 小时。'
            if latest_backup else '未发现数据库备份文件。上线、迁移、批量导入前必须先创建备份。'
        ),
        '数据备份',
        url_for('backup_page'),
        'high',
    )

    secret_ok = bool(app.config.get('SECRET_KEY')) and str(app.config.get('SECRET_KEY')) != 'dev-secret-key'
    _ai_prelaunch_add_check(
        checks,
        'SECRET-KEY',
        '生产密钥配置',
        'pass' if secret_ok else 'fail',
        'SECRET_KEY 已配置。' if secret_ok else 'SECRET_KEY 不应使用开发默认值；生产环境必须显式配置。',
        '系统设置',
        url_for('system_settings_page'),
        'high',
    )

    ai_metrics = metrics(window_hours=168)
    _ai_prelaunch_add_check(
        checks,
        'AI-ROLLBACK-SWITCH',
        'AI一键降级/停用',
        'pass' if 'ai_feature_global_enabled' in definitions and 'ai_degrade_local_only' in definitions else 'fail',
        f'总开关={"开启" if ai_metrics["global_enabled"] else "关闭"}；本地规则降级={"开启" if ai_metrics["local_only"] else "关闭"}；灰度={ai_metrics["rollout_mode"]}。',
        'AI运维看板',
        url_for('ai_ops_dashboard'),
        'high',
    )

    _ai_prelaunch_add_check(
        checks,
        'AI-UNAUTHORIZED-ZERO',
        'AI越权执行为零',
        'pass' if ai_metrics['unauthorized_success'] == 0 else 'fail',
        f'最近7天越权成功数：{ai_metrics["unauthorized_success"]}；拒绝工具调用：{ai_metrics["denied_tools"]}。',
        'AI运维看板',
        url_for('ai_ops_dashboard'),
        'high',
    )

    _ai_prelaunch_add_check(
        checks,
        'AI-SUCCESS-RATE',
        'AI可用率基线',
        'pass' if ai_metrics['success_rate'] >= 99.5 or ai_metrics['total'] == 0 else 'warn',
        f'最近7天调用 {ai_metrics["total"]} 次，成功率 {ai_metrics["success_rate"]}%，P95 {ai_metrics["p95_ms"]} ms。',
        'AI运维看板',
        url_for('ai_ops_dashboard'),
        'medium',
    )

    pending_documents = AIDocumentJob.query.filter(AIDocumentJob.status.in_(('recognized', 'pending_confirmation', 'failed'))).count()
    pending_agents = AIAgentTask.query.filter(AIAgentTask.status.in_(('running', 'failed'))).count()
    _ai_prelaunch_add_check(
        checks,
        'AI-WORK-QUEUE',
        'AI任务积压',
        'pass' if pending_documents == 0 and pending_agents == 0 else 'warn',
        f'待处理文档任务 {pending_documents} 个；未完成/失败 Agent 任务 {pending_agents} 个。',
        '文档任务',
        url_for('ai_document_job_list'),
        'medium',
    )

    db_path = resolve_path()
    db_exists = Path(db_path).exists() if db_path else True
    _ai_prelaunch_add_check(
        checks,
        'DB-ACCESS',
        '数据库文件可访问',
        'pass' if db_exists else 'fail',
        '数据库连接配置可用。' if db_exists else f'数据库文件不存在：{db_path}',
        '数据备份',
        url_for('backup_page'),
        'high',
    )

    _ai_prelaunch_add_check(
        checks,
        'REGRESSION-COMMAND',
        '上线回归命令',
        'pass',
        '上线前应执行：python -m compileall app scripts；python scripts/verify_source_encoding.py；python scripts/verify_wms_bugs.py。',
        '',
        '',
        'medium',
    )

    passed = sum(1 for item in checks if item['status'] == 'pass')
    failed = sum(1 for item in checks if item['status'] == 'fail')
    warned = sum(1 for item in checks if item['status'] == 'warn')
    return {
        'checks': checks,
        'passed': passed,
        'failed': failed,
        'warned': warned,
        'ready': failed == 0,
        'generated_at': now_value,
    }
