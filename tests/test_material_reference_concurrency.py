'''Concurrent references to a selected material in the verified private file fixture.'''
from concurrent.futures import ThreadPoolExecutor
import re
import sqlite3

import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError, OperationalError

import app as w
from models import MaterialImage
from services.material_delete import delete_unused_materials
from tests.test_native_request_concurrent import file_case


def test_material_cleanup_serializes_new_references(file_case):
    engine, _, _, material_id, _, _ = file_case
    statements = []
    observed = []

    def add_reference():
        with engine.begin() as writer:
            writer.exec_driver_sql('PRAGMA foreign_keys=ON')
            assert writer.exec_driver_sql('PRAGMA foreign_keys').scalar_one() == 1
            writer.exec_driver_sql('PRAGMA busy_timeout=100')
            writer.execute(MaterialImage.__table__.insert(),
                           {'material_id': material_id, 'image': 'synthetic.jpg'})

    def before_read(_connection, _cursor, statement, *_):
        statements.append(statement)
        if not observed and re.search(r'\bFROM\s+material\b', statement, re.I):
            # Start a second, real connection while the eligibility query is pending.
            with ThreadPoolExecutor(max_workers=1) as pool:
                with pytest.raises(OperationalError) as blocked:
                    pool.submit(add_reference).result(timeout=10)
            observed.append(blocked.value.orig.sqlite_errorcode)

    with w.app.app_context():
        assert w.db.engine is engine
        event.listen(engine, 'before_cursor_execute', before_read)
        try:
            result, removed = delete_unused_materials([material_id])
        finally:
            event.remove(engine, 'before_cursor_execute', before_read)
        assert statements[0] == 'BEGIN IMMEDIATE'
        assert observed == [sqlite3.SQLITE_BUSY]
        assert result['deleted_count'] == 1 and [r['id'] for r in removed] == [material_id]
        with pytest.raises(IntegrityError) as late:
            add_reference()
        assert late.value.orig.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY
        assert w.db.session.get(w.Material, material_id) is None
        assert not MaterialImage.query.filter_by(material_id=material_id).count()
