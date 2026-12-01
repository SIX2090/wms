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
