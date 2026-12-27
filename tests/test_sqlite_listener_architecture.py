"""Mutate only private source copies. The architecture gate must follow the live listener."""
from unittest.mock import patch

from scripts import lint_architecture as gate


def test_sqlite_pragma_order_checks_live_registration(tmp_path):
    entry = gate.APP_DIR / "app.py"
    source = entry.read_text(encoding="utf-8")
    legacy = (gate.APP_DIR / "legacy_migrate.py").read_text(encoding="utf-8")
    busy = "cursor.execute('PRAGMA busy_timeout=30000')"
    wal = "cursor.execute('PRAGMA journal_mode=WAL')"
    register = "sa_event.listens_for(target_engine, 'connect')(_set_sqlite_pragma)"
    definition = source[source.index("def _set_sqlite_pragma("):source.index("def _register_sqlite_pragma_listener(")]
    stub = definition.splitlines()[0] + '\n    """PRAGMA busy_timeout then PRAGMA journal_mode=WAL"""\n    pass\n\n'
    assert source.count(busy) == source.count(wal) == source.count(register) == 1
    mutations = {
        "missing": source.replace(definition, ""),
        "no timeout": source.replace(busy, "pass"),
        "no WAL": source.replace(wal, "pass"),
        "reversed": source.replace(busy, "__swap_sql__").replace(wal, busy).replace("__swap_sql__", wal),
        "docstring only": source.replace(definition, stub),
        "no registration": source.replace(register, "pass"),
        "wrong callback": source.replace(register, register.replace("_set_sqlite_pragma", "lambda db, record: None")),
        "unreachable": source.replace(register, "return True\n    " + register),
        "other event": source.replace(register, register.replace("'connect'", "'checkout'")),
        "no engine binding": source.replace("        _register_sqlite_pragma_listener()", "        pass"),
        "no fallback": source.replace("    _register_sqlite_pragma_listener()\n\n    if startup_db_upgrade_disabled()",
                                      "    if startup_db_upgrade_disabled()"),
        "dead binding": source.replace("and getattr(getattr(db.engine, 'url'", "and False and getattr(getattr(db.engine, 'url'"),
    }
    with patch.object(gate, "APP_DIR", tmp_path):
        (tmp_path / "legacy_migrate.py").write_text(legacy, encoding="utf-8")
        target = tmp_path / "app.py"
        target.write_text(source, encoding="utf-8")
        assert gate._check_sqlite_pragma_order() == []
        missed = []
        for name, changed in mutations.items():
            assert changed != source, name
            target.write_text(changed, encoding="utf-8")
            if not gate._check_sqlite_pragma_order():
                missed.append(name)
        assert not missed, missed
        target.write_text(source, encoding="utf-8")
        (tmp_path / "legacy_migrate.py").write_text(
            legacy.replace("cursor.execute('PRAGMA busy_timeout=60000')", "# PRAGMA busy_timeout=60000"),
            encoding="utf-8",
        )
        assert gate._check_sqlite_pragma_order()
