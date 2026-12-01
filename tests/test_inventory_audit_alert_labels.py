"""Equality is still a warning and is described accurately on the page and in Excel."""

from io import BytesIO

from openpyxl import load_workbook

import app as w
from tests.test_menu_document_regressions import menu_documents, soup  # noqa: F401


def test_inventory_alert_status_label(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        w.set_system_setting('inventory_alert_enabled', '1')
        w.set_system_setting('location_management_enabled', '0')
        warehouse = w.db.session.get(w.Warehouse, ids['warehouses'][1])
        for code, quantity in [('EDGE-4', 4), ('EDGE-5', 5), ('EDGE-6', 6), ('EDGE-7', 7), ('EDGE-8', 8)]:
            material = w.Material(code=code, name=code, stock=quantity, min_stock=5, reorder_point=7)
            w.db.session.add(material)
            w.db.session.flush()
            w.db.session.add(w.StockTransaction(material_id=material.id, quantity=quantity,
                                                 transaction_type='in', location=warehouse.name,
                                                 warehouse_id=warehouse.id))
        w.db.session.commit()

    client = clients('warehouse')
    scope = {'warehouse_id': ids['warehouses'][1], 'search': 'EDGE-'}
    expected = {'EDGE-4': '低于最低库存', 'EDGE-5': '等于最低库存',
                'EDGE-6': '低于安全库存', 'EDGE-7': '等于安全库存', 'EDGE-8': '正常'}
    for status, codes in [('low', ('EDGE-4', 'EDGE-5')), ('danger', ('EDGE-6', 'EDGE-7')), ('normal', ('EDGE-8',))]:
        page = soup(client.get('/alert', query_string={**scope, 'status': status}))
        rows = {cells[2].get_text(strip=True): cells[-1].get_text(strip=True)
                for row in page.select('tbody tr') if len(cells := row.find_all('td')) >= 10}
        assert rows == {code: expected[code] for code in codes}
        assert '含等于' in page.select_one(f'option[value="{status}"]').text or status == 'normal'

    for code, label in expected.items():
        if label == '正常':
            continue
        page = soup(client.get('/alert', query_string={**scope, 'search': label}))
        codes = [cells[2].get_text(strip=True) for row in page.select('tbody tr')
                 if len(cells := row.find_all('td')) >= 10]
        assert codes == [code], (label, codes)

    response = client.get('/report/stock/print', query_string={'warehouse_id': ids['warehouses'][1]})
    assert response.status_code == 200
    sheet = load_workbook(BytesIO(response.data), read_only=True).active
    rows = {row[0]: row[-1] for row in sheet.values if row[0] in expected}
    assert rows == expected
