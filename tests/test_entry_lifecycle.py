"""The production registration order determines which request exemptions run first."""
from unittest.mock import Mock

import app as w
from startup_jobs import _register_server_jobs


def test_request_registration_order():
    app = w.app
    assert [fn.__name__ for fn in app.before_request_funcs[None]] == [
        '_start_request_timer', 'csrf_protect', '_enforce_legacy_html_print_roles',
        'runtime_pause_guard', '_block_anonymous_print_template_static',
        'block_location_modules_when_disabled', 'refresh_session_lifetime',
        'enforce_initial_password_change', 'limit_query_string_length', 'enforce_read_only_role',
    ]
    # Flask applies after_request in reverse registration order.
    assert [fn.__name__ for fn in reversed(app.after_request_funcs[None])] == [
        'apply_security_headers', '_update_remember_cookie', '_log_slow_request',
    ]
    assert [fn.__name__ for fn in app.template_context_processors[None]] == [
        '_default_template_ctx_processor', '<lambda>', '_user_context_processor',
        'material_page_script_context', '_inject_print_url_helpers',
        'runtime_status_context', 'inject_print_alert_unread', 'inject_query_helpers',
    ]
    assert app.login_manager.unauthorized_callback is w.unauthorized
    assert [(code, handler) for code, handlers in app.error_handler_spec[None].items()
            for handler in handlers.values()] == [
        (404, w.not_found), (405, w.method_not_allowed), (400, w.handle_csrf_error),
        (500, w.internal_error), (None, w.handle_exception),
    ]


def test_register_server_jobs(monkeypatch):
    import backup_scheduler

    backup = Mock()
    share = Mock()
    scheduler = Mock()
    monkeypatch.setattr(backup_scheduler, 'register_backup_jobs', backup)
    for _ in range(2):
        scheduler.reset_mock()
        _register_server_jobs(scheduler, w.app, share)
        wechat, health = scheduler.add_job.call_args_list
        assert wechat.args == (share, 'interval')
        assert health.args[0].__name__ == '_print_health_check' and health.args[1:] == ('interval',)
        for call, name in ((wechat, 'wechat_share_due_check'), (health, 'print_health_check')):
            assert call.kwargs == dict(id=name, minutes=1, replace_existing=True, max_instances=1)
    assert backup.call_count == 2
    share.assert_not_called()
    scheduler.start.assert_not_called()
