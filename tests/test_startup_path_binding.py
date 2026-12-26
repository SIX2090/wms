"""历史迁移只依赖入口当前配置。所有 SQL 都在私有 SQLite 内存库执行。"""
import builtins
from contextvars import Context
import importlib.util
import sqlite3
from unittest.mock import Mock

from flask import has_app_context
import pytest

import app as wms
import legacy_migrate


def _migrate():
    assert not has_app_context()
    return wms.auto_migrate_database()


@pytest.fixture
def guarded_migration(monkeypatch):
    """连库默认拒绝，连同二次导入 WMS 一起记录，防止吞错后假绿。"""
    connect = sqlite3.connect
    forbidden = Mock(side_effect=AssertionError('不允许额外连接或重新导入入口'))
    real_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == 'app' or name.startswith('app.'):
            forbidden(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(sqlite3, 'connect', forbidden)
    monkeypatch.setattr(sqlite3.dbapi2, 'connect', forbidden)
    monkeypatch.setattr(builtins, '__import__', guarded_import)
    yield connect
    forbidden.assert_not_called()


def test_legacy_migration_import_never_opens_database(guarded_migration):
    # 在新命名空间执行真实模块，不能 reload 或替换已注册到应用的模块。
    spec = importlib.util.spec_from_file_location('isolated_legacy_migration', legacy_migrate.__file__)
    isolated = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(isolated)
    assert callable(isolated.auto_migrate_database)
    assert wms.auto_migrate_database is legacy_migrate.auto_migrate_database


def test_auto_migrate_database(monkeypatch, tmp_path, guarded_migration):
    missing = tmp_path / 'missing.db'
    for target in (None, str(missing), None):
        resolve = Mock(return_value=target)
        monkeypatch.setattr(wms, '_resolve_sqlite_db_path', resolve)
        assert Context().run(_migrate) is None
        resolve.assert_called_once_with()
    assert not missing.exists()


@pytest.mark.parametrize('reject_status_column', [False, True])
def test_migration_resolves_each_target_and_closes_each_connection(
        monkeypatch, tmp_path, guarded_migration, reject_status_column):
    # 只用空标记文件经过真实 exists 检查，禁止 SQLite 打开任何磁盘文件。
    targets = [tmp_path / name for name in ('first', 'second')]
    opened = []
    connections = []
    warnings = Mock(wraps=wms.app.logger.warning)
    monkeypatch.setattr(wms.app.logger, 'warning', warnings)

    def memory_only(path, *, timeout):
        assert path == str(targets[len(opened)])
        assert timeout == 60
        opened.append(path)
        conn = guarded_migration(':memory:')
        assert all(not row[2] for row in conn.execute('PRAGMA database_list'))
        # 省略 supplier_id 等列，触发真实索引失败日志及继续迁移分支。
        conn.execute('CREATE TABLE material (id INTEGER PRIMARY KEY)')
        statements = []
        conn.set_trace_callback(statements.append)
        if reject_status_column:
            def deny_alter(action, *_args):
                return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_ALTER_TABLE else sqlite3.SQLITE_OK
            conn.set_authorizer(deny_alter)
        connections.append((conn, statements))
        return conn

    monkeypatch.setattr(sqlite3, 'connect', memory_only)
    for index, target in enumerate(targets, start=1):
        target.touch()
        resolve = Mock(return_value=str(target))
        monkeypatch.setattr(wms, '_resolve_sqlite_db_path', resolve)
        if reject_status_column:
            with pytest.raises(sqlite3.DatabaseError, match='not authorized'):
                Context().run(_migrate)
        else:
            assert Context().run(_migrate) is None
        resolve.assert_called_once_with()
        assert len(opened) == index
        assert target.read_bytes() == b''
        conn, statements = connections[-1]
        assert 'BEGIN EXCLUSIVE' in statements
        assert any('CREATE TABLE IF NOT EXISTS opening_stock_doc' in sql for sql in statements)
        if reject_status_column:
            assert 'ROLLBACK' in statements and 'COMMIT' not in statements
        else:
            assert any('ALTER TABLE material ADD COLUMN status' in sql for sql in statements)
            assert 'COMMIT' in statements and 'ROLLBACK' not in statements
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute('SELECT 1')
        assert any('索引创建失败' in call.args[0] for call in warnings.call_args_list)
        warnings.reset_mock()
    assert opened == list(map(str, targets))


def test_configure_legacy_migration(guarded_migration):
    spec = importlib.util.spec_from_file_location('unbound_migration', legacy_migrate.__file__)
    isolated = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(isolated)
    with pytest.raises(RuntimeError, match='未装配'):
        isolated.auto_migrate_database()
    resolve = Mock(return_value=None)
    with pytest.raises(TypeError, match='回调'):
        isolated.configure_legacy_migration(resolve_path=resolve, warn=None)
    with pytest.raises(RuntimeError, match='未装配'):
        isolated.auto_migrate_database()
    warn = Mock()
    isolated.configure_legacy_migration(resolve_path=resolve, warn=warn)
    resolve.assert_not_called()
    isolated.auto_migrate_database()
    resolve.assert_called_once_with()
    warn.assert_not_called()


def test_configure_sqlite_maintenance(monkeypatch, guarded_migration):
    import sqlite_startup
    with pytest.raises(TypeError):
        sqlite_startup.configure_sqlite_maintenance(None, logger=lambda: wms.app.logger)

    resolve = Mock(return_value=None)
    monkeypatch.setattr(wms, '_resolve_sqlite_db_path', resolve)
    Context().run(wms.ensure_department_table)
    resolve.assert_called_once_with()


def _verify_maintenance_path(fn, monkeypatch, tmp_path):
    # 使用入口已绑定的延迟回调，每次调用都读取当前配置。
    resolve = Mock(return_value=None)
    monkeypatch.setattr(wms, '_resolve_sqlite_db_path', resolve)
    Context().run(fn)
    resolve.assert_called_once_with()
    Context().run(fn, str(tmp_path / 'missing.db'))
    resolve.assert_called_once_with()
    assert not (tmp_path / 'missing.db').exists()


def test_ensure_print_job_columns(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_print_job_columns, monkeypatch, tmp_path)


def test_ensure_excel_print_template_table(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_excel_print_template_table, monkeypatch, tmp_path)


def test_ensure_department_table(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_department_table, monkeypatch, tmp_path)


def test_ensure_outbound_department_columns(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_outbound_department_columns, monkeypatch, tmp_path)


def test_ensure_stock_transaction_warehouse_id_column(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_stock_transaction_warehouse_id_column, monkeypatch, tmp_path)


def test_ensure_inventory_check_columns(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_inventory_check_columns, monkeypatch, tmp_path)


def test_ensure_sales_return_source_columns(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_sales_return_source_columns, monkeypatch, tmp_path)


def test_ensure_material_status_column(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_material_status_column, monkeypatch, tmp_path)


def test_ensure_material_dedupe_unique_index(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_material_dedupe_unique_index, monkeypatch, tmp_path)


def test_ensure_purchase_return_source_columns(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_purchase_return_source_columns, monkeypatch, tmp_path)


def test_ensure_in_order_item_batch_columns(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_in_order_item_batch_columns, monkeypatch, tmp_path)


def test_ensure_opening_stock_doc_table(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_opening_stock_doc_table, monkeypatch, tmp_path)


def test_cleanup_dangling_opening_stock_transactions(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.cleanup_dangling_opening_stock_transactions, monkeypatch, tmp_path)


def test_ensure_opening_stock_doc_columns(monkeypatch, tmp_path, guarded_migration):
    _verify_maintenance_path(wms.ensure_opening_stock_doc_columns, monkeypatch, tmp_path)
