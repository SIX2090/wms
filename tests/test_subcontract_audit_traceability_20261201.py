"""委外详情随单追溯与报表状态文字的隔离回归。"""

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
        from services.document_result_links import _result_marker
        order_id, child_id = order.id, child.id
        marker = _result_marker([model.__name__, child_id, number, child.created_at.isoformat()])
        w.db.session.commit()

    parent = client.get(f'/subcontract/{order_id}?embedded=1')
    soup = BeautifulSoup(parent.data, 'html.parser')
    link = soup.find('a', string=number)
    assert link is not None and label in link.parent.get_text()
    assert link.has_attr('data-document-origin')
    path = urlsplit(link['href'])
    assert path.path == f'/subcontract_{kind}/{child_id}'
    assert parse_qs(path.query, keep_blank_values=True) == {
        'full': ['1'], 'embedded': ['1'], 'from_result': [marker],
    }
    assert client.get(link['href'].replace(marker, marker + '0')).status_code == 409
    full = client.get(link['href'])
    assert full.status_code == 200
    body = BeautifulSoup(full.data, 'html.parser')
    assert body.select_one('#wmsDocumentBody [data-sheet-form]') is not None
    assert number in body.get_text()
    legacy = client.get(f'/subcontract/{kind}', query_string={'search': number,
        'detail_id': child_id, 'embedded': '1'}, follow_redirects=True)
    assert len(legacy.history) == 1 and legacy.history[0].status_code == 302
    # The legacy lookup is still a direct search by ID, without an earlier receipt.
    assert urlsplit(legacy.history[0].location) == path._replace(query='full=1&embedded=1')
    assert number in legacy.get_data(as_text=True)
    listing = client.get(f'/subcontract/{kind}', query_string={'search': number, 'embedded': '1'})
    assert listing.status_code == 200
    assert number in listing.get_data(as_text=True)
    assert BeautifulSoup(listing.data, 'html.parser').select_one(
        f'a[data-document-origin][href="/subcontract_{kind}/{child_id}?full=1"]'
    )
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
