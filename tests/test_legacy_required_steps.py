"""Real legacy startup migration on disposable SQLite files, including rollback."""
from contextlib import closing
import sqlite3

import pytest
import sqlalchemy as sa


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    from app import db
    import legacy_migrate

    path = tmp_path / 'old.db'
    engine = sa.create_engine('sqlite:///' + path.as_posix())
    try:
        db.metadata.create_all(engine)
    finally:
        engine.dispose()
    monkeypatch.setattr(legacy_migrate, '_resolve_sqlite_db_path', lambda: path)
    return path, legacy_migrate.auto_migrate_database


def test_opening_missing_columns_before_grouping(legacy):
    path, migrate = legacy
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            DROP TABLE opening_stock;
            DROP TABLE out_order;
            CREATE TABLE opening_stock(id INTEGER PRIMARY KEY, material_id INTEGER, quantity REAL);
            INSERT INTO opening_stock VALUES(1,7,1.2345);
        """)
    for _ in range(3):
        migrate()
        with closing(sqlite3.connect(path)) as conn:
            assert conn.execute("""
                SELECT o.quantity,o.date,o.location,o.warehouse_id,d.date,d.warehouse_id
                FROM opening_stock o JOIN opening_stock_doc d ON d.id=o.doc_id
            """).fetchall() == [(1.2345, '2023-01-01', '', None, '2023-01-01', None)]
            assert conn.execute("SELECT count(*) FROM opening_stock_doc").fetchone() == (1,)


def test_existing_null_date_and_case_insensitive_columns(legacy):
    path, migrate = legacy
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            DROP TABLE opening_stock;
            CREATE TABLE opening_stock(id INTEGER PRIMARY KEY, material_id INTEGER,
                                       WAREHOUSE_ID INTEGER, DATE TEXT, LOCATION TEXT);
            INSERT INTO opening_stock VALUES(1,7,2,NULL,'L');
        """)
    migrate()
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT warehouse_id,date,location,doc_id FROM opening_stock").fetchall() == [
            (2, None, 'L', None)]


TABLES = ('inventory_check', 'inventory_check_scan', 'adjustment_order', 'production_requisition')


@pytest.mark.parametrize('table', TABLES + ('opening_stock',))
def test_backfill_abort_rolls_back_ddl_then_retries(legacy, table, caplog):
    path, migrate = legacy
    field = 'date' if table == 'opening_stock' else 'warehouse'
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(f"""
            INSERT INTO warehouse(id,code,name,status,is_default) VALUES(1,'A','Alpha','active',1);
            DROP TABLE IF EXISTS {table};
            CREATE TABLE {table}(id INTEGER PRIMARY KEY, material_id INTEGER, warehouse_id INTEGER);
            INSERT INTO {table} VALUES(1,2,1);
            CREATE TRIGGER fail_write BEFORE UPDATE OF {field} ON {table}
            BEGIN SELECT RAISE(ABORT,'required backfill denied'); END;
        """)
        before = list(conn.iterdump())
    with pytest.raises(sqlite3.IntegrityError, match='required backfill denied'):
        migrate()
    assert '迁移失败' in caplog.text
    with closing(sqlite3.connect(path)) as conn:
        assert list(conn.iterdump()) == before
        conn.execute("DROP TRIGGER fail_write")
    migrate()
    migrate()
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute(f'SELECT {field} FROM {table}').fetchall() == [
            ('2023-01-01' if field == 'date' else 'Alpha',)]


@pytest.mark.parametrize('count', [0, 1, 4])
def test_single_warehouse_only(legacy, count):
    path, migrate = legacy
    with closing(sqlite3.connect(path)) as conn:
        for table in TABLES:
            conn.executescript(f"""
                DROP TABLE IF EXISTS {table};
                CREATE TABLE {table}(id INTEGER PRIMARY KEY);
                INSERT INTO {table} VALUES (1);
            """)
        conn.executemany("INSERT INTO warehouse(code,name,status,is_default) VALUES(?,?,'active',?)",
                         [(str(i), f'W{i}', i == 0) for i in range(count)])
        conn.commit()
    migrate()
    with closing(sqlite3.connect(path)) as conn:
        for table in TABLES:
            assert conn.execute(f'SELECT warehouse FROM {table}').fetchall() == [
                ('W0' if count == 1 else None,)]


@pytest.mark.parametrize('table,column', [
    ('subcontract_issue', 'location'), ('subcontract_receive', 'location'),
    ('opening_stock', 'location'), ('opening_stock', 'date'),
])
def test_required_column_denied(legacy, table, column, monkeypatch):
    path, migrate = legacy
    connect = sqlite3.connect
    with closing(connect(path)) as conn:
        conn.executescript(f"""
            DROP TABLE IF EXISTS {table};
            CREATE TABLE {table}(id INTEGER PRIMARY KEY, material_id INTEGER, warehouse_id INTEGER);
        """)
        if table.startswith('subcontract_'):
            conn.execute(f'ALTER TABLE {table} ADD COLUMN warehouse TEXT')
        if column == 'location':
            conn.execute(f'ALTER TABLE {table} ADD COLUMN date DATE')
        before = list(conn.iterdump())

    def restricted(*args, **kwargs):
        conn = connect(*args, **kwargs)

        def check(action, database, name, *_):
            if action == sqlite3.SQLITE_ALTER_TABLE and name == table:
                cols = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
                if 'doc_id' in cols or table != 'opening_stock':
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(check)
        return conn

    monkeypatch.setattr(sqlite3, 'connect', restricted)
    with pytest.raises(sqlite3.DatabaseError, match='not authorized'):
        migrate()
    with closing(connect(path)) as conn:
        assert list(conn.iterdump()) == before


@pytest.mark.parametrize('failure', ['locked', 'corrupt', 'readonly', 'image_table'])
def test_inaccessible_migration_cannot_succeed(legacy, failure, monkeypatch):
    path, migrate = legacy
    connect = sqlite3.connect
    if failure == 'corrupt':
        path.write_bytes(b'not a database' * 256)
    if failure == 'image_table':
        with closing(connect(path)) as db:
            db.execute("DROP TABLE IF EXISTS material_image")
    before = path.read_bytes()

    def constrained(database, **kwargs):
        assert database == path
        if failure == 'readonly':
            return connect(path.as_uri() + '?mode=ro', uri=True)
        db = connect(path)
        if failure == 'image_table':
            db.set_authorizer(lambda action, name, *_: sqlite3.SQLITE_DENY
                              if action == sqlite3.SQLITE_CREATE_TABLE and name == 'material_image'
                              else sqlite3.SQLITE_OK)
        return db

    monkeypatch.setattr(sqlite3, 'connect', constrained)
    with closing(connect(path)) as holder:
        if failure == 'locked':
            holder.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.DatabaseError, match={
            'locked': 'locked', 'corrupt': 'not a database', 'readonly': 'readonly',
            'image_table': 'not authorized'}[failure]):
            migrate()
    if failure in ('corrupt', 'readonly', 'locked'):
        assert path.read_bytes() == before
    else:
        with closing(connect(path)) as db:
            assert not db.execute("SELECT name FROM sqlite_master WHERE name='material_image'").fetchall()
