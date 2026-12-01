"""Inventory list templates and uploads must agree on the document type."""
from io import BytesIO

from bs4 import BeautifulSoup
from openpyxl import load_workbook
import pytest

from tests.test_browser_audit_workflows_20261027 import _warehouses, _xlsx


@pytest.mark.parametrize(('path', 'family', 'kind'), [
    ('/in_order?type=product_in', 'in', '产品入库'),
    ('/other_in_order', 'in', '其他入库'),
    ('/in_order?type=purchase_in', 'in', '采购入库'),
    ('/other_out_order?embedded=1', 'out', '其他出库'),
    ('/out_order', 'out', '领料单'),
])
def test_list_template_import_creates_matching_draft(bom_case, path, family, kind):
    from app import InOrder, OutOrder, Material, StockTransaction, db

    client, ids = bom_case
    _, warehouse = _warehouses()
    response = client.get(path)
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    template = page.select_one(f'.page-header a[href^="/export/template/{family}_order"]')
    form = page.select_one(f'#{family}OrderImportForm')
    assert template and form
    workbook = client.get(template['href'])
    assert workbook.status_code == 200
    headers, sample = list(load_workbook(BytesIO(workbook.data)).active.values)
    exported = dict(zip(headers, sample))
    assert exported['业务类型'] == kind

    values = {
        '单据编号': 'AUDIT-TYPED', '业务类型': kind, '物料编码': 'B-M', '数量': 2.5,
        '仓库': warehouse.code, '库位': 'AUDIT-BIN', '单价': 5,
        '供应商': 'AUDIT-SUPPLIER' if kind == '采购入库' else None,
        '领用单位': 'AUDIT-RECIPIENT' if kind == '其他出库' else None,
    }
    response = client.post(form['action'], data={
        'file': (_xlsx(headers, [[values.get(header) for header in headers]]), 'typed.xlsx'),
    })
    assert response.status_code == 200, response.get_json()
    model = InOrder if family == 'in' else OutOrder
    order = model.query.filter_by(order_no='AUDIT-TYPED').one()
    assert (order.business_type, order.status, order.warehouse, order.location) == (
        kind, 'pending', warehouse.name, 'AUDIT-BIN',
    )
    assert [(item.material_id, item.quantity) for item in order.items] == [(ids['material'], 2.5)]
    if kind == '其他出库':
        assert order.customer == 'AUDIT-RECIPIENT'
    assert db.session.get(Material, ids['material']).stock == 10
    assert StockTransaction.query.count() == 0


@pytest.mark.parametrize(('family', 'scope', 'wrong_kind'), [
    ('in', '其他入库', '采购入库'),
    ('in', '产品入库', '其他入库'),
    ('out', '其他出库', '领料单'),
    ('out', '', '其他出库'),
])
def test_type_mismatch_rejects_whole_upload(bom_case, family, scope, wrong_kind):
    from app import InOrder, OutOrder, StockTransaction

    client, _ = bom_case
    _, warehouse = _warehouses()
    first_kind = scope or '领料单'
    headers = ['单据编号', '业务类型', '物料编码', '数量', '仓库']
    rows = [['AUDIT-MATCH', first_kind, 'B-M', 1, warehouse.code],
            ['AUDIT-MATCH', wrong_kind, 'B-M', 1, warehouse.code]]
    response = client.post(f'/import/{family}_order', query_string={'business_type': scope},
                           data={'file': (_xlsx(headers, rows), 'mismatch.xlsx')})
    assert response.status_code == 400, response.get_json()
    message = response.get_json()['msg']
    assert all(value in message for value in ('第 3 行', first_kind, wrong_kind))
    assert InOrder.query.count() == OutOrder.query.count() == StockTransaction.query.count() == 0


@pytest.mark.parametrize(('path', 'family', 'kind'), [
    ('/out_order?type=sale&embedded=1', 'out', '销售出库'),
    ('/out_order?type=purchase_return&embedded=1', 'out', '采购退货出库'),
    ('/in_order?type=sales_return&embedded=1', 'in', '销售退货入库'),
])
def test_lists_without_document_import_show_no_wrong_type_action(bom_case, path, family, kind):
    from app import InOrder, OutOrder

    client, _ = bom_case
    response = client.get(path)
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    assert kind in page.select_one('.page-header h2').get_text()
    assert 'wms-no-global-actionbar' in page.body.get('class', [])
    assert page.select_one(f'#{family}OrderImportForm') is None
    assert page.select_one(f'.page-header a[href^="/export/template/{family}_order"]') is None
    assert client.get(f'/export/template/{family}_order', query_string={
        'business_type': kind,
    }).status_code == 400
    assert client.post(f'/import/{family}_order', query_string={
        'business_type': kind,
    }).status_code == 400
    assert InOrder.query.count() == OutOrder.query.count() == 0


def test_general_inbound_accepts_multiple_types_and_scoped_inbound_supplies_missing_type(bom_case):
    from app import InOrder

    client, _ = bom_case
    _, warehouse = _warehouses()
    headers = ['单据编号', '物料编码', '数量', '仓库']
    response = client.post('/import/in_order', query_string={'business_type': '其他入库'}, data={
        'file': (_xlsx(headers, [['SCOPED', 'B-M', 1, warehouse.code]]), 'scoped.xlsx'),
    })
    assert response.status_code == 200, response.get_json()
    response = client.post('/import/in_order', data={'file': (_xlsx(
        [*headers, '业务类型', '供应商'],
        [['GENERAL-PURCHASE', 'B-M', 1, warehouse.code, '采购入库', 'AUDIT-SUPPLIER'],
         ['GENERAL-PRODUCT', 'B-M', 1, warehouse.code, '产品入库', None]],
    ), 'general.xlsx')})
    assert response.status_code == 200, response.get_json()
    assert {order.order_no: order.business_type for order in InOrder.query.all()} == {
        'SCOPED': '其他入库', 'GENERAL-PURCHASE': '采购入库', 'GENERAL-PRODUCT': '产品入库',
    }
