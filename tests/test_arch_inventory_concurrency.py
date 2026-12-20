"""ARCH-016. Two real SQLite connections, isolated synthetic users and warehouses."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest
from flask import request
from flask_login import login_user

import app as w
from models import Customer, DocumentPushLine
from services.warehouse_stock_service import apply_stock_delta, find_location_ledger_mismatches
from tests.test_native_request_concurrent import file_case
from tests.test_web_document_idempotency import receipt_case


def _compete(post):
    barrier = Barrier(2)

    def send(index):
        with w.app.app_context():
            connection = w.db.session.connection().connection.driver_connection
            barrier.wait(timeout=15)
            response = post(index)
            return id(connection), response.status_code, response.get_json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(send, (0, 1)))
    assert results[0][0] != results[1][0]
    return [(status, body) for _, status, body in results]


@pytest.fixture
def pair(file_case):
    _, _, uid, mid, code, material = file_case
    with w.app.app_context():
        second = w.User(username='operator-two', role='warehouse', password_hash='unused',
                        must_change_password=False, status='normal')
        other = w.Warehouse(code='STORE2', name='合成乙仓', status='active')
        w.db.session.add_all([second, other])
        w.set_system_setting('allow_negative_stock', '0')
        w.db.session.commit()
        primary = w.Warehouse.query.filter_by(code=code).one()
        return (uid, second.id), (primary.id, other.id), (code, other.code), mid, material


@pytest.mark.parametrize('bins', [False, True])
@pytest.mark.parametrize('split', [False, True])
def test_concurrent_outbound(pair, monkeypatch, bins, split):
    users, warehouses, codes, mid, material = pair
    with w.app.app_context():
        w.set_system_setting('location_management_enabled', '1' if bins else '0')
        w.db.session.commit()
        assert w.location_management_enabled() == bins and not w.allow_negative_stock()
    monkeypatch.setattr(w, 'get_bearer_user', lambda: w.db.session.get(
        w.User, int(request.headers['X-Synthetic-Actor'])))

    def post(kind, index, store, quantity):
        line = {'material_code': material, 'quantity': quantity}
        if bins:
            line['location'] = 'Rack-1'
        return w.app.test_client().post('/api/' + kind,
            headers={'X-Synthetic-Actor': str(users[index])},
            json={'warehouse_code': codes[store], 'request_id': f'{kind}-{index}', 'lines': [line]})

    def issue(index):
        return post('outbound', index, index if split else 0, 4)

    for index in range(2):
        response = post('inbound', index, index, 5)
        assert response.status_code == 200, response.get_json()
    results = _compete(issue)
    assert sorted(status for status, _ in results) == ([200, 200] if split else [200, 400]), results
    for index, (status, body) in enumerate(results):
        if status == 200:
            replay = issue(index)
            assert replay.status_code == 200 and replay.get_json() == body
        else:
            assert '不足' in str(body), body
    with w.app.app_context():
        expected = [1, 1 if split else 5]
        assert w.db.session.get(w.Material, mid).stock == sum(expected)
        assert sorted(row.operator_id for row in w.OutOrder.query.all()) == sorted(
            users[i] for i, (status, _) in enumerate(results) if status == 200)
        for index, whid in enumerate(warehouses):
            movements = w.StockTransaction.query.filter_by(material_id=mid, warehouse_id=whid).all()
            assert sorted(row.quantity for row in movements) == ([-4, 5] if expected[index] == 1 else [5])
            if bins:
                assert w.LocationInventory.query.filter_by(
                    material_id=mid, warehouse_id=whid, location='Rack-1').one().quantity == expected[index]
        if bins:
            assert find_location_ledger_mismatches() == []


def test_concurrent_return_keeps_one_shipment_balance(pair):
    users, warehouses, _, mid, _ = pair
    with w.app.app_context():
        w.set_system_setting('location_management_enabled', '0')
        wh = w.db.session.get(w.Warehouse, warehouses[0])
        shipment = w.OutOrder(order_no='SALE-ONE', status='completed', warehouse=wh.name,
                              customer='C-RET', business_type='销售出库', operator_id=users[0])
        line = w.OutOrderItem(out_order=shipment, material_id=mid, quantity=5, price=10,
                              amount=50, contract_no='HT-RET')
        w.db.session.add_all([Customer(code='C-RET', name='合成退货客户'), shipment, line])
        w.db.session.commit()
        payload = dict(shipment_id=shipment.id, warehouse_id=warehouses[1], save_and_complete=True,
                       date=date.today().isoformat(), items=[dict(source_id=line.id, quantity=4)])

    def post(index):
        client = w.app.test_client()
        with client.session_transaction() as session:
            session.update(_user_id=str(users[index]), _fresh=True)
        return client.post('/sales/returns/new', headers={'X-Idempotency-Key': f'return-{index}'},
                           json=payload)

    results = _compete(post)
    assert sorted(status for status, _ in results) == [200, 400], results
    winner = next(i for i, (status, _) in enumerate(results) if status == 200)
    assert '可退数量为 1' in str(results[1 - winner][1]), results
    replay = post(winner)
    assert replay.status_code == 200 and replay.get_json() == results[winner][1]
    with w.app.app_context():
        order = w.InOrder.query.one()
        assert (order.status, order.operator_id, order.contract_no) == ('completed', users[winner], 'HT-RET')
        link = DocumentPushLine.query.filter_by(target_document_type='sales_return').one()
        assert link.source_item_id == payload['items'][0]['source_id'] and link.pushed_quantity == 4
        movement = w.StockTransaction.query.filter_by(material_id=mid).one()
        assert (movement.warehouse_id, movement.quantity) == (warehouses[1], 4)
        assert w.db.session.get(w.Material, mid).stock == 4


@pytest.mark.parametrize('bins', [True, False])
def test_transfer_and_revert_preserve_stock(receipt_case, bins):
    client, _ = receipt_case
    with w.app.app_context():
        first = w.Warehouse.query.one()
        second = w.Warehouse(name='乙仓', code='B', status='active')
        user, material = w.User.query.one(), w.Material.query.one()
        w.db.session.add(second)
        w.set_system_setting('location_management_enabled', '1' if bins else '0')
        w.set_system_setting('allow_negative_stock', '0')
        w.db.session.flush()
        with w.app.test_request_context():
            login_user(user)
            for wh, quantity, loc in [(first, 10, 'AL'), (second, 2, 'BL')]:
                ok, reason = apply_stock_delta(material, quantity, transaction_type='in',
                    reference_type='transfer-fixture', reference_id=1, warehouse=wh.name,
                    location=loc if bins else wh.name)
                assert ok, reason
        doc = w.TransferOrder(transfer_no='TEN-TWO', operator_id=user.id, status='pending',
                              from_warehouse=first.name, to_warehouse=second.name,
                              from_location='AL' if bins else '', to_location='BL' if bins else '')
        w.db.session.add(doc)
        w.db.session.flush()
        w.db.session.add(w.TransferOrderItem(transfer_order_id=doc.id, material_id=material.id,
                                              quantity=3, price=1, amount=3))
        w.db.session.commit()
        ia, ib, mid, order_id = first.id, second.id, material.id, doc.id
    for action, expected, status in [('complete', (7, 5), 'completed'), ('revert', (10, 2), 'pending')]:
        result = client.post(f'/transfer/{order_id}/{action}')
        assert result.status_code == 200 and result.json['status'] == 'success', result.json
        with w.app.app_context():
            assert w.db.session.get(w.TransferOrder, order_id).status == status
            assert w.db.session.get(w.Material, mid).stock == 12
            for whid, qty, loc, delta in [(ia, expected[0], 'AL', -3), (ib, expected[1], 'BL', 3)]:
                movements = w.StockTransaction.query.filter_by(material_id=mid, warehouse_id=whid).all()
                assert sum(row.quantity for row in movements) == qty
                if action == 'complete':
                    assert [row.quantity for row in movements if row.reference_type == 'transfer'] == [delta]
                if bins:
                    assert w.LocationInventory.query.filter_by(
                        warehouse_id=whid, material_id=mid, location=loc).one().quantity == qty
            if bins:
                assert find_location_ledger_mismatches() == []


@pytest.mark.parametrize('bins', [False, True])
def test_four_warehouse_transfer_race_and_recovery(pair, bins, monkeypatch):
    """同一张调拨单在审计失败、两人并发和重试时，四仓同名库位仍独立。"""
    from services import transfer_completion

    users, _, _, mid, _ = pair
    start = [10, 2, 31, 47]
    moved = [6.75, 5.25, 31, 47]
    slot = 'Rack-1' if bins else ''
    with w.app.test_request_context():
        login_user(w.db.session.get(w.User, users[0]))
        w.set_system_setting('location_management_enabled', '1' if bins else '0')
        for n in (3, 4):
            w.db.session.add(w.Warehouse(code=f'STORE{n}', name=f'合成仓{n}', status='active'))
        w.db.session.flush()
        warehouses = w.Warehouse.query.order_by(w.Warehouse.id).all()
        assert len(warehouses) == 4 and w.location_management_enabled() == bins
        material = w.db.session.get(w.Material, mid)
        for warehouse, qty in zip(warehouses, start):
            ok, message = apply_stock_delta(material, qty, transaction_type='in',
                reference_type='transfer-fixture', reference_id=warehouse.id,
                warehouse=warehouse.name, location=slot or warehouse.name)
            assert ok, message
        transfer = w.TransferOrder(transfer_no='FOUR', operator_id=users[0], status='pending',
            from_warehouse=warehouses[0].name, to_warehouse=warehouses[1].name,
            from_location=slot, to_location=slot)
        w.db.session.add(transfer)
        w.db.session.flush()
        w.db.session.add(w.TransferOrderItem(transfer_order_id=transfer.id, material_id=mid,
                                             quantity=3.25, price=2, amount=6.5))
        w.db.session.commit()
        order_id = transfer.id
        whids = [row.id for row in warehouses]

    def check(expected, status, movement_count):
        with w.app.app_context():
            assert w.db.session.get(w.TransferOrder, order_id).status == status
            assert w.db.session.get(w.Material, mid).stock == sum(expected)
            movements = w.StockTransaction.query.filter_by(material_id=mid).all()
            assert len(movements) == movement_count
            assert sum(row.quantity for row in movements) == sum(expected)
            for wid, qty in zip(whids, expected):
                assert sum(row.quantity for row in movements if row.warehouse_id == wid) == qty
                warehouse = w.db.session.get(w.Warehouse, wid)
                assert w.get_warehouse_stock_quantities(warehouse)[mid] == qty
                if bins:
                    assert w.LocationInventory.query.filter_by(
                        material_id=mid, warehouse_id=wid, location=slot).one().quantity == qty
            if bins:
                assert find_location_ledger_mismatches() == []
            else:
                assert w.LocationInventory.query.filter_by(material_id=mid).count() == 0

    def send(index, action='complete'):
        client = w.app.test_client()
        with client.session_transaction() as session:
            session.update(_user_id=str(users[index]), _fresh=True)
        return client.post(f'/transfer/{order_id}/{action}')

    staged = []

    def fail_audit(*args, **kwargs):
        staged.extend(row.quantity for row in w.StockTransaction.query.filter_by(
            reference_type='transfer', reference_id=order_id))
        raise RuntimeError('合成审计中断')

    check(start, 'pending', 4)
    with monkeypatch.context() as context:
        context.setattr(transfer_completion, 'stage_stock_document_snapshot', fail_audit)
        assert send(0).json['status'] == 'error'
    assert sorted(staged) == [-3.25, 3.25]
    check(start, 'pending', 4)
    outcomes = _compete(send)
    assert sorted(result['status'] for _, result in outcomes) == ['error', 'success'], outcomes
    assert send(0).json['status'] == 'error'
    check(moved, 'completed', 6)
    assert send(1, 'revert').json['status'] == 'success'
    assert send(0, 'revert').json['status'] == 'error'
    check(start, 'pending', 8)
