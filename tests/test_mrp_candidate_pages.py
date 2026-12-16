"""MRP 指定来源的分页边界、搜索范围和完整性。"""
from datetime import date

import pytest

from app import app, db, Customer, Material, SalesOrder, User, Warehouse, WorkOrder


@pytest.fixture
def candidates():
    with app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.session.remove()
        db.drop_all()
        db.create_all()
        admin = User(username='mrp-paging', role='admin', password_hash='unused', must_change_password=False)
        customer = Customer(code='CP', name='分页%客户')
        mat = Material(code='ITEM-PAGE', name='分页物料')
        warehouses = [Warehouse(name=f'仓{i}', code=f'W{i}', status='active') for i in range(1, 5)]
        db.session.add_all([admin, customer, mat, *warehouses])
        db.session.commit()
        client = app.test_client()
        with client.session_transaction() as s:
            s['_user_id'], s['_fresh'] = str(admin.id), True
        yield client, customer, mat, warehouses
        db.session.remove()
        db.drop_all()


@pytest.mark.parametrize('kind', ['sales_order', 'work_order'])
def test_mrp_candidate_pages(candidates, kind):
    client, customer, mat, warehouses = candidates
    due = date(2027, 1, 1)
    sales = kind == 'sales_order'
    def row(n):
        wh = warehouses[n % 2]
        if sales:
            return SalesOrder(order_no=f'SO-{n:04}', customer_id=customer.id, warehouse=wh.name,
                              warehouse_id=wh.id, status='confirmed', delivery_date=due)
        return WorkOrder(work_order_no=f'WO-{n:04}', material_id=mat.id, planned_quantity=2,
                         planned_end_date=due, issue_warehouse_id=wh.id, receipt_warehouse_id=wh.id,
                         status='draft')
    db.session.add_all([row(i) for i in range(1, 1000)])
    def page(**args):
        response = client.get('/mrp', query_string={'candidate_kind': kind, **args})
        assert response.status_code == 200
        assert response.is_json
        return response.json

    prefix = 'SO' if sales else 'WO'
    for count in [999, 1000, 1001]:
        if count > 999:
            db.session.add(row(count))
        db.session.commit()
        first = page()
        assert first['total'] == count
        assert first['page'] == 1 and 0 < first['page_size'] < 999
        last = page(candidate_page=first['total_pages'])
        assert f'{prefix}-0001' in last['html']
        found = page(q=f'{prefix}-0001')
        assert found['total'] == 1 and f'{prefix}-0001' in found['html']
        assert page(warehouse_id=warehouses[0].id)['total'] == count // 2
        assert page(q='分页%客户' if sales else 'ITEM-PAGE')['total'] == count
    assert page(q='no-such-order')['total'] == 0
    oldest = db.session.get(SalesOrder if sales else WorkOrder, 1)
    oldest.status = 'cancelled' if sales else 'closed'
    db.session.commit()
    assert page(q=f'{prefix}-0001')['total'] == 0
    assert client.get('/mrp', query_string={'candidate_kind': kind, 'warehouse_id': '0'}).status_code == 400


@pytest.mark.parametrize('role', ['admin', 'warehouse', 'production', 'finance', 'purchase'])
@pytest.mark.parametrize('kind', ['sales_order', 'work_order'])
def test_mrp_candidate_permission_matches_run_panel(candidates, role, kind):
    client, customer, mat, warehouses = candidates
    User.query.one().role = role
    db.session.add(SalesOrder(order_no='SO-PRIVATE', customer_id=customer.id, status='confirmed',
                              warehouse=warehouses[0].name, warehouse_id=warehouses[0].id))
    db.session.add(WorkOrder(work_order_no='WO-PRIVATE', material_id=mat.id, planned_quantity=2,
                             issue_warehouse_id=warehouses[0].id, receipt_warehouse_id=warehouses[0].id, status='draft'))
    db.session.commit()
    history = client.get('/mrp')
    assert history.status_code == 200
    allowed = role in ('admin', 'warehouse', 'production')
    assert ('id="panelSalesOrder"' in history.text) == allowed
    result = client.get('/mrp', query_string={'candidate_kind': kind, 'q': 'PRIVATE'})
    if allowed:
        assert result.status_code == 200 and result.json['total'] == 1
        assert 'PRIVATE' in result.json['html']
    else:
        assert 'PRIVATE' not in history.text
        assert result.status_code == 403 and 'PRIVATE' not in result.text


@pytest.mark.parametrize('kind', ['sales_order', 'work_order'])
def test_endpage_mrp(candidates, kind):
    """千单末页和重复 ID 在运算、到货抵扣及请购中只计一次。"""
    import json
    from datetime import timedelta

    import app as w
    from tests.test_project_equipment_http import _post

    client, customer, mat, warehouses = candidates
    sales = kind == 'sales_order'
    due = date.today() + timedelta(days=10)
    wh = warehouses[0]
    mat.supply_type = 'purchase'
    mat.status = 'active'
    fg = Material(code='FG-END', name='合成成品', supply_type='manufacture', status='active')
    supplier = w.Supplier(code='SEND', name='合成供应商')
    db.session.add_all([fg, supplier])
    db.session.flush()
    orders = []
    for i in range(1, 1002):
        if sales:
            obj = SalesOrder(order_no=f'SO-{i:04}', customer_id=customer.id, warehouse_id=wh.id,
                             warehouse=wh.name, status='confirmed', delivery_date=due)
        else:
            obj = WorkOrder(work_order_no=f'WO-{i:04}', material_id=fg.id, planned_quantity=50,
                            planned_end_date=due, issue_warehouse_id=wh.id,
                            receipt_warehouse_id=wh.id, status='draft')
        orders.append(obj)
    db.session.add_all(orders)
    db.session.flush()
    for i, qty in ((1, 5), (951, 6), (1001, 7), (2, 100)):
        if sales:
            db.session.add(w.SalesOrderItem(sales_order_id=orders[i-1].id, material_id=mat.id,
                                             quantity=qty, contract_no='SYN', project_name='末页'))
        else:
            db.session.add(w.WorkOrderMaterial(work_order_id=orders[i-1].id, material_id=mat.id,
                                                planned_qty=qty, per_unit_qty=qty / 50))
    po = w.PurchaseOrder(order_no='PO-END', supplier_id=supplier.id, status='pending')
    db.session.add(po)
    db.session.flush()
    for place, qty in ((wh, 3), (warehouses[1], 50)):
        db.session.add(w.PurchaseOrderItem(
            purchase_order_id=po.id, material_id=mat.id, quantity=qty,
            confirmed_warehouse_id=place.id, confirmed_receipt_date=date.today() + timedelta(days=1),
            confirmed_receipt_quantity=qty, confirmed_receipt_base_qty=0, received_quantity=0,
        ))
    db.session.commit()
    field = kind + '_ids'
    page = client.get('/mrp', query_string={'candidate_kind': kind, 'candidate_page': 21,
                                            'warehouse_id': wh.id}).get_json()
    assert page['total'] == 1001 and page['total_pages'] == 21
    assert ('SO-0001' if sales else 'WO-0001') in page['html']
    payload = {'scope_type': kind, 'include_allocations': False, 'include_in_transit': True,
               'warehouse_id': wh.id}

    def rejected(ids, key):
        response = client.post('/mrp/run', json={**payload, field: ids},
                               headers={'X-Idempotency-Key': key})
        assert response.status_code == 400, response.json
        assert w.MrpRun.query.count() == 0 and w.StockTransaction.query.count() == 0

    rejected([], 'empty-mrp')
    orders[1].status = 'cancelled' if sales else 'closed'
    db.session.commit()
    rejected([2], 'expired-mrp')
    payload[field] = [1001, 951, 1, 1]
    rid = _post(client, '/mrp/run', payload, 'chosen-end')['id']
    run = db.session.get(w.MrpRun, rid)
    assert json.loads(run.source_ids_json)[field] == [1, 951, 1001]
    row = w.MrpRunItem.query.filter_by(mrp_run_id=rid, material_id=mat.id).one()
    assert (row.gross_requirement, row.on_hand_qty, row.in_transit_qty, row.net_requirement) == (18, 0, 3, 15)
    assert client.get(f'/mrp/{rid}/export').status_code == 200
    push = _post(client, f'/mrp/{rid}/push_purchase_request',
                 {'items': [{'item_id': row.id, 'quantity': 15}]}, 'push-end')
    request = db.session.get(w.PurchaseRequest, push['request_id'])
    assert len(request.items) == 1 and request.items[0].quantity == 15
    assert request.status == 'pending' and w.PurchaseRequest.query.count() == 1
    assert w.StockTransaction.query.count() == 0
    assert w.InOrder.query.count() == 0 and w.OutOrder.query.count() == 0
