"""Critical audit reads must be complete before the maintenance transaction commits."""
from contextlib import closing
import json
import sqlite3

import pytest

from tests import test_audit_data_repairs_tool as repair
from tests import test_audit_merge_materials_tool as merge


@pytest.mark.parametrize("table", ["ai_cleanup_log", "material", "stock_transaction", "location_inventory"])
@pytest.mark.parametrize("apply", [False, True])
def test_incomplete_audit_cannot_authorize_repairs(tmp_path, table, apply):
    path = tmp_path / "audit.sqlite"
    repair._make_db(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"DROP TABLE {table}")
        db.commit()
    before = path.read_bytes()
    args = ["--apply-fk", "--yes"] if apply else []
    result = repair._run(path, "--json", *args)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "读取失败" in result.stderr and table in result.stderr
    assert not result.stdout
    assert path.read_bytes() == before


def test_audit_combined_failure_leaves_both_warehouses_unchanged(tmp_path):
    path = tmp_path / "audit.sqlite"
    repair._make_db(path)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            INSERT INTO stock_transaction VALUES(2,1,2,5);
            INSERT INTO location_inventory VALUES(2,1,2,NULL,5);
            CREATE TRIGGER stop_cleanup BEFORE UPDATE ON ai_cleanup_log
            BEGIN SELECT RAISE(ABORT, 'fixture-stop'); END;
        """)
    result = repair._run(path, "--apply-location-reconcile", "--apply-fk", "--yes", "--json")
    assert result.returncode == 2 and "fixture-stop" in result.stderr
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT warehouse_id,quantity FROM location_inventory ORDER BY id").fetchall() == [(1, 9), (2, 5)]
        assert db.execute("SELECT executed_by FROM ai_cleanup_log").fetchone() == (0,)
        db.execute("DROP TRIGGER stop_cleanup")
    retry = repair._run(path, "--apply-location-reconcile", "--apply-fk", "--yes", "--json")
    assert retry.returncode == 1  # the duplicate materials remain
    counts = json.loads(retry.stdout)["counts"]
    assert counts == dict(ai_cleanup_bad_executor=0, fk_violations=0, duplicate_materials=1,
                          stock_vs_txn=0, location_vs_txn=0)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT warehouse_id,quantity FROM location_inventory ORDER BY id").fetchall() == [(1, 5), (2, 5)]
        assert db.execute("SELECT executed_by FROM ai_cleanup_log").fetchone() == (1,)


def test_merge_verification_error_rolls_back_material_and_references(tmp_path, monkeypatch, capsys):
    from scripts import merge_duplicate_materials as tool

    path, backup = tmp_path / "merge.sqlite", tmp_path / "copies"
    merge._make_db(path, backup)
    original = tool.connect
    denied = []

    def fail_location_check(*args, **kwargs):
        db = original(*args, **kwargs)
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and table == "location_inventory" and column == "warehouse_id":
                denied.append(column)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        def trace(statement):
            if statement.startswith("DELETE FROM material WHERE"):
                db.set_authorizer(authorize)
        db.set_trace_callback(trace)
        return db

    monkeypatch.setattr(tool, "connect", fail_location_check)
    result = tool.main(["--db", str(path), "--backup-dir", str(backup), "--pairs", "2:1", "--apply", "--yes"])
    assert denied == ["warehouse_id"]
    assert result == 3 and "已回滚" in capsys.readouterr().err
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT id,stock FROM material ORDER BY id").fetchall() == [(1, 2), (2, 3)]
        assert db.execute("SELECT material_id FROM in_order_item").fetchone() == (2,)
        for table in ("stock_transaction", "location_inventory"):
            assert db.execute(f"SELECT material_id,quantity FROM {table} ORDER BY id").fetchall() == [(1, 2), (2, 3)]
