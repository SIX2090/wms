"""能力检查与请求内审计。业务端点、当前用户和灰度必须在每次调用时判定。"""
# AI_TASK: AI-R17-F01
from datetime import datetime

from flask import current_app as app, g, has_request_context
from flask_login import current_user

from ai.documents.constants import _document_draft_capability
from ai.policies import (
    AI_CAPABILITY_BUSINESS_ENDPOINTS, ai_capability_requires_manual_confirmation,
    is_ai_capability_allowed_for_role,
)
from ai.reply_cards import _ai_manual_confirmation_required_text, _ai_permission_denied_text
from ai.tools.registry import get_ai_tool_spec
from db import db
from models.ai import AIToolCall


def _ai_record_capability_audit(capability, allowed, *, reason='', source='api', stage=''):
    """记录 AI 能力权限判定结果到 AIToolCall。

    AI-R17-F01：扩展记录 user_id/role/denied_reason/source/denied_stage，
    灰度拒绝必须可反查用户/角色/能力/原因/来源/时间，不保存密钥或完整敏感原文。
    """
    if not has_request_context():
        return
    run_id = getattr(g, 'ai_run_id', None)
    if not run_id:
        return
    tool_call = AIToolCall.query.filter_by(
        ai_run_id=run_id,
        tool_name=capability,
    ).first()
    now_value = datetime.now()
    # AI_TASK: AI-R17-F01 用户/角色/来源/原因/阶段
    cur_uid = current_user.id if current_user.is_authenticated else None
    cur_role = current_user.role if current_user.is_authenticated else None
    if not tool_call:
        tool_spec = get_ai_tool_spec(capability)
        tool_call = AIToolCall(
            ai_run_id=run_id,
            tool_name=capability,
            capability=capability,
            risk_level=tool_spec.risk_level if tool_spec else 'read',
            status='authorized' if allowed else 'denied',
            permission_allowed=bool(allowed),
            created_at=now_value,
            completed_at=now_value,
            user_id=cur_uid,
            role=cur_role,
            denied_reason=(reason if not allowed else None),
            source=source or 'api',
            denied_stage=(stage if not allowed else None),
        )
        db.session.add(tool_call)
        return
    tool_call.status = 'authorized' if allowed else 'denied'
    tool_call.permission_allowed = bool(allowed)
    tool_call.completed_at = now_value
    tool_call.user_id = cur_uid or tool_call.user_id
    tool_call.role = cur_role or tool_call.role
    if not allowed:
        tool_call.denied_reason = reason or tool_call.denied_reason
        tool_call.source = source or tool_call.source or 'api'
        tool_call.denied_stage = stage or tool_call.denied_stage
    else:
        tool_call.source = source or tool_call.source or 'api'


def _bind_access(*, _ai_global_enabled, _ai_feature_enabled, _ai_rollout_mode,
                 _ai_allowed_user_ids, _ai_record_rollout_denied_audit, _ai_record_capability_audit):
    def _ai_capability_allowed_by_rollout(capability, role, user_id=None, risk_level=None, source='api', audit=True):
        """AI-R17-F01：按固定权限判定顺序进行灰度判定。

        权限判定顺序固定为：全局开关 → 功能开关 → 角色权限 → 用户白名单 → 风险级别 → 人工确认边界。

        Args:
            capability: AI 能力名。
            role: 用户角色（admin 直通）。
            user_id: 用户 ID（allowlist 模式必填，None 视为未登录）。
            risk_level: 风险级别（None 时从工具规范读取）。
            source: 请求来源（api/page/agent/background），用于审计。

        Returns:
            bool：是否允许。
        """
        # AI_TASK: AI-R17-F01
        from ai.ops.rollout_control import evaluate_rollout_access
        if risk_level is None:
            spec = get_ai_tool_spec(capability)
            risk_level = spec.risk_level if spec else 'read'
        decision = evaluate_rollout_access(
            capability=capability,
            role=role,
            user_id=user_id,
            risk_level=risk_level,
            mode=_ai_rollout_mode(),
            allowed_user_ids=_ai_allowed_user_ids(),
            global_enabled=_ai_global_enabled(),
        )
        # 被拒绝时写灰度拒绝审计（不阻塞主流程，仅记录）
        if audit and not decision.allowed and has_request_context():
            try:
                _ai_record_rollout_denied_audit(decision, source)
            except Exception as exc:  # noqa: BLE001
                app.logger.warning(f'AI-R17-F01 写灰度拒绝审计失败: {exc}')
        return decision.allowed

    def _ai_capability_allowed(capability, *, source='api', audit=True):
        """AI-R17-F01：能力权限判定主流程。

        权限判定顺序固定为：全局开关 → 功能开关 → 角色权限 → 用户白名单 → 风险级别 → 人工确认边界。
        """
        if not current_user.is_authenticated:
            return False
        spec = get_ai_tool_spec(capability)
        business_endpoint = AI_CAPABILITY_BUSINESS_ENDPOINTS.get(capability)
        if not business_endpoint:
            if audit:
                _ai_record_capability_audit(capability, False, reason='未配置业务端点', source=source, stage='flag')
            return False
        business_view = app.view_functions.get(business_endpoint)
        if business_view is None:
            if audit:
                _ai_record_capability_audit(capability, False, reason='业务端点视图缺失', source=source, stage='flag')
            return False
        business_roles = getattr(business_view, '_required_roles', None)
        allowed = is_ai_capability_allowed_for_role(
            capability,
            current_user.role,
            business_roles=business_roles,
        )
        if allowed and not _ai_global_enabled():
            allowed = False
            if audit:
                _ai_record_capability_audit(capability, False, reason='AI 功能总开关已关闭', source=source, stage='global')
            return False
        if allowed:
            # AI-R17-F01：传 user_id + source，由 rollout_control 按固定顺序判定并写灰度拒绝审计
            rollout_ok = _ai_capability_allowed_by_rollout(
                capability,
                current_user.role,
                user_id=current_user.id,
                risk_level=(spec.risk_level if spec else 'read'),
                source=source,
                audit=audit,
            )
            if not rollout_ok:
                if audit:
                    _ai_record_capability_audit(capability, False, reason='灰度判定拒绝', source=source, stage='allowlist')
                return False
        if allowed and spec and spec.risk_level == 'draft' and not _ai_feature_enabled('ai_feature_drafts_enabled', True):
            allowed = False
            if audit:
                _ai_record_capability_audit(capability, False, reason='草稿开关已关闭', source=source, stage='risk')
            return False
        if allowed and capability.endswith('_agent') and not _ai_feature_enabled('ai_feature_agents_enabled', True):
            allowed = False
            if audit:
                _ai_record_capability_audit(capability, False, reason='Agent 开关已关闭', source=source, stage='risk')
            return False
        if audit:
            _ai_record_capability_audit(capability, allowed, source=source)
        return allowed

    return _ai_capability_allowed_by_rollout, _ai_capability_allowed


def _bind_draft_access(_ai_capability_allowed):
    def _ai_draft_execution_allowed(capability, manual_confirmation=False):
        if not _ai_capability_allowed(capability):
            return False, _ai_permission_denied_text(capability)
        if ai_capability_requires_manual_confirmation(capability) and not manual_confirmation:
            return False, _ai_manual_confirmation_required_text(capability)
        return True, None

    def _ai_document_confirm_allowed(doc_type):
        doc_type = (doc_type or '').strip()
        if doc_type == 'sales_out':
            doc_type = 'sales_out_order'
        capability = _document_draft_capability(doc_type)
        return bool(capability and _ai_capability_allowed(capability))

    return _ai_draft_execution_allowed, _ai_document_confirm_allowed
