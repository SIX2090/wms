"""A sorted document list and the file downloaded from that list must agree."""
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import app as w
import pytest
from openpyxl import load_workbook

from tests.test_menu_document_regressions import menu_documents, soup


@pytest.mark.parametrize(('page', 'export_path', 'number_field', 'model'), [
    ('/transfer', '/transfer/export', 'transfer_no', w.TransferOrder),
    ('/adjustment', '/adjustment/export', 'adjustment_no', w.AdjustmentOrder),
    ('/check', '/check/export', 'check_no', w.InventoryCheck),
    ('/after_sale_out', '/after_sale_out/export', 'order_no', w.AfterSaleOutOrder),
    ('/purchase_request', '/purchase_request/export', 'request_no', w.PurchaseRequest),
    ('/purchase_order', '/purchase_order/export', 'order_no', w.PurchaseOrder),
    ('/sales', '/sales/export', 'order_no', w.SalesOrder),
    ('/sales/outbound', '/sales/outbound/export', 'order_no', w.OutOrder),
])
def test_downloaded_document_numbers_follow_the_sorted_page(menu_documents, page, export_path, number_field, model):
    clients, ids = menu_documents
    client = clients()
    warehouse_id = ids['warehouses'][0]
    numbers = ['SORT-100', 'SORT-200']
    with w.app.app_context():
        warehouse = w.db.session.get(w.Warehouse, warehouse_id).name
        fields = {
            w.TransferOrder: dict(from_warehouse=warehouse, to_warehouse='菜单乙仓', from_location='', to_location=''),
            w.AdjustmentOrder: dict(warehouse=warehouse, adjustment_type='盘盈'),
            w.InventoryCheck: dict(warehouse=warehouse),
            w.AfterSaleOutOrder: dict(warehouse=warehouse),
            w.PurchaseRequest: dict(applicant='合成申请人'),
            w.PurchaseOrder: dict(supplier_id=w.Supplier.query.one().id),
            w.SalesOrder: dict(customer_id=ids['customer'], warehouse_id=warehouse_id, warehouse=warehouse),
            w.OutOrder: dict(business_type='销售出库', warehouse=warehouse),
        }[model]
        for number in numbers:
            w.db.session.add(model(**{number_field: number}, **fields))
        w.db.session.commit()

    for direction in ('asc', 'desc'):
        listing = soup(client.get(page, query_string=dict(warehouse_id=warehouse_id, sort=number_field,
                                                          order=direction, search='SORT-', embedded=1)))
        expected = numbers if direction == 'asc' else numbers[::-1]
        cells = [td.get_text(strip=True) for td in listing.select('tbody td')]
        assert [value for value in cells if value in numbers] == expected
        link = listing.select_one(f'a[href^="{export_path}?"]')['href']
        params = parse_qs(urlsplit(link).query)
        assert params['sort'] == [number_field] and params['order'] == [direction]
        response = client.get(link)
        assert response.status_code == 200
        with BytesIO(response.data) as stream:
            book = load_workbook(stream, read_only=True)
            exported = [row[0] for row in list(book.active.values)[1:]]
            book.close()
        assert exported == expected

@pytest.mark.parametrize('field', ['from_warehouse', 'to_warehouse'])
def test_transfer_warehouse_sort_orders_the_actual_download(menu_documents, field):
    clients, _ = menu_documents
    client = clients()
    with w.app.app_context():
        for suffix, source, destination in (('1', 'B', 'C'), ('2', 'C', 'A'), ('3', 'A', 'B')):
            w.db.session.add(w.TransferOrder(transfer_no='WH-SORT-'+suffix, from_warehouse=source,
                                             to_warehouse=destination, from_location='', to_location=''))
        w.db.session.commit()
    page = soup(client.get('/transfer', query_string={'sort': field, 'order': 'asc', 'embedded': 1}))
    numbers = [a.get_text(strip=True) for a in page.select('#transferTable tr[data-id] td:nth-child(2) a')]
    expected = ['WH-SORT-3', 'WH-SORT-1', 'WH-SORT-2'] if field == 'from_warehouse' else ['WH-SORT-2', 'WH-SORT-3', 'WH-SORT-1']
    assert numbers == expected
    link = page.select_one('a[href^="/transfer/export?"]')['href']
    book = load_workbook(BytesIO(client.get(link).data), read_only=True)
    try:
        assert [row[0] for row in list(book.active.values)[1:]] == expected
    finally:
        book.close()
