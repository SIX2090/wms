"""A disabled warehouse remains a valid filter for its historical movements."""

from io import BytesIO

from openpyxl import load_workbook
import app as w
import pytest

from tests.test_menu_document_regressions import menu_documents, soup


@pytest.mark.parametrize('path, kind, business, form_path, export_path, query', [
    ('/in_order', 'in_order', '产品入库', '/in_order/add?type=product', '/in_order/export', {'type': 'product_in'}),
    ('/other_in_order', 'in_order', '其他入库', '/other_in_order/add', '/in_order/export', {'type': 'other_in'}),
    ('/out_order', 'out_order', '领料单', '/out_order/add', '/out_order/export', {'type': 'requisition'}),
    ('/other_out_order', 'out_order', '其他出库', '/other_out_order/add', '/out_order/export', {'type': 'other_out'}),
])
def test_get_warehouse_query_options(
    menu_documents, path, kind, business, form_path, export_path, query,
):
    clients, ids = menu_documents
    warehouse_id = ids['warehouses'][1]
    order_id = ids[kind][business][1]
    model = w.InOrder if kind == 'in_order' else w.OutOrder
    with w.app.app_context():
        warehouse = w.db.session.get(w.Warehouse, warehouse_id)
        warehouse.status = 'inactive'
        order = w.db.session.get(model, order_id)
        order.status = 'completed'
        order_number = order.order_no
        w.db.session.commit()

    client = clients('warehouse')
    filters = {**query, 'warehouse_id': warehouse_id, 'status': 'completed', 'search': order_number}
    listing = soup(client.get(path, query_string=filters))
    selected = listing.select_one('select[name="warehouse_id"] option[selected]')
    assert selected and selected['value'] == str(warehouse_id)
    assert '已停用' in selected.get_text(strip=True)
    row = listing.select_one('table tbody tr')
    assert order_number in row.get_text()
    assert row.select_one(f'a[href^="/{kind}/{order_id}"]')

    export = client.get(export_path, query_string=filters)
    assert export.status_code == 200
    workbook = load_workbook(BytesIO(export.data), read_only=True, data_only=True)
    try:
        assert [values[0] for values in list(workbook.active.values)[1:]] == [order_number]
    finally:
        workbook.close()

    new_form = soup(client.get(form_path))
    assert not new_form.select(f'select[name="warehouse_id"] option[value="{warehouse_id}"]')
    with w.app.app_context():
        assert w.db.session.get(model, order_id).status == 'completed'
        assert w.StockTransaction.query.count() == 0


def test_inventory_check_and_adjustment_share_history_options_but_only_create_in_active_warehouse(menu_documents):
    clients, ids = menu_documents
    client = clients('warehouse')
    warehouse_id = ids['warehouses'][1]
    with w.app.app_context():
        warehouse = w.db.session.get(w.Warehouse, warehouse_id)
        warehouse.status = 'inactive'
        w.db.session.add(w.InventoryCheck(check_no='HIST-CHECK', warehouse=warehouse.name, status='completed'))
        w.db.session.add(w.AdjustmentOrder(adjustment_no='HIST-ADJ', warehouse=warehouse.name,
                                           adjustment_type='surplus', status='completed'))
        w.db.session.commit()

    filters = {'warehouse_id': warehouse_id, 'status': 'completed'}
    check_list = soup(client.get('/check', query_string=filters))
    adjust_list = soup(client.get('/adjustment', query_string=filters))
    for page, number in ((check_list, 'HIST-CHECK'), (adjust_list, 'HIST-ADJ')):
        selected = page.select_one('form[method="get"] select[name="warehouse_id"] option[selected]')
        assert selected and selected['value'] == str(warehouse_id)
        assert '已停用' in selected.get_text(strip=True)
        assert number in page.select_one('table tbody').get_text()
    option = f'select[name="warehouse_id"] option[value="{warehouse_id}"]'
    assert not check_list.select('.modal ' + option)
    assert not soup(client.get('/adjustment/add')).select(option)


def test_finance_can_keep_inactive_warehouse_selected_in_read_only_opening_stock_and_ledger(menu_documents):
    clients, ids = menu_documents
    finance = clients('finance')
    warehouse_id = ids['warehouses'][1]
    with w.app.app_context():
        w.db.session.get(w.Warehouse, warehouse_id).status = 'inactive'
        w.db.session.add(w.OpeningStock(material_id=ids['material'], warehouse_id=warehouse_id, quantity=3))
        w.db.session.commit()

    opening = soup(finance.get('/opening_stock', query_string={'warehouse_id': warehouse_id}))
    selected = opening.select_one('select[name="warehouse_id"] option[selected]')
    assert selected and selected['value'] == str(warehouse_id)
    assert '已停用' in selected.get_text(strip=True)
    assert 'MENU-M' in opening.select_one('table tbody').get_text()

    ledger = soup(finance.get('/report/view/ledger'))
    option = ledger.select_one(f'select[name="warehouse_id"] option[value="{warehouse_id}"]')
    assert option and '已停用' in option.get_text(strip=True)
    response = finance.get('/report/api/ledger', query_string={'warehouse_id': warehouse_id})
    assert response.status_code == 200
    assert response.json['status'] == 'success'
