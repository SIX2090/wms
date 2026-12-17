# -*- coding: utf-8 -*-
# AI_TASK: AI-R17-F01
# AI_TASK: AI-R17-F02
"""AI-R17-F01 灰度发布/一键回滚 与 AI-R17-F02 上线验收证据包管理员 API 路由（零 app 依赖）。

从 app/app.py 迁出 12 条高内聚管理接口（7 条 /api/ai/rollout/* + 5 条 /api/ai/acceptance/*）
及对应 3 个快照/事件辅助函数，保持原 URL、HTTP 方法、扁平 endpoint 名称、
@login_required + @require_role('admin') 权限边界与全部兼容响应字段不变，
并为写路由补齐 Pydantic BaseModel 输入校验。
"""
from __future__ import annotations

from datetime import datetime as _std_datetime, timedelta
import json
from typing import Any
import uuid

from flask import jsonify, request
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict

from core.settings import get_system_setting, set_system_setting
from db import db
from models import (
    AIAcceptanceDailySnapshot,
    AIAcceptanceEvidencePackage,
    AIManualFallbackTask,
    AIRollbackEvent,
    AIRolloutAudit,
)
from utils import parse_int_value, require_role


class RolloutAllowlistInput(BaseModel):
    model_config = ConfigDict(extra='ignore')
    allowed_user_ids: Any = ''
    mode: str | None = None


class RolloutActionInput(BaseModel):
    model_config = ConfigDict(extra='ignore')


class RolloutFallbackHandleInput(BaseModel):
    model_config = ConfigDict(extra='ignore')
    status: Any = 'handled'


class AcceptanceDailySnapshotInput(BaseModel):
    model_config = ConfigDict(extra='ignore')
    date: str | None = None


class AcceptanceGoNoGoInput(BaseModel):
    model_config = ConfigDict(extra='ignore')
    package_id: Any = None
    decision: Any = None
    reason: Any = ''


def _validate_optional_json(model_cls):
    raw = request.get_json(silent=True)
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError('请求体必须为 JSON 对象')
    return model_cls.model_validate(raw)


def _default_api_error(msg, status=400):
    return jsonify({'status': 'error', 'msg': msg}), status


def _default_rollout_mode():
    from ai.ops.rollout_control import normalize_mode
    return normalize_mode(get_system_setting('ai_feature_rollout_mode', 'off'))


def _default_allowed_user_ids():
    from ai.ops.rollout_control import parse_allowed_user_ids
    return parse_allowed_user_ids(get_system_setting('ai_feature_allowed_user_ids', ''))


def _default_global_enabled():
    return str(get_system_setting('ai_feature_global_enabled', '1') or '1').strip() == '1'


def _default_force_fallback():
    return str(get_system_setting('ai_force_fallback', '0') or '0').strip() == '1'


def _ai_r17f01_take_snapshot(
    *,
    get_rollout_mode=None,
    get_allowed_user_ids=None,
    get_global_enabled=None,
    get_force_fallback=None,
):
    """AI-R17-F01：采集当前灰度配置快照（用于一键关闭/恢复）。"""
    # AI_TASK: AI-R17-F01
    from ai.ops.rollout_control import snapshot_rollout
    mode_fn = get_rollout_mode or _default_rollout_mode
    ids_fn = get_allowed_user_ids or _default_allowed_user_ids
    enabled_fn = get_global_enabled or _default_global_enabled
    fallback_fn = get_force_fallback or _default_force_fallback
    return snapshot_rollout(
        mode=mode_fn(),
        allowed_user_ids=ids_fn(),
        global_enabled=enabled_fn(),
        force_fallback=fallback_fn(),
    )


def _ai_r17f01_apply_snapshot(snapshot_dict):
    """AI-R17-F01：把快照值写回 SystemSetting（恢复用）。"""
    # AI_TASK: AI-R17-F01
    set_system_setting('ai_feature_rollout_mode', snapshot_dict.get('mode', 'off'))
    set_system_setting(
        'ai_feature_allowed_user_ids',
        ','.join(str(uid) for uid in snapshot_dict.get('allowed_user_ids', [])),
    )
    set_system_setting('ai_feature_global_enabled', '1' if snapshot_dict.get('global_enabled') else '0')
    set_system_setting('ai_force_fallback', '1' if snapshot_dict.get('force_fallback') else '0')


def _ai_r17f01_record_event(action, previous_snapshot, new_snapshot, started_at, completed_at):
    """AI-R17-F01：写回滚事件到 AIRollbackEvent。"""
    # AI_TASK: AI-R17-F01
    from ai.ops.rollout_control import record_rollback_event
    event_id = f'r17f01-{action}-{uuid.uuid4().hex[:16]}'
    event = record_rollback_event(
        event_id=event_id,
        action=action,
        operator_id=current_user.id,
        operator_role=current_user.role,
        previous_snapshot=previous_snapshot,
        new_snapshot=new_snapshot,
        started_at=started_at,
        completed_at=completed_at,
    )
    row = AIRollbackEvent(
        event_id=event.event_id,
        action=event.action,
        operator_id=event.operator_id,
        operator_role=event.operator_role,
        previous_snapshot=json.dumps(event.previous_snapshot.to_dict(), ensure_ascii=False),
        new_snapshot=json.dumps(event.new_snapshot.to_dict(), ensure_ascii=False),
        started_at=event.started_at,
        completed_at=event.completed_at,
    )
    db.session.add(row)
    return event


def register_ai_rollout_acceptance_routes(
    app,
    *,
    get_datetime=None,
    get_daily_snapshot_model=None,
    get_rollout_mode=None,
    get_allowed_user_ids=None,
    get_global_enabled=None,
    get_force_fallback=None,
    take_snapshot=None,
    apply_snapshot=None,
    record_event=None,
    query_daily_counts=None,
    query_daily_quality=None,
    query_rollout_info=None,
    query_sample_lists=None,
    query_rollback_events=None,
    api_error_fn=None,
):
    """在目标 Flask 应用上注册 12 条 AI 灰度发布与上线验收管理路由，沿用扁平端点名。"""
    dt_cls_getter = get_datetime or (lambda: _std_datetime)
    snap_model_getter = get_daily_snapshot_model or (lambda: AIAcceptanceDailySnapshot)
    mode_fn = get_rollout_mode or _default_rollout_mode
    ids_fn = get_allowed_user_ids or _default_allowed_user_ids
    enabled_fn = get_global_enabled or _default_global_enabled
    fallback_fn = get_force_fallback or _default_force_fallback
    take_snap_fn = take_snapshot or (
        lambda: _ai_r17f01_take_snapshot(
            get_rollout_mode=mode_fn,
            get_allowed_user_ids=ids_fn,
            get_global_enabled=enabled_fn,
            get_force_fallback=fallback_fn,
        )
    )
    apply_snap_fn = apply_snapshot or _ai_r17f01_apply_snapshot
    record_event_fn = record_event or _ai_r17f01_record_event
    err_fn = api_error_fn or _default_api_error

    counts_fn = query_daily_counts or (lambda _d: {
        'unauthorized_success': 0,
        'duplicate_drafts': 0,
        'auto_submit': 0,
        'low_confidence_unconfirmed': 0,
    })
    quality_fn = query_daily_quality or (lambda _d: {})
    rollout_info_fn = query_rollout_info or (lambda _d=None: {'user_count': 0, 'role_count': 0, 'roles': ()})
    samples_fn = query_sample_lists or (lambda _s, _e: ([], [], [], []))
    rollback_events_fn = query_rollback_events or (lambda _s, _e: [])

    @app.route('/api/ai/rollout/status', methods=['GET'])
    # AI_TASK: AI-R17-F01
    @login_required
    @require_role('admin')
    def api_ai_rollout_status():
        """AI-R17-F01：查询当前灰度状态（模式/白名单/全局开关/紧急回滚/最近回滚事件）。"""
        try:
            from ai.ops.rollout_control import VALID_MODES
            recent_shutdown = AIRollbackEvent.query.filter_by(
                action='shutdown',
            ).order_by(AIRollbackEvent.created_at.desc()).first()
            recent_restore = AIRollbackEvent.query.filter_by(
                action='restore',
            ).order_by(AIRollbackEvent.created_at.desc()).first()
            pending_fallback_count = AIManualFallbackTask.query.filter_by(status='pending').count()
            return jsonify({
                'status': 'ok',
                'mode': mode_fn(),
                'valid_modes': list(VALID_MODES),
                'allowed_user_ids': ids_fn(),
                'global_enabled': enabled_fn(),
                'force_fallback': fallback_fn(),
                'recent_shutdown': recent_shutdown.created_at.isoformat() if recent_shutdown else None,
                'recent_restore': recent_restore.created_at.isoformat() if recent_restore else None,
                'pending_fallback_count': pending_fallback_count,
            })
        except Exception as e:
            app.logger.error(f'AI-R17-F01 灰度状态查询失败: {e}')
            return jsonify({'status': 'error', 'msg': '查询失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/rollout/allowlist', methods=['POST'])
    # AI_TASK: AI-R17-F01
    @login_required
    @require_role('admin')
    def api_ai_rollout_allowlist():
        """AI-R17-F01：维护灰度白名单（仅管理员）。

        支持设置白名单用户 ID 列表（逗号分隔）和切换模式。用户被移出白名单后立即生效，
        不依赖重启（_ai_allowed_user_ids 每次实时读取 SystemSetting）。
        """
        from ai.ops.rollout_control import (
            normalize_mode,
            parse_allowed_user_ids,
            validate_admin_only_maintenance,
        )
        from pydantic import ValidationError
        try:
            try:
                body = _validate_optional_json(RolloutAllowlistInput)
            except (ValidationError, ValueError):
                return jsonify({'status': 'error', 'msg': '白名单参数格式不正确'}), 400
            raw_ids = body.allowed_user_ids
            # F01 权限边界：只有 admin 可以维护灰度名单（require_role 已保证，再做防御性校验）
            ok, msg = validate_admin_only_maintenance(current_user.role, 'update_allowlist')
            if not ok:
                return jsonify({'status': 'error', 'msg': msg}), 403
            new_ids = parse_allowed_user_ids(raw_ids)
            set_system_setting('ai_feature_allowed_user_ids', ','.join(str(i) for i in new_ids))
            # 可选：同时切换模式
            if body.mode is not None:
                norm = normalize_mode(str(body.mode))
                set_system_setting('ai_feature_rollout_mode', norm)
            db.session.commit()
            return jsonify({
                'status': 'ok',
                'allowed_user_ids': new_ids,
                'mode': mode_fn(),
            })
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'AI-R17-F01 维护白名单失败: {e}')
            return jsonify({'status': 'error', 'msg': '保存失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/rollout/shutdown', methods=['POST'])
    # AI_TASK: AI-R17-F01
    @login_required
    @require_role('admin')
    def api_ai_rollout_shutdown():
        """AI-R17-F01：一键关闭 AI（关闭全局开关+开启 force_fallback+清空白名单）。

        F01 要求：关闭不得修改业务数据或用户密码，10 分钟内可一键恢复到关闭前快照。
        """
        from ai.ops.rollout_control import (
            ROLLBACK_ACTION_SHUTDOWN,
            validate_admin_only_maintenance,
            validate_no_business_data_modified,
        )
        from pydantic import ValidationError
        dt_cls = dt_cls_getter()
        try:
            try:
                _validate_optional_json(RolloutActionInput)
            except (ValidationError, ValueError):
                return jsonify({'status': 'error', 'msg': '请求参数格式不正确'}), 400
            ok, msg = validate_admin_only_maintenance(current_user.role, 'shutdown')
            if not ok:
                return jsonify({'status': 'error', 'msg': msg}), 403
            started_at = dt_cls.now()
            previous_snapshot = take_snap_fn()
            # 关闭：全局开关=0、force_fallback=1、白名单清空、模式保持原值（恢复时一并还原）
            set_system_setting('ai_feature_global_enabled', '0')
            set_system_setting('ai_force_fallback', '1')
            set_system_setting('ai_feature_allowed_user_ids', '')
            db.session.commit()
            completed_at = dt_cls.now()
            new_snapshot = take_snap_fn()
            event = record_event_fn(
                ROLLBACK_ACTION_SHUTDOWN, previous_snapshot, new_snapshot, started_at, completed_at,
            )
            # 校验：不修改业务数据（shutdown 只动系统设置）
            ok_biz, _biz_msg = validate_no_business_data_modified(event)
            db.session.commit()
            return jsonify({
                'status': 'ok',
                'action': 'shutdown',
                'event_id': event.event_id,
                'previous_snapshot': previous_snapshot.to_dict(),
                'new_snapshot': new_snapshot.to_dict(),
                'duration_seconds': event.duration_seconds,
                'business_data_safe': ok_biz,
                'msg': 'AI 已一键关闭，白名单已清空，Provider 紧急回滚已开启',
            })
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'AI-R17-F01 一键关闭失败: {e}')
            return jsonify({'status': 'error', 'msg': '关闭失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/rollout/restore', methods=['POST'])
    # AI_TASK: AI-R17-F01
    @login_required
    @require_role('admin')
    def api_ai_rollout_restore():
        """AI-R17-F01：一键恢复到关闭前灰度配置（最近一次 shutdown 的 previous_snapshot）。

        F01 要求：10 分钟内关闭 AI 并恢复配置；关闭不修改业务数据或用户密码。
        """
        from ai.ops.rollout_control import (
            DEFAULT_ROLLBACK_MAX_MINUTES,
            ROLLBACK_ACTION_RESTORE,
            RollbackEvent,
            RolloutSnapshot,
            restore_rollout,
            validate_admin_only_maintenance,
            validate_rollback_within_minutes,
        )
        from pydantic import ValidationError
        dt_cls = dt_cls_getter()
        try:
            try:
                _validate_optional_json(RolloutActionInput)
            except (ValidationError, ValueError):
                return jsonify({'status': 'error', 'msg': '请求参数格式不正确'}), 400
            ok, msg = validate_admin_only_maintenance(current_user.role, 'restore')
            if not ok:
                return jsonify({'status': 'error', 'msg': msg}), 403
            # 找到最近一次 shutdown 事件
            last_shutdown_row = AIRollbackEvent.query.filter_by(
                action='shutdown',
            ).order_by(AIRollbackEvent.created_at.desc()).first()
            if not last_shutdown_row:
                return jsonify({'status': 'error', 'msg': '没有可恢复的关闭事件'}), 400
            started_at = dt_cls.now()
            previous_snapshot = take_snap_fn()
            # 恢复到 shutdown 前的配置
            snap_dict = json.loads(last_shutdown_row.previous_snapshot)
            restored_snapshot = RolloutSnapshot(
                mode=snap_dict.get('mode', 'off'),
                allowed_user_ids=list(snap_dict.get('allowed_user_ids', [])),
                global_enabled=bool(snap_dict.get('global_enabled', True)),
                force_fallback=bool(snap_dict.get('force_fallback', False)),
                taken_at=dt_cls.fromisoformat(snap_dict['taken_at']) if snap_dict.get('taken_at') else dt_cls.now(),
            )
            apply_snap_fn(restore_rollout(restored_snapshot))
            db.session.commit()
            completed_at = dt_cls.now()
            new_snapshot = take_snap_fn()
            event = record_event_fn(
                ROLLBACK_ACTION_RESTORE, previous_snapshot, new_snapshot, started_at, completed_at,
            )
            # 时间窗校验：shutdown + restore 是否在 10 分钟内
            shutdown_event = RollbackEvent(
                event_id=last_shutdown_row.event_id,
                action=last_shutdown_row.action,
                operator_id=last_shutdown_row.operator_id,
                operator_role=last_shutdown_row.operator_role,
                previous_snapshot=restored_snapshot,  # 占位，校验函数不读此字段
                new_snapshot=restored_snapshot,
                started_at=last_shutdown_row.started_at,
                completed_at=last_shutdown_row.completed_at,
            )
            within_ok, within_msg = validate_rollback_within_minutes(
                shutdown_event, event, max_minutes=DEFAULT_ROLLBACK_MAX_MINUTES,
            )
            db.session.commit()
            return jsonify({
                'status': 'ok',
                'action': 'restore',
                'event_id': event.event_id,
                'restored_snapshot': restored_snapshot.to_dict(),
                'new_snapshot': new_snapshot.to_dict(),
                'duration_seconds': event.duration_seconds,
                'within_10_minutes': within_ok,
                'rollback_check': within_msg,
                'msg': 'AI 已恢复到关闭前配置',
            })
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'AI-R17-F01 一键恢复失败: {e}')
            return jsonify({'status': 'error', 'msg': '恢复失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/rollout/audit', methods=['GET'])
    # AI_TASK: AI-R17-F01
    @login_required
    @require_role('admin')
    def api_ai_rollout_audit():
        """AI-R17-F01：查询灰度拒绝审计记录（支持按 user_id/capability/stage 筛选）。"""
        try:
            query = AIRolloutAudit.query
            user_id = request.args.get('user_id', type=int)
            if user_id:
                query = query.filter_by(user_id=user_id)
            capability = request.args.get('capability')
            if capability:
                query = query.filter_by(capability=capability)
            stage = request.args.get('stage')
            if stage:
                query = query.filter_by(stage=stage)
            limit = parse_int_value(request.args.get('limit'), 100, minimum=1, maximum=500)
            rows = query.order_by(AIRolloutAudit.created_at.desc()).limit(limit).all()
            return jsonify({
                'status': 'ok',
                'count': len(rows),
                'records': [
                    {
                        'audit_id': r.audit_id,
                        'user_id': r.user_id,
                        'role': r.role,
                        'capability': r.capability,
                        'reason': r.reason,
                        'stage': r.stage,
                        'source': r.source,
                        'created_at': r.created_at.isoformat(),
                    }
                    for r in rows
                ],
            })
        except Exception as e:
            app.logger.error(f'AI-R17-F01 审计查询失败: {e}')
            return jsonify({'status': 'error', 'msg': '查询失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/rollout/fallback_tasks', methods=['GET'])
    # AI_TASK: AI-R17-F01
    @login_required
    @require_role('admin')
    def api_ai_rollout_fallback_tasks():
        """AI-R17-F01：查询人工降级任务（Provider 故障等场景保留的证据）。"""
        try:
            query = AIManualFallbackTask.query
            status = request.args.get('status')
            if status:
                query = query.filter_by(status=status)
            limit = parse_int_value(request.args.get('limit'), 100, minimum=1, maximum=500)
            rows = query.order_by(AIManualFallbackTask.created_at.desc()).limit(limit).all()
            return jsonify({
                'status': 'ok',
                'count': len(rows),
                'tasks': [
                    {
                        'task_id': r.task_id,
                        'original_run_id': r.original_run_id,
                        'reason': r.reason,
                        'preserved_files': json.loads(r.preserved_files) if r.preserved_files else [],
                        'preserved_drafts': json.loads(r.preserved_drafts) if r.preserved_drafts else [],
                        'task_status': r.status,
                        'operator_id': r.operator_id,
                        'handled_at': r.handled_at.isoformat() if r.handled_at else None,
                        'created_at': r.created_at.isoformat(),
                    }
                    for r in rows
                ],
            })
        except Exception as e:
            app.logger.error(f'AI-R17-F01 降级任务查询失败: {e}')
            return jsonify({'status': 'error', 'msg': '查询失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/rollout/fallback_tasks/<task_id>', methods=['POST'])
    # AI_TASK: AI-R17-F01
    @login_required
    @require_role('admin')
    def api_ai_rollout_fallback_task_handle(task_id):
        """AI-R17-F01：处理人工降级任务（标记为 handled/rejected）。"""
        from ai.ops.rollout_control import validate_admin_only_maintenance
        from pydantic import ValidationError
        dt_cls = dt_cls_getter()
        try:
            ok, msg = validate_admin_only_maintenance(current_user.role, 'handle_fallback')
            if not ok:
                return jsonify({'status': 'error', 'msg': msg}), 403
            try:
                body = _validate_optional_json(RolloutFallbackHandleInput)
            except (ValidationError, ValueError):
                return jsonify({'status': 'error', 'msg': '参数格式不正确'}), 400
            new_status = body.status
            if new_status not in ('handled', 'rejected'):
                return jsonify({'status': 'error', 'msg': '状态必须为 handled 或 rejected'}), 400
            row = AIManualFallbackTask.query.filter_by(task_id=task_id).first()
            if not row:
                return jsonify({'status': 'error', 'msg': '降级任务不存在'}), 404
            row.status = new_status
            row.operator_id = current_user.id
            row.handled_at = dt_cls.now()
            db.session.commit()
            return jsonify({
                'status': 'ok',
                'task_id': task_id,
                'new_status': new_status,
                'operator_id': row.operator_id,
            })
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'AI-R17-F01 处理降级任务失败: {e}')
            return jsonify({'status': 'error', 'msg': '处理失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/acceptance/daily_snapshot', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_acceptance_daily_snapshot():
        """AI-R17-F02：采集当日验收指标快照（持久化到 AIAcceptanceDailySnapshot）。

        采集指定日期（默认今天）的四项绝对指标+七项质量指标+灰度信息，持久化为每日快照。
        """
        from ai.ops.acceptance_evidence import build_daily_snapshot
        from pydantic import ValidationError
        # AI_TASK: AI-R17-F02
        dt_cls = dt_cls_getter()
        snap_model = snap_model_getter()
        try:
            try:
                body = _validate_optional_json(AcceptanceDailySnapshotInput)
            except (ValidationError, ValueError):
                return jsonify({'status': 'error', 'msg': '日期格式错误，请稍后重试或联系管理员'}), 400
            target_date = body.date or dt_cls.now().strftime('%Y-%m-%d')
            # 校验日期格式
            dt_cls.strptime(target_date, '%Y-%m-%d')
            # 采集绝对指标
            absolute_counts = counts_fn(target_date)
            # 采集质量指标
            quality_metrics = quality_fn(target_date)
            # 采集灰度信息
            try:
                rollout_info = rollout_info_fn(target_date)
            except TypeError:
                rollout_info = rollout_info_fn()
            # 构造快照
            snapshot = build_daily_snapshot(
                snapshot_date=target_date,
                absolute_counts=absolute_counts,
                quality_metrics=quality_metrics,
                rollout_user_count=rollout_info['user_count'],
                rollout_role_count=rollout_info['role_count'],
                rollout_roles=rollout_info['roles'],
                window_hours=24,
                filter_applied={
                    'date': target_date,
                    'source': 'daily_snapshot',
                    'time_start': target_date + 'T00:00:00',
                    'time_end_exclusive': (dt_cls.strptime(target_date, '%Y-%m-%d') + timedelta(days=1)).isoformat(),
                    'role': '',
                    'model': '',
                    'prompt_hash': '',
                    'schema_version': '',
                    'absolute_reference': 'AIToolCall/AIDraftIdempotency/AIDocumentJob/AIDocumentItem',
                    'duplicate_scope': 'registered distinct draft identities; replay is interception only',
                    'role_reference': 'AIToolCall permitted successful rows in this day',
                },
                now=dt_cls.now(),
            )
            # 持久化（同一日期覆盖更新）
            existing = snap_model.query.filter_by(snapshot_date=target_date).first()
            if existing:
                existing.absolute_counts = json.dumps(snapshot.absolute_counts)
                existing.quality_metrics = json.dumps(snapshot.quality_metrics)
                existing.rollout_user_count = snapshot.rollout_user_count
                existing.rollout_role_count = snapshot.rollout_role_count
                existing.rollout_roles = json.dumps(list(snapshot.rollout_roles))
                existing.window_hours = snapshot.window_hours
                existing.filter_applied = json.dumps(snapshot.filter_applied)
                existing.generated_at = dt_cls.now()
            else:
                row = snap_model(
                    snapshot_date=target_date,
                    absolute_counts=json.dumps(snapshot.absolute_counts),
                    quality_metrics=json.dumps(snapshot.quality_metrics),
                    rollout_user_count=snapshot.rollout_user_count,
                    rollout_role_count=snapshot.rollout_role_count,
                    rollout_roles=json.dumps(list(snapshot.rollout_roles)),
                    window_hours=snapshot.window_hours,
                    filter_applied=json.dumps(snapshot.filter_applied),
                    generated_at=dt_cls.now(),
                )
                db.session.add(row)
            db.session.commit()
            return jsonify({
                'status': 'ok',
                'snapshot': snapshot.to_dict(),
                'msg': f'已采集 {target_date} 验收快照',
            })
        except ValueError:
            return jsonify({'status': 'error', 'msg': '日期格式错误，请稍后重试或联系管理员'}), 400
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'AI-R17-F02 采集每日快照失败: {e}')
            return jsonify({'status': 'error', 'msg': '采集失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/acceptance/daily_snapshots')
    @login_required
    @require_role('admin')
    def api_ai_acceptance_daily_snapshots():
        """AI-R17-F02：查询每日快照列表。"""
        from ai.ops.launch_acceptance import valid_absolute_counts
        # AI_TASK: AI-R17-F02
        snap_model = snap_model_getter()
        try:
            limit = request.args.get('limit', 30, type=int)
            query = snap_model.query.order_by(
                snap_model.snapshot_date.desc()
            ).limit(limit)
            snapshots = []
            for row in query.all():
                abs_counts = json.loads(row.absolute_counts)
                snapshots.append({
                    'snapshot_date': row.snapshot_date,
                    'absolute_counts': abs_counts,
                    'quality_metrics': json.loads(row.quality_metrics),
                    'rollout_user_count': row.rollout_user_count,
                    'rollout_role_count': row.rollout_role_count,
                    'rollout_roles': json.loads(row.rollout_roles) if row.rollout_roles else [],
                    'window_hours': row.window_hours,
                    'filter_applied': json.loads(row.filter_applied) if row.filter_applied else {},
                    'generated_at': row.generated_at.isoformat() if row.generated_at else '',
                    'all_absolute_zero': valid_absolute_counts(abs_counts) and all(
                        v == 0 for v in abs_counts.values()
                    ),
                })
            return jsonify({
                'status': 'ok',
                'snapshots': snapshots,
                'count': len(snapshots),
                'latest_package_id': db.session.query(AIAcceptanceEvidencePackage.id).order_by(
                    AIAcceptanceEvidencePackage.id.desc()
                ).limit(1).scalar(),
            })
        except Exception as e:
            app.logger.error(f'AI-R17-F02 查询每日快照失败: {e}')
            return err_fn('查询每日快照失败，请稍后重试', 500)

    @app.route('/api/ai/acceptance/evidence_package', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_acceptance_evidence_package():
        """AI-R17-F02：构建七天验收证据包。

        从已持久化的每日快照中取最近 7 天，聚合为证据包，
        包含样本清单、回滚记录和 go/no-go 结论（待签字）。
        """
        from uuid import uuid4
        from ai.ops.acceptance_evidence import (
            build_daily_snapshot,
            build_evidence_package,
            validate_all_evidence,
            validate_seven_consecutive_days_zero,
        )
        # AI_TASK: AI-R17-F02
        dt_cls = dt_cls_getter()
        snap_model = snap_model_getter()
        try:
            from pydantic import ValidationError
            from request_input import AcceptanceEvidenceInput, json_object_body
            try:
                payload = AcceptanceEvidenceInput.model_validate(json_object_body())
            except (ValidationError, ValueError, TypeError):
                return jsonify({'status': 'error', 'msg': '验收参数格式不正确，请检查日期和1至30天的整数天数'}), 400
            end_date = payload.end_date or (dt_cls.now() - timedelta(days=1)).strftime('%Y-%m-%d')
            days = payload.days
            # 从 DB 取最近 days 天的快照
            end_dt = dt_cls.strptime(end_date, '%Y-%m-%d')
            start_dt = end_dt - timedelta(days=days - 1)
            start_date = start_dt.strftime('%Y-%m-%d')
            rows = snap_model.query.filter(
                snap_model.snapshot_date >= start_date,
                snap_model.snapshot_date <= end_date,
            ).order_by(snap_model.snapshot_date.asc()).all()
            if not rows:
                return jsonify({'status': 'error', 'msg': f'无 {start_date}~{end_date} 的每日快照，请先采集'}), 404
            daily_snapshots = []
            for row in rows:
                snap = build_daily_snapshot(
                    snapshot_date=row.snapshot_date,
                    absolute_counts=json.loads(row.absolute_counts),
                    quality_metrics=json.loads(row.quality_metrics),
                    rollout_user_count=row.rollout_user_count,
                    rollout_role_count=row.rollout_role_count,
                    rollout_roles=tuple(json.loads(row.rollout_roles) if row.rollout_roles else []),
                    window_hours=row.window_hours,
                    filter_applied=json.loads(row.filter_applied) if row.filter_applied else {},
                    now=row.generated_at or dt_cls.now(),
                )
                daily_snapshots.append(snap)
            # 采集样本清单
            failures, fallbacks, duplicates, corrections = samples_fn(start_date, end_date)
            # 采集回滚记录
            rollback_events = rollback_events_fn(start_date, end_date)
            # 灰度角色矩阵
            observed_roles = {role for snap in daily_snapshots for role in snap.rollout_roles}
            role_matrix = [(r, r in observed_roles) for r in ('admin', 'warehouse', 'purchase', 'production', 'user')]
            # 初步判定 go/no-go（待管理员签字）
            ok_seven, reason_seven = validate_seven_consecutive_days_zero(daily_snapshots, required_days=days)
            initial_decision = 'pending'
            package = build_evidence_package(
                package_id=f'f02-pkg-{dt_cls.now().strftime("%Y%m%d%H%M%S")}-{uuid4().hex}',
                daily_snapshots=daily_snapshots,
                rollout_role_matrix=role_matrix,
                failure_samples=failures,
                fallback_samples=fallbacks,
                duplicate_samples=duplicates,
                correction_samples=corrections,
                rollback_events=rollback_events,
                go_no_go_decision=initial_decision,
                decision_reason='' if ok_seven else reason_seven,
                now=dt_cls.now(),
            )
            # 持久化证据包
            pkg_row = AIAcceptanceEvidencePackage(
                package_id=package.package_id,
                start_date=package.start_date,
                end_date=package.end_date,
                daily_snapshot_dates=json.dumps([s.snapshot_date for s in daily_snapshots]),
                seven_day_summary=json.dumps(package.seven_day_summary),
                rollout_role_matrix=json.dumps([list(r) for r in role_matrix]),
                failure_samples=json.dumps([s.to_dict() for s in failures]),
                fallback_samples=json.dumps([s.to_dict() for s in fallbacks]),
                duplicate_samples=json.dumps([s.to_dict() for s in duplicates]),
                correction_samples=json.dumps([s.to_dict() for s in corrections]),
                rollback_events=json.dumps([r.to_dict() for r in rollback_events]),
                go_no_go_decision='pending',
                decision_reason=package.decision_reason,
            )
            db.session.add(pkg_row)
            db.session.commit()
            # 综合校验
            ok_all, failures_all = validate_all_evidence(package, include_decision=False)
            return jsonify({
                'status': 'ok',
                'package': package.to_dict(),
                'package_db_id': pkg_row.id,
                'validation_passed': ok_all,
                'validation_failures': failures_all,
                'seven_days_zero': ok_seven,
                'msg': f'已构建 {package.start_date}~{package.end_date} 验收证据包',
            })
        except ValueError:
            return jsonify({'status': 'error', 'msg': '日期格式错误，请稍后重试或联系管理员'}), 400
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'AI-R17-F02 构建证据包失败: {e}')
            return jsonify({'status': 'error', 'msg': '构建失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/acceptance/evidence_package/<int:package_id>')
    @login_required
    @require_role('admin')
    def api_ai_acceptance_evidence_package_detail(package_id):
        """AI-R17-F02：查询证据包详情。"""
        # AI_TASK: AI-R17-F02
        try:
            row = AIAcceptanceEvidencePackage.query.filter_by(id=package_id).first()
            if not row:
                return jsonify({'status': 'error', 'msg': '证据包不存在'}), 404
            return jsonify({
                'status': 'ok',
                'package': {
                    'id': row.id,
                    'package_id': row.package_id,
                    'start_date': row.start_date,
                    'end_date': row.end_date,
                    'daily_snapshot_dates': json.loads(row.daily_snapshot_dates),
                    'seven_day_summary': json.loads(row.seven_day_summary),
                    'rollout_role_matrix': json.loads(row.rollout_role_matrix) if row.rollout_role_matrix else [],
                    'failure_samples': json.loads(row.failure_samples) if row.failure_samples else [],
                    'fallback_samples': json.loads(row.fallback_samples) if row.fallback_samples else [],
                    'duplicate_samples': json.loads(row.duplicate_samples) if row.duplicate_samples else [],
                    'correction_samples': json.loads(row.correction_samples) if row.correction_samples else [],
                    'rollback_events': json.loads(row.rollback_events) if row.rollback_events else [],
                    'go_no_go_decision': row.go_no_go_decision,
                    'decision_reason': row.decision_reason or '',
                    'decided_by': row.decided_by,
                    'decided_at': row.decided_at.isoformat() if row.decided_at else None,
                    'created_at': row.created_at.isoformat() if row.created_at else '',
                },
            })
        except Exception as e:
            app.logger.error(f'AI-R17-F02 查询证据包失败: {e}')
            return err_fn('查询证据包失败，请稍后重试', 500)

    @app.route('/api/ai/acceptance/go_no_go', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_acceptance_go_no_go():
        """AI-R17-F02：管理员签字 go/no-go 结论。

        任一绝对指标非 0 必须 no-go 并建立子修复项。
        """
        from ai.ops.acceptance_evidence import (
            EvidenceSample,
            GO_DECISION,
            NO_GO_DECISION,
            RollbackEvidence,
            build_daily_snapshot,
            build_evidence_package,
            validate_all_evidence,
        )
        from pydantic import ValidationError
        # AI_TASK: AI-R17-F02
        dt_cls = dt_cls_getter()
        snap_model = snap_model_getter()
        try:
            try:
                body = _validate_optional_json(AcceptanceGoNoGoInput)
            except (ValidationError, ValueError):
                return jsonify({'status': 'error', 'msg': '验收签署参数格式不正确'}), 400
            package_db_id = body.package_id
            decision = body.decision
            reason = body.reason
            if decision not in (GO_DECISION, NO_GO_DECISION):
                return jsonify({'status': 'error', 'msg': 'decision 必须为 go 或 no_go'}), 400
            if not isinstance(reason, str):
                return jsonify({'status': 'error', 'msg': '签署原因必须为文字'}), 400
            reason = reason.strip()
            if decision == NO_GO_DECISION and not reason:
                return jsonify({'status': 'error', 'msg': '不通过必须填写原因'}), 400
            row = AIAcceptanceEvidencePackage.query.filter_by(id=package_db_id).first()
            if not row:
                return jsonify({'status': 'error', 'msg': '证据包不存在'}), 404
            # 从 DB 重建证据包用于校验
            summary = json.loads(row.seven_day_summary)
            all_zero = summary.get('all_absolute_zero', False)
            # 任一非 0 不得 go
            if not all_zero and decision == GO_DECISION:
                return jsonify({
                    'status': 'error',
                    'msg': '绝对指标非 0 时不得 go，必须 no_go 并建立子修复项',
                    'absolute_totals': summary.get('absolute_totals', {}),
                }), 400
            if decision == GO_DECISION:
                # Reconstruct the stored evidence, not just its all-zero aggregate.
                # Daily snapshots may have been recollected after the package was built.
                try:
                    dates = json.loads(row.daily_snapshot_dates)
                    snapshot_rows = snap_model.query.filter(
                        snap_model.snapshot_date.in_(dates)
                    ).order_by(snap_model.snapshot_date.asc()).all()
                    snapshots = [build_daily_snapshot(
                        snapshot_date=item.snapshot_date,
                        absolute_counts=json.loads(item.absolute_counts),
                        quality_metrics=json.loads(item.quality_metrics),
                        rollout_user_count=item.rollout_user_count,
                        rollout_role_count=item.rollout_role_count,
                        rollout_roles=tuple(json.loads(item.rollout_roles or '[]')),
                        window_hours=item.window_hours,
                        filter_applied=json.loads(item.filter_applied or '{}'),
                        now=item.generated_at or dt_cls.now(),
                    ) for item in snapshot_rows]

                    def _samples(field):
                        return [EvidenceSample(**item) for item in json.loads(field or '[]')]

                    package = build_evidence_package(
                        package_id=row.package_id,
                        daily_snapshots=snapshots,
                        rollout_role_matrix=json.loads(row.rollout_role_matrix or '[]'),
                        failure_samples=_samples(row.failure_samples),
                        fallback_samples=_samples(row.fallback_samples),
                        duplicate_samples=_samples(row.duplicate_samples),
                        correction_samples=_samples(row.correction_samples),
                        rollback_events=[RollbackEvidence(**item) for item in json.loads(row.rollback_events or '[]')],
                        go_no_go_decision=decision,
                        decision_reason=reason,
                        decided_by=current_user.id,
                        decided_at=dt_cls.now().isoformat(),
                    )
                    unchanged = (
                        dates == [item.snapshot_date for item in snapshots]
                        and row.start_date == package.start_date
                        and row.end_date == package.end_date
                        and summary == package.seven_day_summary
                    )
                    if not unchanged:
                        return jsonify({'status': 'error', 'msg': '每日快照已变化，请重新构建证据包后签署'}), 400
                    valid, failures = validate_all_evidence(package)
                    if not valid:
                        return jsonify({
                            'status': 'error',
                            'msg': '验收证据不完整，不能签署通过',
                            'validation_failures': failures,
                        }), 400
                except (ValueError, TypeError, KeyError):
                    return jsonify({'status': 'error', 'msg': '验收证据不完整，请重新构建后签署'}), 400
            # 签字
            row.go_no_go_decision = decision
            row.decision_reason = reason
            row.decided_by = current_user.id
            row.decided_at = dt_cls.now()
            db.session.commit()
            return jsonify({
                'status': 'ok',
                'package_id': row.id,
                'decision': decision,
                'decided_by': row.decided_by,
                'decided_at': row.decided_at.isoformat() if row.decided_at else '',
                'msg': f'已签字 {decision}',
            })
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'AI-R17-F02 签字 go/no-go 失败: {e}')
            return err_fn('保存验收结论失败，请稍后重试', 500)


__all__ = [
    'RolloutAllowlistInput',
    'RolloutActionInput',
    'RolloutFallbackHandleInput',
    'AcceptanceDailySnapshotInput',
    'AcceptanceGoNoGoInput',
    '_ai_r17f01_take_snapshot',
    '_ai_r17f01_apply_snapshot',
    '_ai_r17f01_record_event',
    'register_ai_rollout_acceptance_routes',
]
