"""Reconcile full purchase receipt summaries with the actual posted lines on every page."""
from decimal import Decimal
from io import BytesIO

from openpyxl import load_workbook
import pytest

import app as w
from tests.test_arch_inventory_concurrency import pair
from tests.test_native_request_concurrent import file_case


@pytest.mark.parametrize('bins', [False, True])
@pytest.mark.parametrize('price,returned,net', [(1.01, 0.6, '0.40'), (2.25, 0.5, '1.12')],
                         ids=['partial', 'half-cent'])
def test_purchase_report_line_totals(pair, bins, price, returned, net):
    users, stores, _, mid, code = pair
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '1')
        w.set_system_setting('location_management_enabled', '1' if bins else '0')
        w.db.session.get(w.Material, mid).unit = w.Unit(code='LAB-U', name='合成个')
        vendor = w.Supplier(code='ROUND-S', name='合成供货商')
        w.db.session.add(vendor)
        w.db.session.commit()
        vendor_id = vendor.id
    client = w.app.test_client()
    with client.session_transaction() as session:
        session.update(_user_id=str(users[0]), _fresh=True)

    def post(path, key, warehouse_id, item, **values):
        response = client.post(path, headers={'X-Idempotency-Key': key}, json={
            'save_and_complete': True, 'warehouse_id': warehouse_id,
            'location': 'A1' if bins else '', 'items': [item], **values})
        assert response.status_code == 200 and response.json['status'] == 'success', response.json
        assert response.json['completed'], response.json
        return response.json['id']

    for i, warehouse in enumerate([stores[0], stores[0], stores[1]]):
        order = post('/in_order/add', f'buy-{i}', warehouse,
                     dict(code=code, quantity=1 + (i % 2), price=price),
                     supplier_id=vendor_id, business_type='采购入库')
        if warehouse == stores[0]:
            with w.app.app_context():
                source, = w.db.session.get(w.InOrder, order).items
                assert source.material_id == mid and source.quantity == 1 + i and source.price == price
                line_id = source.id
            post('/out_order/add', f'return-{i}', warehouse,
                 dict(code=code, quantity=returned + i, price=price, source_in_order_item_id=line_id),
                 business_type='采购退货出库', source_in_order_id=order, customer='合成供货商')

    endpoint = '/report/api/purchase_in_detail'
    query = dict(warehouse_id=stores[0], page_size=1)
    pages = [client.get(endpoint, query_string=dict(query, page=p)).json for p in (1, 2)]
    assert all(p['total_pages'] == p['total'] == 2 and len(p['data']) == 1 for p in pages)
    assert pages[0]['summary'] == pages[1]['summary']
    rows = [p['data'][0] for p in pages]
    assert len({row['order_no'] for row in rows}) == 2
    assert sorted(row['returned_quantity'] for row in rows) == [returned, returned + 1]
    assert all(row['net_quantity'] == 1 - returned for row in rows)
    assert [Decimal(str(row['net_amount'])) for row in rows] == [Decimal(net)] * 2

    export = client.get(endpoint, query_string=dict(query, export='excel'))
    assert export.status_code == 200
    header, *data = load_workbook(BytesIO(export.data), data_only=True).active.values
    amounts = [Decimal(str(row[header.index('净入库金额')])) for row in data]
    assert amounts == [Decimal(net)] * 2
    other = client.get(endpoint, query_string=dict(warehouse_id=stores[1])).json
    combined = client.get(endpoint, query_string=dict(warehouse_id=0, page_size=1)).json
    assert other['total'] == 1 and other['summary']['net_amount'] == price
    assert combined['total'] == combined['total_pages'] == 3
    assert Decimal(str(pages[0]['summary']['net_amount'])) == sum(amounts)
    assert Decimal(str(combined['summary']['net_amount'])) == sum(amounts) + Decimal(str(price))


@pytest.mark.parametrize('include_prices', [False, True])
def test_receipt_summary_legacy_price(pair, include_prices):
    """An unrelated historic price must not make a quantity or settled summary fail."""
    from datetime import date
    from sqlalchemy import text

    users, stores, _, mid, _ = pair
    with w.app.app_context():
        warehouse = w.db.session.get(w.Warehouse, stores[0])
        order = w.InOrder(order_no='LEGACY', date=date.today(), warehouse=warehouse.name,
                          status='completed', business_type='采购入库', operator_id=users[0])
        w.db.session.add(order)
        w.db.session.flush()
        w.db.session.add_all([
            w.InOrderItem(in_order_id=order.id, material_id=mid, quantity=1, price=2, amount=2.005),
            w.InOrderItem(in_order_id=order.id, material_id=mid, quantity=1, price=1, amount=1)])
        w.db.session.flush()
        # SQLite historical import with a non-numeric value in a price column.
        w.db.session.execute(text("UPDATE in_order_item SET price=:value WHERE amount=:amount"),
                             dict(value='异常单价', amount=2.005))
        w.db.session.commit()
    with w.app.test_request_context():
        _, rows, summary, total = w._sql_paged_purchase_in_detail_report(dict(
            all_warehouses=True, page=1, page_size=1, include_prices=include_prices))
        assert total == summary['count'] == 2 and summary['net_quantity'] == 2
        assert len(rows) == 1 and rows[0]['quantity'] == 1
        if include_prices:
            assert summary['net_amount'] == summary['amount'] == 3.0
        else:
            assert {'price', 'amount', 'net_amount'}.isdisjoint(summary.keys() | rows[0].keys())
            _, second, _, _ = w._sql_paged_purchase_in_detail_report(dict(
                all_warehouses=True, page=2, page_size=1, include_prices=False))
            assert second[0]['net_quantity'] == 1
            assert {'price', 'amount', 'net_amount'}.isdisjoint(second[0])
