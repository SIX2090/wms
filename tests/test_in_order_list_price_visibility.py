"""入库单列表的价格开关同时约束可选栏目、明细单元格和勾选导出。"""
from io import BytesIO

from bs4 import BeautifulSoup
from openpyxl import load_workbook
import pytest

import app as w
from tests.test_web_document_idempotency import receipt_case


@pytest.mark.parametrize(('path', 'alias', 'business_type'), [
    ('/in_order', '', '采购入库'),
    ('/in_order', 'purchase_in', '采购入库'),
    ('/in_order', 'product_in', '产品入库'),
    ('/in_order', 'other_in', '其他入库'),
    ('/other_in_order', '', '其他入库'),
    ('/in_order', 'sales_return', '销售退货入库'),
])
def test_receipt_list_price_toggle_matches_selected_export(receipt_case, path, alias, business_type):
    client, _ = receipt_case
    with w.app.app_context():
        material = w.Material.query.filter_by(code='RETRY').one()
        order = w.InOrder(order_no='IN-PRICE-135', business_type=business_type,
                          warehouse='重试仓', status='pending', total_amount=135)
        w.db.session.add(order)
        w.db.session.flush()
        item = w.InOrderItem(in_order_id=order.id, material_id=material.id, quantity=27, price=5, amount=135)
        w.db.session.add(item)
        w.db.session.commit()
        order_id, item_id = order.id, item.id

    for enabled in (True, False, True):
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            w.db.session.commit()
        response = client.get(path, query_string={'type': alias, 'embedded': 1})
        assert response.status_code == 200
        table = BeautifulSoup(response.data, 'html.parser').select_one('#inOrderTable')
        assert table.select_one('td[data-column-key="quantity"]').get_text(strip=True) == '27.00'
        assert table.select_one('td[data-column-key="order_no"]').get_text(strip=True) == 'IN-PRICE-135'
        if enabled:
            assert table.select_one('th[data-column-key="price"]').get_text(strip=True) == '单价'
            assert table.select_one('th[data-column-key="amount"]')['data-sortable'] == 'total_amount'
            assert table.select_one('td[data-column-key="price"]').get_text(strip=True) == '¥5.00'
            assert table.select_one('td[data-column-key="amount"]').get_text(strip=True) == '¥135.00'
        else:
            assert not table.select('[data-column-key="price"], [data-column-key="amount"]')
            assert '¥135.00' not in str(table) and '¥5.00' not in str(table)

        if path == '/in_order' and not alias:
            empty = client.get(path, query_string={'search': 'IN-NO-SUCH-DOCUMENT'})
            assert empty.status_code == 200
            empty_table = BeautifulSoup(empty.data, 'html.parser').select_one('#inOrderTable')
            placeholder = empty_table.select_one('tbody td[colspan]')
            assert '暂无入库明细' in placeholder.get_text(strip=True)
            assert int(placeholder['colspan']) == len(empty_table.select('thead th')) == len(table.select('thead th'))

        export = client.post('/in_order/batch_export', json={'ids': [order_id]})
        assert export.status_code == 200
        book = load_workbook(BytesIO(export.data), read_only=True)
        try:
            labels, values = list(book.active.values)
        finally:
            book.close()
        row = dict(zip(labels, values))
        assert (row['单据编号'], row['数量']) == ('IN-PRICE-135', 27)
        assert (row.get('单价'), row.get('金额')) == ((5, 135) if enabled else (None, None))
        assert ('单价' in labels) == ('金额' in labels) == enabled
        if not enabled:
            assert len(labels) == len(values) == 14
            assert 5 not in values and 135 not in values
            assert labels[-2:] == ('状态', '备注')

    with w.app.app_context():
        saved = w.db.session.get(w.InOrderItem, item_id)
        assert (saved.quantity, saved.price, saved.amount) == (27, 5, 135)
