"""按发货仓、原订单行及交期核对选单、工作台、工程进度和实际出库。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from sqlalchemy import create_engine

import app as w
from routes.sales import _sales_shortage_rows
from services.project_progress import _sales
from tests.document_revision_client import document_post
from tests.test_menu_document_regressions import menu_documents  # noqa: F401
from tests.test_sales_first_fixes_20261211 import seed_order, select_outbound, warehouse_stock


@pytest.fixture
def delivery(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        warehouse_stock(ids, 7)
        material = w.db.session.get(w.Material, ids['material'])
        material.unit.name = '件'
        b = w.db.session.get(w.Warehouse, ids['warehouses'][1])
        w.db.session.add(w.StockTransaction(material_id=material.id, warehouse_id=b.id, location=b.name,
                                          transaction_type='in', reference_type='opening', quantity=12))
        material.stock = 19
        # 晚行先录，保证不能按明细 ID 重新分摊额度。中间一单的交期来自单头。
        first, late = seed_order(ids, 'S1', 6, 1, 'CNY', 25)
        early = w.SalesOrderItem(sales_order_id=first, material_id=material.id, quantity=4, price=1,
                                 shipped_quantity=0, delivery_date=date.today() + timedelta(days=10))
        w.db.session.add(early)
        second, middle = seed_order(ids, 'S2', 3, 1, 'CNY', 15)
        third, other = seed_order(ids, 'S3', 4, 1, 'CNY', 1)
        order = w.db.session.get(w.SalesOrder, third)
        order.warehouse_id, order.warehouse = b.id, b.name
        for line in (early, w.db.session.get(w.SalesOrderItem, late)):
            number = f'HT-{line.id}'
            line.contract = w.Contract(contract_no=number, project_name=number)
            line.contract_no = line.project_name = number
        ids.update(first=first, second=second, third=third, early=early.id, late=late, middle=middle, other=other)
        w.db.session.commit()
    return clients, ids


def availability(client, *orders):
    response = client.get('/sales/availability/selection', query_string=[('order_id', oid) for oid in orders])
    assert response.status_code == 200, response.data
    return {int(key): value for key, value in response.json['items'].items()}


def test_sales_dispatch_snapshot(delivery):
    clients, ids = delivery
    a, b, c = (ids[key] for key in ('early', 'middle', 'late'))
    client = clients('warehouse')
    rows = availability(client, ids['first'], ids['second'], ids['third'])
    assert [rows[i]['pushable'] for i in (a, b, c, ids['other'])] == [4, 3, 0, 4]
    assert rows[a]['available'] == rows[c]['available'] == 4
    assert availability(clients('sales'), ids['first'])[c]['pushable'] == 0
    assert select_outbound(client, 'over', (a, 4), (c, 1)).status_code == 400
    assert select_outbound(client, 'other-order', (a, 2), (b, 4)).status_code == 400
    assert select_outbound(client, 'cross', (a, 2), (ids['other'], 1)).status_code == 400
    # 允许在同单额度内调整，另一单的三件保留。
    result = select_outbound(client, 'split', (a, 2), (c, 2))
    assert result.status_code == 200, result.json
    oid = result.json['id']
    assert select_outbound(client, 'split', (a, 2), (c, 2)).json['id'] == oid
    held = availability(client, ids['first'], ids['second'])
    assert [held[i]['pushable'] for i in (a, c)] == [0, 0]
    assert held[a]['open_draft'] == held[c]['open_draft'] == result.json['order_no']
    with w.app.app_context():
        assert {r.source_sales_order_item_id: (r.quantity, r.contract_no)
                for r in w.db.session.get(w.OutOrder, oid).items} == {i: (2, f'HT-{i}') for i in (a, c)}
        assert w.StockTransaction.query.count() == 2
    assert document_post(client, f'/out_order/{oid}/complete', json={}).status_code == 200
    posted = availability(client, ids['first'], ids['second'])
    assert [posted[i]['remaining'] for i in (a, c)] == [2, 4]
    assert [posted[i]['pushable'] for i in (a, b, c)] == [2, 1, 0]
    assert document_post(client, f'/out_order/{oid}/revert', json={}).status_code == 200
    assert availability(client, ids['first'])[a]['open_draft'] == result.json['order_no']
    assert document_post(client, f'/out_order/{oid}/delete', json={}).status_code == 200
    assert availability(client, ids['first'], ids['second'], ids['third']) == rows
    with w.app.app_context():
        assert w.db.session.get(w.Material, ids['material']).stock == 19
        assert [sum(t.quantity for t in w.StockTransaction.query.filter_by(warehouse_id=wid))
                for wid in ids['warehouses']] == [7, 12]


def test_sales_shortage_rows(delivery):
    _, ids = delivery
    with w.app.app_context():
        order = w.db.session.get(w.SalesOrder, ids['first'])
        rows = _sales_shortage_rows(order, {})
        assert [(r['item'].id, r['available'], r['cumulative_demand'], r['shortage_qty'])
                for r in rows] == [(ids['late'], 0, 13, 6)]


def test_sales_project_delivery_order(delivery):
    _, ids = delivery
    with w.app.app_context():
        groups = {c.id: dict(contract=c, sales=[], customers=set(), pending=False, issues=set(), dates=[], details=[])
                  for c in w.Contract.query.all()}
        sources = _sales(groups)
        assert '可发 4（' in sources[ids['early']]['details'][0][-1]
        assert '可发 0（' in sources[ids['late']]['details'][0][-1]


def test_sales_quantity_step(delivery):
    clients, ids = delivery
    with w.app.app_context():
        # 两条同量历史来源不合并。甲仓剩 3.9999，普通行不能建议会舍入至 4 的数量。
        for name, qty in [('early', 3.0001), ('late', 3.0001), ('middle', 4)]:
            w.db.session.get(w.SalesOrderItem, ids[name]).quantity = qty
        order = w.db.session.get(w.SalesOrder, ids['second'])
        order.warehouse_id = None  # 旧单仅有仓名。
        w.db.session.commit()
    client = clients('sales')
    rows = availability(client, ids['first'], ids['second'])
    assert [rows[ids[key]]['pushable'] for key in ('early', 'middle', 'late')] == [3.0001, 3.99, 0]
    from services.sales_report_analytics import sales_quantity_step
    assert sales_quantity_step(3, 1.01) == Decimal('0.01')
    assert sales_quantity_step(3, 1.0001) == Decimal('0.0001')
    assert sales_quantity_step(3.0001, 0) == Decimal('0.0001')
    assert [rows[ids[key]]['quantity_step'] for key in ('early', 'middle', 'late')] == [.0001, .01, .0001]
    assert rows[ids['middle']]['available'] == 3.9999
    draft = select_outbound(client, 'legacy-shared',
                            *((i, row['pushable']) for i, row in rows.items() if row['pushable']))
    assert draft.status_code == 200, draft.json
    with w.app.app_context():
        assert {r.source_sales_order_item_id: r.quantity for r in w.db.session.get(w.OutOrder, draft.json['id']).items} == {
            ids['early']: 3.0001, ids['middle']: 3.99}


def test_sales_selection_availability_whole_equipment(delivery):
    clients, ids = delivery
    with w.app.app_context():
        material = w.db.session.get(w.Material, ids['material'])
        material.unit.name = '台'
        material.stock = 18.75
        w.StockTransaction.query.filter_by(warehouse_id=ids['warehouses'][0]).one().quantity = 6.75
        w.db.session.commit()
    client = clients('warehouse')
    rows = availability(client, ids['first'], ids['second'])
    assert [rows[ids[key]]['pushable'] for key in ('early', 'middle', 'late')] == [4, 2, 0]
    assert rows[ids['middle']]['quantity_step'] == 1
    assert rows[ids['middle']]['available'] == 2.75
    assert select_outbound(client, 'whole', (ids['early'], 4), (ids['middle'], 2)).status_code == 200


def test_api_sales_order_selectable_pages(delivery):
    clients, ids = delivery
    client = clients('sales')
    pages = [client.get('/api/sales_order/selectable', query_string={
        'limit': 1, 'page': n, 'warehouse': '菜单甲仓'}).json for n in (1, 2)]
    assert [[r['sales_order_item_id'] for r in p['items']] for p in pages] == [
        [ids['early'], ids['late']], [ids['middle']]]
    assert [p['truncated'] for p in pages] == [True, False]
    assert [(p['total'], p['page'], p['page_size'], p['total_pages']) for p in pages] == [
        (2, 1, 1, 2), (2, 2, 1, 2)]


def test_last_stock_race(delivery, tmp_path, monkeypatch):
    clients, ids = delivery
    engine = create_engine('sqlite:///' + str(tmp_path / 'sales.db'), connect_args={'timeout': 15})
    with w.app.app_context():
        w.db.session.remove()
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        with w.db.engine.connect() as source, engine.connect() as target:
            source.connection.driver_connection.backup(target.connection.driver_connection)
        monkeypatch.setitem(w.db.engines, None, engine)
    try:
        barrier = Barrier(2)

        def submit(role):
            client = clients(role)
            rows = availability(client, ids['first'])
            assert (rows[ids['early']]['pushable'], rows[ids['late']]['pushable']) == (4, 0)
            barrier.wait(timeout=15)
            return select_outbound(client, 'last-' + role, (ids['early'], 4))

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(submit, ('warehouse', 'sales')))
        assert sorted(r.status_code for r in responses) == [200, 400]
        assert '待处理' in next(r.json['msg'] for r in responses if r.status_code == 400)
        with w.app.app_context():
            assert w.OutOrderItem.query.filter_by(source_sales_order_item_id=ids['early']).count() == 1
            assert w.StockTransaction.query.count() == 2
    finally:
        with w.app.app_context():
            w.db.session.remove()
        engine.dispose()
