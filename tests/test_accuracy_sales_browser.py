"""Capture synthetic HTTP results in pytest, then replay only this selection in offline Edge."""
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

if __name__ != '__main__':
    import app as w
    from bs4 import BeautifulSoup
    from tests.accuracy_browser_replay import save_replay
    from tests.test_accuracy_sales import delivery, menu_documents  # noqa: F401


def test_sales_selection_http(delivery, tmp_path):
    clients, ids = delivery
    client = clients('sales')
    # 甲仓的两张目标订单跨越默认 150 单边界，其余订单不占用目标物料。
    with w.app.app_context():
        wh = w.db.session.get(w.Warehouse, ids['warehouses'][0])
        extra = w.Material(code='UI-NO-STOCK', name='无库存占位物料', stock=0)
        for i in range(149):
            order = w.SalesOrder(order_no=f'UI-{i:03}', warehouse_id=wh.id, warehouse=wh.name,
                                 customer_id=ids['customer'], currency='CNY', status='confirmed',
                                 shipment_status='pending', delivery_date=date.today() + timedelta(days=12))
            w.db.session.add(w.SalesOrderItem(sales_order=order, material=extra, quantity=1, price=2))
        w.db.session.commit()
    home = BeautifulSoup(client.get('/').get_data(as_text=True), 'html.parser')
    link = home.select_one('.module-menu a.flyout-link[href="/sales/outbound_selection"]')
    assert link is not None
    html = BeautifulSoup(client.get(link['href']).get_data(as_text=True), 'html.parser')
    section = html.select_one('section[aria-labelledby="salesOrderSelectionTitle"]')
    assert section.select_one('#warehouseFilter')
    controller = next(s for s in html.find_all('script') if 'let selectable =' in s.get_text())
    api = (Path(__file__).resolve().parents[1] / 'app/static/js/api.js').read_text(encoding='utf-8')
    style = next(s for s in html.find_all('style') if '#selectionTable' in s.get_text())
    page = f'{style}{section}<script>{api}</script>{controller}'
    lists, snapshots = {}, {}
    for warehouse, n in [('', 1), ('菜单乙仓', 1), ('菜单甲仓', 1), ('菜单甲仓', 2)]:
        response = client.get('/api/sales_order/selectable', query_string={'warehouse': warehouse, 'page': n})
        assert response.status_code == 200
        result = response.json
        assert result['status'] == 'success'
        lists[f'{warehouse}-{n}'] = result
        orders = list(dict.fromkeys(i['sales_order_id'] for i in result['items']))
        for start in range(0, len(orders), 100):
            batch = orders[start:start + 100]
            response = client.get('/sales/availability/selection', query_string=[('order_id', i) for i in batch])
            assert response.status_code == 200
            snapshots[','.join(map(str, batch))] = response.json
    assert [row['sales_order_id'] for row in lists['菜单甲仓-2']['items']] == [ids['second']]
    payload = {'items': [{'sales_order_item_id': ids[name], 'quantity': quantity}
                         for name, quantity in [('early', 2), ('late', 2), ('middle', 3)]]}
    draft = client.post('/sales/create_outbound_from_selection', json=payload,
                        headers={'X-Idempotency-Key': 'sales-ui-split'})
    assert draft.status_code == 200, draft.json
    with w.app.app_context():
        assert {r.source_sales_order_item_id: r.quantity for r in w.db.session.get(w.OutOrder, draft.json['id']).items} == {
            row['sales_order_item_id']: row['quantity'] for row in payload['items']}
        assert w.StockTransaction.query.count() == 2
    save_replay(tmp_path, 'sales', dict(menu=str(link), page=page, lists=lists, snapshots=snapshots,
                                       payload=payload, result=draft.json,
                                       ids={key: ids[key] for key in ('early', 'middle', 'late', 'other')}))


def exercise(page, data):
    from playwright.sync_api import expect

    ids = data['ids']
    origin = 'https://wms.invalid'
    sent = []

    def respond(route):
        request = route.request
        parsed = urlsplit(request.url)
        args = parse_qs(parsed.query)
        if parsed.path == '/':
            return route.fulfill(content_type='text/html; charset=utf-8', body=data['menu'])
        if parsed.path == '/sales/outbound_selection':
            return route.fulfill(content_type='text/html; charset=utf-8', body=data['page'])
        if parsed.path == '/api/sales_order/selectable':
            key = args.get('warehouse', [''])[0] + '-' + args.get('page', ['1'])[0]
            return route.fulfill(json=data['lists'][key])
        if parsed.path == '/sales/availability/selection':
            return route.fulfill(json=data['snapshots'][','.join(args['order_id'])])
        if parsed.path == '/sales/create_outbound_from_selection' and request.method == 'POST':
            sent.append(request.post_data_json)
            assert request.headers.get('x-idempotency-key')
            return route.fulfill(json=data['result'])
        if parsed.path == urlsplit(data['result']['redirect_url']).path:
            return route.fulfill(content_type='text/html', body='<title>Draft</title>')
        return route.abort()

    def field(key, css='qty-input'):
        return page.locator(f'.{css}[data-id="{ids[key]}"]')

    page.route(origin + '/**', respond)
    page.goto(origin + '/')
    page.locator('a[href="/sales/outbound_selection"]').click()
    expect(field('early')).to_have_value('4.00')
    expect(field('late')).to_be_disabled()
    page.select_option('#warehouseFilter', '菜单乙仓')
    expect(field('other')).to_have_value('4.00')
    page.check('#selectAll')
    expect(page.locator('#footerQty')).to_have_text('4.00')
    page.select_option('#warehouseFilter', '菜单甲仓')
    expect(field('other')).to_have_count(0)
    expect(field('early')).to_have_value('4.00')
    expect(page.locator('#footerQty')).to_have_text('0.00')
    field('early', 'select-row').check()
    page.click('#loadMoreSales')
    expect(field('early', 'select-row')).to_be_checked()
    expect(field('middle')).to_have_value('3.00')
    page.check('#selectAll')
    expect(page.locator('#footerQty')).to_have_text('7.00')
    field('early').fill('0')
    expect(field('early', 'select-row')).not_to_be_checked()
    expect(field('late')).to_have_value('4.00')
    expect(page.locator('#footerQty')).to_have_text('7.00')
    field('early').fill('2')
    expect(field('late')).to_have_value('2.00')
    field('late', 'select-row').check()
    expect(field('middle')).to_have_value('3.00')
    expect(page.locator('#footerQty')).to_have_text('7.00')
    page.click('#createSelectedOutboundBtn')
    page.wait_for_url('**' + data['result']['redirect_url'])
    assert sent == [data['payload']], sent
    return {'warehouse': '菜单甲仓', 'default': [4, 3, 0], 'submitted': sent[0], 'draft': data['result']['id']}


if __name__ == '__main__':
    from accuracy_browser_replay import replay
    replay('sales', exercise)
