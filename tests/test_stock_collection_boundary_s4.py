"""四仓集合边界及普领请求、版本和重放核账。采样数据不作耗时门禁。"""
import json
import sqlite3
from time import perf_counter_ns

import pytest
from sqlalchemy import event

from models import LocationInventory, SystemSetting
from services.document_edit_guard import document_row_revision, verify_document_revision
from services.stock_primitives import get_warehouse_stock_quantities_for_materials
from services.warehouse_stock_service import apply_stock_delta
from tests.test_project_equipment_http import receipt_case, w
from tests.test_operations_readiness_admin import four


@pytest.mark.parametrize('bins', [False, True])
def test_scope_250001(four, bins, record_property):
    _, _, ids = four
    with w.app.app_context():
        if bins:
            w.db.session.add(SystemSetting(key='location_management_enabled', value='1'))
        warehouses = [w.db.session.get(w.Warehouse, i) for i in ids]
        keys = [499, 500, 501, 999, 1000, 1001, 249999, 250000, 250001]
        materials = [w.Material(id=i, code=f'Q{i}', name=f'料{i}', stock=0) for i in keys]
        w.db.session.add_all(materials)
        w.db.session.flush()
        with w.app.test_request_context('/'):
            for m in materials:
                for j, wh in enumerate(warehouses, 1):
                    ok, error = apply_stock_delta(m, j, warehouse=wh, transaction_type='in',
                                                  reference_type='qa_query', operator_id=1,
                                                  location=f'B{j}' if bins else None)
                    assert ok, error
        w.db.session.flush()
        conn = w.db.session.connection().connection.driver_connection
        prior = conn.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
        record_property('sqlite_limit', prior)
        sizes = []

        def capture(conn, cursor, statement, parameters, context, executemany):
            sizes.append(len(parameters))

        engine = w.db.engine
        event.listen(engine, 'before_cursor_execute', capture)
        try:
            for count in (499, 500, 501, 249999, 250000, 250001):
                for j, wh in enumerate(warehouses, 1):
                    scope = iter([*range(1, count+1), 499, '499', None])
                    actual = get_warehouse_stock_quantities_for_materials(wh, scope)
                    assert actual == {i:j for i in keys if i <= count}
            assert 500 <= max(sizes) <= min(prior, 999)
            record_property('largest_bind_count', max(sizes))
        finally:
            event.remove(engine, 'before_cursor_execute', capture)
        for m in materials:
            assert m.stock == 10
            assert sum(t.quantity for t in w.StockTransaction.query.filter_by(material_id=m.id)) == 10
            rows = LocationInventory.query.filter_by(material_id=m.id).all()
            assert {r.warehouse_id:r.quantity for r in rows} == (dict(zip(ids, range(1, 5))) if bins else {})


@pytest.mark.parametrize('n', [1, 10, 50, 100, 101, 500, 1000])
def test_issue_server_sample(four, n, record_property):
    client, _, ids = four
    codes = [f'S4-{i}' for i in range(n)]
    with w.app.app_context():
        engine = w.db.engine
        wh = [w.db.session.get(w.Warehouse, i) for i in ids]
        unit = w.Unit(code='ITEM', name='件')
        mats = [w.Material(code=c, name=c, stock=0, unit=unit) for c in codes]
        w.db.session.add_all(mats)
        w.db.session.flush()
        with w.app.test_request_context('/'):
            for m in mats:
                for warehouse, qty in zip(wh[:2], (3, 5)):
                    ok, error = apply_stock_delta(m, qty, warehouse=warehouse, reference_type='qa_query',
                                                  transaction_type='in', operator_id=1)
                    assert ok, error
        w.db.session.commit()
        mids = [m.id for m in mats]
    payload = dict(warehouse_id=ids[0], business_type='领料单', save_and_complete=True,
                   items=[dict(code=c, quantity=1, price=1) for c in codes])
    headers = {'X-Idempotency-Key': f's4-issue-{n}'}
    statements = []
    def count(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.partition(' ')[0])
    event.listen(engine, 'before_cursor_execute', count)
    try:
        start = perf_counter_ns()
        response = client.post('/out_order/add', json=payload, headers=headers)
        elapsed = (perf_counter_ns() - start) / 1e6
    finally:
        event.remove(engine, 'before_cursor_execute', count)
    record_property('http_sample', json.dumps(dict(lines=n, ms=elapsed, sql=len(statements),
                                                   status=response.status_code)))
    assert response.status_code == 200 and response.json['completed']
    # 整单直接办理返回完成回执。行级修订由列表签发，分别核对重放和非本人。
    with w.app.test_request_context('/'):
        order = w.db.session.get(w.OutOrder, response.json['id'])
        actor = w.User.query.filter_by(username='retry-test').one().id
        other = w.User.query.filter_by(username='s4-stock').one().id
        revision = document_row_revision('out_order', order, user_id=actor)
        assert revision
        assert not verify_document_revision('out_order', order, revision, user_id=other)[0]
    retry = client.post('/out_order/add', json=payload, headers=headers)
    assert retry.status_code == 200 and retry.json['id'] == response.json['id']
    assert retry.json['order_no'] == response.json['order_no'] and retry.json['completed']
    with w.app.test_request_context('/'):
        order = w.db.session.get(w.OutOrder, retry.json['id'])
        assert verify_document_revision('out_order', order, revision, user_id=actor)[0]
    with w.app.app_context():
        assert w.OutOrder.query.one().status == 'completed'
        assert w.OutOrderItem.query.count() == n
        assert w.StockTransaction.query.count() == 3*n
        assert sum(t.quantity for t in w.StockTransaction.query.all()) == 7*n
        assert {m.id:m.stock for m in w.Material.query.all() if m.code.startswith('S4-')} == dict.fromkeys(mids,7)
        for key, expected in zip(ids, (2,5,0,0)):
            actual = get_warehouse_stock_quantities_for_materials(w.db.session.get(w.Warehouse,key),mids)
            assert [actual.get(mid,0) for mid in mids] == [expected]*n
