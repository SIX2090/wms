"""Inbound drafts use the same state wording in the list, details and work queue."""
from urllib.parse import urlsplit

import app as w

from tests.test_menu_document_regressions import menu_documents, soup


def test_inbound_draft_has_consistent_status_across_pages(menu_documents):
    clients, ids = menu_documents
    draft_id, completed_id = ids['in_order']['采购入库']
    with w.app.app_context():
        completed = w.db.session.get(w.InOrder, completed_id)
        completed.status = 'completed'
        w.db.session.commit()

    client = clients()
    listing = soup(client.get('/in_order', query_string={'type': 'purchase_in', 'status': 'pending'}))
    assert listing.select_one('select[name="status"] option[value="pending"]').get_text(strip=True) == '草稿'
    order_links = {urlsplit(link['href']).path: link
                   for link in listing.select('#inOrderTable td[data-column-key="order_no"] a[href]')}
    row = order_links[f'/in_order/{draft_id}'].find_parent('tr')
    assert row.select_one('.badge.bg-warning').get_text(strip=True) == '草稿'
    assert f'/in_order/{completed_id}' not in order_links

    detail = soup(client.get(f'/in_order/{draft_id}'))
    assert detail.select_one('.status-badge').get_text(strip=True) == '草稿'
    completed_detail = soup(client.get(f'/in_order/{completed_id}'))
    assert completed_detail.select_one('.status-badge').get_text(strip=True) == '已完成'

    queue = soup(client.get('/pending_documents', query_string={'module': 'in_order', 'search': '草稿'}))
    queued = queue.select_one(f'a[href="/in_order/{draft_id}"]').find_parent('tr')
    assert queued.select_one('.badge').get_text(strip=True) == '草稿'
    assert queue.select_one(f'a[href="/in_order/{completed_id}"]') is None

    matches = client.get('/api/document_navigation/in_order', query_string={'q': '草稿'}).get_json()
    assert draft_id in {row['id'] for row in matches['list']}
    assert completed_id not in {row['id'] for row in matches['list']}
