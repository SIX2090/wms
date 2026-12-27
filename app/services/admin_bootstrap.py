"""显式数据库初始化的管理员保护。导入只定义策略，不访问用户表。"""
from datetime import datetime
import os

from werkzeug.security import check_password_hash, generate_password_hash

from db import db
from models import User
from services.account_queries import DISABLED_USER_STATUSES


def _bind_bootstrap_admin(app):
    def ensure_bootstrap_admin_user():
        """Create an initial admin account when the user table is empty."""
        if User.query.count() > 0:
            return None

        username = (os.environ.get('WMS_BOOTSTRAP_USERNAME') or 'admin').strip() or 'admin'
        configured_password = (os.environ.get('WMS_BOOTSTRAP_PASSWORD') or '').strip()
        is_non_prod = bool(
            app.config.get('TESTING')
            or app.debug
            or os.environ.get('FLASK_ENV', '').strip().lower() in ('testing', 'development')
            or os.environ.get('WMS_ALLOW_SYNTHETIC_TEST_DB') == '1'
        )
        if not configured_password and not is_non_prod:
            raise RuntimeError(
                'G10 安全门禁：生产环境初始化空库必须显式配置 WMS_BOOTSTRAP_PASSWORD，禁止自动创建默认弱口令 admin/admin'
            )
        password = os.environ.get('WMS_BOOTSTRAP_PASSWORD') or 'admin'
        if not configured_password:
            app.logger.warning(
                "WMS_BOOTSTRAP_PASSWORD not set (non-production mode). Using default password 'admin'. "
                "Please set WMS_BOOTSTRAP_PASSWORD environment variable for a secure password."
            )
        user = User(
            username=username,
            password_hash=generate_password_hash(password),
            role='admin',
            status='normal',
            created_at=datetime.now(),
            must_change_password=(password == 'admin'),
        )
        db.session.add(user)
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to create bootstrap admin user: {e}")
            raise
        app.logger.warning("Bootstrap admin account created: username=%s.", username)
        return user

    return ensure_bootstrap_admin_user


def _bind_admin_recovery(app, _env_flag):
    def ensure_admin_user_exists():
        """Ensure admin user exists; create if missing, unlock only if disabled."""
        user = User.query.filter_by(username='admin').first()
        if user:
            # 已有账号按持久化口令判断，保留密码重置流程设置的强制改密标记。
            try:
                if not user.must_change_password and check_password_hash(user.password_hash, 'admin'):
                    user.must_change_password = True
                    db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'Failed to sync must_change_password for admin: {e}')
            # 仅在账号被显式 disabled 时启动期解锁；is_locked（因登录失败次数过多触发的临时锁定）
            # 应等待 locked_until 自然到期，避免攻击者通过触发重启重置锁定计数绕过暴力破解保护。
            #
            # G10（2026-11-11 体检缺口）：原来这里是**无条件**解锁——"停用 admin"
            # 这条安全动作，只要重启一次就自动失效，等于停用不了；而停用 admin 恰恰是
            # 账号泄露时的第一处置手段。改为显式开关，**默认不解锁**：
            #   - 现网托管入口（run_wms_task.bat / start_wms_offline.bat 设
            #     WMS_NO_DB_TOUCH=1）下 initialize_database() 早退，本函数根本不执行，
            #     故改默认值对现网无即时行为变化；
            #   - 首次部署/手工初始化路径下也不再"静默解锁"，符合"停用即停用"；
            #   - 确有误禁需要恢复时，设 WMS_AUTO_UNLOCK_DISABLED_ADMIN=1 重启一次，
            #     解锁后立即改回 0（下方 warning 日志可作审计证据）。
            # 不会把人锁死在门外：user_auth 的停用保护已保证不能停用自己、且至少保留
            # 一个启用状态的管理员（_has_other_active_admin）。
            if user.status == 'disabled' and _env_flag('WMS_AUTO_UNLOCK_DISABLED_ADMIN'):
                user.status = 'normal'
                try:
                    db.session.commit()
                except Exception as e:
                    db.session.rollback()
                    app.logger.error(f"Failed to unlock admin account: {e}")
                app.logger.warning(
                    "Admin account auto-unlocked by WMS_AUTO_UNLOCK_DISABLED_ADMIN=1 "
                    "(was disabled). Unset this variable after recovery."
                )
            return user

        # AUD-022 / G10：库内已有其他活跃管理员时不再强行重建 admin，避免管理员更名/替换后复活默认账号
        if User.query.filter(User.role == 'admin', ~User.status.in_(DISABLED_USER_STATUSES)).first():
            return None

        configured_bootstrap = (os.environ.get('WMS_BOOTSTRAP_PASSWORD') or '').strip()
        is_non_prod = bool(
            app.config.get('TESTING')
            or app.debug
            or os.environ.get('FLASK_ENV', '').strip().lower() in ('testing', 'development')
            or os.environ.get('WMS_ALLOW_SYNTHETIC_TEST_DB') == '1'
        )
        if not configured_bootstrap and not is_non_prod:
            raise RuntimeError(
                'G10 安全门禁：生产环境初始化管理员必须显式配置 WMS_BOOTSTRAP_PASSWORD，禁止自动创建默认弱口令 admin/admin'
            )
        bootstrap_password = configured_bootstrap or 'admin'
        if not configured_bootstrap:
            app.logger.warning(
                "WMS_BOOTSTRAP_PASSWORD not set (non-production mode). Using default password 'admin'. "
                "Please set WMS_BOOTSTRAP_PASSWORD environment variable for a secure password."
            )
        user = User(
            username='admin',
            password_hash=generate_password_hash(bootstrap_password),
            role='admin',
            status='normal',
            created_at=datetime.now(),
            must_change_password=(bootstrap_password == 'admin'),
        )
        db.session.add(user)
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to create admin user: {e}")
            raise
        app.logger.warning("Admin user created with default password 'admin'. Please set WMS_BOOTSTRAP_PASSWORD for a secure password.")
        return user

    return ensure_admin_user_exists
