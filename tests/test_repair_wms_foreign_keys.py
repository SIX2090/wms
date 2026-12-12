"""Isolated synthetic full WMS schemas, no server, app config or production fixtures."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest.mock import patch

import pytest
from sqlalchemy import MetaData, create_engine

from scripts import repair_wms_foreign_keys as repair


def _fixture(path, omit=repair.LINKS, populate=True):
    meta = MetaData()
    for table in repair.db.metadata.tables.values():
        table.to_metadata(meta)
    for name, column, _ in omit:
        table = meta.tables[name]
        key, = table.c[column].foreign_keys
        table.constraints.remove(key.constraint)
    engine = create_engine('sqlite:///' + path.as_posix())
    try:
        meta.create_all(engine)
    finally:
        engine.dispose()
    with closing(sqlite3.connect(path)) as con:
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('BEGIN')
        con.execute('PRAGMA defer_foreign_keys=ON')
        if populate:
            pending = {name for name, _, _ in repair.LINKS} | {dest for _, _, dest in repair.LINKS}
            done = set()
            while pending:
                name = pending.pop()
                done.add(name)
                required = [c for c in meta.tables[name].c if not c.nullable or c.primary_key]
                for col in required:
                    pending.update(fk.column.table.name for fk in col.foreign_keys
                                   if fk.column.table.name not in done)
                fields = ','.join('"' + col.name + '"' for col in required)
                values = [0 if col.name in ('quantity', 'stock') else 1 for col in required]
                con.execute(f'INSERT INTO "{name}" ({fields}) VALUES ({",".join("?" for _ in values)})', values)
            con.execute("UPDATE employee SET department_id=1")
        con.execute('CREATE INDEX fk22_extra ON employee(name) WHERE name IS NOT NULL')
        con.execute('CREATE VIEW fk22_view AS SELECT id,name FROM employee')
        con.execute('CREATE TRIGGER fk22_trigger AFTER UPDATE OF name ON employee BEGIN SELECT 1; END')
        if populate:
            con.execute('ANALYZE')
        con.commit()


def _call(path, backup):
    return repair._apply(path, backup)


def _snapshot(path):
    with closing(sqlite3.connect(path)) as con:
        return list(con.iterdump())


def test_full_repair_and_repeat(tmp_path, capsys):
    path = tmp_path / 'old.db'
    backup = tmp_path / 'before.db'
    _fixture(path)
    before = _snapshot(path)
    assert repair.main(['--db', str(path)]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert len(preview['links']) == 22 and len(preview['rebuild']) == 14
    assert sum(len(clauses) for clauses in preview['rebuild'].values()) == 22
    assert _snapshot(path) == before
    assert repair.main(['--db', str(path), '--apply', '--backup', str(backup)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['committed'] and result['unchanged_rows']['employee'] == 1
    assert _snapshot(backup) == before
    assert result['unchanged_rows']['sqlite_stat1'] > 0
    assert len(result['after']) == 22 and all(row['state'] == 'present' for row in result['after'])
    with closing(sqlite3.connect(path)) as con:
        con.execute('PRAGMA foreign_keys=ON')
        assert con.execute('SELECT COUNT(*) FROM fk22_view').fetchone() == (1,)
        for name, column, parent in repair.LINKS:
            update = f'UPDATE "{name}" SET "{column}"=? WHERE id=1'
            assert con.execute(update, (None,)).rowcount == 1
            assert con.execute(update, (1,)).rowcount == 1
            with pytest.raises(sqlite3.IntegrityError, match='FOREIGN KEY'):
                con.execute(update, (999999,))
            assert con.execute(f'SELECT "{column}" FROM "{name}" WHERE id=1').fetchone() == (1,)
            with pytest.raises(sqlite3.IntegrityError, match='FOREIGN KEY'):
                con.execute(f'UPDATE "{parent}" SET id=999999 WHERE id=1')
            if (name, column) == ('sales_equipment', 'receipt_item_id'):
                con.execute('DELETE FROM in_order_item WHERE id=1')
                assert con.execute('SELECT receipt_item_id FROM sales_equipment').fetchone() == (None,)
            else:
                with pytest.raises(sqlite3.IntegrityError, match='FOREIGN KEY'):
                    con.execute(f'DELETE FROM "{parent}" WHERE id=1')
            con.rollback()
        assert not con.execute('PRAGMA foreign_key_check').fetchall()
    after = _snapshot(path)
    again = tmp_path / 'again.db'
    assert not _call(path, again)['rebuild']
    assert not again.exists() and _snapshot(path) == after


@pytest.mark.parametrize('number', [0, 3, 22])
def test_partial_empty_and_new(tmp_path, number):
    path = tmp_path / 'partial.db'
    _fixture(path, repair.LINKS[:number], False)
    result = _call(path, tmp_path / 'snapshot.db')
    assert sum(map(len, result['rebuild'].values())) == number
    assert not result['blocked']
    with closing(repair._read(path)) as check:
        assert all(row['state'] == 'present' for row in repair._plan(check)['links'])


def test_failure_and_restore(tmp_path):
    path = tmp_path / 'old.db'
    _fixture(path)
    before = _snapshot(path)
    with repair.acquire_database_lease(path), pytest.raises(RuntimeError, match='独占'):
        _call(path, tmp_path / 'lock.db')
    with closing(sqlite3.connect(path)) as owner, pytest.raises(ValueError, match='占用'):
        owner.execute('SELECT * FROM employee').fetchall()
        _call(path, tmp_path / 'open.db')
    with patch.object(repair.shutil, 'disk_usage', return_value=type('Space', (), {'free': 0})):
        with pytest.raises(ValueError, match='空间'):
            _call(path, tmp_path / 'full.db')
    with patch.object(repair, '_backup', side_effect=OSError('backup failed')):
        with pytest.raises(OSError, match='backup failed'):
            _call(path, tmp_path / 'fail.db')
    assert not (tmp_path / 'full.db').exists()
    assert _snapshot(path) == before
    real = repair._rebuild
    for stop in (1, 7, 14):
        seen = []

        def interrupt(conn, name, clauses):
            real(conn, name, clauses)
            seen.append(name)
            if len(seen) == stop:
                if stop == 14:
                    conn.execute('UPDATE employee SET department_id=99999')
                else:
                    raise ValueError('中途失败')

        with patch.object(repair, '_rebuild', interrupt), pytest.raises(ValueError, match='中途失败|外键违规'):
            _call(path, tmp_path / f'broken-{stop}.db')
        assert len(seen) == stop
        assert _snapshot(path) == before
    backup = tmp_path / 'good.db'
    _call(path, backup)
    with pytest.raises(ValueError, match='已存在'):
        _call(path, backup)
    target = tmp_path / 'restored.db'
    subprocess.run([sys.executable, '-B', str(Path(repair.__file__).with_name('restore_backup.py')),
                    str(backup), '--db', str(target), '--yes'], check=True)
    assert _snapshot(target) == before
    assert len(_call(target, tmp_path / 'rehearsal.db')['rebuild']) == 14


def test_orphan_blocks_before_writing(tmp_path):
    path = tmp_path / 'orphan.db'
    _fixture(path)
    with closing(sqlite3.connect(path)) as con:
        con.execute('UPDATE employee SET department_id=9999')
        con.commit()
    before = _snapshot(path)
    out = tmp_path / 'snapshot.db'
    result = _call(path, out)
    assert result['links'][0]['orphans'] == 1 and result['blocked']
    assert not out.exists() and _snapshot(path) == before


def test_sequence_and_conflict(tmp_path):
    path = tmp_path / 'seq.db'
    with closing(sqlite3.connect(path)) as con:
        con.execute('CREATE TABLE department (id INTEGER PRIMARY KEY)')
        con.execute('CREATE TABLE employee (id INTEGER PRIMARY KEY AUTOINCREMENT, '
                    "name TEXT DEFAULT 'A', department_id INTEGER, UNIQUE(name))")
        con.execute('INSERT INTO employee DEFAULT VALUES')
        con.execute("INSERT INTO employee(name) VALUES ('B')")
        con.execute('DELETE FROM employee WHERE id=2')
        repair._rebuild(con, 'employee', ['FOREIGN KEY (department_id) REFERENCES department(id)'])
        assert con.execute("INSERT INTO employee(name) VALUES ('C')").lastrowid == 3
        assert con.execute('SELECT name FROM employee WHERE id=1').fetchone() == ('A',)
        with pytest.raises(sqlite3.IntegrityError):
            con.execute('INSERT INTO employee DEFAULT VALUES')
    other = tmp_path / 'wrong-key.db'
    _fixture(other, repair.LINKS[:1], False)
    with closing(sqlite3.connect(other)) as con:
        con.execute('PRAGMA legacy_alter_table=ON')
        con.execute('BEGIN')
        repair._rebuild(con, 'employee', ['FOREIGN KEY (department_id) REFERENCES department(id) ON DELETE CASCADE'])
        con.commit()
    result = _call(other, tmp_path / 'unused.db')
    assert result['blocked'] and result['links'][0]['state'] == 'conflict'
    assert not (tmp_path / 'unused.db').exists()


def test_fail_closed_paths_and_commit_check(tmp_path):
    path = tmp_path / 'fixture.db'
    _fixture(path, populate=False)
    with pytest.raises(ValueError, match='旁文件'):
        _call(path, Path(str(path) + '-wal'))
    with pytest.raises(ValueError, match='绝对路径'):
        _call(path, Path('relative.db'))
    backup = tmp_path / 'snapshot.db'
    with closing(repair._read(path)) as source:
        repair._backup(source, backup)
    with closing(sqlite3.connect(path)) as con, closing(repair._read(backup)) as original:
        plan = repair._plan(original)
        with patch.object(repair, '_rebuild', side_effect=sqlite3.OperationalError('failure')):
            with pytest.raises(sqlite3.OperationalError):
                repair._migrate(con, original, plan)
        assert con.execute('PRAGMA foreign_keys').fetchone() == (1,)
        assert not con.in_transaction


def test_register_request_foreign_keys(tmp_path):
    from flask import Flask
    from db import register_request_foreign_keys
    from sqlalchemy.exc import IntegrityError

    app = Flask('checkout_test')
    engine = create_engine('sqlite:///' + (tmp_path / 'check.db').as_posix())
    register_request_foreign_keys(engine)
    register_request_foreign_keys(engine)
    try:
        with engine.begin() as con:
            con.exec_driver_sql('CREATE TABLE parent(id INTEGER PRIMARY KEY)')
            con.exec_driver_sql('CREATE TABLE child(pid INTEGER REFERENCES parent(id))')
            con.exec_driver_sql('PRAGMA foreign_keys=OFF')
        for _ in range(2):
            with app.test_request_context('/'), engine.connect() as con:
                assert con.exec_driver_sql('PRAGMA foreign_keys').scalar() == 1
                with pytest.raises(IntegrityError, match='FOREIGN KEY'):
                    con.exec_driver_sql('INSERT INTO child VALUES(100)')
            engine.dispose()
    finally:
        engine.dispose()


def test_foreign_key_enforcement_refuses_inactive_connection():
    from db import _check_request_foreign_keys
    from flask import Flask

    with closing(sqlite3.connect(':memory:')) as raw, Flask('guard').test_request_context('/'):
        raw.execute('PRAGMA foreign_keys=OFF')
        raw.execute('BEGIN')
        with pytest.raises(RuntimeError, match='外键'):
            _check_request_foreign_keys(raw, None, None)
