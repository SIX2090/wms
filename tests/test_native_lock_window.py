"""Bound the SQLite writer window on actual native inventory requests."""
import json
import sqlite3
from contextlib import closing
from time import perf_counter_ns

from sqlalchemy import event

import app as w
from tests.test_native_request_concurrent import file_case


def test_native_writer_window(file_case, record_property):
    engine, database, uid, mid, warehouse, code = file_case
    client = w.app.test_client()
    windows = []
    held = {}
    samples = []

    with closing(sqlite3.connect(database, timeout=0)) as observer:
        def probe():
            try:
                observer.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                    return False
                raise
            observer.rollback()
            return True

        def after_sql(conn, cursor, statement, params, context, many):
            identity = id(conn.connection.driver_connection)
            if identity in held:
                held[identity][1] += 1
                return
            verb = statement.lstrip().split(None, 1)[0].upper()
            if verb in {'BEGIN', 'UPDATE', 'INSERT', 'DELETE', 'REPLACE'} and not probe():
                held[identity] = [perf_counter_ns(), 1]

        def before_commit(conn):
            window = held.pop(id(conn.connection.driver_connection), None)
            if window:
                windows.append([(perf_counter_ns() - window[0]) / 1e6, window[1]])

        event.listen(engine, 'after_cursor_execute', after_sql)
        event.listen(engine, 'commit', before_commit)
        try:
            for run in range(7):
                for kind in ('inbound', 'outbound'):
                    assert probe()
                    windows.clear()
                    begin = perf_counter_ns()
                    response = client.post('/api/' + kind, json={
                        'warehouse_code': warehouse, 'request_id': f'window-{run}-{kind}',
                        'lines': [{'material_code': code, 'quantity': 2 if kind == 'inbound' else 1}],
                    })
                    elapsed = (perf_counter_ns() - begin) / 1e6
                    assert response.status_code == 200 and response.json['success'], response.json
                    assert probe() and windows and not held
                    samples.append(dict(kind=kind, run=run, http_ms=elapsed, windows=list(windows)))
        finally:
            event.remove(engine, 'commit', before_commit)
            event.remove(engine, 'after_cursor_execute', after_sql)
    record_property('writer_samples', json.dumps(samples))
    with w.app.app_context():
        assert w.db.session.get(w.Material, mid).stock == 7
        movements = w.StockTransaction.query.filter_by(material_id=mid).all()
        assert len(movements) == 14 and sum(t.quantity for t in movements) == 7
        assert w.MobileApiRequest.query.filter_by(user_id=uid).count() == 14
