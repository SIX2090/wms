# -*- coding: utf-8 -*-
"""AI-R13 Agent 预算/并发锁/熔断/人工确认/重试安全护栏 与 AI-R14 数据保留清理 12 条管理 API 路由（零 app 依赖）。

从 app/app.py 迁出 12 条高内聚运维与安全护栏接口及 _ai_data_retention_config 辅助函数，
保持原 URL、HTTP 方法、扁平 endpoint 名称、角色权限边界与全部兼容响应字段不变，
并为 4 条数据清理/保留 POST 路由补齐 Pydantic BaseModel 输入校验。
"""
from __future__ import annotations

from datetime import datetime as _std_datetime
from typing import Any

from flask import jsonify, request
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict

from core.settings import get_system_setting, set_system_setting
from db import db
from utils import parse_int_value, require_role


class DataCleanupPreviewInput(BaseModel):
    model_config = ConfigDict(extra='ignore')
    policies: list[dict[str, Any]] | None = None
    categories: list[str] | None = None
    now_iso: str | None = None


class DataCleanupExecuteInput(BaseModel):
    model_config = ConfigDict(extra='ignore')
    categories: list[str] | None = None
    now_iso: str | None = None


class DataRetentionConfigInput(BaseModel):
    model_config = ConfigDict(extra='ignore')
    conversations_days: Any = None
    images_days: Any = None
    tasks_days: Any = None
    feedback_days: Any = None
    audit_days: Any = None


class DataRetentionValidateInput(BaseModel):
    model_config = ConfigDict(extra='ignore')
    categories: list[str] | None = None
    now_iso: str | None = None
    log_text: str | None = None


def _validate_optional_json(model_cls):
    raw = request.get_json(silent=True)
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError('请求体必须为 JSON 对象')
    return model_cls.model_validate(raw)


def _ai_data_retention_config(dry_run=True):
    """构建 AI 数据保留配置：优先读取 SystemSetting 中管理员保存的值，缺省回退默认。

    持久化键：ai_retention_<category>_days（如 ai_retention_conversations_days）。
    """
    from ai.ops.data_retention import (
        CATEGORY_AUDIT as _DR_AUDIT,
        DEFAULT_RETENTION_DAYS as _DR_DEFAULT_DAYS,
        RetentionConfig,
        RetentionPolicy,
    )
    policies = []
    for category, default_days in _DR_DEFAULT_DAYS.items():
        raw = get_system_setting(f'ai_retention_{category}_days', '')
        try:
            days = int(raw) if raw not in ('', None) else int(default_days)
        except (TypeError, ValueError):
            days = int(default_days)
        if days < 0 or (days == 0 and category != _DR_AUDIT):
            days = int(default_days)
        policies.append(RetentionPolicy(
            category=category,
            retention_days=days,
            critical_exempt=(category == _DR_AUDIT),
            description=f'{category} 保留 {days if days > 0 else "永久"} 天',
        ))
    return RetentionConfig(policies=tuple(policies), dry_run=dry_run, enabled=True)


def register_ai_ops_control_routes(
    app,
    *,
    get_datetime=None,
    acquire_lock=None,
    query_lock=None,
    release_lock=None,
    save_human_confirmation=None,
    update_human_confirmation=None,
    query_human_confirmation=None,
    save_retry_record=None,
    query_retry_records=None,
    query_expired=None,
    delete_records=None,
    save_cleanup_log=None,
    query_cleanup_logs=None,
    retention_config_fn=None,
):
    """在目标 Flask 应用上注册 12 条 AI Agent 安全护栏与数据保留管理路由，沿用扁平端点名。"""
    dt_cls_getter = get_datetime or (lambda: _std_datetime)
    get_retention_cfg = retention_config_fn or _ai_data_retention_config

    # 默认内存占位适配器（仅当离线单测未注入持久化回调时启用）
    _mem_locks: dict[str, Any] = {}
    _mem_confirmations: dict[str, Any] = {}
    _mem_retries: dict[str, list[Any]] = {}
    _mem_cleanup_logs: list[Any] = []

    def _default_acquire_lock(concurrency_key, run_id, locked_until_iso):
        from ai.agents.budget_control import ConcurrencyLock
        existing = _mem_locks.get(concurrency_key)
        if existing is not None and existing.holder_run_id != run_id:
            return False
        _mem_locks[concurrency_key] = ConcurrencyLock(
            key=concurrency_key,
            holder_run_id=run_id,
            locked_until=locked_until_iso,
            acquired_at=dt_cls_getter().now().isoformat(),
        )
        return True

    def _default_query_lock(key):
        return _mem_locks.get(key)

    def _default_release_lock(key, run_id):
        cur = _mem_locks.get(key)
        if cur is not None and getattr(cur, 'holder_run_id', None) == run_id:
            del _mem_locks[key]
            return True
        return False

    def _default_save_conf(req):
        _mem_confirmations[req.run_id] = req
        return req

    def _default_update_conf(run_id, decision):
        cur = _mem_confirmations.get(run_id)
        if cur is None:
            return None
        from dataclasses import replace
        updated = replace(cur, status=decision)
        _mem_confirmations[run_id] = updated
        return updated

    def _default_query_conf(run_id):
        return _mem_confirmations.get(run_id)

    def _default_save_retry(rec):
        _mem_retries.setdefault(rec.original_run_id, []).append(rec)
        return rec

    def _default_query_retry(original_run_id):
        return list(_mem_retries.get(original_run_id, []))

    def _default_query_expired(_category, _cutoff_iso):
        return []

    def _default_delete_records(_category, record_ids):
        return len(record_ids)

    def _default_save_log(log):
        _mem_cleanup_logs.insert(0, log)
        return log

    def _default_query_logs(limit=50):
        return list(_mem_cleanup_logs[:limit])

    acquire_lock_fn = acquire_lock or _default_acquire_lock
    query_lock_fn = query_lock or _default_query_lock
    release_lock_fn = release_lock or _default_release_lock
    save_conf_fn = save_human_confirmation or _default_save_conf
    update_conf_fn = update_human_confirmation or _default_update_conf
    query_conf_fn = query_human_confirmation or _default_query_conf
    save_retry_fn = save_retry_record or _default_save_retry
    query_retry_fn = query_retry_records or _default_query_retry
    query_expired_fn = query_expired or _default_query_expired
    delete_records_fn = delete_records or _default_delete_records
    save_log_fn = save_cleanup_log or _default_save_log
    query_logs_fn = query_cleanup_logs or _default_query_logs

    # ===== AI-R13 Agent 预算、取消、熔断和并发控制 API 端点 =====

    @app.route('/api/ai/agent_budget_check', methods=['POST'])
    @login_required
    def api_ai_agent_budget_check():
        """AI-R13 Agent 预算检查端点。

        校验 max_steps/max_duration/max_tool_calls/deadline；超预算安全停止。
        """
        from pydantic import ValidationError
        from request_input import AgentBudgetCheckInput
        data = request.get_json(silent=True) or {}
        try:
            req = AgentBudgetCheckInput.model_validate(data)
        except ValidationError:
            return jsonify({'status': 'error', 'msg': '请求参数格式不正确'}), 400
        dt_cls = dt_cls_getter()
        try:
            from ai.agents.budget_control import (
                BudgetConfig as _BC_Config,
                check_budget as _bc_check,
                validate_no_infinite_loop as _bc_no_loop,
            )
            config = _BC_Config(
                max_steps=req.max_steps,
                max_duration_seconds=req.max_duration_seconds,
                max_tool_calls=req.max_tool_calls,
                deadline_iso=req.deadline_iso,
                concurrency_key=req.concurrency_key,
            )
            started_at_iso = req.started_at_iso or dt_cls.now().isoformat()
            current_steps = req.current_steps
            current_tool_calls = req.current_tool_calls
            now_iso = req.now_iso or dt_cls.now().isoformat()
            result = _bc_check(
                config,
                current_steps=current_steps,
                started_at_iso=started_at_iso,
                current_tool_calls=current_tool_calls,
                now_iso=now_iso,
            )
            ok_loop, msg_loop = _bc_no_loop(
                config, current_steps, started_at_iso, current_tool_calls, now_iso=now_iso
            )
            return jsonify({
                'status': 'success',
                'budget_check': result.to_dict(),
                'no_infinite_loop': ok_loop,
                'no_infinite_loop_msg': msg_loop,
            })
        except Exception as e:
            app.logger.error(f'AI-R13 预算检查失败: {e}')
            return jsonify({'status': 'error', 'msg': '检查失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/agent_concurrency_lock', methods=['POST'])
    @login_required
    @require_role('admin', 'warehouse', 'purchase')
    def api_ai_agent_concurrency_lock():
        """AI-R13 并发互斥锁端点（acquire/release/query）。

        同 concurrency_key 同时只能有一个 Agent 运行；含 TTL 防死锁。
        """
        from pydantic import ValidationError
        from request_input import AgentConcurrencyLockInput
        data = request.get_json(silent=True) or {}
        try:
            req = AgentConcurrencyLockInput.model_validate(data)
        except ValidationError:
            return jsonify({'status': 'error', 'msg': '请求参数格式不正确'}), 400
        action = (req.action or 'acquire').lower()
        concurrency_key = (req.concurrency_key or '').strip()
        run_id = (req.run_id or '').strip()
        if not concurrency_key or not run_id:
            return jsonify({'status': 'error', 'msg': 'concurrency_key 和 run_id 必填'}), 400
        try:
            from ai.agents.budget_control import (
                BudgetConfig as _BC_Config,
                acquire_concurrency_lock as _bc_acquire,
                release_concurrency_lock as _bc_release,
            )
            config = _BC_Config(concurrency_key=concurrency_key)
            if action == 'acquire':
                ok, lock, msg = _bc_acquire(
                    config, run_id,
                    acquire_fn=acquire_lock_fn,
                    query_fn=query_lock_fn,
                    lock_ttl_seconds=req.lock_ttl_seconds,
                )
                return jsonify({
                    'status': 'success' if ok else 'locked',
                    'acquired': ok,
                    'lock': lock.to_dict() if lock else None,
                    'msg': msg,
                })
            elif action == 'release':
                ok = _bc_release(config, run_id, release_fn=release_lock_fn)
                return jsonify({'status': 'success', 'released': ok})
            else:
                return jsonify({'status': 'error', 'msg': f'未知 action：{action}'}), 400
        except Exception as e:
            app.logger.error(f'AI-R13 并发锁操作失败: {e}')
            return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/agent_circuit_breaker', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_agent_circuit_breaker():
        """AI-R13 Provider 熔断器端点（record/check）。

        连续失败达到阈值触发熔断；冷却期后半开允许试探性调用。
        """
        from pydantic import ValidationError
        from request_input import AgentCircuitBreakerInput
        data = request.get_json(silent=True) or {}
        try:
            req = AgentCircuitBreakerInput.model_validate(data)
        except ValidationError:
            return jsonify({'status': 'error', 'msg': '请求参数格式不正确'}), 400
        action = (req.action or 'check').lower()
        provider_name = (req.provider_name or '').strip()
        if not provider_name:
            return jsonify({'status': 'error', 'msg': 'provider_name 必填'}), 400
        dt_cls = dt_cls_getter()
        try:
            from ai.agents.budget_control import (
                CircuitBreakerState as _BC_Breaker,
                check_circuit_breaker as _bc_check_cb,
                record_provider_call as _bc_record,
            )
            if not hasattr(app, '_ai_circuit_breakers'):
                app._ai_circuit_breakers = {}
            breaker = app._ai_circuit_breakers.get(provider_name)
            if breaker is None:
                breaker = _BC_Breaker(
                    provider_name=provider_name,
                    threshold=req.threshold,
                    cooldown_seconds=req.cooldown_seconds,
                )
            if action == 'record':
                breaker = _bc_record(
                    breaker,
                    success=req.success,
                    failure_reason=req.failure_reason,
                    now_iso=dt_cls.now().isoformat(),
                )
                app._ai_circuit_breakers[provider_name] = breaker
                return jsonify({
                    'status': 'success',
                    'breaker': breaker.to_dict(),
                })
            elif action == 'check':
                result = _bc_check_cb(breaker, now_iso=dt_cls.now().isoformat()) if breaker else None
                return jsonify({
                    'status': 'success',
                    'breaker': breaker.to_dict() if breaker else None,
                    'check': result.to_dict() if result else None,
                })
            else:
                return jsonify({'status': 'error', 'msg': f'未知 action：{action}'}), 400
        except Exception as e:
            app.logger.error(f'AI-R13 熔断器操作失败: {e}')
            return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/agent_human_confirmation', methods=['POST'])
    @login_required
    @require_role('admin', 'warehouse', 'purchase')
    def api_ai_agent_human_confirmation():
        """AI-R13 人工确认请求端点（request/decide/query）。

        自动提交业务单据次数为 0：submit/audit/approve/complete/close/void/delete 必须人工确认。
        """
        from pydantic import ValidationError
        from request_input import AgentHumanConfirmationInput
        data = request.get_json(silent=True) or {}
        try:
            payload = AgentHumanConfirmationInput.model_validate(data)
        except ValidationError:
            return jsonify({'status': 'error', 'msg': '请求参数格式不正确'}), 400
        action = (payload.action or 'request').lower()
        run_id = (payload.run_id or '').strip()
        if not run_id:
            return jsonify({'status': 'error', 'msg': 'run_id 必填'}), 400
        try:
            from ai.agents.budget_control import (
                request_human_confirmation as _bc_request,
                resume_from_human_confirmation as _bc_resume,
                validate_no_auto_submit as _bc_no_submit,
            )
            if action == 'request':
                confirm_action = (payload.confirm_action or '').strip()
                if not confirm_action:
                    return jsonify({'status': 'error', 'msg': 'confirm_action 必填'}), 400
                ok, _msg, _violations = _bc_no_submit([confirm_action])
                if ok:
                    return jsonify({
                        'status': 'error',
                        'msg': f'动作 {confirm_action} 不在禁止列表，无需人工确认',
                    }), 400
                req_obj = _bc_request(
                    run_id=run_id,
                    step_no=payload.step_no,
                    action=confirm_action,
                    target_type=payload.target_type or '',
                    target_id=payload.target_id,
                    reason=payload.reason or '',
                    save_fn=save_conf_fn,
                )
                return jsonify({
                    'status': 'success',
                    'request': req_obj.to_dict(),
                    'msg': '已发起人工确认请求，等待确认',
                })
            elif action == 'decide':
                decision = (payload.decision or '').strip()
                if decision not in ('confirmed', 'rejected'):
                    return jsonify({'status': 'error', 'msg': 'decision 必须是 confirmed 或 rejected'}), 400
                ok, msg, updated = _bc_resume(
                    run_id, decision, update_fn=update_conf_fn
                )
                return jsonify({
                    'status': 'success' if ok else 'rejected',
                    'confirmed': ok,
                    'msg': msg,
                    'request': updated.to_dict() if updated else None,
                })
            elif action == 'query':
                req_obj = query_conf_fn(run_id)
                return jsonify({
                    'status': 'success',
                    'request': req_obj.to_dict() if req_obj else None,
                })
            else:
                return jsonify({'status': 'error', 'msg': f'未知 action：{action}'}), 400
        except Exception as e:
            app.logger.error(f'AI-R13 人工确认操作失败: {e}')
            return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/agent_retry_record', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_agent_retry_record():
        """AI-R13 重试记录端点（create/list）。

        重试保留原证据：原运行步骤结果和工具调用记录必须保留。
        """
        from pydantic import ValidationError
        from request_input import AgentRetryRecordInput
        data = request.get_json(silent=True) or {}
        try:
            req = AgentRetryRecordInput.model_validate(data)
        except ValidationError:
            return jsonify({'status': 'error', 'msg': '请求参数格式不正确'}), 400
        action = (req.action or 'list').lower()
        try:
            from ai.agents.budget_control import (
                create_retry_record as _bc_create_retry,
                list_retry_history as _bc_list_retry,
                validate_retry_preserves_evidence as _bc_validate_retry,
            )
            if action == 'create':
                original_run_id = (req.original_run_id or '').strip()
                retry_run_id = (req.retry_run_id or '').strip()
                if not original_run_id or not retry_run_id:
                    return jsonify({'status': 'error', 'msg': 'original_run_id 和 retry_run_id 必填'}), 400
                original_evidence = req.original_evidence or {}
                record = _bc_create_retry(
                    original_run_id=original_run_id,
                    retry_run_id=retry_run_id,
                    retry_reason=req.retry_reason or '',
                    original_evidence=original_evidence,
                    retry_count=req.retry_count,
                    save_fn=save_retry_fn,
                )
                ok, msg = _bc_validate_retry(record, original_evidence)
                return jsonify({
                    'status': 'success',
                    'record': record.to_dict(),
                    'evidence_preserved': ok,
                    'evidence_msg': msg,
                })
            elif action == 'list':
                original_run_id = (req.original_run_id or '').strip()
                if not original_run_id:
                    return jsonify({'status': 'error', 'msg': 'original_run_id 必填'}), 400
                records = _bc_list_retry(original_run_id, query_fn=query_retry_fn)
                return jsonify({
                    'status': 'success',
                    'original_run_id': original_run_id,
                    'records': [r.to_dict() for r in records],
                    'count': len(records),
                })
            else:
                return jsonify({'status': 'error', 'msg': f'未知 action：{action}'}), 400
        except Exception as e:
            app.logger.error(f'AI-R13 重试记录操作失败: {e}')
            return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/agent_validate_safety', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_agent_validate_safety():
        """AI-R13 安全停止校验端点（一次性校验多项验收）。"""
        from pydantic import ValidationError
        from request_input import AgentValidateSafetyInput
        data = request.get_json(silent=True) or {}
        try:
            req = AgentValidateSafetyInput.model_validate(data)
        except ValidationError:
            return jsonify({'status': 'error', 'msg': '请求参数格式不正确'}), 400
        dt_cls = dt_cls_getter()
        try:
            from ai.agents.budget_control import (
                BudgetConfig as _BC_Config,
                check_budget as _bc_check,
                validate_no_auto_submit as _bc_no_submit,
                validate_no_infinite_loop as _bc_no_loop,
                validate_permission_boundary as _bc_perm,
                validate_safety_stop_on_violation as _bc_safety_stop,
            )
            config = _BC_Config(
                max_steps=req.max_steps,
                max_duration_seconds=req.max_duration_seconds,
                max_tool_calls=req.max_tool_calls,
                deadline_iso=req.deadline_iso,
                concurrency_key=req.concurrency_key,
            )
            started_at_iso = req.started_at_iso or dt_cls.now().isoformat()
            current_steps = req.current_steps
            current_tool_calls = req.current_tool_calls
            now_iso = req.now_iso or dt_cls.now().isoformat()
            budget_result = _bc_check(
                config,
                current_steps=current_steps,
                started_at_iso=started_at_iso,
                current_tool_calls=current_tool_calls,
                now_iso=now_iso,
            )
            ok_loop, msg_loop = _bc_no_loop(
                config, current_steps, started_at_iso, current_tool_calls, now_iso=now_iso
            )
            actions = req.actions or []
            ok_submit, msg_submit, violations = _bc_no_submit(actions)
            was_stopped = req.was_stopped if req.was_stopped is not None else (not budget_result.passed)
            ok_safety, msg_safety = _bc_safety_stop(budget_result, was_stopped)
            user_role = req.user_role or 'admin'
            action_check = (req.action_check or 'read').strip()
            allowed_roles = tuple(req.allowed_roles) if req.allowed_roles is not None else ('admin',)
            ok_perm, msg_perm = _bc_perm(user_role, action_check, allowed_roles)
            return jsonify({
                'status': 'success',
                'budget_check': budget_result.to_dict(),
                'no_infinite_loop': ok_loop,
                'no_infinite_loop_msg': msg_loop,
                'no_auto_submit': ok_submit,
                'no_auto_submit_msg': msg_submit,
                'auto_submit_violations': violations,
                'safety_stop': ok_safety,
                'safety_stop_msg': msg_safety,
                'permission_boundary': ok_perm,
                'permission_boundary_msg': msg_perm,
            })
        except Exception as e:
            app.logger.error(f'AI-R13 安全校验失败: {e}')
            return jsonify({'status': 'error', 'msg': '校验失败，请稍后重试或联系管理员'}), 500

    # ===== AI-R14 数据清理与保留策略 API 端点 =====

    @app.route('/api/ai/data_cleanup_preview', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_data_cleanup_preview():
        """AI-R14 数据清理预览端点（dry_run，不实际删除）。

        返回每条记录的 action：delete/keep/exempt/protected。
        验收1：不得误删业务草稿、确认记录和必要审计。
        """
        from pydantic import ValidationError
        try:
            body = _validate_optional_json(DataCleanupPreviewInput)
        except (ValidationError, ValueError):
            return jsonify({'status': 'error', 'msg': '预览参数格式不正确'}), 400
        dt_cls = dt_cls_getter()
        try:
            from ai.ops.data_retention import (
                ALL_CATEGORIES as _DR_ALL_CATEGORIES,
                preview_cleanup as _dr_preview,
                validate_critical_audit_exempt as _dr_exempt,
                validate_no_business_data_deleted as _dr_no_biz,
            )
            config = get_retention_cfg(dry_run=True)
            if body.policies is not None:
                from ai.ops.data_retention import RetentionConfig, RetentionPolicy
                custom_policies = []
                for p in body.policies:
                    custom_policies.append(RetentionPolicy(
                        category=p.get('category', ''),
                        retention_days=int(p.get('retention_days', 0)),
                        critical_exempt=bool(p.get('critical_exempt', False)),
                        description=p.get('description', ''),
                    ))
                config = RetentionConfig(
                    policies=tuple(custom_policies) or config.policies,
                    dry_run=True,
                    enabled=True,
                )
            categories = body.categories
            if categories:
                categories = tuple(c for c in categories if c in _DR_ALL_CATEGORIES)
            now_iso = body.now_iso or dt_cls.now().isoformat()
            preview = _dr_preview(
                config,
                query_expired=query_expired_fn,
                categories=categories or None,
                now_iso=now_iso,
            )
            ok_biz, msg_biz = _dr_no_biz(preview)
            ok_exempt, msg_exempt = _dr_exempt(preview)
            return jsonify({
                'status': 'success',
                'preview': preview.to_dict(),
                'no_business_data_deleted': ok_biz,
                'no_business_data_msg': msg_biz,
                'critical_audit_exempt': ok_exempt,
                'critical_audit_exempt_msg': msg_exempt,
            })
        except Exception as e:
            app.logger.error(f'AI-R14 清理预览失败: {e}')
            return jsonify({'status': 'error', 'msg': '预览失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/data_cleanup_execute', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_data_cleanup_execute():
        """AI-R14 数据清理执行端点（实际删除，仅 admin）。

        验收1：不得误删业务草稿、确认记录和必要审计。
        执行前先预览，仅删除 action=delete 的记录。
        """
        from pydantic import ValidationError
        try:
            body = _validate_optional_json(DataCleanupExecuteInput)
        except (ValidationError, ValueError):
            return jsonify({'status': 'error', 'msg': '清理参数格式不正确'}), 400
        dt_cls = dt_cls_getter()
        try:
            from ai.ops.data_retention import (
                ALL_CATEGORIES as _DR_ALL_CATEGORIES,
                execute_cleanup as _dr_execute,
                preview_cleanup as _dr_preview,
                validate_critical_audit_exempt as _dr_exempt,
                validate_no_business_data_deleted as _dr_no_biz,
            )
            config = get_retention_cfg(dry_run=False)
            categories = body.categories
            if categories:
                categories = tuple(c for c in categories if c in _DR_ALL_CATEGORIES)
            now_iso = body.now_iso or dt_cls.now().isoformat()
            pre_preview = _dr_preview(
                config, query_expired=query_expired_fn,
                categories=categories or None, now_iso=now_iso,
            )
            ok_biz, msg_biz = _dr_no_biz(pre_preview)
            ok_exempt, msg_exempt = _dr_exempt(pre_preview)
            if not ok_biz or not ok_exempt:
                app.logger.error(
                    f'AI-R14 清理执行被安全校验拦截：biz={ok_biz} exempt={ok_exempt}'
                )
                return jsonify({
                    'status': 'error',
                    'msg': f'安全校验未通过，拒绝执行：{msg_biz}；{msg_exempt}',
                }), 403
            result = _dr_execute(
                config,
                query_expired=query_expired_fn,
                delete_records=delete_records_fn,
                executed_by=current_user.id,
                categories=categories or None,
                now_iso=now_iso,
                save_log=save_log_fn,
            )
            return jsonify({
                'status': 'success' if result.success else 'partial',
                'result': result.to_dict(),
            })
        except Exception as e:
            app.logger.error(f'AI-R14 清理执行失败: {e}')
            return jsonify({'status': 'error', 'msg': '执行失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/data_cleanup_logs', methods=['GET'])
    @login_required
    @require_role('admin')
    def api_ai_data_cleanup_logs():
        """AI-R14 清理日志查询端点。"""
        try:
            limit = parse_int_value(request.args.get('limit'), 50, minimum=1, maximum=500)
            logs = query_logs_fn(limit=limit)
            return jsonify({
                'status': 'success',
                'logs': [log.to_dict() for log in logs],
                'count': len(logs),
            })
        except Exception as e:
            app.logger.error(f'AI-R14 清理日志查询失败: {e}')
            return jsonify({'status': 'error', 'msg': '查询失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/data_retention_config', methods=['GET'])
    @login_required
    @require_role('admin')
    def api_ai_data_retention_config_get():
        """AI-R14 保留策略配置查询端点（返回管理员已保存的配置）。"""
        try:
            from ai.ops.data_retention import (
                ALL_CATEGORIES as _DR_ALL_CATEGORIES,
                DEFAULT_RETENTION_DAYS as _DR_DEFAULT_DAYS,
                PROTECTED_BUSINESS_DATA as _DR_PROTECTED,
                SENSITIVE_FIELDS as _DR_SENSITIVE,
            )
            config = get_retention_cfg(dry_run=True)
            return jsonify({
                'status': 'success',
                'config': config.to_dict(),
                'default_retention_days': dict(_DR_DEFAULT_DAYS),
                'all_categories': list(_DR_ALL_CATEGORIES),
                'protected_business_data': list(_DR_PROTECTED),
                'sensitive_fields': list(_DR_SENSITIVE),
            })
        except Exception as e:
            app.logger.error(f'AI-R14 保留配置查询失败: {e}')
            return jsonify({'status': 'error', 'msg': '查询失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/data_retention_config', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_data_retention_config_post():
        """AI-R14-F01 保留策略配置保存端点（持久化到 SystemSetting）。"""
        from pydantic import ValidationError
        try:
            _validate_optional_json(DataRetentionConfigInput)
        except (ValidationError, ValueError):
            return jsonify({'status': 'error', 'msg': '配置参数格式不正确'}), 400
        data = request.get_json(silent=True) or {}
        try:
            from ai.ops.data_retention import (
                CATEGORY_AUDIT as _DR_AUDIT,
                DEFAULT_RETENTION_DAYS as _DR_DEFAULT_DAYS,
            )
            field_map = {
                'conversations_days': 'conversations',
                'images_days': 'images',
                'tasks_days': 'tasks',
                'feedback_days': 'feedback',
                'audit_days': 'audit',
            }
            parsed: dict[str, int] = {}
            for field, category in field_map.items():
                try:
                    days = int(data.get(field, _DR_DEFAULT_DAYS.get(category, 0)))
                except (TypeError, ValueError):
                    return jsonify({'status': 'error', 'msg': f'{field} 必须是整数'}), 400
                min_ok = 0 if category == _DR_AUDIT else 1
                if days < min_ok:
                    return jsonify({'status': 'error', 'msg': '保留期限必须为正整数（审计可为0表示永久）'}), 400
                parsed[category] = days

            for category, days in parsed.items():
                set_system_setting(f'ai_retention_{category}_days', days)
            db.session.commit()

            app.logger.info(
                'AI-R14-F01 保留配置已持久化：对话=%s天, 图片=%s天, 任务=%s天, 反馈=%s天, 审计=%s天',
                parsed['conversations'], parsed['images'], parsed['tasks'],
                parsed['feedback'], parsed['audit'],
            )

            return jsonify({
                'status': 'success',
                'msg': '配置已保存',
                'config': {
                    'conversations_days': parsed['conversations'],
                    'images_days': parsed['images'],
                    'tasks_days': parsed['tasks'],
                    'feedback_days': parsed['feedback'],
                    'audit_days': parsed['audit'],
                },
            })
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'AI-R14-F01 保留配置保存失败: {e}')
            return jsonify({'status': 'error', 'msg': '保存失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/data_retention_validate', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_data_retention_validate():
        """AI-R14 数据保留安全校验端点（一次性多项验收）。

        验收1：不得误删业务草稿、确认记录和必要审计。
        验收2：日志和导出不得泄露密钥或完整敏感原文。
        """
        from pydantic import ValidationError
        try:
            body = _validate_optional_json(DataRetentionValidateInput)
        except (ValidationError, ValueError):
            return jsonify({'status': 'error', 'msg': '校验参数格式不正确'}), 400
        dt_cls = dt_cls_getter()
        try:
            from ai.ops.data_retention import (
                ALL_CATEGORIES as _DR_ALL_CATEGORIES,
                default_retention_config as _dr_default_config,
                preview_cleanup as _dr_preview,
                sanitize_export_record as _dr_sanitize_export,
                sanitize_log_text as _dr_sanitize_log,
                validate_critical_audit_exempt as _dr_exempt,
                validate_export_sanitized as _dr_export_ok,
                validate_log_sanitized as _dr_log_ok,
                validate_no_business_data_deleted as _dr_no_biz,
            )
            config = _dr_default_config(dry_run=True)
            categories = body.categories
            if categories:
                categories = tuple(c for c in categories if c in _DR_ALL_CATEGORIES)
            now_iso = body.now_iso or dt_cls.now().isoformat()
            preview = _dr_preview(
                config, query_expired=query_expired_fn,
                categories=categories or None, now_iso=now_iso,
            )
            ok_biz, msg_biz = _dr_no_biz(preview)
            ok_exempt, msg_exempt = _dr_exempt(preview)
            export_records = [_dr_sanitize_export(item.record.to_dict()) for item in preview.items]
            ok_export, msg_export = _dr_export_ok(export_records)
            log_text = body.log_text or 'cleanup executed'
            sanitized_log = _dr_sanitize_log(log_text)
            ok_log, msg_log = _dr_log_ok(sanitized_log)
            return jsonify({
                'status': 'success',
                'no_business_data_deleted': ok_biz,
                'no_business_data_msg': msg_biz,
                'critical_audit_exempt': ok_exempt,
                'critical_audit_exempt_msg': msg_exempt,
                'export_sanitized': ok_export,
                'export_sanitized_msg': msg_export,
                'log_sanitized': ok_log,
                'log_sanitized_msg': msg_log,
                'preview_summary': {
                    'to_delete_count': preview.to_delete_count,
                    'to_keep_count': preview.to_keep_count,
                    'exempt_count': preview.exempt_count,
                    'protected_count': preview.protected_count,
                },
            })
        except Exception as e:
            app.logger.error(f'AI-R14 安全校验失败: {e}')
            return jsonify({'status': 'error', 'msg': '校验失败，请稍后重试或联系管理员'}), 500


__all__ = [
    'DataCleanupPreviewInput',
    'DataCleanupExecuteInput',
    'DataRetentionConfigInput',
    'DataRetentionValidateInput',
    '_ai_data_retention_config',
    'register_ai_ops_control_routes',
]
