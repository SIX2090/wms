#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
库存预警通知模块
支持邮件通知和系统内通知
"""

import os
import logging
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime, date
from flask import render_template_string, current_app
import json


class NotificationManager:
    """通知管理器"""
    
    def __init__(self, app=None):
        self.app = app
        if app:
            self.init_app(app)
    
    def init_app(self, app):
        """初始化应用"""
        self.app = app
        # SMTP配置
        self.smtp_host = app.config.get('SMTP_HOST', os.environ.get('SMTP_HOST', ''))
        self.smtp_port = app.config.get('SMTP_PORT', int(os.environ.get('SMTP_PORT', 587)))
        self.smtp_user = app.config.get('SMTP_USER', os.environ.get('SMTP_USER', ''))
        self.smtp_password = app.config.get('SMTP_PASSWORD', os.environ.get('SMTP_PASSWORD', ''))
        self.smtp_from = app.config.get('SMTP_FROM', os.environ.get('SMTP_FROM', self.smtp_user))
        self.notification_enabled = app.config.get('NOTIFICATION_ENABLED', True)
        # SMTP 连接/读写超时（秒）。未配置时默认 30 秒，避免后台定时任务
        # 因 SMTP 服务器无响应而永久阻塞线程。
        self.smtp_timeout = app.config.get(
            'SMTP_TIMEOUT',
            int(os.environ.get('SMTP_TIMEOUT', '30') or '30'),
        )
    
    def send_email(self, to_email, subject, html_content, text_content=None):
        """发送邮件通知"""
        if not self.notification_enabled or not self.smtp_host:
            self._log('邮件通知已禁用', subject=subject)
            return False

        try:
            msg = MIMEMultipart('alternative')
            msg['Subject'] = subject
            msg['From'] = self.smtp_from
            msg['To'] = to_email

            # 纯文本内容
            if text_content:
                msg.attach(MIMEText(text_content, 'plain', 'utf-8'))

            # HTML内容
            msg.attach(MIMEText(html_content, 'html', 'utf-8'))

            # 发送邮件
            # 显式传入 timeout，避免 SMTP 服务器无响应时后台定时任务线程永久阻塞
            with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=self.smtp_timeout) as server:
                # starttls/login/sendmail 同样受 timeout 保护
                server.starttls()
                server.login(self.smtp_user, self.smtp_password)
                server.sendmail(self.smtp_from, to_email, msg.as_string())

            self._log('邮件发送成功', subject=subject)
            return True

        except Exception as e:
            self._log('邮件发送失败', error=str(e))
            return False

    def _log(self, message, *, subject=None, error=None):
        """Log notification events via the Flask app logger (no email addresses in logs)."""
        parts = [f'[通知] {message}']
        if subject:
            parts.append(f'主题={subject}')
        if error:
            parts.append(f'错误={error}')
        try:
            current_app.logger.info(' '.join(parts))
        except Exception:
            logging.getLogger('app').warning(' '.join(parts))

    def check_low_stock(self, db, Material, User):
        """检查低库存物料并发送通知"""
        from app import Notification, _material_low_stock_filter, inventory_alert_enabled

        # AI-CI-GREEN-005-F02：总开关未启用时一律不发预警通知。
        # 此前本函数直接查 `stock <= min_stock`，与列表/页面侧口径不一致 ——
        # 那边走 _material_low_stock_filter()，内含 inventory_alert_enabled() 判断。
        # 结果就是：开关关着时页面写「库存预警未启用」，定时器却每天 9:00 照发
        # 站内通知 + 邮件，用户会被自相矛盾的系统搞糊涂。
        if not inventory_alert_enabled():
            return []

        # 获取需要预警的物料。AI-CI-GREEN-005-F04：直接复用页面/列表侧的
        # _material_low_stock_filter()，避免这里长出第二套判定（此前这里是
        # `stock <= min_stock and min_stock > 0`，只覆盖 low 档、漏了 danger 档）。
        low_stock_materials = Material.query.filter(_material_low_stock_filter()).all()
        
        if not low_stock_materials:
            return []
        
        notifications = []
        
        for material in low_stock_materials:
            # 检查今天是否已经发送过通知
            # created_at 是 DateTime 列，必须与 datetime 比较（而非 date），
            # 否则 SQLite 下类型不匹配可能导致"今天已发"判断失效，重复发或漏发
            today_start = datetime.combine(date.today(), datetime.min.time())
            existing = Notification.query.filter(
                Notification.type == 'low_stock',
                Notification.target_id == material.id,
                Notification.created_at >= today_start
            ).first()
            
            if existing:
                continue
            
            # 创建系统通知
            notification = Notification(
                type='low_stock',
                target_id=material.id,
                title=f'库存预警：{material.name}',
                content=f'物料 "{material.name}" ({material.code}) 库存不足，当前库存 {material.stock}，最低库存 {material.min_stock}',
                is_read=False
            )
            db.session.add(notification)
            notifications.append(notification)
            
            # 发送邮件通知给管理员
            admins = User.query.filter_by(role='admin').all()
            for admin in admins:
                if hasattr(admin, 'email') and admin.email:
                    self.send_low_stock_email(admin.email, material)

        # 后台定时任务中 commit 必须包裹 try/except + rollback，
        # 否则 session 进入脏状态后同一后台线程后续每次定时任务都会持续 PendingRollbackError
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            logging.getLogger(__name__).error(f'check_low_stock 提交通知失败: {e}', exc_info=True)
        return notifications

    def check_low_stock_digest(self, force=False, trigger_source='scheduler'):
        """执行每日缺货汇总站内通知与可选企业微信机器人播报。"""
        from services.inventory_replenishment import run_low_stock_digest
        return run_low_stock_digest(force=force, trigger_source=trigger_source)
    
    def send_low_stock_email(self, to_email, material):
        """发送低库存预警邮件"""
        # BUG-2026-08-30-007：物料名/编码/规格来自导入等外部输入，拼 HTML 前转义防注入
        import html as _html
        _code = _html.escape(str(material.code or ''))
        _name = _html.escape(str(material.name or ''))
        _spec = _html.escape(str(material.spec or '-'))
        subject = f'【库存预警】{material.name} 库存不足'
        
        html_content = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="UTF-8">
            <style>
                body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
                .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
                .header {{ background: #dc3545; color: white; padding: 20px; text-align: center; }}
                .content {{ background: #f8f9fa; padding: 20px; margin: 20px 0; }}
                .warning {{ color: #dc3545; font-weight: bold; }}
                table {{ width: 100%; border-collapse: collapse; margin: 20px 0; }}
                th, td {{ padding: 10px; text-align: left; border-bottom: 1px solid #ddd; }}
                th {{ background: #e9ecef; }}
                .footer {{ text-align: center; color: #6c757d; font-size: 12px; margin-top: 30px; }}
            </style>
        </head>
        <body>
            <div class="container">
                <div class="header">
                    <h2>⚠️ 库存预警通知</h2>
                </div>
                <div class="content">
                    <p>您好，</p>
                    <p>系统检测到以下物料库存不足，请及时处理：</p>
                    
                    <table>
                        <tr>
                            <th>物料编码</th>
                            <td>{_code}</td>
                        </tr>
                        <tr>
                            <th>物料名称</th>
                            <td>{_name}</td>
                        </tr>
                        <tr>
                            <th>规格</th>
                            <td>{_spec}</td>
                        </tr>
                        <tr>
                            <th class="warning">当前库存</th>
                            <td class="warning">{material.stock}</td>
                        </tr>
                        <tr>
                            <th>最低库存</th>
                            <td>{material.min_stock}</td>
                        </tr>
                        <tr>
                            <th>单位</th>
                            <td>{material.unit.name if material.unit else '-'}</td>
                        </tr>
                    </table>
                    
                    <p>请及时补充库存，以免影响正常生产。</p>
                </div>
                <div class="footer">
                    <p>此邮件由仓库管理系统自动发送</p>
                    <p>发送时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
                </div>
            </div>
        </body>
        </html>
        """
        
        return self.send_email(to_email, subject, html_content)
    
    def check_expiring_materials(self, db, Material, User):
        """检查即将过期物料"""
        from app import Notification
        today = date.today()
        today_start = datetime.combine(today, datetime.min.time())
        expiring_materials = Material.query.filter(Material.expiry_date >= today).yield_per(500)
        
        notifications = []
        
        for material in expiring_materials:
            days_remaining = (material.expiry_date - today).days
            alert_days = material.alert_days if material.alert_days is not None else 30
            if days_remaining > alert_days:
                continue
            
            # 检查今天是否已经发送过通知（created_at 是 DateTime，需与 datetime 比较）
            existing = Notification.query.filter(
                Notification.type == 'expiring',
                Notification.target_id == material.id,
                Notification.created_at >= today_start
            ).first()
            
            if existing:
                continue
            
            # 创建系统通知
            notification = Notification(
                type='expiring',
                target_id=material.id,
                title=f'即将过期：{material.name}',
                content=f'物料 "{material.name}" ({material.code}) 将在 {days_remaining} 天后过期（{material.expiry_date}）',
                is_read=False
            )
            db.session.add(notification)
            notifications.append(notification)

        # 后台定时任务中 commit 必须包裹 try/except + rollback，避免 session 脏状态持续失败
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            logging.getLogger(__name__).error(f'check_expiring_materials 提交通知失败: {e}', exc_info=True)
        return notifications

    def check_low_stock_digest(self, force=False, trigger_source='scheduler'):
        """执行每日缺货汇总站内通知与可选企业微信机器人播报。"""
        from services.inventory_replenishment import run_low_stock_digest
        return run_low_stock_digest(force=force, trigger_source=trigger_source)


    def check_inventory_ledgers(self):
        """记录当日全仓账簿核对结果。同日重跑更新同一条站内通知；差异触发高优未读及管理员邮件。"""
        import html as _html
        from app import Notification, User, db
        from services.warehouse_stock_service import inventory_reconciliation_summary

        title, content = inventory_reconciliation_summary()
        has_diff = '发现差异' in (title or '')
        now = datetime.now()
        key = {'type': 'inventory_reconciliation', 'target_id': int(now.strftime('%Y%m%d'))}
        try:
            existing = Notification.query.filter_by(**key).update({
                Notification.title: title,
                Notification.content: content,
                Notification.is_read: False if has_diff else True,
                Notification.created_at: now,
            }, synchronize_session=False)
            if not existing:
                db.session.add(Notification(
                    **key,
                    title=title,
                    content=content,
                    is_read=(not has_diff),
                    created_at=now,
                ))
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise

        if has_diff:
            try:
                admins = User.query.filter_by(role='admin').all()
                escaped_content = _html.escape(content or '')
                html_body = (
                    f'<h3>⚠️ { _html.escape(title) }</h3>'
                    f'<p>{escaped_content}</p>'
                    f'<p>巡检时间：{now.strftime("%Y-%m-%d %H:%M:%S")}</p>'
                )
                for admin in admins:
                    if getattr(admin, 'email', None):
                        self.send_email(admin.email, f'【紧急账簿告警】{title}', html_body, text_content=content)
            except Exception as e:
                logging.getLogger(__name__).error(f'check_inventory_ledgers 发送告警邮件失败: {e}', exc_info=True)

    def check_operations_readiness(self, minimum_free_bytes=512 * 1024 * 1024):
        """AUD-036：每日运维就绪度巡检（接入 services/operations_readiness.py），备份失败/超36h/低空间自动写管理员告警。"""
        import os as _os
        import shutil as _shutil
        from app import Notification, db
        from services.operations_readiness import MESSAGES, assess_readiness

        backup_state = 'unknown'
        try:
            import backup_scheduler as _bs
            status = _bs.get_backup_status() if hasattr(_bs, 'get_backup_status') else {}
            if isinstance(status, dict):
                last_ok = status.get('last_success_at') or status.get('last_backup_time')
                last_status = str(status.get('status') or status.get('last_status') or '').lower()
                if last_status in ('error', 'failed', 'failure'):
                    backup_state = 'failure'
                elif last_ok:
                    try:
                        ts = datetime.fromisoformat(str(last_ok).replace('Z', '+00:00')).replace(tzinfo=None)
                        age_hours = (datetime.now() - ts).total_seconds() / 3600.0
                        backup_state = 'stale' if age_hours > 36.0 else 'success'
                    except Exception:
                        backup_state = 'success' if last_status in ('ok', 'success') else 'unknown'
                elif last_status in ('ok', 'success'):
                    backup_state = 'success'
        except Exception:
            backup_state = 'unknown'

        try:
            free_bytes = int(_shutil.disk_usage(_os.getcwd()).free)
        except Exception:
            free_bytes = -1

        report = assess_readiness('ok', backup_state, free_bytes, int(minimum_free_bytes))
        issues = report.get('issues') or []
        now = datetime.now()
        key = {'type': 'operations_readiness', 'target_id': int(now.strftime('%Y%m%d'))}
        has_issue = bool(issues)
        title = '运维巡检告警：备份或磁盘状态异常' if has_issue else '每日运维就绪度巡检正常'
        content = '；'.join(MESSAGES.get(code, code) for code in issues) if has_issue else '数据库、自动备份与磁盘空间状态正常'
        try:
            existing = Notification.query.filter_by(**key).update({
                Notification.title: title,
                Notification.content: content,
                Notification.is_read: False if has_issue else True,
                Notification.created_at: now,
            }, synchronize_session=False)
            if not existing:
                db.session.add(Notification(
                    **key, title=title, content=content, is_read=(not has_issue), created_at=now,
                ))
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        return report


# 全局通知管理器实例
notification_manager = NotificationManager()
_active_scheduler = None


def reschedule_low_stock_digest_job(hour=None, minute=None):
    """按最新配置动态调整每日缺货汇总提醒定时任务的时间（免重启生效）。"""
    global _active_scheduler
    if _active_scheduler is None:
        return False
    try:
        if hour is None or minute is None:
            from services.inventory_replenishment import get_low_stock_digest_config
            cfg = get_low_stock_digest_config()
            hour, minute = int(cfg['hour']), int(cfg['minute'])
        job = _active_scheduler.get_job('daily_low_stock_digest')
        if job is None:
            return False
        _active_scheduler.reschedule_job(
            'daily_low_stock_digest',
            trigger='cron',
            hour=int(hour),
            minute=int(minute),
        )
        return True
    except Exception as exc:
        logging.getLogger(__name__).warning('动态更新每日缺货提醒定时时间失败: %s', exc)
        return False


def init_notification_scheduler(app, db, Material, User):
    """初始化定时通知任务"""
    global _active_scheduler
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler()
    notification_manager.init_app(app)

    # 每天上午9点检查库存
    # 显式指定 id、replace_existing、max_instances，避免 init_notification_scheduler
    # 被多次调用（debug reloader、测试）时注册多个相同 job 导致重复执行
    # 注意：APScheduler 3.10.x 的 @scheduler.scheduled_job 装饰器签名不含 replace_existing，
    # 传入会被吞入 **trigger_args 再传给 add_job，与装饰器内部硬编码的 True 位置参数冲突，
    # 报 "got multiple values for argument 'replace_existing'"。因此改用 add_job 直接调用。
    def daily_stock_check():
        logger = logging.getLogger(__name__)
        with app.app_context():
            logger.info('执行每日库存检查...')
            for step_name, step_fn in (
                ('check_low_stock', lambda: notification_manager.check_low_stock(db, Material, User)),
                ('check_expiring_materials', lambda: notification_manager.check_expiring_materials(db, Material, User)),
                ('check_inventory_ledgers', lambda: notification_manager.check_inventory_ledgers()),
                ('check_operations_readiness', lambda: notification_manager.check_operations_readiness()),
            ):
                try:
                    step_fn()
                except Exception as exc:
                    db.session.rollback()
                    logger.error(f'daily_stock_check 子任务 {step_name} 失败: {exc}', exc_info=True)

    scheduler.add_job(
        daily_stock_check,
        'cron',
        hour=9,
        minute=0,
        id='daily_stock_check',
        replace_existing=True,
        max_instances=1,
    )

    # AI-R14-F01: 每日凌晨2点执行数据保留清理预览（默认只预览，不自动删除）
    def daily_data_retention_cleanup():
        with app.app_context():
            logging.getLogger(__name__).info('AI-R14-F01: 执行每日数据保留清理预览...')
            try:
                from ai.ops.data_retention import default_retention_config, preview_cleanup
                from datetime import datetime
                
                # 使用默认配置
                config = default_retention_config(dry_run=True)
                
                # 依赖注入函数（从app.py导入）
                # 注意：这里需要延迟导入避免循环依赖
                try:
                    from app import (
                        _ai_dr_query_expired,
                        _ai_dr_resolve_system_executor_id,
                        _ai_dr_save_log,
                    )
                    
                    # 执行预览
                    preview_result = preview_cleanup(
                        config=config,
                        query_expired=_ai_dr_query_expired,
                    )
                    
                    logging.getLogger(__name__).info(
                        f'AI-R14-F01 清理预览完成: '
                        f'待删除={preview_result.to_delete_count}, '
                        f'受保护={preview_result.protected_count}, '
                        f'豁免={preview_result.exempt_count}, '
                        f'保留={preview_result.to_keep_count}'
                    )
                    
                    # 保存预览日志（dry_run=True）
                    # BUG-2026-09-04-001：历史写 executed_by=0（无对应用户，外键必失败，
                    # 每日 02:00 日志复现）。改为解析真实系统归属账号，无账号可归时跳过落库。
                    executor_id = _ai_dr_resolve_system_executor_id()
                    if executor_id is None:
                        logging.getLogger(__name__).warning(
                            'AI-R14-F01: 库中无可用账号，跳过保存自动预览日志（不影响清理预览）')
                    else:
                        from ai.ops.data_retention import CleanupLogEntry
                        log_entry = CleanupLogEntry(
                            log_id=f'auto-preview-{datetime.now().strftime("%Y%m%d-%H%M%S")}',
                            executed_by=executor_id,  # 系统自动执行 → 归属系统管理账号
                            categories=list(set(item.record.category for item in preview_result.items)),
                            dry_run=True,
                            deleted_count=0,  # 预览模式不删除
                            kept_count=preview_result.to_keep_count,
                            exempt_count=preview_result.exempt_count,
                            protected_count=preview_result.protected_count,
                            failed_count=0,
                            cutoff_date=preview_result.generated_at,
                            executed_at=datetime.now().isoformat(),
                            notes='系统自动预览（未实际删除）',
                        )
                        _ai_dr_save_log(log_entry)
                    
                except ImportError as e:
                    logging.getLogger(__name__).warning(f'AI-R14-F01: 依赖注入函数未找到，跳过清理预览: {e}')
                    
            except Exception as e:
                logging.getLogger(__name__).error(f'AI-R14-F01: 清理预览失败: {e}')

    scheduler.add_job(
        daily_data_retention_cleanup,
        'cron',
        hour=2,
        minute=0,
        id='daily_data_retention_cleanup',
        replace_existing=True,
        max_instances=1,
    )

    # AI-ASSISTANT-PATROL-001：每日 08:10 自动巡检仓库（负库存/待处理单据/
    # 草稿阻塞/采购到货），生成 Agent 巡检任务并给管理员发站内通知。
    # 设计边界：巡检是纯读取分析（_ai_run_warehouse_patrol_agent 只建任务
    # 记录 steps，不执行任何业务写操作）；AI 能力关闭时静默跳过（巡检是
    # 增值功能，不应当在 AI 关闭时报错）。
    # 上下文依赖：巡检链路里 _ai_create_agent_task 取 current_user.id、
    # 5 处 url_for 需要 request context；scheduler 只有 app context，因此
    # 用 test_request_context() 包装并以首位管理员身份执行（系统行为，
    # 不代表具体用户操作）。
    def daily_agent_patrol():
        with app.app_context():
            from flask_login import login_user
            from app import (Notification, User, _ai_global_enabled,
                             _ai_run_warehouse_patrol_agent)
            if not _ai_global_enabled():
                return
            try:
                with app.test_request_context():
                    sys_user = User.query.filter_by(
                        role='admin', status='normal'
                    ).order_by(User.id).first()
                    if sys_user is None:
                        logging.getLogger(__name__).warning(
                            'AI-ASSISTANT-PATROL-001 无可用管理员，跳过巡检')
                        return
                    login_user(sys_user)
                    task, error = _ai_run_warehouse_patrol_agent()
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).exception(
                    'AI-ASSISTANT-PATROL-001 巡检执行失败')
                return
            if error or task is None:
                return
            notification = Notification(
                type='ai_patrol',
                target_id=task.id,
                title=f'AI 巡检完成：任务 #{task.id}',
                content=(task.summary or '今日仓库巡检已完成，'
                         '点击查看库存风险、待处理单据与采购到货情况。'),
                is_read=False
            )
            db.session.add(notification)
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                logging.getLogger(__name__).error(
                    f'AI-ASSISTANT-PATROL-001 通知落库失败: {e}')

    scheduler.add_job(
        daily_agent_patrol,
        'cron',
        hour=8,
        minute=10,
        id='daily_agent_patrol',
        replace_existing=True,
        max_instances=1,
    )

    def _daily_low_stock_digest():
        logger = logging.getLogger(__name__)
        with app.app_context():
            try:
                notification_manager.check_low_stock_digest(force=False, trigger_source='scheduler')
            except Exception as exc:
                db.session.rollback()
                logger.error(f'daily_low_stock_digest 执行失败: {exc}', exc_info=True)

    digest_hour, digest_minute = 9, 0
    try:
        with app.app_context():
            from services.inventory_replenishment import get_low_stock_digest_config
            cfg = get_low_stock_digest_config()
            digest_hour, digest_minute = int(cfg['hour']), int(cfg['minute'])
    except Exception:
        digest_hour, digest_minute = 9, 0

    scheduler.add_job(
        _daily_low_stock_digest,
        'cron',
        hour=digest_hour,
        minute=digest_minute,
        id='daily_low_stock_digest',
        replace_existing=True,
        max_instances=1,
    )

    scheduler.start()
    _active_scheduler = scheduler
    return scheduler
