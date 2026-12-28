"""S1 受管合成库。对照回执、来源行、持久化结果和每仓流水。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import event

from tests.test_audit95_batch2_locks_concurrency import _setup_mrp_env
from tests.test_audit95_batch3_ops_device import _setup_batch3_env
from tests.test_native_request_concurrent import file_case


def _client(env):
    client = env['wms'].app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(env.get('admin_id') or env['user_id'])
        session['_fresh'] = True
    return client


def _push(env, key=None):
    return _client(env).post(
        f"/mrp/{env['run_id']}/push_work_order",
        json={'issue_warehouse_id': env['wh_id'], 'receipt_warehouse_id': env['wh_id'],
              'items': [{'item_id': env['it1_id'], 'quantity': 5},
                        {'item_id': env['it2_id'], 'quantity': 4}]},
        headers={'X-Idempotency-Key': key} if key else {},
    )


def _check_jobs(env, response):
    from models import MrpRun, SalesOrderItem, WorkOrder
    w = env['wms']
    assert response.status_code == 200, response.json
    created = response.json['created']
    assert len(created) == len({x['id'] for x in created}) == 2
    with w.app.app_context():
        w.db.session.remove()
        run = w.db.session.get(MrpRun, env['run_id'])
        assert run.status == 'pushed'
        assert WorkOrder.query.count() == 2
        assert {x.pushed_doc_id for x in run.items} == {x['id'] for x in created}
        assert len({x.work_order_no for x in WorkOrder.query}) == 2
        for n, qty in ((1, 5), (2, 4)):
            mrp = next(x for x in run.items if x.id == env[f'it{n}_id'])
            order = w.db.session.get(WorkOrder, mrp.pushed_doc_id)
            line = SalesOrderItem.query.filter_by(sales_order_id=env[f'so{n}_id']).one()
            assert (order.source_sales_order_id, order.source_sales_order_item_id) == (line.sales_order_id, line.id)
            assert (order.material_id, order.planned_quantity, mrp.pushed_qty) == (line.material_id, qty, qty)
            assert order.bom_id and order.status == 'draft'
            assert order.work_order_no == mrp.pushed_doc_no


@pytest.mark.parametrize('key', [None, 's1-retry'])
def test_mrp_two_distinct_sources_and_replay(monkeypatch, key):
    env = _setup_mrp_env(monkeypatch)
    first = _push(env, key)
    _check_jobs(env, first)
    retry = _push(env, key)
    if key:
        assert retry.status_code == 200 and retry.json == first.json
    else:
        assert retry.status_code in (400, 409)
    _check_jobs(env, first)


def test_mrp_second_insert_failure_is_atomic(monkeypatch):
    from models import MrpRun, WorkOrder
    env = _setup_mrp_env(monkeypatch)
    w = env['wms']
    attempts = []

    def reject_second(mapper, connection, target):
        attempts.append(target.planned_quantity)
        if len(attempts) == 2:
            raise RuntimeError('synthetic second line')

    event.listen(WorkOrder, 'before_insert', reject_second)
    try:
        response = _push(env, 's1-retry-atomic')
    finally:
        event.remove(WorkOrder, 'before_insert', reject_second)
    assert len(attempts) == 2 and response.status_code == 500
    with w.app.app_context():
        w.db.session.remove()
        run = w.db.session.get(MrpRun, env['run_id'])
        assert run.status == 'computed' and WorkOrder.query.count() == 0
        assert all(x.pushed_qty == 0 and x.pushed_doc_id is None for x in run.items)
    _check_jobs(env, _push(env, 's1-retry-atomic'))


def test_two_connections_push_one_run(file_case, monkeypatch):
    env = _setup_mrp_env(monkeypatch)
    barrier = Barrier(2)

    def compete():
        barrier.wait(timeout=15)
        return _push(env)

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(compete) for _ in range(2)]
        responses = [j.result(timeout=40) for j in jobs]
    assert sorted(r.status_code for r in responses) in ([200, 400], [200, 409])
    _check_jobs(env, next(r for r in responses if r.status_code == 200))


@pytest.mark.parametrize('scenario,quantity', [
    ('req', '1.5'), ('issue', '1.001'), ('issue', '1.5'), ('check', '2.5'),
    ('req', '2'), ('issue', '2'),
])
def test_device_final_balance_and_state(monkeypatch, scenario, quantity):
    from models import (InventoryCheck, Material, ProductionRequisition, ProductionRequisitionItem,
                        StockTransaction, SubcontractIssue, SubcontractOrder, Warehouse)
    from services.stock_primitives import get_warehouse_stock_quantities
    env = _setup_batch3_env(monkeypatch)
    w = env['wms']
    client = _client(env)
    valid = quantity == '2'
    with w.app.app_context():
        w.set_system_setting('location_management_enabled', '0')
        w.db.session.add_all([Warehouse(code=f'S1-{n}', name=f'合成{n}仓', status='active')
                              for n in range(2, 5)])
        if scenario == 'req' and valid:
            ProductionRequisitionItem.query.one().quantity = 2
        w.db.session.commit()
    if scenario == 'req':
        url, options = f"/requisition/{env['req_id']}/complete", {'json': {}}
    elif scenario == 'issue':
        url = f"/subcontract/{env['sc_id']}/issue"
        options = {'data': {'material_code': env['dev_code'], 'quantity': quantity}}
    else:
        url = '/check/save_table'
        options = {'json': {'warehouse': env['wh_name'], 'items': [
            {'material_id': env['dev_id'], 'code': env['dev_code'], 'actual_stock': quantity}]}}
    headers = {'X-Requested-With': 'XMLHttpRequest'}
    if valid:
        headers['X-Idempotency-Key'] = 's1-device'
    response = client.post(url, headers=headers, **options)
    if valid:
        assert response.status_code == 200 and response.json['status'] == 'success', response.json
        replay = client.post(url, headers=headers, **options)
        if scenario == 'req':
            assert replay.status_code == 400 and '状态不可完结' in replay.json['msg']
        else:
            assert replay.status_code == 200 and replay.json == response.json
    else:
        assert response.status_code == 400 and '整台' in response.json['msg'], response.json
    with w.app.app_context():
        w.db.session.remove()
        tx = StockTransaction.query.order_by(StockTransaction.id).all()
        assert [x.quantity for x in tx] == ([10, -2] if valid else [10])
        assert tx[0].transaction_type == 'opening'
        assert all(x.warehouse_id == env['wh_id'] and x.material_id == env['dev_id'] for x in tx)
        balances = [get_warehouse_stock_quantities(wh).get(env['dev_id'], 0)
                    for wh in Warehouse.query.order_by(Warehouse.id)]
        assert balances == [8 if valid else 10, 0, 0, 0]
        assert Material.query.one().stock == sum(balances) == sum(x.quantity for x in tx)
        assert ProductionRequisition.query.one().status == ('completed' if valid and scenario == 'req' else 'pending')
        sent = valid and scenario == 'issue'
        assert SubcontractOrder.query.one().status == ('processing' if sent else 'pending')
        assert SubcontractIssue.query.count() == int(sent)
        assert InventoryCheck.query.count() == 0


def test_outer_sqlite_write_survives_first_guard_call(monkeypatch):
    from models import MrpRun, SalesOrder
    from services.stock_primitives import _acquire_order_write_lock
    env = _setup_mrp_env(monkeypatch)
    w = env['wms']
    with w.app.app_context():
        session = w.db.session()
        session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        outer = session.get_transaction()
        session.get(MrpRun, env['run_id']).run_no = 'S1-OUTER'
        session.flush()
        _, locked = _acquire_order_write_lock(SalesOrder, env['so1_id'], 'confirmed')
        assert locked
        retained = session.get_transaction() is outer
        session.commit()
        w.db.session.remove()
        assert w.db.session.get(MrpRun, env['run_id']).run_no == 'S1-OUTER'
        assert retained


def test_lock_exception_records_context_without_row_contents(monkeypatch, caplog):
    import logging
    from models import SalesOrder
    from services.stock_primitives import _acquire_order_write_lock
    env = _setup_mrp_env(monkeypatch)
    w = env['wms']
    with w.app.app_context():
        engine = w.db.engine
        attempts = []

        def lock_failure(conn, cursor, statement, parameters, context, many):
            if statement == 'BEGIN IMMEDIATE':
                attempts.append(True)
                raise RuntimeError('S1-private-marker')

        event.listen(engine, 'before_cursor_execute', lock_failure)
        try:
            with caplog.at_level(logging.WARNING):
                locked, ok = _acquire_order_write_lock(SalesOrder, env['so1_id'], 'confirmed')
        finally:
            event.remove(engine, 'before_cursor_execute', lock_failure)
        assert attempts and not ok and locked is None
        assert not w.db.session().in_transaction()
        assert 'SalesOrder' in caplog.text and 'RuntimeError' in caplog.text
        assert 'S1-private-marker' not in caplog.text
        assert w.db.session.get(SalesOrder, env['so1_id']).status == 'confirmed'


@pytest.mark.parametrize('locations', [False, True])
def test_four_warehouse_device_ledgers(monkeypatch, locations):
    from models import LocationInventory, Material, StockTransaction, Warehouse
    from services.stock_primitives import get_warehouse_stock_quantities
    from services.warehouse_stock_service import apply_stock_delta
    env = _setup_batch3_env(monkeypatch)
    w = env['wms']
    mid = env['dev_id']
    with w.app.test_request_context('/'):
        w.set_system_setting('location_management_enabled', '1' if locations else '0')
        if locations:
            w.db.session.add(LocationInventory(material_id=mid, warehouse_id=env['wh_id'],
                                               location='A-1', quantity=10))
        for n in (2, 3, 4):
            wh = Warehouse(code=f'W-{n}', name=f'合成仓{n}', status='active')
            w.db.session.add(wh)
            w.db.session.flush()
            ok, error = apply_stock_delta(w.db.session.get(Material, mid), n, transaction_type='in',
                                          warehouse=wh, location='A-1' if locations else None,
                                          operator_id=env['admin_id'])
            assert ok, error
        w.db.session.commit()
    client = _client(env)
    url = f"/subcontract/{env['sc_id']}/issue"
    data = {'material_code': env['dev_code'], 'quantity': '2', 'location': 'A-1' if locations else ''}
    headers = {'X-Idempotency-Key': 's1-warehouse'}
    reply = client.post(url, data=data, headers=headers)
    assert reply.status_code == 200 and reply.json['status'] == 'success', reply.json
    assert client.post(url, data=data, headers=headers).json == reply.json
    with w.app.app_context():
        w.db.session.remove()
        facilities = Warehouse.query.order_by(Warehouse.id).all()
        assert len(facilities) == 4
        assert Material.query.one().stock == 17
        for wh, expected in zip(facilities, [8, 2, 3, 4]):
            movements = StockTransaction.query.filter_by(warehouse_id=wh.id, material_id=mid).all()
            assert sum(r.quantity for r in movements) == expected
            assert get_warehouse_stock_quantities(wh)[mid] == expected
            if locations:
                location = LocationInventory.query.filter_by(warehouse_id=wh.id, material_id=mid).one()
                assert (location.location, location.quantity) == ('A-1', expected)
