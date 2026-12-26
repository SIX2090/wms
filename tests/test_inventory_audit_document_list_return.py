"""Verify the actual links rendered by the inventory document lists and details."""

from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

import app as w
from tests.test_menu_document_regressions import menu_documents, soup  # noqa: F401


@pytest.mark.parametrize('kind,business,list_path,type_filter', [
    ('in_order', '采购入库', '/in_order', 'purchase_in'),
    ('in_order', '产品入库', '/in_order', 'product_in'),
    ('in_order', '其他入库', '/other_in_order', None),
    ('in_order', '销售退货入库', '/in_order', 'sales_return'),
    ('out_order', '领料单', '/out_order', 'requisition'),
    ('out_order', '销售出库', '/out_order', 'sales'),
    ('out_order', '其他出库', '/other_out_order', None),
    ('out_order', '采购退货出库', '/out_order', 'purchase_return'),
])
def test_document_list_return(menu_documents, kind, business, list_path, type_filter):
    clients, ids = menu_documents
    client = clients('warehouse')
    order_id = ids[kind][business][1]
    with w.app.app_context():
        model = w.InOrder if kind == 'in_order' else w.OutOrder
        order = w.db.session.get(model, order_id)
        order.order_no = f'{kind} R&D+1'
        w.db.session.commit()
    query = {
        'warehouse_id': str(ids['warehouses'][1]), 'search': 'R&D+1',
        'status': 'pending', 'contract_no': 'LINE-C', 'project_name': '行工程',
        'date_start': date.today().isoformat(), 'sort': 'order_no', 'order': 'asc',
        'per_page': '10', 'page': '1', 'embedded': '1',
    }
    if type_filter:
        query['type'] = type_filter
    listing = soup(client.get(list_path, query_string=query))
    number_link = listing.select_one('td[data-column-key="order_no"] a')
    row = number_link.find_parent('tr')
    links = [number_link, row.select_one('a[title="查看详情"]')]
    if kind == 'in_order':
        links.append(row.select_one('a[title="编辑"]'))
        assert links[-1].has_attr('data-sheet-edit')
        assert not number_link.has_attr('data-sheet-edit')
    assert [urlsplit(link['href']).path for link in links] == [f'/{kind}/{order_id}'] * len(links)
    assert len({link['href'] for link in links}) == 1
    detail = soup(client.get(links[0]['href'] + '&embedded=1'))
    back_href = detail.select_one('a[data-wms-back]')['href']
    back = urlsplit(back_href)
    assert back.path == list_path
    assert parse_qs(back.query) == {key: [value] for key, value in query.items()}
    returned = soup(client.get(back_href))
    assert returned.select_one('select[name="warehouse_id"] option[selected]')['value'] == query['warehouse_id']
    assert returned.select_one('input[name="search"]')['value'] == 'R&D+1'


def test_direct_detail_ignores_return_targets_outside_its_document_lists(menu_documents):
    clients, ids = menu_documents
    client = clients('warehouse')
    order_id = ids['in_order']['产品入库'][1]
    detail_path = f'/in_order/{order_id}'
    expected = soup(client.get(detail_path)).select_one('a[data-wms-back]')['href']
    for outside in ('/out_order?warehouse_id=2', '/sales', 'https://example.test/in_order'):
        detail = soup(client.get(detail_path, query_string={'from_list': outside}))
        assert detail.select_one('a[data-wms-back]')['href'] == expected

@pytest.mark.parametrize(('path', 'model', 'number_field'), [
    ('/transfer', w.TransferOrder, 'transfer_no'), ('/check', w.InventoryCheck, 'check_no'),
    ('/adjustment', w.AdjustmentOrder, 'adjustment_no'), ('/requisition', w.ProductionRequisition, 'req_no'),
    ('/bom', w.BOM, 'bom_no'), ('/subcontract', w.SubcontractOrder, 'order_no'),
    ('/after_sale_out', w.AfterSaleOutOrder, 'order_no'),
])
def test_filtered_stock_document_opens_and_returns_to_original_list(menu_documents, path, model, number_field):
    clients, ids = menu_documents
    client = clients('admin')
    term = 'RET-R&D+1'
    with w.app.app_context():
        warehouse = w.db.session.get(w.Warehouse, ids['warehouses'][0]).name
        extra = {
            w.TransferOrder: dict(from_warehouse=warehouse, to_warehouse='菜单乙仓', from_location='', to_location=''),
            w.InventoryCheck: dict(warehouse=warehouse), w.AdjustmentOrder: dict(warehouse=warehouse, adjustment_type='盘盈'),
            w.ProductionRequisition: dict(warehouse=warehouse), w.BOM: dict(product_code='RET-P', product_name='测试品'),
            w.SubcontractOrder: dict(warehouse=warehouse), w.AfterSaleOutOrder: dict(warehouse=warehouse),
        }[model]
        record = model(**{number_field: term}, **extra)
        w.db.session.add(record)
        w.db.session.commit()
        detail_path = f'{path}/{record.id}'
    query = dict(search=term, page='1', per_page='50', embedded='1')
    if path in ('/check', '/adjustment'):
        query['warehouse_id'] = str(ids['warehouses'][0])
    listing = soup(client.get(path, query_string=query))
    links = [a['href'] for a in listing.select('tbody a[href]') if urlsplit(a['href']).path == detail_path]
    assert links
    for href in set(links):
        detail = soup(client.get(href))
        back = detail.select_one('a[data-wms-back]')['href']
        assert urlsplit(back).path == path
        assert parse_qs(urlsplit(back).query) == {k: [v] for k, v in query.items() if k != 'embedded'}
        reopened = soup(client.get(back))
        assert any(term in row.get_text() for row in reopened.select('tbody tr'))
        if path == '/after_sale_out':
            edit = detail.select_one(f'a[href^="{detail_path}/edit"]')['href']
            assert soup(client.get(edit)).select_one('a[data-wms-back]')['href'] == back

def test_filtered_detail_url(menu_documents):
    with w.app.test_request_context('/transfer?search=R%26D%2B1&embedded=1&unrelated=ignored'):
        filtered_detail_url = w.inject_query_helpers()['filtered_detail_url']
        source = parse_qs(urlsplit(filtered_detail_url('transfer_detail', id=42)).query)['from_list'][0]
        assert urlsplit(source).path == '/transfer'
        assert parse_qs(urlsplit(source).query) == {'search': ['R&D+1']}


def test_filtered_list_return(menu_documents):
    with w.app.test_request_context('/transfer/42', query_string={'from_list': '/check?search=wrong'}):
        filtered_list_return = w.inject_query_helpers()['filtered_list_return']
        assert filtered_list_return('/transfer') == '/transfer'
