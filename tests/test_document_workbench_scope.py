"""Check business results against fixture IDs, independent of generated menu URLs."""
from io import BytesIO

import pytest
from openpyxl import load_workbook

from tests.test_menu_document_regressions import menu_documents, soup


@pytest.mark.parametrize('kind', ['product', 'product_in'])
def test_product_lookup_and_export(menu_documents, kind):
    client_for, ids = menu_documents
    client = client_for('warehouse')
    warehouse = ids['warehouses'][0]
    query = f'?type={kind}&warehouse_id={warehouse}&status=pending'
    expected = ids['in_order']['产品入库'][0]
    from routes.in_order import _build_batch_in_order_select_all_query
    import app as w
    with w.app.app_context():
        selected, error = _build_batch_in_order_select_all_query(
            dict(type=kind, warehouse_id=warehouse, status='pending'))
        assert not error and [order.id for order in selected.all()] == [expected]
    page = soup(client.get('/in_order' + query))
    assert '产品入库' in page.h2.get_text()
    assert page.select_one('input[name=type]')['value'] == 'product_in'
    assert [int(cb['value']) for cb in page.select('#inOrderTable tbody .check-item')] == [expected]
    assert [e.get_text(strip=True) for e in page.select('tbody td[data-column-key=business_type]')] == ['产品入库']
    doc = soup(client.get('/in_order/add?type=' + kind))
    assert doc.select_one('[name=business_type]')['value'] == '产品入库'
    response = client.get('/in_order/export' + query)
    assert response.status_code == 200
    workbook = load_workbook(BytesIO(response.data), read_only=True)
    try:
        rows = list(workbook.active.values)
        assert [(r[0], r[2]) for r in rows[1:]] == [('MENU-in_order-1-0', '产品入库')]
    finally:
        workbook.close()
    full = soup(client.get(f'/in_order?warehouse_id={warehouse}'))
    assert {int(cb['value']) for cb in full.select('#inOrderTable tbody .check-item')} == {
        orders[0] for orders in ids['in_order'].values()
    }
