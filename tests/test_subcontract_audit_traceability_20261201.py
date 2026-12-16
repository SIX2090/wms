"""委外详情随单追溯与报表状态文字的隔离回归。"""

import json
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from openpyxl import load_workbook
import pytest

import app as w
from tests.test_bug_2026_08_16_001_subcontract_location_inventory import client  # noqa: F401


@pytest.mark.parametrize('kind,model,number_field,number,status,label', [
    ('issue', w.SubcontractIssue, 'issue_no', 'SF-TRACE', 'completed', '已发料'),
    ('receive', w.SubcontractReceive, 'receive_no', 'SR-TRACE', 'pending', '待入库'),
])
def test_subcontract_detail_links_exact_child_document(client, kind, model, number_field, number, status, label):
    with w.app.app_context():
        order = w.SubcontractOrder.query.filter_by(order_no='SC001').one()
        child = model(**{number_field: number}, subcontract_order_id=order.id,
                      supplier_id=order.supplier_id, warehouse='主仓', status=status)
        w.db.session.add(child)
        w.db.session.flush()
        order_id, child_id = order.id, child.id
        w.db.session.commit()

    parent = client.get(f'/subcontract/{order_id}?embedded=1')
    soup = BeautifulSoup(parent.data, 'html.parser')
    link = soup.find('a', string=number)
    assert link is not None and label in link.parent.get_text()
    path = urlsplit(link['href'])
    assert path.path == f'/subcontract/{kind}'
    assert parse_qs(path.query) == {'search': [number], 'detail_id': [str(child_id)], 'embedded': ['1']}
    listing = client.get(link['href'])
    assert listing.status_code == 200
    listing_html = listing.get_data(as_text=True)
    cfg_id = f'subcontract-{kind}-config'
    cfg_node = BeautifulSoup(listing_html, 'html.parser').find('script', id=cfg_id, attrs={'type': 'application/json'})
    assert cfg_node is not None and json.loads(cfg_node.string or '{}').get('detailId') == child_id
    assert 'showDetail(' in listing_html
    detail = client.get(f'/subcontract/{kind}/{child_id}')
    assert detail.status_code == 200 and number in detail.get_data(as_text=True)


def test_subcontract_processing_status_matches_query_preview_and_export(client):
    with w.app.app_context():
        warehouse_id = w.Warehouse.query.filter_by(name='主仓').one().id
    scope = {'warehouse_id': warehouse_id, 'status': 'processing'}
    query = client.get('/report/api/subcontract', query_string=scope)
    assert query.status_code == 200
    assert [(row['order_no'], row['status']) for row in query.json['data']] == [('SC001', '加工中')]
    preview = client.get('/report/subcontract/print_preview', query_string=scope)
    assert preview.status_code == 200 and '加工中' in preview.get_data(as_text=True)
    for path, filters in [('/report/api/subcontract', dict(scope, export='excel')),
                          ('/report/subcontract/print_excel', scope)]:
        download = client.get(path, query_string=filters)
        assert download.status_code == 200
        rows = list(load_workbook(BytesIO(download.data)).active.values)
        assert any('SC001' in row and '加工中' in row for row in rows)
