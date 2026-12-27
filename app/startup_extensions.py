"""Flask extension setup. Each stage is called at its original point in startup."""
import os

from flask import g
from flask_login import LoginManager
from flask_wtf.csrf import CSRFProtect


def _init_csrf_and_uploads(app, env):
    if env == 'production':
        if not app.config.get('SESSION_COOKIE_SECURE'):
            # 能走到这里说明已通过 validate_production_security_config 的显式放行
            # （WMS_ALLOW_INSECURE_COOKIE=1），升级为高危告警并点名放行依据。
            app.logger.critical(
                '[SECURITY] SESSION_COOKIE_SECURE=False in production with explicit '
                'WMS_ALLOW_INSECURE_COOKIE=1 opt-in: session cookies transmitted over '
                'HTTP in plaintext (high risk, trusted intranet only). '
                'Set SESSION_COOKIE_SECURE=true and deploy behind HTTPS to remove this alert '
                '(AUDIT-2026-09-13-003 / BUG-2026-09-19-003).'
            )
        if not app.config.get('WTF_CSRF_ENABLED', True):
            app.logger.error(
                '[SECURITY] CSRF protection is DISABLED in production (WMS_DISABLE_CSRF is set). '
                'This exposes all state-changing endpoints to CSRF attacks. '
                'Unset WMS_DISABLE_CSRF immediately.'
            )

    # CSRF
    csrf = CSRFProtect(app)

    # Uploads
    upload_folder = app.config.get('UPLOAD_FOLDER', os.path.join(app.root_path, 'static', 'uploads'))
    app.config['UPLOAD_FOLDER'] = upload_folder
    return csrf, upload_folder


def _guard_schema_reset(app, db):
    _original_drop_all = getattr(db.drop_all, "_wms_original_drop_all", db.drop_all)

    def guarded_drop_all(*args, _orig=_original_drop_all, **kwargs):
        if not app.config.get('TESTING') or app.config.get('SQLALCHEMY_DATABASE_URI') != 'sqlite:///:memory:':
            raise RuntimeError('Refusing db.drop_all outside testing in-memory database')
        # 重建测试 schema 前释放旧 ORM 对象及登录缓存，避免跨用例复用已删除行。
        g.pop('_login_user', None)
        db.session.remove()
        return _orig(*args, **kwargs)

    db.drop_all = guarded_drop_all
    guarded_drop_all._wms_original_drop_all = _original_drop_all
    return guarded_drop_all


def _init_login(app):
    login_manager = LoginManager(app)
    login_manager.login_view = 'login'
    login_manager.login_message = '请先登录后再继续'
    login_manager.login_message_category = 'warning'
    login_manager.session_protection = 'basic'
    return login_manager
