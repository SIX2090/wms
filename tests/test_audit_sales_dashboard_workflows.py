from datetime import date, timedelta
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from openpyxl import load_workbook

import app as w
from tests.test_menu_document_regressions import menu_documents


def sales_page(client, path, **kwargs):
    response = client.get(path, **kwargs)
    assert response.status_code == 200, response.text[:500]
    return BeautifulSoup(response.text, 'html.parser')


def sales_order(ids, number, *, shipment='pending', status='confirmed', day=None, total=0, warehouse_index=0):
    warehouse = w.db.session.get(w.Warehouse, ids['warehouses'][warehouse_index])
    order = w.SalesOrder(
        order_no=number, customer_id=ids['customer'], warehouse_id=warehouse.id,
        warehouse=warehouse.name, date=day or date.today(), status=status,
        shipment_status=shipment, total_amount=total,
    )
    w.db.session.add(order)
    return order


def order_numbers(page):
    return {anchor.get_text(strip=True) for anchor in page.select('#salesOrderTable tbody td a[href^="/sales/"]')
            if urlsplit(anchor['href']).path.rsplit('/', 1)[-1].isdigit() and not anchor.get('title')}


def test_ready_sales_dashboard_link_matches_confirmed_pending_and_partial_orders(menu_documents):
    clients, ids = menu_documents
    client = clients()
    with w.app.app_context():
        w.db.session.get(w.SalesOrder, ids['sales']).shipment_status = 'shipped'
        for name, shipment, status in (
            ('READY-PENDING', 'pending', 'confirmed'),
            ('READY-PARTIAL', 'partial', 'confirmed'),
            ('READY-SHIPPED', 'shipped', 'confirmed'),
            ('READY-DRAFT', 'pending', 'draft'),
            ('READY-CANCELLED', 'pending', 'cancelled'),
        ):
            sales_order(ids, name, shipment=shipment, status=status)
        w.db.session.commit()

    dashboard = sales_page(client, '/sales/dashboard')
    tile = next(header for header in dashboard.select('.card-header')
                if header.select_one('span') and header.span.get_text(strip=True) == '待出库/部分发货')
    expected = {'READY-PENDING', 'READY-PARTIAL'}
    shown = {node.get_text(strip=True) for node in tile.parent.select('.list-group-item strong')}
    assert shown == expected
    assert order_numbers(sales_page(client, tile.a['href'])) == expected


def test_sales_shipment_scope_survives_controls_and_excel_export(menu_documents):
    clients, ids = menu_documents
    client = clients()
    with w.app.app_context():
        for index in range(22):
            sales_order(ids, f'PAGE-{index:02}', shipment='partial' if index % 2 else 'pending')
        sales_order(ids, 'PAGE-READY-OTHER-WAREHOUSE', shipment='pending', warehouse_index=1)
        sales_order(ids, 'PAGE-SHIPPED', shipment='shipped')
        sales_order(ids, 'PAGE-DRAFT', status='draft')
        w.db.session.commit()

    query = {'status': 'confirmed', 'shipment_status': 'open', 'search': 'PAGE-',
             'sort': 'order_no', 'order': 'asc', 'per_page': '20', 'embedded': '1'}
    page = sales_page(client, '/sales', query_string=query)
    assert order_numbers(page) == {f'PAGE-{index:02}' for index in range(20)}
    selected = page.select_one('select[name="shipment_status"] option[selected]')
    assert selected and selected['value'] == 'open'
    pager = next(link for link in page.select('a.page-link[href]') if link.get_text(strip=True) == '2')
    size_selector = page.select_one('#salesPageSize')
    for link in (pager['href'], size_selector['data-base-url']):
        args = parse_qs(urlsplit(link).query)
        assert args['shipment_status'] == ['open'] and args['status'] == ['confirmed']
        assert args['search'] == ['PAGE-'] and args['sort'] == ['order_no']
    next_page = sales_page(client, pager['href'])
    assert order_numbers(next_page) == {'PAGE-20', 'PAGE-21', 'PAGE-READY-OTHER-WAREHOUSE'}

    export_url = page.select_one('a[href^="/sales/export"]')['href']
    exported = client.get(export_url)
    assert exported.status_code == 200, exported.text[:500]
    with BytesIO(exported.data) as data:
        workbook = load_workbook(data, data_only=True, read_only=True)
        try:
            exported_numbers = {row[0] for row in list(workbook.active.values)[1:]}
        finally:
            workbook.close()
    assert exported_numbers == {f'PAGE-{index:02}' for index in range(22)}


def test_sales_exception_cards_remain_global_while_list_drills_down(menu_documents):
    clients, ids = menu_documents
    client = clients()
    with w.app.app_context():
        order = w.db.session.get(w.SalesOrder, ids['sales'])
        order.delivery_date = date.today() - timedelta(days=3)
        order.items[0].price = 0
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()

    def categories(page):
        return {anchor.span.get_text(strip=True): int(anchor.strong.get_text(strip=True))
                for anchor in page.select('a.card') if anchor.span and anchor.strong}

    whole = sales_page(client, '/sales/exceptions')
    original = categories(whole)
    assert original['逾期未发货'] == original['库存不足'] == original['价格异常'] == 1
    assert original['全部异常'] == sum(count for label, count in original.items() if label != '全部异常')
    for kind, label in (('overdue', '逾期未发货'), ('shortage', '库存不足'), ('price', '销售价异常')):
        target = whole.select_one(f'a.card[href*="kind={kind}"]')['href']
        filtered = sales_page(client, target)
        assert categories(filtered) == original
        assert [cell.get_text(strip=True) for cell in filtered.select('table tbody tr td:first-child')] == [label]


def test_sales_exception_sort_places_missing_delivery_date_after_dated_order(menu_documents):
    clients, ids = menu_documents
    client = clients()
    with w.app.app_context():
        dated = w.db.session.get(w.SalesOrder, ids['sales'])
        dated.delivery_date = date.today() - timedelta(days=3)
        dated.items[0].price = 0
        undated = sales_order(ids, 'NO-DUE-DATE')
        w.db.session.flush()
        w.db.session.add(w.SalesOrderItem(
            sales_order_id=undated.id, material_id=ids['material'], quantity=2, price=0,
        ))
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()

    whole = sales_page(client, '/sales/exceptions')
    price_link = whole.select_one('a.card[href*="kind=price"]')
    assert price_link.strong.get_text(strip=True) == '2'
    filtered = sales_page(client, price_link['href'])
    orders = [cell.get_text(strip=True) for cell in filtered.select('table tbody td:nth-child(3)')]
    assert orders == ['MENU-SALES', 'NO-DUE-DATE']
    assert filtered.select_one('a.card[href*="kind=price"] strong').get_text(strip=True) == '2'


def test_sales_month_amount_orders_and_customer_ranking_ignore_next_month(menu_documents):
    clients, ids = menu_documents
    client = clients()
    month_start = date.today().replace(day=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    with w.app.app_context():
        existing = w.db.session.get(w.SalesOrder, ids['sales'])
        existing.date = month_start - timedelta(days=1)
        existing.total_amount = 800
        sales_order(ids, 'MONTH-CURRENT-START', day=month_start, total=321.25)
        sales_order(ids, 'MONTH-CURRENT-END', day=next_month - timedelta(days=1), total=78.75)
        sales_order(ids, 'MONTH-NEXT-START', day=next_month, total=45678)
        sales_order(ids, 'MONTH-CANCELLED', day=month_start, total=10, status='cancelled')
        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()

    dashboard = sales_page(client, '/sales/dashboard')
    month_tiles = {
        card.select_one('.text-muted').get_text(strip=True): card.select_one('.fs-3').get_text(strip=True)
        for card in dashboard.select('.card-body') if card.select_one('.text-muted') and card.select_one('.fs-3')
    }
    assert month_tiles['本月订单数'] == '2'
    assert month_tiles['本月含税销售金额'].replace(' ', '') == '¥400.00'
    ranking = next(card for card in dashboard.select('.card')
                   if card.select_one('.card-header') and card.select_one('.card-header').get_text(strip=True) == '本月客户销售排行')
    assert [cell.get_text(strip=True) for cell in ranking.select('tbody td')][:3] == ['菜单客户', '2', '¥400.00']
    listing = sales_page(client, '/sales')
    amount_label = listing.find('div', string='本月销售金额')
    assert amount_label.parent.select_one('.fs-5').get_text(strip=True) == '¥400.00'
