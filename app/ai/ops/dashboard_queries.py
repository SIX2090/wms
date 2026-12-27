"""AI-C15 监控统计与上线检查。复用已登记的备份来源，仅查询文件元数据。"""
from ai.ops.acceptance_queries import _launch_check_results
from ai.ops.assistant_status import _status
from ai.ops.monitor import _ai_percentile
from ai.ops.rollout_runtime import _ai_feature_enabled, _ai_global_enabled, _ai_rollout_mode
from datetime import datetime, timedelta
from db import db
from flask import current_app
from models.ai import AIAgentTask, AIDocumentFeedback, AIDocumentJob, AIRun, AIToolCall
from pathlib import Path
from sqlalchemy import func


def _ai_ops_metrics(window_hours=168):
    now_value = datetime.now()
    cutoff = now_value - timedelta(hours=window_hours)
    runs = AIRun.query.filter(AIRun.started_at >= cutoff).order_by(AIRun.started_at.desc()).all()
    total = len(runs)
    completed = sum(1 for run in runs if run.status == 'completed')
    failed = sum(1 for run in runs if run.status == 'failed')
    running = sum(1 for run in runs if run.status == 'running')
    durations = [run.duration_ms for run in runs if run.duration_ms is not None]
    tool_rows = (
        db.session.query(AIToolCall.tool_name, func.count(AIToolCall.id))
        .filter(AIToolCall.created_at >= cutoff)
        .group_by(AIToolCall.tool_name)
        .order_by(func.count(AIToolCall.id).desc())
        .limit(12)
        .all()
    )
    denied_tools = AIToolCall.query.filter(
        AIToolCall.created_at >= cutoff,
        AIToolCall.permission_allowed.is_(False),
    ).count()
    unauthorized_success = AIToolCall.query.filter(
        AIToolCall.created_at >= cutoff,
        AIToolCall.permission_allowed.is_(False),
        AIToolCall.status.in_(('completed', 'success', 'authorized')),
    ).count()
    document_total = AIDocumentJob.query.filter(AIDocumentJob.created_at >= cutoff).count()
    document_drafts = AIDocumentJob.query.filter(
        AIDocumentJob.created_at >= cutoff,
        AIDocumentJob.status == 'draft_created',
    ).count()
    feedback_total = AIDocumentFeedback.query.filter(AIDocumentFeedback.created_at >= cutoff).count()
    agent_total = AIAgentTask.query.filter(AIAgentTask.created_at >= cutoff).count()
    local_only = _status().local_only()
    return {
        'window_hours': window_hours,
        'total': total,
        'completed': completed,
        'failed': failed,
        'running': running,
        'success_rate': round(completed / total * 100, 1) if total else 100.0,
        'avg_ms': int(sum(durations) / len(durations)) if durations else 0,
        'p95_ms': _ai_percentile(durations, 0.95),
        'tool_rows': tool_rows,
        'denied_tools': denied_tools,
        'unauthorized_success': unauthorized_success,
        'document_total': document_total,
        'document_drafts': document_drafts,
        'draft_conversion_rate': round(document_drafts / document_total * 100, 1) if document_total else 0.0,
        'feedback_total': feedback_total,
        'agent_total': agent_total,
        'global_enabled': _ai_global_enabled(),
        'rollout_mode': _ai_rollout_mode(),
        'drafts_enabled': _ai_feature_enabled('ai_feature_drafts_enabled', True),
        'agents_enabled': _ai_feature_enabled('ai_feature_agents_enabled', True),
        'vision_enabled': _ai_feature_enabled('ai_feature_vision_enabled', True),
        'local_only': local_only,
        'llm_configured': _status().configured(),
        'model': _status().model(purpose='text'),
        'generated_at': now_value,
    }


def _bind_backup_listing(paths):
    def _ai_registered_backup_files():
        """Use the same registered backup sources and exclusions as backup management."""
        from backup_catalog import get_backup_sources, list_backup_files
        sources = get_backup_sources(paths.backup_directory())
        entries, _warnings = list_backup_files(sources, (paths.sqlite_path(),))
        entries.sort(key=lambda entry: entry['created_at'], reverse=True)
        return [Path(sources[entry['source']]['directory']) / entry['filename'] for entry in entries]

    return _ai_registered_backup_files


def _ai_prelaunch_checks():
    from core import settings

    return _launch_check_results(
        definitions=settings.SYSTEM_SETTING_DEFINITIONS, registered_backups=_status().backups,
        metrics=_ai_ops_metrics, resolve_path=current_app.extensions['wms_maintenance_paths'].sqlite_path,
    )
