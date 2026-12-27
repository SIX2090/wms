"""验证导入和显式启动边界，不启动服务器。"""
import ast
from pathlib import Path

import app as w

ROOT = Path(__file__).resolve().parents[1]


def test_import_skips_maintenance_and_file_writes():
    modules = ['app', 'startup_controls', 'startup_files', 'startup_database', 'startup_extensions',
               'startup_jobs', 'static_assets', 'core/request_hooks', 'core/error_handlers', 'core/template_context']
    for name in modules:
        _check_import_boundary(ROOT / 'app' / (name + '.py'))


def _check_import_boundary(path):
    tree = ast.parse(path.read_bytes())
    forbidden = {'_run_startup_db_maintenance', '_run_explicit_startup_maintenance',
                 '_prepare_startup_files', 'migrate_legacy_material_images', '_stock_txn_backfill_ready',
                 'backfill_stock_txn_warehouse_id', 'backup_sqlite_on_startup', 'init_notification_scheduler',
                 'auto_migrate_database', 'RotatingFileHandler', 'os.makedirs', 'os.chmod'}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'":
            continue
        for call in (n for n in ast.walk(node) if isinstance(n, ast.Call)):
            assert ast.unparse(call.func) not in forbidden, call.lineno
            if ast.unparse(call.func) == 'open':
                mode = next((k.value for k in call.keywords if k.arg == 'mode'), None)
                if mode is None and len(call.args) > 1:
                    mode = call.args[1]
                assert mode is None or ast.literal_eval(mode) in ('r', 'rb', 'rt'), call.lineno


def test__prepare_startup_files(tmp_path, monkeypatch):
    import logging
    state = w._startup_files
    monkeypatch.setattr(state, 'secret_file', str(tmp_path / 'instance/key'))
    monkeypatch.setattr(state, 'helper_file', str(tmp_path / 'instance/helper'))
    monkeypatch.setattr(state, 'pending_secret', 'synthetic-only-key')
    monkeypatch.setattr(state, 'pending_helper', 'synthetic-only-helper')
    monkeypatch.setattr(state, 'log_folder', str(tmp_path / 'logs'))
    monkeypatch.setattr(state, 'log_file', str(tmp_path / 'logs/isolated.log'))
    monkeypatch.setattr(w, 'BACKUP_DIR', str(tmp_path / 'backups'))
    monkeypatch.setattr(w, 'UPLOAD_FOLDER', str(tmp_path / 'uploads'))
    uploads = []
    monkeypatch.setattr(w, 'migrate_legacy_material_images', lambda folder: uploads.append(folder))
    original = list(w.app.logger.handlers)
    try:
        w._prepare_startup_files()
        key = tmp_path / 'instance/key'
        token = tmp_path / 'instance/helper'
        assert key.read_text() == 'synthetic-only-key'
        assert token.read_text() == 'synthetic-only-helper'
        assert (tmp_path / 'backups').is_dir() and (tmp_path / 'uploads').is_dir()
        first = (key.stat().st_mtime_ns, token.stat().st_mtime_ns)
        w._prepare_startup_files()
        assert (key.stat().st_mtime_ns, token.stat().st_mtime_ns) == first
        assert uploads == [str(tmp_path / 'uploads')] * 2
        new = [h for h in w.app.logger.handlers if h not in original]
        assert len(new) == 1 and isinstance(new[0], logging.FileHandler)
        assert w._safe_log_filter in new[0].filters
    finally:
        for handler in list(w.app.logger.handlers):
            if handler not in original:
                w.app.logger.removeHandler(handler)
                handler.close()


def test__run_explicit_startup_maintenance(monkeypatch):
    def unexpected(*args):
        raise AssertionError('strong no-touch must not query or write the database')
    monkeypatch.setenv('WMS_NO_DB_TOUCH', '1')
    monkeypatch.setattr(w, '_stock_txn_backfill_ready', unexpected)
    monkeypatch.setattr(w, 'ensure_print_job_columns', unexpected)
    w._run_explicit_startup_maintenance()


def test_configure_console(tmp_path):
    import logging
    from types import SimpleNamespace

    from ai.security import SafeLogFilter
    from startup_files import StartupFiles

    logger = logging.Logger('synthetic-entry')
    logger.addHandler(logging.StreamHandler())
    target = tmp_path / 'instance'
    config = dict(LOG_LEVEL='warning', LOG_FILE=str(tmp_path / 'logs' / 'startup.log'))
    app = SimpleNamespace(config=config, logger=logger, instance_path=str(target))
    state = StartupFiles(app, 'testing')
    redaction = state.configure_console(app)
    assert isinstance(redaction, SafeLogFilter)
    assert logger.level == logging.WARNING and not logger.propagate
    console, = logger.handlers
    assert isinstance(console, logging.StreamHandler) and not isinstance(console, logging.FileHandler)
    assert redaction in logger.filters and redaction in console.filters
    assert not list(tmp_path.iterdir())
    assert config['SECRET_KEY'] == state.pending_secret and len(state.pending_secret) == 64
    assert config['WECHAT_HELPER_TOKEN'] == state.pending_helper and len(state.pending_helper) == 32


def test_prepare(tmp_path):
    import logging
    from types import SimpleNamespace

    from startup_files import StartupFiles

    target = tmp_path / 'instance'
    target.mkdir()
    (target / 'secret_key').write_text('s' * 32)
    (target / 'wechat_helper_token').write_text('w' * 16)
    app = SimpleNamespace(config={}, logger=logging.Logger('synthetic-files'), instance_path=str(target))
    state = StartupFiles(app, 'testing')
    assert state.pending_secret is None and state.pending_helper is None
    assert app.config == {'SECRET_KEY': 's' * 32, 'WECHAT_HELPER_TOKEN': 'w' * 16}
    before = {p: p.stat().st_mtime_ns for p in target.iterdir()}
    migrations = []
    state.prepare(app, tmp_path / 'backups', tmp_path / 'uploads', migrations.append)
    assert migrations == [tmp_path / 'uploads']
    assert {p: p.stat().st_mtime_ns for p in target.iterdir()} == before


def test_failed_secret_persistence_requires_explicit_opt_in(tmp_path, monkeypatch):
    import logging
    from types import SimpleNamespace

    import pytest
    from startup_files import StartupFiles

    # A regular file cannot be traversed as an instance directory, even for privileged test users.
    blocked = tmp_path / 'not-a-directory'
    blocked.touch()
    app = SimpleNamespace(config={'WECHAT_HELPER_TOKEN': 'synthetic-only'},
                          logger=logging.Logger('synthetic-denied'), instance_path=str(blocked))
    state = StartupFiles(app, 'production')
    monkeypatch.delenv('WMS_ALLOW_AUTO_SECRET_KEY', raising=False)
    migrations = []
    with pytest.raises(RuntimeError, match='SECRET_KEY is required in production'):
        state.prepare(app, tmp_path / 'backup', tmp_path / 'uploads', migrations.append)
    assert not migrations and not (tmp_path / 'backup').exists()
    monkeypatch.setenv('WMS_ALLOW_AUTO_SECRET_KEY', '1')
    state.prepare(app, tmp_path / 'backup', tmp_path / 'uploads', migrations.append)
    assert migrations == [tmp_path / 'uploads']
    assert state.pending_secret == app.config['SECRET_KEY']
    assert blocked.read_bytes() == b''
