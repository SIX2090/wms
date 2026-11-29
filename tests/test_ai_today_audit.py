"""AI daily summary cards agree with their dated and authorized list destinations."""

from datetime import date
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

from flask_login import login_user
from openpyxl import load_workbook

import app as w
from tests.test_menu_document_regressions import menu_documents, soup


def _summary_for_role(user_id):
    with w.app.test_request_context('/'):
        login_user(w.db.session.get(w.User, user_id))
        _reply, cards = w._ai_today_summary()
        return {card['title']: card for card in cards}


def test_ai_today_audit_counts_and_links_match_actual_documents(menu_documents):
    clients, ids = menu_documents
    client = clients('admin')
    with w.app.app_context():
        w.set_system_setting('prefer_default_warehouse', '1')
        w.set_system_setting('inventory_alert_enabled', '1')
        w.db.session.add(w.Material(code='AQ-NEG', name='隔离负库存', stock=-2, status='inactive'))
        w.db.session.add(w.Material(code='AQ-OK', name='隔离充足库存', stock=10, status='active'))
        w.db.session.add(w.PurchaseOrder(order_no='AQ-WAIT', status='pending',
                                       supplier_id=w.Supplier.query.one().id, date=date.today()))
        w.db.session.commit()
        today = date.today().isoformat()
        expected_pending = sum(cfg['model'].query.filter(cfg['model'].status.in_(cfg['status'])).count()
                               for cfg in w.PENDING_DOCUMENT_MODULES)

    cards = _summary_for_role(ids['users']['admin'])
    for title, path, count, warehouse in (
        ('今日入库单', '/in_order', 4, True),
        ('今日领料单', '/out_order', 1, True),
        ('今日售后出库', '/after_sale_out', 0, False),
        ('今日调拨', '/transfer', 0, False),
        ('今日盘点', '/check', 0, True),
    ):
        card = cards[title]
        link = urlsplit(card['url'])
        query = parse_qs(link.query)
        assert card['meta'] == f'{count} 张'
        assert link.path == path
        assert query['date_start'] == query['date_end'] == [today]
        if warehouse:
            assert query['warehouse_id'] == [str(ids['warehouses'][0])]
        destination = client.get(card['url'])
        assert destination.status_code == 200
        if path in ('/in_order', '/out_order'):
            table_id = 'inOrderTable' if path == '/in_order' else 'outOrderTable'
            numbers = {a.get_text(strip=True) for a in
                       soup(destination).select(f'#{table_id} td[data-column-key="order_no"] a')}
            assert len(numbers) == count
            assert all(number.endswith('-0') for number in numbers)

    pending = cards['待处理单据']
    assert pending['meta'] == f'{expected_pending} 张'
    assert client.get(pending['url']).status_code == 200
    negative = cards['负库存']
    assert negative['meta'] == '1 项'
    page = soup(client.get(negative['url']))
    assert 'AQ-NEG' in page.text and 'AQ-OK' not in page.text
    export = client.get('/material/export', query_string=urlsplit(negative['url']).query)
    assert export.status_code == 200
    exported = list(load_workbook(BytesIO(export.data), data_only=True).active.values)
    assert [row[0] for row in exported[1:]] == ['AQ-NEG']
    assert cards['低库存']['url'] != negative['url']


def test_ai_today_audit_does_not_offer_unavailable_destinations(menu_documents):
    clients, ids = menu_documents
    cards = _summary_for_role(ids['users']['viewer'])
    for title in ('今日领料单', '负库存', '低库存'):
        assert title not in cards or not cards[title]['url']
    for card in cards.values():
        if card['url']:
            assert clients('viewer').get(card['url']).status_code == 200
