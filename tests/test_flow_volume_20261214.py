"""Synthetic HTTP tests for the direct receipt and normal material issue."""
from concurrent.futures import ThreadPoolExecutor
import logging
from threading import Barrier
from time import perf_counter

import app as w
import pytest
from tests.test_purchase_push_reservation_concurrency import purchase_race
from tests.test_project_equipment_http import _post, engineering_case, receipt_case
from tests.test_flow_chain_20261214 import _masters


def test_two_operators_take_eight_from_ten(purchase_race):
    users, wh, _, _ = purchase_race
    w.Material.query.one().unit = w.Unit(code='VOL', name='个')
    w.db.session.commit()
    w.db.session.remove()
    actors = [w.app.test_client(), w.app.test_client()]
    for actor, uid in zip(actors, users):
        with actor.session_transaction() as session:
            session['_user_id'] = str(uid)
            session['_fresh'] = True
    doc = _post(actors[0], '/in_order/add', dict(business_type='其他入库', warehouse_id=wh,
                items=[dict(code='PUR', quantity=10, price=1)]), 'start')
    _post(actors[0], f"/in_order/{doc['id']}/complete", {}, 'start-done')
    docs = [_post(client, '/out_order/add', dict(business_type='领料单', warehouse_id=wh,
                   purpose=f'生产{i}', items=[dict(code='PUR', quantity=8, price=1)]), f'issue-{i}')
            for i, client in enumerate(actors)]
    w.db.session.remove()
    gate = Barrier(2)

    def issue(i):
        gate.wait(timeout=10)
        result = actors[i].post(f"/out_order/{docs[i]['id']}/complete", json={},
                                headers={'X-Idempotency-Key': f'post-{i}'})
        return result.status_code, result.json

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(issue, [0, 1]))
    assert sum(code == 200 and r['status'] == 'success' for code, r in results) == 1, results
    assert all(code in (200,400,409,423) for code, _ in results), results
    w.db.session.remove()
    assert w.Material.query.one().stock == 2
    assert w.OutOrder.query.filter_by(status='completed').count() == 1
    assert sorted(t.quantity for t in w.StockTransaction.query.all()) == [-8, 10]


@pytest.mark.parametrize('count', [10, 20, 50, 100, 300, 500])
def test_daily_volume(engineering_case, count):
    client, keys = engineering_case
    supplier, _ = _masters(keys)
    wh, first = keys[2:]
    with w.app.app_context():
        unit = w.db.session.get(w.Material, first).unit_id
        w.db.session.add_all([w.Material(code=f'COUNT{i}', name=f'验收件{i}', unit_id=unit) for i in range(count)])
        w.db.session.commit()
    start = perf_counter()
    for path, kind, qty in [('in_order', '采购入库', 10), ('out_order', '领料单', 3)]:
        data = dict(business_type=kind, warehouse_id=wh,
                    items=[dict(code=f'COUNT{i}', quantity=qty, price=1) for i in range(count)])
        if path == 'in_order':
            data['supplier_id'] = supplier
        doc = _post(client, f'/{path}/add', data, f'create-{path}')
        _post(client, f"/{path}/{doc['id']}/complete", {}, f'post-{path}')
        logging.warning('FLOW-VOLUME %s %s %.3fs', count, kind, perf_counter()-start)
        start = perf_counter()
    with w.app.app_context():
        rows = w.Material.query.filter(w.Material.code.like('COUNT%')).all()
        assert len(rows) == count and all(row.stock == 7 for row in rows)
        movements = w.StockTransaction.query.all()
        assert len(movements) == 2*count and all(t.warehouse_id == wh for t in movements)
        assert sorted((t.material_id, t.quantity) for t in movements) == sorted(
            (row.id, q) for row in rows for q in (-3, 10))
