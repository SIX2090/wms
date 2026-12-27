"""Isolated ORM events and backup boundary. No WMS application import."""
import ast
from datetime import datetime
import importlib.util
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch

from flask import Flask
from sqlalchemy import create_engine, event

APP = Path(__file__).resolve().parents[1] / 'app'


def _load(name):
    spec = importlib.util.spec_from_file_location(name, APP / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ops():
    ns = dict(_SQLITE_PRAGMA_REGISTERED=False, db=Obj(), Path=Path, datetime=datetime,
              os=os, __file__=str(APP / 'app.py'))
    tree = ast.parse((APP / 'app.py').read_text(encoding='utf8'))
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in (
                '_set_sqlite_pragma', '_register_sqlite_pragma_listener'):
            exec(compile(ast.Module([n], []), 'app.py', 'exec'), ns)
    assert any(isinstance(n, ast.ImportFrom) and n.module == 'assembly.storage_api'
               and any(a.name == '_startup_backup_interval_seconds' and not a.asname for a in n.names)
               for n in tree.body)
    storage = ast.parse((APP / 'assembly/storage_api.py').read_bytes())
    assert any(
        isinstance(n, ast.ImportFrom) and n.module == 'sqlite_startup'
        and any(alias.name == '_startup_backup_interval_seconds' and not alias.asname for alias in n.names)
        for n in storage.body
    )
    ns['_remove_backup_with_sidecars'] = _load('sqlite_startup')._remove_backup_with_sidecars
    ns['_startup_backup_interval_seconds'] = _load('sqlite_startup')._startup_backup_interval_seconds
    # Exercise the real backup dispatch, without executing the server or DDL.
    main = next(n for n in tree.body if isinstance(n, ast.If)
                and ast.unparse(n.test) == "__name__ == '__main__'"
                and any(isinstance(x, ast.Call) and ast.unparse(x.func) == 'backup_sqlite_on_startup'
                        for x in ast.walk(n)))
    context = next(n for n in ast.walk(main) if isinstance(n, ast.With)
                   and ast.unparse(n.items[0].context_expr) == 'app.app_context()')
    dispatch = next(n for n in context.body if any(
        isinstance(x, ast.Call) and ast.unparse(x.func) == 'backup_sqlite_on_startup'
        for x in ast.walk(n)))
    return ns, compile(ast.Module([dispatch], []), 'backup-dispatch', 'exec')


class StartupBoundary(unittest.TestCase):
    def test_set_sqlite_pragma(self):
        ns, _ = _ops()
        with tempfile.TemporaryDirectory() as root:
            for url, expected in [('sqlite:///:memory:', 'memory'),
                                  ('sqlite:///' + (Path(root) / 'test.db').as_posix(), 'wal')]:
                engine = create_engine(url)
                ns['db'].engine = engine
                connections = []
                event.listen(engine, 'connect', lambda *args: connections.append(1))
                for _ in range(2):
                    ns['_register_sqlite_pragma_listener']()
                self.assertFalse(connections)
                for _ in range(2):
                    try:
                        with engine.connect() as conn:
                            for key, value in [('journal_mode', expected), ('synchronous', 1),
                                               ('busy_timeout', 30000), ('foreign_keys', 1)]:
                                self.assertEqual(conn.exec_driver_sql('PRAGMA ' + key).scalar(), value)
                    finally:
                        engine.dispose()
                self.assertEqual(len(connections), 2)

    def test_default_engine_rebinding(self):
        ns, _ = _ops()
        engines = [create_engine('sqlite:///:memory:') for _ in range(2)]
        try:
            for engine in [*engines, engines[0]]:
                ns['db'].engine = engine
                ns['_register_sqlite_pragma_listener']()
                self.assertTrue(event.contains(engine, 'connect', ns['_set_sqlite_pragma']))
                with engine.connect() as conn:
                    self.assertEqual(conn.exec_driver_sql('PRAGMA busy_timeout').scalar(), 30000)
        finally:
            for engine in engines:
                engine.dispose()

    def test_non_sqlite(self):
        ns, _ = _ops()
        ns['db'].engine = Obj(dialect=Obj(name='other'))
        with patch.object(event, 'listens_for') as register:
            ns['_register_sqlite_pragma_listener']()
            register.assert_not_called()

    def test_server_database_lease_active(self):
        guard = _load('runtime_guard')
        # No dispatch without a live lease, including in the explicit startup path.
        ns, code = _ops()
        with tempfile.TemporaryDirectory() as root, patch.dict(sys.modules, sqlite_snapshot=_load('sqlite_snapshot')):
            local = Path(root) / 'instance'
            local.mkdir()
            source = local / 'synthetic-lease.db'
            conn = sqlite3.connect(source)
            conn.execute('create table stock(q integer)')
            conn.execute('insert into stock values(10)')
            conn.commit()
            conn.close()
            url = 'sqlite:///' + source.as_posix()
            folder = Path(root) / 'copies'
            app = Flask(__name__, instance_path=str(local))
            app.config.update(BACKUP_FOLDER=str(folder), SQLALCHEMY_DATABASE_URI='sqlite:///synthetic-lease.db')
            with patch.dict(sys.modules, runtime_guard=guard, sqlite_startup=_load('sqlite_startup')):
                startup = _load('startup_database').StartupDatabase(app)
            app.extensions['wms_maintenance_paths'] = Obj(sqlite_path=startup._resolve_sqlite_db_path)
            ns.update(app=app, runtime_guard=guard, backup_sqlite_on_startup=startup.backup_sqlite_on_startup)
            callbacks = []
            with patch.dict(os.environ, WMS_SKIP_STARTUP_BACKUP='0', WMS_NO_DB_TOUCH='1',
                            WMS_STARTUP_BACKUP_MIN_INTERVAL_SECONDS='600'):
                exec(code, ns)
                self.assertFalse(folder.exists(), 'plain import created backup')
                with patch.object(guard.atexit, 'register', callbacks.append):
                    guard.hold_server_database_lease({'DATABASE_URL': url})
                try:
                    with patch.dict(app.config, SQLALCHEMY_DATABASE_URI='sqlite:///other-synthetic.db'):
                        with self.assertRaisesRegex(RuntimeError, '租约不一致'):
                            exec(code, ns)
                    with patch.dict(os.environ, WMS_SKIP_STARTUP_BACKUP='1'):
                        exec(code, ns)
                        self.assertFalse(folder.exists())
                    exec(code, ns)
                    exec(code, ns)
                    copies = list(folder.glob('*.db'))
                    self.assertEqual(len(copies), 1)
                    db = sqlite3.connect(copies[0])
                    try:
                        self.assertEqual(db.execute('pragma integrity_check').fetchone(), ('ok',))
                        self.assertEqual(db.execute('select q from stock').fetchone(), (10,))
                    finally:
                        db.close()
                finally:
                    callbacks[0]()
                self.assertFalse(guard.server_database_lease_active())


if __name__ == '__main__':
    unittest.main()
