"""Regression tests for purchase replacement, timely supply and order changes."""
from datetime import date, timedelta
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

APP = Path(__file__).resolve().parents[1] / 'app'
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from services.mrp_engine import run_mrp_calculation
from services.purchase_followup import allocate_purchase_supply
from services.purchase_fulfillment import purchase_change_quantity, remaining_confirmed_receipt
from tests.test_purchase_audit_batch2_20261203 import env as fulfillment_env  # noqa: F401 (pytest fixture)


def test_purchase_change_quantity():
    assert purchase_change_quantity(10, 6, 6, 8) == 8
    assert purchase_change_quantity(10, 6, 6, None, terminate=True) == 6
    with pytest.raises(ValueError, match='草稿'):
        purchase_change_quantity(10, 9, 6, 8)
    with pytest.raises(ValueError, match='草稿'):
        purchase_change_quantity(10, 9, 6, None, terminate=True)


def test_remaining_confirmed_receipt():
    line = SimpleNamespace(confirmed_receipt_base_qty=3, confirmed_receipt_quantity=6)
    assert remaining_confirmed_receipt(line, 3, 10) == 6
    assert remaining_confirmed_receipt(line, 7, 8) == 2
    assert remaining_confirmed_receipt(line, 7, 1) == 1
    assert remaining_confirmed_receipt(line, 9, 4) == 0


def _dated_rows(today):
    demands = [{'id': i, 'required_date': today + timedelta(days=i), 'material_id': 1, 'quantity': 6}
               for i in (2, 1)]
    plans = [{'item_id': i, 'receipt_date': today + timedelta(days=days), 'material_id': 1, 'quantity': qty}
             for i, days, qty in ((1, -1, 100), (2, 1, 6), (3, 7, 100))]
    return demands, plans


def test_allocate_purchase_supply():
    today = date(2026, 12, 10)
    demands, plans = _dated_rows(today)
    rows = allocate_purchase_supply(demands, {1: 2}, plans, today=today)
    assert [(row['id'], row['stock_used'], row['arrival_quantity'], row['shortage']) for row in rows] == [
        (1, 2, 4, 0), (2, 0, 2, 4),
    ]
    assert allocate_purchase_supply([{**demands[0], 'required_date': None}], {}, plans, today=today)[0]['shortage'] == 6
    assert plans[1]['quantity'] == 6


def test_mrp_only_offsets_confirmed_supply_by_requirement_date():
    today = date(2026, 12, 10)
    demands, plans = _dated_rows(today)
    result = run_mrp_calculation(demands, {}, {1: {'status': 'active', 'supply_type': 'purchase'}}, {1: 2},
                                 today=today, confirmed_purchase_plans=plans)
    assert result['items'][0]['in_transit_qty'] == 6
    assert result['items'][0]['suggested_qty'] == 4


def test_purchase_fulfillment_additive_schema_upgrade():
    from sqlalchemy import Column, MetaData, Table
    from sqlalchemy.dialects.sqlite import dialect
    from sqlalchemy.schema import CreateTable
    from models import OutOrder, PurchaseOrderItem
    from schema_upgrade import apply_schema_upgrade, plan_schema_upgrade

    added = {'purchase_return_disposition', 'fulfillment_revision', 'confirmed_receipt_quantity',
             'confirmed_receipt_date', 'confirmed_warehouse_id', 'confirmed_receipt_base_qty'}
    old, current = MetaData(), MetaData()
    with sqlite3.connect(':memory:') as connection:
        for model in (OutOrder, PurchaseOrderItem):
            name = model.__tablename__
            columns = model.__table__.columns
            legacy = Table(name, old, *(Column(col.name, col.type, primary_key=col.primary_key)
                                       for col in columns if col.name not in added))
            Table(name, current, *(Column(col.name, col.type, primary_key=col.primary_key, nullable=col.nullable)
                                   for col in columns))
            connection.execute(str(CreateTable(legacy).compile(dialect=dialect())))
            connection.execute(f'INSERT INTO {name}(id) VALUES (1)')
        connection.commit()
        assert not plan_schema_upgrade(connection, current)['blocked']
        assert apply_schema_upgrade(connection, current) == len(added)
        assert apply_schema_upgrade(connection, current) == 0
        assert connection.execute('SELECT id, purchase_return_disposition FROM out_order').fetchall() == [(1, None)]
        assert connection.execute('SELECT id, fulfillment_revision FROM purchase_order_item').fetchall() == [(1, None)]


_INTEGRATION = os.environ.get('DATABASE_URL') == 'sqlite:///:memory:' and bool(
    os.environ.get('WMS_TEST_RUNTIME_HANDLE') or os.environ.get('WMS_TEST_RUNTIME_PROOF'))


@pytest.mark.skipif(not _INTEGRATION, reason='完整路由需项目隔离运行时')
@pytest.mark.parametrize(('disposition', 'expected_pending'), [('replace', 4), ('terminate', 0)])
def test_apply_purchase_return_reservations(fulfillment_env, disposition, expected_pending):
    from tests.test_purchase_audit_batch2_20261203 import _create_po
    from services.purchase_fulfillment import purchase_return_disposition_totals

    w, client_for, ids = fulfillment_env
    client = client_for(ids['admin_id'])
    with w.app.app_context():
        po_id, item_id = _create_po(w, ids, 'PO-FULFILLMENT', 10, price=5)
        before = w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, ids['wh_a_id']))[ids['mat_id']]

    def push(quantity):
        response = client.post(f'/purchase_order/{po_id}/create_in_order', json={
            'warehouse_id': ids['wh_a_id'], 'items': [{'item_id': item_id, 'quantity': quantity}],
        })
        assert response.json['status'] == 'success', response.json
        return response.json['id']

    first = push(10)
    assert client.post(f'/in_order/{first}/complete?force=1').json['status'] == 'success'
    with w.app.app_context():
        source = w.db.session.get(w.InOrder, first).items[0]
        out = w.OutOrder(order_no='OUT-FULFILLMENT', business_type='采购退货出库', status='pending',
                         date=date.today(), supplier_id=ids['sup_id'], customer=ids['sup_name'],
                         source_in_order_id=first, warehouse=ids['wh_a_name'], purchase_return_disposition=disposition)
        w.db.session.add(out)
        w.db.session.flush()
        out_id = out.id
        w.db.session.add(w.OutOrderItem(out_order_id=out.id, material_id=ids['mat_id'], quantity=4, price=5,
                                       amount=20, source_in_order_item_id=source.id))
        w.db.session.commit()
    assert client.post(f'/out_order/{out_id}/complete?force=1').json['status'] == 'success'
    with w.app.app_context():
        assert w.get_purchase_in_transit(ids['mat_id']) == expected_pending
        line = w.build_purchase_order_execution(w.db.session.get(w.PurchaseOrder, po_id))[item_id]
        assert line['remaining_to_push'] == expected_pending
        assert line['completed_quantity'] == 10 and line['net_quantity'] == 6
        assert purchase_return_disposition_totals([item_id], disposition)[item_id] == 4
    if disposition == 'replace':
        replacement = push(4)
        with w.app.app_context():
            assert w.get_purchase_in_transit(ids['mat_id']) == 4
            assert w.get_purchase_in_transit(ids['mat_id'], include_draft_as_pending=False) == 0
        assert client.post(f'/out_order/{out_id}/revert').json['status'] == 'error'
        assert client.post(f'/in_order/{replacement}/complete?force=1').json['status'] == 'success'
        with w.app.app_context():
            po = w.db.session.get(w.PurchaseOrder, po_id)
            line = w.build_purchase_order_execution(po)[item_id]
            assert po.status == 'completed' and line['completed_quantity'] == 14 and line['net_quantity'] == 10
            assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, ids['wh_a_id']))[ids['mat_id']] == before + 10


@pytest.mark.skipif(not _INTEGRATION, reason='完整路由需项目隔离运行时')
def test_work_order_purchase_followup(fulfillment_env):
    from tests.test_purchase_audit_batch2_20261203 import _create_po
    from tests.document_revision_client import document_post
    from services.purchase_followup import purchase_followup_supply, work_order_purchase_followup
    from services.purchase_fulfillment import purchase_receipt_totals_in_warehouse

    w, client_for, ids = fulfillment_env
    buyer = client_for(ids['buyer_id'])
    warehouse_user = client_for(ids['wh_user_id'])
    with w.app.app_context():
        po_id, item_id = _create_po(w, ids, 'PO-CHANGE', 10, price=5)
    push = warehouse_user.post(f'/purchase_order/{po_id}/create_in_order', json={
        'warehouse_id': ids['wh_a_id'], 'items': [{'item_id': item_id, 'quantity': 6}],
    })
    assert push.json['status'] == 'success', push.json
    receipt_id = push.json['id']
    assert warehouse_user.post(f'/in_order/{receipt_id}/complete?force=1').json['status'] == 'success'
    uri = f'/purchase_order/{po_id}/lines/{item_id}/change'
    promise_date = date.today() + timedelta(days=2)
    data = {'revision': 0, 'quantity': 8, 'receipt_date': promise_date.isoformat(),
            'warehouse_id': ids['wh_a_id'], 'confirmed_quantity': 2, 'reason': '合成改单'}
    assert warehouse_user.post(uri, json=data).status_code == 403
    assert buyer.post(uri, json=data).json['code'] == 'DOCUMENT_REVISION_REQUIRED'
    assert document_post(buyer, uri, json=data).json['status'] == 'success'
    assert document_post(buyer, uri, json=data).status_code == 409
    with w.app.app_context():
        wh_a = w.db.session.get(w.Warehouse, ids['wh_a_id'])
        wh_b = w.db.session.get(w.Warehouse, ids['wh_b_id'])
        plans, _ = purchase_followup_supply({ids['mat_id']}, wh_a)
        assert [(plan['receipt_date'], plan['quantity']) for plan in plans] == [(promise_date, 2)]
        assert purchase_followup_supply({ids['mat_id']}, wh_b)[0] == []
        assert work_order_purchase_followup(wh_b) == []
        assert purchase_receipt_totals_in_warehouse([item_id], wh_a)[item_id] == 6
        assert w.db.session.get(w.InOrder, receipt_id).items[0].amount == 30
        order = w.WorkOrder(work_order_no='WO-PURCHASE-FOLLOWUP', material_id=ids['mat_id'], planned_quantity=1,
                            issue_warehouse_id=wh_a.id, receipt_warehouse_id=wh_a.id, status='released',
                            planned_start_date=promise_date)
        w.db.session.add(order)
        w.db.session.flush()
        w.db.session.add(w.WorkOrderMaterial(work_order_id=order.id, material_id=ids['mat_id'],
                                             per_unit_qty=20, planned_qty=20))
        w.db.session.commit()
        rows = work_order_purchase_followup(wh_a)
        assert len(rows) == 1 and rows[0]['arrival_quantity'] == 2
        assert rows[0]['shortage'] == 20 - rows[0]['stock_used'] - 2
    assert 'WO-PURCHASE-FOLLOWUP' in buyer.get(f'/purchase_order/followup?warehouse_id={ids["wh_a_id"]}').text
    assert document_post(buyer, uri, json={'revision': 1, 'action': 'terminate', 'reason': '合成终止'}).json['status'] == 'success'
    with w.app.app_context():
        assert w.db.session.get(w.PurchaseOrderItem, item_id).quantity == 6
        assert w.get_purchase_in_transit(ids['mat_id']) == 0
        assert w.OperationAudit.query.filter_by(operation='change_purchase_order_line', target_id=po_id).count() == 2


@pytest.mark.parametrize('quantity', [0.004, 1.235, 1.1265])
def test_purchase_selector_legacy_quantity(fulfillment_env, quantity):
    from tests.test_purchase_audit_batch2_20261203 import _create_po
    w, client_for, ids = fulfillment_env
    with w.app.app_context():
        oid, lid = _create_po(w, ids, 'PO-LEGACY', quantity)
    client = client_for(ids['wh_user_id'])
    rows = client.get(f'/api/purchase_order/selectable?purchase_order_id={oid}').json['items']
    assert [(r['purchase_order_item_id'], r['quantity'], r['remaining_quantity']) for r in rows] == [(lid, quantity, quantity)]


def test_purchase_delivery_split():
    from services.purchase_fulfillment import purchase_delivery_split
    today = date.today()
    due = today + timedelta(days=1)
    line = SimpleNamespace(confirmed_receipt_base_qty=80, confirmed_receipt_quantity=8, confirmed_receipt_date=due)
    for posted, promised, late in [(80, 8, 12), (85, 3, 12), (90, 0, 10), (100, 0, 0)]:
        row = purchase_delivery_split(line, today - timedelta(days=1), 100 - posted, posted, today)
        assert (row['promised_quantity'], row['overdue_quantity']) == (promised, late)


@pytest.mark.parametrize('channel', ['home', 'selector', 'list'])
def test_purchase_due_summary(fulfillment_env, channel):
    from tests.test_purchase_audit_batch2_20261203 import _create_po
    from tests.document_revision_client import document_post
    from services.purchase_monitor import build_purchase_order_todo_summary
    w, client_for, ids = fulfillment_env
    buyer = client_for(ids['buyer_id'])
    warehouse = client_for(ids['wh_user_id'])
    yesterday = date.today() - timedelta(days=1)
    with w.app.app_context():
        oid, lid = _create_po(w, ids, 'PO-SPLIT', 100, expected_date=yesterday)
    receipt = warehouse.post(f'/purchase_order/{oid}/create_in_order', json={
        'warehouse_id': ids['wh_a_id'], 'items': [{'item_id': lid, 'quantity': 80}]})
    assert receipt.json['status'] == 'success'
    assert warehouse.post('/in_order/%s/complete?force=1' % receipt.json['id']).json['status'] == 'success'
    change = document_post(buyer, f'/purchase_order/{oid}/lines/{lid}/change', json={
        'revision': 0, 'quantity': 100, 'receipt_date': (date.today() + timedelta(days=2)).isoformat(),
        'warehouse_id': ids['wh_a_id'], 'confirmed_quantity': 8, 'reason': '分批到货'})
    assert change.json['status'] == 'success', change.json
    if channel == 'selector':
        row, = warehouse.get(f'/api/purchase_order/selectable?purchase_order_id={oid}').json['items']
        assert row['completed_quantity'] == 80 and row['unreceived_quantity'] == 20
        assert row['is_overdue'] and row['expected_date'] == yesterday.isoformat()
        assert row['overdue_quantity'] == 12 and row['promised_quantity'] == 8
    elif channel == 'list':
        page = buyer.get('/purchase_order?status=overdue')
        assert page.status_code == 200 and 'PO-SPLIT' in page.text
    else:
        with w.app.app_context():
            assert build_purchase_order_todo_summary()['overdue_count'] == 1
