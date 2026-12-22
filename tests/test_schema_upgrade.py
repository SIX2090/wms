"""Old schema -> explicit additive upgrade; preserve existing row values."""
import ast
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine
import app as w
from schema_upgrade import plan_schema_upgrade, apply_schema_upgrade

ROOT = Path(__file__).resolve().parents[1]


def old_database(path):
    metadata = MetaData()
    for table in w.db.metadata.tables.values():
        if table.name != 'material_image':
            table.to_metadata(metadata)
    table = metadata.tables['in_order']
    removed = {'source_sales_order_id', 'source_purchase_order_id'}
    for constraint in list(table.constraints):
        if any(c.name in removed for c in constraint.columns):
            table.constraints.remove(constraint)
    for column in list(table.columns):
        if column.name in removed:
            table._columns.remove(column)
    engine = create_engine('sqlite:///' + path.as_posix())
    metadata.create_all(engine); engine.dispose()
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("INSERT INTO material(id,code,name,stock) VALUES(1,'KEEP','保留物料',12.5)")


def test_plan_schema_upgrade(tmp_path):
    path = tmp_path / 'old.sqlite'; old_database(path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as conn:
        plan = plan_schema_upgrade(conn, w.db.metadata)
    assert not plan['blocked']
    assert len(plan['statements']) >= 3
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_apply_schema_upgrade(tmp_path):
    path = tmp_path / 'old.sqlite'; old_database(path)
    with closing(sqlite3.connect(path)) as conn, conn:
        before = conn.execute('SELECT * FROM material').fetchall()
        assert apply_schema_upgrade(conn, w.db.metadata) >= 3
        assert conn.execute('SELECT * FROM material').fetchall() == before
        assert not plan_schema_upgrade(conn, w.db.metadata)['statements']
        assert apply_schema_upgrade(conn, w.db.metadata) == 0
    engine = create_engine('sqlite:///' + path.as_posix())
    from startup_check import schema_diff
    assert schema_diff(w.app, w.db, engine=engine)[0] == []
    engine.dispose()


def test_upgrade_cli_preview_backup_and_no_bootstrap(tmp_path):
    path = tmp_path / 'old.sqlite'; old_database(path)
    backup = tmp_path / 'before.sqlite'
    script = str(ROOT / 'scripts/upgrade_schema.py')
    before = path.read_bytes()
    preview = subprocess.run([sys.executable, script, '--db', str(path)], capture_output=True, text=True, encoding='utf-8')
    assert preview.returncode == 0, preview.stderr
    assert path.read_bytes() == before
    applied = subprocess.run([sys.executable, script, '--db', str(path), '--apply', '--backup', str(backup)], capture_output=True, text=True, encoding='utf-8')
    assert applied.returncode == 0, applied.stderr
    with closing(sqlite3.connect(backup)) as conn, conn:
        assert 'source_purchase_order_id' not in {r[1] for r in conn.execute('PRAGMA table_info(in_order)')}
        assert conn.execute('SELECT stock FROM material').fetchone()[0] == 12.5
    with closing(sqlite3.connect(path)) as conn, conn:
        assert conn.execute('SELECT count(*) FROM user').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM warehouse').fetchone()[0] == 0


def test_unsafe_nonnullable_change_blocks_whole_upgrade():
    metadata = MetaData()
    Table('existing', metadata, Column('id', Integer, primary_key=True), Column('optional', String), Column('required', String, nullable=False))
    with sqlite3.connect(':memory:') as conn:
        conn.execute('CREATE TABLE existing(id INTEGER PRIMARY KEY)')
        conn.execute('INSERT INTO existing VALUES(1)'); conn.commit()
        with pytest.raises(ValueError, match='非空列'):
            apply_schema_upgrade(conn, metadata)
        assert [r[1] for r in conn.execute('PRAGMA table_info(existing)')] == ['id']


@pytest.mark.parametrize('name', ['WMS_NO_DB_TOUCH', 'WMS_SKIP_STARTUP_DB_UPGRADE'])
def test_server_schema_guard_is_reachable_with_write_controls(name):
    """Execute actual startup statements before serve, retaining conditional guards."""
    source = (ROOT / 'app/run_server.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
    steps = []
    for node in main.body:
        if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'verify_schema_or_raise' for n in ast.walk(node)):
            steps.append(node)
    reached = []
    ns = {'app': object(), 'db': object(), 'startup_db_upgrade_disabled': lambda: True,
          'verify_schema_or_raise': lambda *a: reached.append(name) or 'ok'}
    exec(compile(ast.Module(body=steps, type_ignores=[]), '<startup>', 'exec'), ns)
    assert reached == [name]


def test_no_touch_missing_schema_is_readonly_failure(tmp_path, monkeypatch):
    from startup_check import verify_schema_or_raise
    path = tmp_path / 'old.sqlite'; old_database(path)
    before = path.read_bytes()
    monkeypatch.setenv('WMS_NO_DB_TOUCH', '1')
    monkeypatch.delenv('WMS_SCHEMA_CHECK', raising=False)
    engine = create_engine('sqlite:///' + path.as_posix())
    with pytest.raises(RuntimeError, match='source_purchase_order_id'):
        verify_schema_or_raise(w.app, w.db, engine=engine)
    engine.dispose()
    assert path.read_bytes() == before


def test_known_migration_gaps_have_explicit_upgrade_coverage(tmp_path):
    from tests.test_r6_startup_migration_column_guard import KNOWN_GAP
    metadata = MetaData()
    for table in w.db.metadata.tables.values():
        table.to_metadata(metadata)
    active = {(t, c) for t, c in KNOWN_GAP if t in metadata.tables and c in metadata.tables[t].columns}
    assert len(active) == len(KNOWN_GAP), 'Historical gaps must map to the current schema'
    for name, table in metadata.tables.items():
        missing = {c for t, c in active if t == name}
        for constraint in list(table.constraints):
            if any(c.name in missing for c in constraint.columns):
                table.constraints.remove(constraint)
        for index in list(table.indexes):
            if any(c.name in missing for c in index.columns):
                table.indexes.remove(index)
        for column in list(table.columns):
            if column.name in missing:
                table._columns.remove(column)
    path = tmp_path / 'gaps.sqlite'
    engine = create_engine('sqlite:///' + path.as_posix())
    metadata.create_all(engine); engine.dispose()
    with closing(sqlite3.connect(path)) as conn, conn:
        assert not plan_schema_upgrade(conn, w.db.metadata)['blocked']
        assert apply_schema_upgrade(conn, w.db.metadata) >= len(active)
        assert not plan_schema_upgrade(conn, w.db.metadata)['statements']


def test_cli_upgrade_rechecks_schema_and_restorable_snapshot(tmp_path, monkeypatch):
    from startup_check import verify_schema_or_raise
    from runtime_guard import acquire_database_lease
    monkeypatch.delenv('WMS_SCHEMA_CHECK', raising=False)
    path, backup = tmp_path / '历史.sqlite', tmp_path / '原件.sqlite'
    old_database(path)
    command = [sys.executable, str(ROOT / 'scripts/upgrade_schema.py'), '--db', str(path),
               '--apply', '--backup', str(backup)]
    before = path.read_bytes()
    with acquire_database_lease(path):
        locked = subprocess.run(command, capture_output=True, timeout=60)
        assert locked.returncode != 0 and not backup.exists() and path.read_bytes() == before
    result = subprocess.run(command, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    engine = create_engine('sqlite:///' + path.as_posix())
    try:
        assert 'schema-check: ok' in verify_schema_or_raise(w.app, w.db, engine=engine)
    finally:
        engine.dispose()
    restored = tmp_path / 'restored.sqlite'
    restored.write_bytes(backup.read_bytes())
    for target in (restored, path):
        with closing(sqlite3.connect(target)) as conn, conn:
            assert conn.execute('PRAGMA integrity_check').fetchone() == ('ok',)
            assert conn.execute('SELECT stock FROM material').fetchall() == [(12.5,)]
            columns = {row[1] for row in conn.execute('PRAGMA table_info(in_order)')}
            assert ('source_purchase_order_id' in columns) == (target == path)


def test_load_schema_models():
    """离线模型注册表必须与运行时完整元数据完全一致，且 CLI 进程不导入 app.py。"""
    import json
    from schema_upgrade import load_schema_models

    assert set(load_schema_models().tables.keys()) == set(w.db.metadata.tables.keys())
    probe = subprocess.run(
        [
            sys.executable, '-I', '-B', '-X', 'utf8', '-c',
            (
                f"import json, sys; sys.path.insert(0, {str(ROOT)!r}); "
                "import scripts.upgrade_schema as us; "
                "assert 'app' not in sys.modules and 'app.app' not in sys.modules; "
                "print(json.dumps(sorted(us.METADATA.tables.keys())))"
            ),
        ],
        capture_output=True, text=True, encoding='utf-8', check=True,
    )
    assert set(json.loads(probe.stdout)) == set(w.db.metadata.tables.keys())


def test_upgrade_cli_covers_extra_models_partial_columns_conflict_and_noop(tmp_path, monkeypatch):
    """覆盖仅含 models 表的合成旧库升级、部分缺列、唯一冲突回滚与完整库无操作。"""
    import json
    from sqlalchemy import UniqueConstraint
    from startup_check import verify_schema_or_raise

    monkeypatch.delenv('WMS_SCHEMA_CHECK', raising=False)
    extra_tables = {'ai_conversation', 'ai_message', 'ai_feedback', 'ai_confirmation', 'document_evidence'}
    assert extra_tables <= set(w.db.metadata.tables.keys())

    old_db = tmp_path / 'models_only.sqlite'
    seed_meta = MetaData()
    for table in w.db.metadata.tables.values():
        if table.name not in extra_tables:
            table.to_metadata(seed_meta)
    # 制造部分缺列（in_order 删一列，同时移除其关联外键与索引约束）与缺失 5 张额外表并存场景
    in_tbl = seed_meta.tables['in_order']
    for constraint in list(in_tbl.constraints):
        if any(c.name == 'source_purchase_order_id' for c in getattr(constraint, 'columns', ())):
            in_tbl.constraints.remove(constraint)
    for index in list(in_tbl.indexes):
        if any(c.name == 'source_purchase_order_id' for c in index.columns):
            in_tbl.indexes.remove(index)
    for col in list(in_tbl.columns):
        if col.name == 'source_purchase_order_id':
            in_tbl._columns.remove(col)
    eng = create_engine('sqlite:///' + old_db.as_posix())
    seed_meta.create_all(eng)
    eng.dispose()
    with closing(sqlite3.connect(old_db)) as conn, conn:
        conn.execute("INSERT INTO material(id,code,name,stock) VALUES(1,'KEEP-5','原行保留',22.5)")

    cli = str(ROOT / 'scripts' / 'upgrade_schema.py')
    before = old_db.read_bytes()
    prev = subprocess.run([sys.executable, cli, '--db', str(old_db)], capture_output=True, text=True, encoding='utf-8')
    assert prev.returncode == 0, prev.stderr
    plan = json.loads(prev.stdout)
    assert not plan['blocked'] and plan['statements']
    joined = '\n'.join(plan['statements'])
    for name in extra_tables:
        assert name in joined
    assert 'source_purchase_order_id' in joined
    assert old_db.read_bytes() == before

    backup = tmp_path / 'pre_extra.sqlite'
    applied = subprocess.run([sys.executable, cli, '--db', str(old_db), '--apply', '--backup', str(backup)], capture_output=True, text=True, encoding='utf-8')
    assert applied.returncode == 0, applied.stderr
    assert backup.is_file()
    with closing(sqlite3.connect(old_db)) as conn:
        assert conn.execute("SELECT stock FROM material WHERE code='KEEP-5'").fetchone() == (22.5,)
        assert conn.execute('SELECT count(*) FROM user').fetchone() == (0,)
    eng2 = create_engine('sqlite:///' + old_db.as_posix())
    try:
        assert 'schema-check: ok' in verify_schema_or_raise(w.app, w.db, engine=eng2)
    finally:
        eng2.dispose()

    # 已完整库无操作且不生成冗余备份
    noop_bk = tmp_path / 'noop.sqlite'
    prev2 = subprocess.run([sys.executable, cli, '--db', str(old_db)], capture_output=True, text=True, encoding='utf-8')
    assert json.loads(prev2.stdout) == {'statements': [], 'blocked': []}
    ap2 = subprocess.run([sys.executable, cli, '--db', str(old_db), '--apply', '--backup', str(noop_bk)], capture_output=True, text=True, encoding='utf-8')
    assert ap2.returncode == 0 and not noop_bk.exists()

    # 唯一约束冲突必须整事务回滚
    conflict_meta = MetaData()
    Table('dup_demo', conflict_meta,
          Column('id', Integer, primary_key=True),
          Column('note', String(20), nullable=True),
          Column('uniq_col', String(20), nullable=True, server_default='DUP'),
          UniqueConstraint('uniq_col', name='ux_dup_demo_uniq'))
    with sqlite3.connect(':memory:') as conn:
        conn.execute('CREATE TABLE dup_demo(id INTEGER PRIMARY KEY)')
        conn.execute('INSERT INTO dup_demo VALUES(1)')
        conn.execute('INSERT INTO dup_demo VALUES(2)')
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            apply_schema_upgrade(conn, conflict_meta)
        assert [r[1] for r in conn.execute('PRAGMA table_info(dup_demo)')] == ['id']

