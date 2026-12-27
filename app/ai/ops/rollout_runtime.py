"""读取当前灰度配置并暂存拒绝审计，提交或回滚仍由调用方负责。"""
# AI_TASK: AI-R17-F01
# AI_TASK: AI-MOB-MEDIA-FIX-20261216-001
from flask import g

from core.settings import get_system_setting, get_system_setting_bool
from db import db
from models.ai import AIRolloutAudit, AIToolCall


def _ai_feature_enabled(key, default=True):
    return get_system_setting_bool(key, bool(default))


def _ai_global_enabled():
    return _ai_feature_enabled('ai_feature_global_enabled', True)


def _ai_rollout_mode():
    """AI-R17-F01：返回归一化后的灰度模式（off/allowlist/role/all，默认 off）。

    旧值 admin_only/read_only/read_draft 通过 rollout_control.normalize_mode 自动映射：
    admin_only→off，read_only/read_draft→role，all→all。
    """
    # AI_TASK: AI-R17-F01
    from ai.ops.rollout_control import normalize_mode, DEFAULT_MODE
    raw_mode = get_system_setting('ai_feature_rollout_mode', DEFAULT_MODE)
    return normalize_mode(raw_mode)


def _ai_allowed_user_ids():
    """AI-R17-F01：从系统设置读取灰度白名单用户 ID 列表。"""
    # AI_TASK: AI-R17-F01
    from ai.ops.rollout_control import parse_allowed_user_ids
    raw = get_system_setting('ai_feature_allowed_user_ids', '')
    return parse_allowed_user_ids(raw)


def _ai_record_rollout_denied_audit(decision, source='api'):
    """AI-R17-F01：灰度拒绝写入 AIRolloutAudit 审计表 + AIToolCall.denied_reason。

    F01 要求：灰度拒绝必须记录用户、角色、能力、原因、请求来源和时间，
    不保存密钥或完整敏感原文。
    """
    # AI_TASK: AI-R17-F01
    from ai.ops.rollout_control import build_rollout_audit_record, validate_no_sensitive_in_audit
    import uuid
    audit_id = f'r17f01-{uuid.uuid4().hex[:16]}'
    record = build_rollout_audit_record(
        audit_id=audit_id,
        user_id=decision.user_id,
        role=decision.role,
        capability=decision.capability,
        reason=decision.reason,
        stage=decision.stage,
        source=source,
    )
    # 脱敏校验：审计记录不得包含密钥或敏感原文
    ok, _msg = validate_no_sensitive_in_audit(record)
    if not ok:
        # 降级为通用原因，不写入原始 reason
        record = build_rollout_audit_record(
            audit_id=audit_id,
            user_id=decision.user_id,
            role=decision.role,
            capability=decision.capability,
            reason='灰度拒绝（原因已脱敏）',
            stage=decision.stage,
            source=source,
        )
    audit_row = AIRolloutAudit(
        audit_id=record.audit_id,
        user_id=record.user_id,
        role=record.role,
        capability=record.capability,
        reason=record.reason,
        stage=record.stage,
        source=record.source,
        created_at=record.created_at,
    )
    db.session.add(audit_row)
    # 同时回写最新一次 AIToolCall 的拒绝详情（如有）
    run_id = getattr(g, 'ai_run_id', None)
    if run_id:
        tool_call = AIToolCall.query.filter_by(
            ai_run_id=run_id,
            tool_name=decision.capability,
        ).first()
        if tool_call:
            tool_call.denied_reason = record.reason
            tool_call.denied_stage = record.stage
            tool_call.source = record.source
            tool_call.user_id = decision.user_id or tool_call.user_id
            tool_call.role = decision.role or tool_call.role


def _ai_degrade_local_only():
    return _ai_feature_enabled('ai_degrade_local_only', False)


def _ai_force_fallback():
    """AI-R17-F01：Provider 紧急回滚（降级为人工流程）是否开启。"""
    # AI_TASK: AI-R17-F01
    return _ai_feature_enabled('ai_force_fallback', False)
