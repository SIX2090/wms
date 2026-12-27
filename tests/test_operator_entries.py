"""Operator entry points must match the document's actual permissions and scope."""
from datetime import date
from io import BytesIO
from pathlib import Path
import re

import pytest
from openpyxl import load_workbook
import app as w
from tests.test_web_document_idempotency import receipt_case

ROOT = Path(__file__).resolve().parents[1] / 'app'


@pytest.mark.parametrize('page', ['in_order_add', 'out_order_add', 'after_sale_out_add',
                                  'sales_order_add', 'purchase_request_add', 'purchase_order_add',
                                  'document_table_form', 'adjustment_add'])
def test_js_only_stock_forms_never_navigate(page):
    template = (ROOT / 'templates' / (page + '.html')).read_text('utf8')
    form = re.search(r'<form\s[^>]*>', template).group()
    assert 'method="dialog"' in form
    assert not re.search(r"addEventListener\('submit', function\(\)\s*\{\s*clearDraft", template)


def test_requisition_actual_script_order_and_stale_query_guard(receipt_case):
    client, _ = receipt_case
    result = client.get('/mobile/requisition', follow_redirects=True)
    assert result.status_code == 200
    html = result.get_data(as_text=True)
    assert html.count('js/mobile-requisition.js?') == 1
    assert html.index('js/api.js?') < html.index('cdn/zxing-library') < html.index('js/mobile-requisition.js?')
    script = (ROOT / 'static/js/mobile-requisition.js').read_text('utf8')
    assert script.count('sequence !== taskSequence') >= 2


@pytest.mark.parametrize('role', ['purchase', 'production', 'warehouse', 'sales', 'admin', 'finance', 'viewer'])
def test_sales_order_write_controls(receipt_case, role):
    client, _ = receipt_case
    with w.app.app_context():
        w.User.query.one().role = role
        w.db.session.commit()
    allowed = role in ('admin', 'warehouse', 'sales')
    page = client.get('/sales')
    assert page.status_code == 200
    assert ('href="/sales/add"' in page.get_data(as_text=True)) == allowed
    assert ('id="salesListExport"' in page.text) == (allowed or role == 'finance')
    if role == 'viewer':
        assert 'href="/sales/dashboard"' in page.text
        blocked = client.get('/sales/export', headers={'Accept': 'application/json'})
        assert blocked.status_code == 403 and 'Content-Disposition' not in blocked.headers
    new = client.get('/sales/add', headers={'Accept': 'application/json'})
    assert new.status_code == (200 if allowed else 403)
    if not allowed:
        assert client.post('/sales/add', json={}).status_code == 403
        with w.app.app_context():
            assert w.SalesOrder.query.count() == 0


@pytest.mark.parametrize('kind', ['purchase_order', 'purchase_request'])
@pytest.mark.parametrize('count', [3, 101, 600])
def test_purchase_detail_export(receipt_case, kind, count):
    client, _ = receipt_case
    po = kind == 'purchase_order'
    with w.app.app_context():
        material = w.Material.query.one()
        material.code = '00019'
        material.name = '=中文'
        for serial, size in [('00123', count), ('OTHER', 1)]:
            order = w.PurchaseOrder(order_no=serial) if po else w.PurchaseRequest(request_no=serial)
            order.expected_date = date(2027, 1, 8)
            w.db.session.add(order)
            for n in range(size):
                line = (w.PurchaseOrderItem(price=123.75, amount=456.25, confirmed_receipt_date=date(2027, 1, 6),
                                            confirmed_receipt_quantity=1) if po
                        else w.PurchaseRequestItem(estimated_price=123.75, estimated_amount=456.25))
                line.material = material
                line.quantity = 2.1234
                line.contract_no = f'C-{n}'
                order.items.append(line)
        w.db.session.commit()
    path = f'/{kind}/1/export'
    for enabled in [True, False]:
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '1' if enabled else '0')
            w.db.session.commit()
        result = client.get(path + '?search=OTHER')
        assert result.status_code == 200
        assert 'attachment' in result.headers['Content-Disposition']
        sheet = load_workbook(BytesIO(result.data)).active
        head, *rows = list(sheet.values)
        assert len(rows) == count
        for i, row in enumerate(rows):
            fields = dict(zip(head, row))
            assert row[:2] == ('00123', i + 1)
            assert fields['物料编码'] == '00019' and fields['合同编号'] == f'C-{i}'
            assert fields['采购数量' if po else '申请数量'] == 2.1234
            assert fields['未入库' if po else '未转采购'] == 2.1234
            assert (123.75 in row) == (456.25 in row) == enabled
            assert any('金额' in key for key in head) == enabled
            if po:
                assert fields['确认到货日'] == '2027-01-06' and fields['确认到货量'] == 1
        assert all(c.data_type != 'f' for r in sheet for c in r)
    assert client.get(f'/{kind}/999/export').status_code == 404
    config = (ROOT / 'static/js/app.js').read_text('utf8')
    assert "detailExportUrl: '/" + kind + "/{id}/export'" in config
    with w.app.app_context():
        assert w.StockTransaction.query.count() == 0
        assert w.Material.query.one().stock == 0


def test_stock_print_explicit_all_warehouses(receipt_case):
    client, _ = receipt_case
    result = client.get('/stock_query?warehouse_id=0&embedded=1')
    assert result.status_code == 200 and 'data-warehouse="0"' in result.text
    assert client.get('/report/stock/print?warehouse_id=0').status_code == 400
    assert client.get('/report/stock/print').status_code == 400
    assert client.get('/report/stock/print_preview').status_code == 400
    assert client.get('/report/stock/print_preview?warehouse_id=0').status_code == 400


@pytest.mark.parametrize('role', ['admin', 'warehouse', 'production', 'purchase', 'sales', 'finance'])
def test_export_purchase_order_detail(receipt_case, role):
    client, _ = receipt_case
    with w.app.app_context():
        w.User.query.one().role = role
        w.db.session.add(w.PurchaseOrder(order_no='P-15'))
        w.db.session.commit()
    headers = {'Accept': 'application/json'}
    expected = 200 if role in ('admin', 'warehouse', 'purchase', 'finance') else 403
    for path in ('/purchase_order/1', '/purchase_order/1/export'):
        assert client.get(path, headers=headers).status_code == expected


def test_export_purchase_request_detail(receipt_case):
    client, _ = receipt_case
    with w.app.app_context():
        request = w.PurchaseRequest(request_no='R-15')
        request.items.append(w.PurchaseRequestItem(material_name='散件', material_code='00012', quantity=9))
        w.db.session.add(request)
        w.db.session.commit()
    for role in ('warehouse', 'production', 'sales', 'purchase', 'finance'):
        with w.app.app_context():
            w.User.query.one().role = role
            w.db.session.commit()
        result = client.get('/purchase_request/1/export')
        assert result.status_code == client.get('/purchase_request').status_code == 200
        sheet = load_workbook(BytesIO(result.data)).active
        assert sheet['C2'].value == '00012' and sheet['D2'].value == '散件'
