"""验证导入和显式启动边界，不启动服务器。"""
import ast
from pathlib import Path

import app as w

ROOT = Path(__file__).resolve().parents[1]


def test_import_skips_maintenance_and_file_writes():
    tree = ast.parse((ROOT / 'app/app.py').read_text(encoding='utf-8'))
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
    for name, value in {
        '_secret_key_file': str(tmp_path / 'instance/key'), '_new_key': 'synthetic-only-key',
        '_pending_secret_key': True, '_wh_token_file': str(tmp_path / 'instance/helper'),
        '_new_wh_token': 'synthetic-only-helper', '_pending_helper_token': True,
        'log_folder': str(tmp_path / 'logs'), 'log_file': str(tmp_path / 'logs/isolated.log'),
        'BACKUP_DIR': str(tmp_path / 'backups'), 'UPLOAD_FOLDER': str(tmp_path / 'uploads'),
    }.items():
        monkeypatch.setattr(w, name, value, raising=False)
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
