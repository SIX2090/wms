"""Read actual preview, fallback paper layout and attachment separately."""
from io import BytesIO
from openpyxl import load_workbook
import pytest
import app as w
from tests.test_web_document_idempotency import receipt_case
from tests.test_sales_outbound_source_guard_20261126 import sales_guard_case


@pytest.mark.parametrize('kind', ['采购入库', '领料单', '采购退货出库', '其他出库'])
def test_operator_print_stock(receipt_case, kind):
    c, _ = receipt_case
    inbound = kind == '采购入库'
    with w.app.app_context():
        model, line = (w.InOrder, w.InOrderItem) if inbound else (w.OutOrder, w.OutOrderItem)
        order = model(order_no='TEST-15', business_type=kind, warehouse='重试仓', status='pending')
        order.items.append(line(material_id=w.Material.query.one().id, quantity=3, price=113, amount=339))
        w.db.session.add(order)
        w.db.session.commit()
        path = ('/in_order/' if inbound else '/out_order/') + str(order.id)
    for prices in (True, False):
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '1' if prices else '0')
            w.db.session.commit()
        page = c.get(path+'/print?format=html')
        assert page.status_code == 200
        result = c.get(path+'/print_file')
        assert result.status_code == 200 and 'attachment' in result.headers['Content-Disposition']
        sheet = load_workbook(BytesIO(result.data)).active
        text = ' '.join(str(cell.value) for row in sheet for cell in row if cell.value is not None)
        assert 'RETRY' in text
        assert ('单价' in text) == ('金额' in text) == ('113' in text) == ('339' in text) == prices
        preview = c.get(path+'/print_preview')
        assert preview.status_code == 200
        if kind == '采购退货出库':
            for document in (page.text, text, preview.text):
                assert '供方签收' in document and '领料' not in document and '领货' not in document
        if kind == '领料单':
            assert '领料：' in text
        if not prices:
            assert '113.00' not in page.text and '339.00' not in preview.text
    with w.app.app_context():
        assert w.StockTransaction.query.count() == 0
        template = w.InOrderPrintTemplate if inbound else w.OutOrderPrintTemplate
        w.db.session.add(template(name='自定义样本', template_type='excel', is_default=True,
                                  excel_template_path='/static/uploads/print_templates/empty.xlsx'))
        w.db.session.commit()
    fallback = c.get(path+'/print')
    assert fallback.status_code == 200
    assert '113.00' not in fallback.text and '339.00' not in fallback.text
    if kind == '采购退货出库':
        assert '供方签收' in fallback.text


def test_operator_sales_print(sales_guard_case):
    c, ids = sales_guard_case
    with w.app.app_context():
        order = w.db.session.get(w.SalesOrder, ids['so'])
        item = w.db.session.get(w.SalesOrderItem, ids['soi'])
        item.quantity, item.price, item.tax_rate = 3, 113, 0.13
        order.total_amount = item.amount = item.tax_included_amount = 339
        item.untaxed_amount, item.tax_amount = 300, 39
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()
    path = f"/sales/{ids['so']}"
    page = c.get(path + '/print')
    assert page.status_code == 200 and '13%' in page.text and '339' in page.text
    result = c.get(path + '/print_file')
    assert result.status_code == 200, result.data[:180]
    sheet = load_workbook(BytesIO(result.data)).active
    assert any(str(cell.value).startswith('339') for row in sheet for cell in row)
    assert any(cell.value == '13%' or (cell.value == 0.13 and '%' in cell.number_format)
               for row in sheet for cell in row)
    preview = c.get(path + '/print_preview')
    assert preview.status_code == 200 and '13%' in preview.text
