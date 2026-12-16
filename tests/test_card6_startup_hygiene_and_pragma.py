# -*- coding: utf-8 -*-
"""卡片 6 纯单元测试（零 app 导入）：净化 import app 启动副作用、PRAGMA 方言分流与清理冲突 SYSTEM_CONFIG。"""
from __future__ import annotations

import ast
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine, event as sa_event

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
APP_PY = APP_DIR / 'app.py'
RUN_SERVER_PY = APP_DIR / 'run_server.py'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _is_main_guard(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == '__name__'
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == '__main__'
    )


def _call_names_in_node(node: ast.AST) -> list[str]:
    names: list[str] = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Name):
                names.append(sub.func.id)
            elif isinstance(sub.func, ast.Attribute):
                names.append(sub.func.attr)
    return names


def _load_pragma_helpers_from_app_ast():
    """从 app/app.py 抽取真实的 _set_sqlite_pragma / _register_sqlite_pragma_listener 源码执行，零导入副作用。"""
    source = APP_PY.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(APP_PY))
    picked = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if '_SQLITE_PRAGMA_REGISTERED' in targets:
                picked.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in (
            '_set_sqlite_pragma',
            '_register_sqlite_pragma_listener',
        ):
            picked.append(node)
    assert len(picked) == 3, 'app/app.py 必须定义 _SQLITE_PRAGMA_REGISTERED、_set_sqlite_pragma 和 _register_sqlite_pragma_listener'
    ns = {'db': SimpleNamespace(engine=None)}
    exec(compile(ast.Module(body=picked, type_ignores=[]), str(APP_PY), 'exec'), ns)
    return ns


def test_import_app_has_no_module_level_backup_or_auto_migrate_or_dead_system_config():
    """纯 import app 不得在模块顶层触发 backup_sqlite_on_startup / auto_migrate_database，且已清除冲突 SYSTEM_CONFIG。"""
    source = APP_PY.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(APP_PY))

    module_top_calls: list[tuple[int, str]] = []
    has_system_config_assign = False
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if _is_main_guard(node):
            continue
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == 'SYSTEM_CONFIG':
                    has_system_config_assign = True
        for name in _call_names_in_node(node):
            if name in ('backup_sqlite_on_startup', 'auto_migrate_database'):
                module_top_calls.append((node.lineno, name))

    assert module_top_calls == [], f'app/app.py 模块导入期仍存在禁止的顶层调用: {module_top_calls}'
    assert not has_system_config_assign, 'app/app.py 仍存在与 config.py 冲突的失效 SYSTEM_CONFIG 字典'
    assert 'SYSTEM_CONFIG' not in source, 'app/app.py 仍残留对 SYSTEM_CONFIG 的引用'


def test_explicit_startup_entrypoints_invoke_backup_before_initialize():
    """显式启动入口（run_server.py:main 与 app.py __main__）必须按先备份后初始化的顺序执行。"""
    # 1) app/run_server.py:main()
    rs_tree = ast.parse(RUN_SERVER_PY.read_text(encoding='utf-8'), filename=str(RUN_SERVER_PY))
    main_fn = next(n for n in rs_tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
    rs_calls = [
        (sub.lineno, sub.func.id)
        for sub in ast.walk(main_fn)
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
        and sub.func.id in ('_prepare_startup_files', 'backup_sqlite_on_startup', '_run_explicit_startup_maintenance', 'initialize_database')
    ]
    rs_names = [name for _, name in sorted(rs_calls)]
    assert rs_names.index('backup_sqlite_on_startup') < rs_names.index('initialize_database')
    assert rs_names == ['_prepare_startup_files', 'backup_sqlite_on_startup',
                        '_run_explicit_startup_maintenance', 'initialize_database']

    # 2) app/app.py if __name__ == '__main__'（文件含顶部加锁块与底部启动块，合并按行号排序核验）
    app_tree = ast.parse(APP_PY.read_text(encoding='utf-8'), filename=str(APP_PY))
    main_ifs = [n for n in app_tree.body if _is_main_guard(n)]
    assert main_ifs, 'app/app.py 缺少 __main__ 启动块'
    app_calls = [
        (sub.lineno, sub.func.id)
        for block in main_ifs
        for sub in ast.walk(block)
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
        and sub.func.id in ('_prepare_startup_files', 'backup_sqlite_on_startup', '_run_explicit_startup_maintenance', 'initialize_database')
    ]
    app_names = [name for _, name in sorted(app_calls)]
    assert app_names.index('backup_sqlite_on_startup') < app_names.index('initialize_database')
    assert app_names == ['_prepare_startup_files', 'backup_sqlite_on_startup',
                        '_run_explicit_startup_maintenance', 'initialize_database']

    # 3) initialize_database 内保留 PRAGMA 幂等调用，且在早退之后执行 auto_migrate_database
    init_fn = next(n for n in app_tree.body if isinstance(n, ast.FunctionDef) and n.name == 'initialize_database')
    init_calls = [
        (sub.lineno, sub.func.id)
        for sub in ast.walk(init_fn)
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
        and sub.func.id in ('_register_sqlite_pragma_listener', 'startup_db_upgrade_disabled', 'auto_migrate_database')
    ]
    init_names = [name for _, name in sorted(init_calls)]
    assert init_names == ['_register_sqlite_pragma_listener', 'startup_db_upgrade_disabled', 'auto_migrate_database']


def test_pragma_listener_frontloaded_right_after_db_init():
    """PRAGMA 监听器必须前移至 db.init_app(app) 紧下方并立即注册，避免滞后 4,000 行。"""
    source = APP_PY.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(APP_PY))
    db_init_line = None
    pragma_def_line = None
    pragma_init_call_line = None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == '_register_sqlite_pragma_listener':
            pragma_def_line = node.lineno
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            if isinstance(node.value.func, ast.Attribute) and node.value.func.attr == 'init_app':
                if isinstance(node.value.func.value, ast.Name) and node.value.func.value.id == 'db':
                    db_init_line = node.lineno
        if isinstance(node, ast.With) and '_register_sqlite_pragma_listener' in _call_names_in_node(node):
            pragma_init_call_line = node.lineno
    assert db_init_line is not None and pragma_def_line is not None and pragma_init_call_line is not None
    assert 0 < pragma_def_line - db_init_line < 60, '监听器定义应紧邻 db.init_app(app)'
    assert 0 < pragma_init_call_line - pragma_def_line < 60, '引擎初始化块应立即调用 _register_sqlite_pragma_listener()'


def test__set_sqlite_pragma():
    """A9 覆盖：_set_sqlite_pragma 作用于真实 SQLite 连接后正确启用 busy_timeout=30000 与 foreign_keys=ON。"""
    ns = _load_pragma_helpers_from_app_ast()
    conn = sqlite3.connect(':memory:')
    try:
        ns['_set_sqlite_pragma'](conn, None)
        assert conn.execute('PRAGMA busy_timeout').fetchone()[0] == 30000
        assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1
        assert conn.execute('PRAGMA synchronous').fetchone()[0] == 1  # NORMAL
    finally:
        conn.close()


def test__register_sqlite_pragma_listener():
    """A9 覆盖：按 dialect.name == 'sqlite' 方言分流，非 SQLite 跳过，SQLite 引擎幂等注册并真实生效。"""
    ns = _load_pragma_helpers_from_app_ast()
    register = ns['_register_sqlite_pragma_listener']

    # 1) 非 SQLite 方言（PostgreSQL / MySQL）必须直接跳过且不置位全局标记
    for non_sqlite in ('postgresql', 'mysql', 'oracle', None):
        fake_engine = SimpleNamespace(dialect=SimpleNamespace(name=non_sqlite))
        assert register(engine=fake_engine) is False
        assert ns['_SQLITE_PRAGMA_REGISTERED'] is False

    # 2) 真实 SQLite 引擎注册一次并幂等生效
    sqlite_engine = create_engine('sqlite:///:memory:')
    try:
        assert register(engine=sqlite_engine) is True
        assert sa_event.contains(sqlite_engine, 'connect', ns['_set_sqlite_pragma'])
        # 重复注册幂等
        assert register(engine=sqlite_engine) is True
        with sqlite_engine.connect() as conn:
            assert conn.exec_driver_sql('PRAGMA busy_timeout').fetchone()[0] == 30000
            assert conn.exec_driver_sql('PRAGMA foreign_keys').fetchone()[0] == 1
    finally:
        sqlite_engine.dispose()


def test_config_password_min_length_single_source():
    """app/config.py 统一承载 PASSWORD_MIN_LENGTH，取代冲突的 SYSTEM_CONFIG。"""
    import config as cfg

    assert cfg.Config.PASSWORD_MIN_LENGTH == 6
    assert cfg._env_int('__WMS_NONEXISTENT_PWD_MIN__', 6, minimum=1) == 6
