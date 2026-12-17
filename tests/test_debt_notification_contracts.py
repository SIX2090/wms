"""通知与定时器：只触发内存替身，不开线程、不连接 SMTP、不清数据。"""
from contextlib import nullcontext
from datetime import date, timedelta
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest


@pytest.fixture
def manager(monkeypatch):
    import notifications

    for key in ('HOST', 'PORT', 'USER', 'PASSWORD', 'FROM', 'TIMEOUT'):
        monkeypatch.delenv('SMTP_' + key, raising=False)
    return notifications.NotificationManager()


def test_init_app(manager):
    app = SimpleNamespace(config={'SMTP_USER': 'demo', 'SMTP_PORT': 999,
                                  'SMTP_TIMEOUT': 4, 'NOTIFICATION_ENABLED': False})
    manager.init_app(app)
    assert manager.smtp_from == manager.smtp_user == 'demo'
    assert manager.smtp_port == 999 and manager.smtp_timeout == 4
    assert not manager.notification_enabled


def test_send_email(manager, monkeypatch):
    import notifications

    smtp = MagicMock()
    monkeypatch.setattr(notifications, 'smtplib', SimpleNamespace(SMTP=smtp))
    manager._log = Mock()
    manager.init_app(SimpleNamespace(config={'SMTP_HOST': 'mail.invalid',
                                             'SMTP_USER': 'demo@unit.invalid'}))
    assert manager.send_email('recipient@unit.invalid', '通知', '<b>提示</b>', '提示') is True
    conn = smtp.return_value.__enter__.return_value
    conn.starttls.assert_called_once()
    sender, to, body = conn.sendmail.call_args.args
    assert (sender, to) == ('demo@unit.invalid', 'recipient@unit.invalid')
    assert 'text/html' in body and 'text/plain' in body
    manager.notification_enabled = False
    assert not manager.send_email('unit@unit.invalid', '未发送', '')
    smtp.assert_called_once()


def test_check_low_stock(manager, monkeypatch):
    from core import settings

    material, db = Mock(), Mock()
    monkeypatch.setattr(settings, 'inventory_alert_enabled', lambda: False)
    assert manager.check_low_stock(db, material, Mock()) == []
    material.query.filter.assert_not_called()
    db.session.add.assert_not_called()


def test_send_low_stock_email(manager):
    manager.send_email = Mock(return_value=True)
    item = SimpleNamespace(name='开关<测试>', code='A&B', spec='1<2', stock=1, min_stock=3, unit=None)
    assert manager.send_low_stock_email('unit@unit.invalid', item)
    to, subject, html = manager.send_email.call_args.args
    assert to == 'unit@unit.invalid' and item.name in subject
    assert '开关&lt;测试&gt;' in html and 'A&amp;B' in html and '1&lt;2' in html
    assert item.name not in html


def test_check_expiring_materials(manager, monkeypatch):
    from models import core as core_models

    db, material, notification = Mock(), MagicMock(), MagicMock()
    notification.created_at.__ge__.return_value = True
    notification.query.filter.return_value.first.side_effect = [None, object()]
    monkeypatch.setattr(core_models, 'Notification', notification)
    material.expiry_date.__ge__.return_value = True
    material.query.filter.return_value.yield_per.return_value = [
        SimpleNamespace(id=i, code=str(i), name='样品', alert_days=3,
                        expiry_date=date.today() + timedelta(days=days))
        for i, days in enumerate((4, 3, 1))
    ]
    results = manager.check_expiring_materials(db, material, Mock())
    assert results == [notification.return_value]
    assert notification.call_args.kwargs['target_id'] == 1  # 正好 3 天；4 天太早，1 天已通知
    db.session.add.assert_called_once_with(results[0])
    db.session.commit.assert_called_once()


@pytest.fixture
def jobs(monkeypatch):
    import app as application
    import notifications
    from services import inventory_replenishment

    scheduler, manager, db = Mock(), Mock(), Mock()
    app = SimpleNamespace(app_context=nullcontext)
    monkeypatch.setitem(sys.modules, 'apscheduler.schedulers.background',
                        SimpleNamespace(BackgroundScheduler=lambda: scheduler))
    monkeypatch.setattr(notifications, 'notification_manager', manager)
    monkeypatch.setattr(notifications, '_active_scheduler', None)
    monkeypatch.setattr(inventory_replenishment, 'get_low_stock_digest_config',
                        lambda: {'hour': 12, 'minute': 35})
    assert application.init_notification_scheduler(app, db, Mock(), Mock()) is scheduler
    tasks = {call.kwargs['id']: call for call in scheduler.add_job.call_args_list}
    return scheduler, manager, db, tasks


def test_init_notification_scheduler(jobs):
    scheduler, manager, _, tasks = jobs
    manager.init_app.assert_called_once()
    scheduler.start.assert_called_once()
    assert {'daily_low_stock_digest', 'daily_stock_check', 'daily_agent_patrol',
            'daily_data_retention_cleanup'} == set(tasks)
    assert all(job.kwargs['max_instances'] == 1 for job in tasks.values())
    digest = tasks['daily_low_stock_digest'].kwargs
    assert (digest['hour'], digest['minute']) == (12, 35)


def test_daily_stock_check(jobs):
    _, manager, db, tasks = jobs
    manager.check_low_stock.side_effect = RuntimeError('模拟异常')
    tasks['daily_stock_check'].args[0]()
    db.session.rollback.assert_called_once()
    manager.check_expiring_materials.assert_called_once()
    manager.check_inventory_ledgers.assert_called_once()
    manager.check_operations_readiness.assert_called_once()


def test_daily_data_retention_cleanup(jobs, monkeypatch):
    import app
    from ai.ops import data_retention

    _, _, _, tasks = jobs
    config, preview, save = Mock(), Mock(), Mock()
    monkeypatch.setattr(data_retention, 'default_retention_config', config)
    monkeypatch.setattr(data_retention, 'preview_cleanup', preview)
    monkeypatch.setattr(app, '_ai_dr_resolve_system_executor_id', lambda: None)
    monkeypatch.setattr(app, '_ai_dr_save_log', save)
    tasks['daily_data_retention_cleanup'].args[0]()
    config.assert_called_once_with(dry_run=True)
    preview.assert_called_once_with(config=config.return_value, query_expired=app._ai_dr_query_expired)
    save.assert_not_called()
