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
