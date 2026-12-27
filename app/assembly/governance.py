"""AI 安全、保留、验收。仅绑定操作，不在装配期生成快照或执行清理。"""


def mount_controls(
    app, *,
    get_datetime, acquire_lock, query_lock, release_lock, save_human_confirmation,
    update_human_confirmation, query_human_confirmation, save_retry_record,
    query_retry_records, query_expired, delete_records, save_cleanup_log, query_cleanup_logs,
    retention_config_fn,
):
    """AI-R13、AI-R14 安全控制与保留策略，以及 AI-R15 质量指标。"""
    from ai.ops.quality_queries import _ai_bq_query_samples
    from ai.ops.acceptance_queries import _ai_r17_acceptance_counts

    from routes.ai_ops_controls import register_ai_ops_control_routes

    register_ai_ops_control_routes(
        app,
        get_datetime=get_datetime,
        acquire_lock=acquire_lock,
        query_lock=query_lock,
        release_lock=release_lock,
        save_human_confirmation=save_human_confirmation,
        update_human_confirmation=update_human_confirmation,
        query_human_confirmation=query_human_confirmation,
        save_retry_record=save_retry_record,
        query_retry_records=query_retry_records,
        query_expired=query_expired,
        delete_records=delete_records,
        save_cleanup_log=save_cleanup_log,
        query_cleanup_logs=query_cleanup_logs,
        retention_config_fn=retention_config_fn,
    )

    # ===== AI-R15 业务质量指标和版本对比 API 端点 =====

    from routes.ai_quality import register_ai_quality_routes

    register_ai_quality_routes(app, query_samples=_ai_bq_query_samples,
                               acceptance_counts=_ai_r17_acceptance_counts)


def mount_acceptance(
    app, *,
    snapshot_source, get_datetime, get_daily_snapshot_model, get_rollout_mode, get_allowed_user_ids,
    get_global_enabled, get_force_fallback, take_snapshot, apply_snapshot, record_event,
    query_daily_counts, query_daily_quality, query_rollout_info, query_sample_lists,
    query_rollback_events, api_error_fn,
):
    """AI-R17-F01 / AI-R17-F02 在快照适配器就绪后挂载灰度与验收证据。"""
    from ai.ops.page_access import _bind_rollout_snapshot
    from routes.ai_rollout_acceptance import register_ai_rollout_acceptance_routes

    # 灰度页与验收快照共享同一组实时策略，历史入口仍可替换快照回调。
    snapshot = _bind_rollout_snapshot(
        snapshot_source,
        mode=get_rollout_mode,
        allowed_users=get_allowed_user_ids,
        enabled=get_global_enabled,
        fallback=get_force_fallback,
    )

    register_ai_rollout_acceptance_routes(
        app,
        get_datetime=get_datetime,
        get_daily_snapshot_model=get_daily_snapshot_model,
        get_rollout_mode=get_rollout_mode,
        get_allowed_user_ids=get_allowed_user_ids,
        get_global_enabled=get_global_enabled,
        get_force_fallback=get_force_fallback,
        take_snapshot=take_snapshot,
        apply_snapshot=apply_snapshot,
        record_event=record_event,
        query_daily_counts=query_daily_counts,
        query_daily_quality=query_daily_quality,
        query_rollout_info=query_rollout_info,
        query_sample_lists=query_sample_lists,
        query_rollback_events=query_rollback_events,
        api_error_fn=api_error_fn,
    )
    return snapshot
