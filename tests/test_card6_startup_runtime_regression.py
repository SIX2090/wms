# -*- coding: utf-8 -*-
"""卡片 6 隔离运行态回归：验证非 SQLite 方言跳过、initialize_database 迁移顺序及密码最小长度配置。"""
from __future__ import annotations

from types import SimpleNamespace

import app as w


def test_runtime_pragma_listener_skips_non_sqlite_and_keeps_default_sqlite_registered():
    """导入期已自动为默认 SQLite 引擎注册 PRAGMA，同时对非 SQLite 引擎安全跳过。"""
    assert w._SQLITE_PRAGMA_REGISTERED is True
    fake_pg = SimpleNamespace(dialect=SimpleNamespace(name='postgresql'))
    assert w._register_sqlite_pragma_listener(engine=fake_pg) is False


def test_runtime_initialize_database_runs_auto_migrate_before_create_all(monkeypatch):
    """显式调用 initialize_database() 在允许升级时应先跑 auto_migrate_database() 再跑 db.create_all()。"""
    events: list[str] = []
    monkeypatch.setattr(w, '_register_sqlite_pragma_listener', lambda: events.append('pragma'))
    monkeypatch.setattr(w, 'startup_db_upgrade_disabled', lambda: False)
    monkeypatch.setattr(w, 'auto_migrate_database', lambda: events.append('auto_migrate'))
    monkeypatch.setattr(w.db, 'create_all', lambda: events.append('create_all'))
    for fn_name in (
        'ensure_bootstrap_admin_user',
        'ensure_admin_user_exists',
        'ensure_default_warehouses',
        'ensure_default_system_settings',
        'ensure_default_print_templates',
        'ensure_builtin_excel_doc_templates',
        'ensure_material_category_tree_defaults',
        '_wechat_share_default_config',
    ):
        monkeypatch.setattr(w, fn_name, lambda *a, **kw: None)
    monkeypatch.setattr(w.Unit, 'query', SimpleNamespace(filter_by=lambda **kw: SimpleNamespace(first=lambda: None)))
    monkeypatch.setattr(
        w.MaterialCategory, 'query', SimpleNamespace(filter_by=lambda **kw: SimpleNamespace(first=lambda: None))
    )

    with w.app.app_context():
        w.initialize_database()

    assert events == ['pragma', 'auto_migrate', 'create_all']


def test_runtime_validate_password_strength_reads_config_and_env(monkeypatch):
    """移除 SYSTEM_CONFIG 后，validate_password_strength 遵循 env > app.config > 默认 6 的优先级。"""
    assert not hasattr(w, 'SYSTEM_CONFIG')
    monkeypatch.delenv('PASSWORD_MIN_LENGTH', raising=False)
    monkeypatch.setitem(w.app.config, 'PASSWORD_MIN_LENGTH', 6)
    assert w.validate_password_strength('12345')[0] is False
    assert w.validate_password_strength('123456') == (True, None)

    monkeypatch.setitem(w.app.config, 'PASSWORD_MIN_LENGTH', 8)
    assert w.validate_password_strength('1234567')[0] is False
    assert w.validate_password_strength('12345678') == (True, None)

    monkeypatch.setenv('PASSWORD_MIN_LENGTH', '10')
    assert w.validate_password_strength('123456789')[0] is False
    assert w.validate_password_strength('1234567890') == (True, None)
