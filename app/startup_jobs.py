"""Additional jobs shared by both server entry points. Never start a scheduler on import."""


def _register_server_jobs(scheduler, app, run_due_wechat_share_jobs):
    from backup_scheduler import register_backup_jobs

    # F1.2：每日自动备份（AUTO_BACKUP_* 配置接入，失败 logger.exception 可见）
    register_backup_jobs(scheduler, app)
    scheduler.add_job(
        run_due_wechat_share_jobs,
        'interval',
        minutes=1,
        id='wechat_share_due_check',
        replace_existing=True,
        max_instances=1,
    )
    # AUD-010 / PRINT-ROUTING-F01-P7：两入口共用打印链路健康巡检。
    # 失败不阻断调度器，告警内部独立事务且当日去重。
    def _print_health_check():
        with app.app_context():
            try:
                from routes.print_alerts import check_print_health
                check_print_health()
            except Exception:
                app.logger.exception("Print health check failed")

    scheduler.add_job(
        _print_health_check,
        'interval',
        minutes=1,
        id='print_health_check',
        replace_existing=True,
        max_instances=1,
    )
