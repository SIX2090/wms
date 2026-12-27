"""Separate import-time configuration reads from leased startup file writes."""
import logging
import os
import secrets
import sys

from startup_controls import _env_flag


def _read_value(path):
    try:
        with open(path, 'r', encoding='utf-8') as stream:
            return stream.read().strip()
    except OSError:
        return None


class StartupFiles:
    """Pending generated values belong to one Flask instance, never to process-wide defaults."""

    def __init__(self, app, env):
        self.env = env
        self.secret_file = os.path.join(app.instance_path, 'secret_key')
        self.helper_file = None
        self.pending_secret = None
        self.pending_helper = None
        if not app.config.get('SECRET_KEY'):
            # Reuse the stored key across restarts to preserve existing sessions.
            key = _read_value(self.secret_file)
            if key and len(key) >= 32:
                app.config['SECRET_KEY'] = key
                app.logger.info('SECRET_KEY loaded from persistent storage')
            else:
                self.pending_secret = secrets.token_hex(32)
                app.config['SECRET_KEY'] = self.pending_secret

        if not app.config.get('WECHAT_HELPER_TOKEN'):
            # Never fall back to a shared public token for the helper interface.
            self.helper_file = os.path.join(app.instance_path, 'wechat_helper_token')
            token = _read_value(self.helper_file)
            if token and len(token) >= 16:
                app.config['WECHAT_HELPER_TOKEN'] = token
            else:
                self.pending_helper = secrets.token_hex(16)
                app.config['WECHAT_HELPER_TOKEN'] = self.pending_helper

        self.log_folder = app.config.get('LOG_FOLDER')
        self.log_file = app.config.get('LOG_FILE')
        self.log_level = getattr(logging, str(app.config.get('LOG_LEVEL', 'INFO')).upper(), logging.INFO)
        self.log_formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(name)s - %(message)s')

    def configure_console(self, app):
        _safe_log_filter = None
        for handler in list(app.logger.handlers):
            if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
                app.logger.removeHandler(handler)

        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(self.log_formatter)
        console_handler.setLevel(self.log_level)
        app.logger.addHandler(console_handler)

        app.logger.setLevel(self.log_level)
        app.logger.propagate = False

        # AI_TASK: AI-R05
        # 挂载日志安全过滤器：自动脱敏 API Key / Bearer token / base64 图片 / 完整敏感原文
        # 验收硬性要求：日志不得泄露密钥或完整敏感原文
        try:
            from ai.security import SafeLogFilter
            _safe_log_filter = SafeLogFilter()
            app.logger.addFilter(_safe_log_filter)
            for _h in app.logger.handlers:
                _h.addFilter(_safe_log_filter)
        except Exception as _safe_filter_exc:  # noqa: BLE001 - 脱敏过滤器加载失败不阻塞启动
            app.logger.warning(f'SafeLogFilter 加载失败，日志脱敏未启用: {_safe_filter_exc}')

        # Log active configuration
        app.logger.info("Flask config loaded: env=%s, DEBUG=%s", self.env, app.config.get('DEBUG'))
        return _safe_log_filter

    def _persist_secret(self, app):
        if self.pending_secret:
            _instance_dir = os.path.dirname(self.secret_file)
            _persisted_ok = False
            try:
                os.makedirs(_instance_dir, exist_ok=True)
                if os.access(_instance_dir, os.W_OK):
                    with open(self.secret_file, 'w', encoding='utf-8') as _sk_f:
                        _sk_f.write(self.pending_secret)
                    try:
                        os.chmod(self.secret_file, 0o600)
                    except OSError:
                        pass
                    _persisted_ok = True
                    self.pending_secret = None
                    app.logger.warning('SECRET_KEY not set. A random key was generated and persisted to instance/secret_key. Set the SECRET_KEY environment variable for explicit control.')
                else:
                    app.logger.error(f'Instance directory {_instance_dir} is not writable. SECRET_KEY will not persist across restarts.')
            except OSError as _sk_err:
                app.logger.error(f'无法持久化 SECRET_KEY: {_sk_err}')
            if self.env == 'production' and not _persisted_ok and not _env_flag('WMS_ALLOW_AUTO_SECRET_KEY'):
                raise RuntimeError(
                    'SECRET_KEY is required in production. Set the SECRET_KEY environment variable, '
                    'or ensure the instance/ directory is writable for auto-persistence, '
                    'or set WMS_ALLOW_AUTO_SECRET_KEY=1 only for a controlled local/offline deployment.'
                )

    def _persist_helper(self, app):
        if self.pending_helper:
            try:
                os.makedirs(os.path.dirname(self.helper_file), exist_ok=True)
                with open(self.helper_file, 'w', encoding='utf-8') as _wh_f:
                    _wh_f.write(self.pending_helper)
                try:
                    os.chmod(self.helper_file, 0o600)
                except OSError:
                    pass
            except OSError as _wh_err:
                app.logger.error(f'无法持久化 WECHAT_HELPER_TOKEN: {_wh_err}')
            else:
                self.pending_helper = None
                app.logger.warning('WECHAT_HELPER_TOKEN not set. A random token was generated and persisted to instance/wechat_helper_token.')
        elif self.helper_file:
            # BUG-2026-08-16-019：存量/历史 token 文件若由旧版本创建未设权限，读取时补 chmod 600
            try:
                os.chmod(self.helper_file, 0o600)
            except OSError:
                pass

    def _attach_log_file(self, app):
        # 优先用显式 LOG_FOLDER；否则用 LOG_FILE 的父目录；保证 CI 等无 logs/ 环境能自愈
        if self.log_folder:
            os.makedirs(self.log_folder, exist_ok=True)
        elif self.log_file:
            _log_parent = os.path.dirname(self.log_file)
            if _log_parent:
                os.makedirs(_log_parent, exist_ok=True)
        if self.log_file and not any(
            isinstance(handler, logging.FileHandler)
            and os.path.abspath(getattr(handler, 'baseFilename', '')) == os.path.abspath(self.log_file)
            for handler in app.logger.handlers
        ):
            # Use RotatingFileHandler so logs don't grow without bound (max 10MB x 5 backups).
            from logging.handlers import RotatingFileHandler
            handler = RotatingFileHandler(
                self.log_file,
                maxBytes=app.config.get('LOG_MAX_BYTES', 10 * 1024 * 1024),
                backupCount=app.config.get('LOG_BACKUP_COUNT', 5),
                encoding='utf-8',
            )
            handler.setFormatter(self.log_formatter)
            handler.setLevel(self.log_level)
            for log_filter in app.logger.filters:
                handler.addFilter(log_filter)
            app.logger.addHandler(handler)

    def prepare(self, app, backup_dir, upload_folder, migrate_legacy_material_images):
        self._persist_secret(app)
        self._persist_helper(app)
        self._attach_log_file(app)
        # AI-CI-GREEN-004: 严禁先检查路径再创建，并发启动存在 TOCTOU 竞态。
        os.makedirs(backup_dir, exist_ok=True)
        os.makedirs(upload_folder, exist_ok=True)
        migrated_legacy_material_images = migrate_legacy_material_images(upload_folder)
        if migrated_legacy_material_images:
            app.logger.info('Migrated %s legacy material images to static uploads', migrated_legacy_material_images)
