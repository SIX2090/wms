"""ARCH-016 read-only aggregation benchmark over a throwaway synthetic fixture."""
from collections import Counter
import logging
from statistics import median
from time import perf_counter

import pytest
from sqlalchemy import event

import app as w
from tests.test_native_request_concurrent import file_case


@pytest.mark.parametrize('count', [2_000, 20_000, 200_000])
def test_four_warehouse_transaction_volume(file_case, count):
    engine = file_case[0]
    with w.app.app_context():
        stores = [w.Warehouse.query.one()]
        stores.extend(w.Warehouse(name=f'样本仓{i}', code=f'WH{i}', status='active') for i in range(1, 4))
        materials = [w.Material(code=f'M{i}', name=f'样本物料{i}') for i in range(103)]
        w.db.session.add_all(stores[1:] + materials)
        w.db.session.flush()
        expected = [Counter() for _ in stores]
        # Historical query fixture only. No business posting or committed stock change.
        for offset in range(0, count, 2000):
            rows = []
            for i in range(offset, offset + 2000):
                index = i % 4
                store, material = stores[index], materials[i % 103]
                quantity = -1 if i % 5 == 0 else 2
                expected[index][material.id] += quantity
                rows.append(dict(warehouse_id=store.id if i % 7 else None, location=store.name,
                                 material_id=material.id, quantity=quantity,
                                 transaction_type='out' if quantity < 0 else 'in'))
            w.db.session.execute(w.StockTransaction.__table__.insert(), rows)
        w.db.session.add(w.StockTransaction(material_id=materials[0].id, quantity=999,
                                           transaction_type='in', location=''))
        w.db.session.flush()
        assert w.StockTransaction.query.count() == count + 1
        statements, samples = [], []

        def observe(conn, cursor, sql, *args):
            statements.append(sql)

        event.listen(engine, 'before_cursor_execute', observe)
        try:
            for _ in range(11):
                statements.clear()
                started = perf_counter()
                for store, totals in zip(stores, expected):
                    assert w._warehouse_ledger_quantities(store, names=[store.name]) == dict(totals)
                samples.append((perf_counter() - started) * 1000)
                assert 0 < len(statements) <= 8
            logging.getLogger(__name__).warning(
                'ledger sample count=%d + orphan=1, total=%d, queries=%d, p50_ms=%.2f, p95_ms=%.2f',
                count, sum(sum(t.values()) for t in expected), len(statements), median(samples), max(samples))
        finally:
            event.remove(engine, 'before_cursor_execute', observe)
            w.db.session.rollback()
