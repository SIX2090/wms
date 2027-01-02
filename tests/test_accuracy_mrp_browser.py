"""对合成工单的真实下达/下推响应和界面做离线 Edge 重放。"""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

if __name__ != '__main__':
    from bs4 import BeautifulSoup
    from tests.accuracy_browser_replay import save_replay
    from tests.test_accuracy_mrp import assembly, _post, _stock  # noqa: F401
    from tests.test_web_document_idempotency import receipt_case  # noqa: F401


def test_work_order_plan_pages(assembly, tmp_path):
    client, ids = assembly
    _stock(assembly, 'S', 4)
    wh = ids['warehouse']
    wo = _post(client, '/work_order/add', dict(material_id=ids['P'], bom_id=ids['bom_P'],
               planned_quantity=10, issue_warehouse_id=wh, receipt_warehouse_id=wh), 'ui-add')
    path = f"/work_order/{wo['id']}"

    def render():
        response = client.get(path)
        assert response.status_code == 200
        doc = BeautifulSoup(response.get_data(as_text=True), 'html.parser')
        controller = next(s for s in doc.select('script') if 'function woPostAction' in s.get_text())
        fragments = [doc.select_one(selector) for selector in (
            '.wms-action-bar.wms-entry-toolbar', 'table[data-wms-doc-primary-grid]',
            '#woChildModal', '#cbConfirmOverlay', '#cbToastStack', '#work-order-detail-config')]
        assert all(fragments)
        return ''.join(map(str, fragments + [controller]))

    draft = render()
    assert 'woPreferStock' in draft
    release = _post(client, path + '/release', {'prefer_stock': True}, 'ui-release')
    released = render()
    payload = dict(issue_warehouse_id=wh, receipt_warehouse_id=wh, remark=f"来源于母工单 {wo['work_order_no']}",
                   items=[dict(material_id=ids['S'], quantity=6, bom_id=ids['bom_S'])])
    result = _post(client, path + '/create_child_work_order', payload, 'ui-child')
    _stock(assembly, 'R', 32)
    listing = client.get('/bom')
    assert listing.status_code == 200
    sheet = BeautifulSoup(listing.get_data(as_text=True), 'html.parser')
    kit_html = str(sheet.select_one(f'.bom-kitting-btn[data-id="{ids["bom_P"]}"]'))
    kit_html += str(sheet.select_one('#bomKittingModal'))
    kit_html += str(next(s for s in sheet.select('script') if 'function initBomKittingAndWhereUsed' in s.get_text()))
    kit_path = f"/api/bom/{ids['bom_P']}/kitting"
    kit = {str(n): client.get(kit_path, query_string=dict(warehouse_id=wh, sets=n)).json for n in (1, 10)}
    assert kit['10']['items'][0]['material_code'] == 'R'
    save_replay(tmp_path, 'mrp', dict(path=path, pages=[draft, released, render()],
                                      kit_html=kit_html, kit_path=kit_path, kit=kit, warehouse_id=wh,
                                      release=release, payload=payload, result=result))


def exercise(page, data):
    from playwright.sync_api import expect

    origin = 'https://wms.invalid'
    static = Path(__file__).resolve().parents[1] / 'app/static'
    scripts = ['cdn/bootstrap-bundle-5.3.0.min.js', 'js/api.js', 'js/app.js']
    assets = {name: (static / name).read_text(encoding='utf-8') for name in scripts}
    # 只保留生产页面使用的通知及确认框，离线测试不启动桌面工作区。
    assets['js/app.js'] = assets['js/app.js'].split('function isWmsEmbeddedPage()', 1)[0] + '\ninitDialogEvents();'
    head = ''.join(f'<script src="/{name}"></script>' for name in scripts)
    sent = []

    def respond(route):
        req = route.request
        path = urlsplit(req.url).path
        if path[1:] in assets:
            return route.fulfill(content_type='text/javascript; charset=utf-8', body=assets[path[1:]])
        if path == data['path']:
            doc = data['pages'][len(sent)]
            return route.fulfill(content_type='text/html; charset=utf-8', body=f'<body>{doc}{head}</body>')
        if path == '/bom':
            return route.fulfill(content_type='text/html; charset=utf-8', body=f'<body>{head}{data["kit_html"]}</body>')
        if path == data['kit_path']:
            params = parse_qs(urlsplit(req.url).query)
            assert params['warehouse_id'] == [str(data['warehouse_id'])]
            return route.fulfill(json=data['kit'][params['sets'][0]])
        if req.method == 'POST' and path in [data['path'] + '/release', data['path'] + '/create_child_work_order']:
            sent.append(req.post_data_json)
            return route.fulfill(json=data['release' if path.endswith('/release') else 'result'])
        return route.abort()

    page.route(origin + '/**', respond)
    page.goto(origin + data['path'])
    prefer = page.locator('#woPreferStock')
    expect(prefer).not_to_be_checked()
    prefer.check()
    page.get_by_role('button', name='下达工单').click()
    with page.expect_navigation():
        page.click('#cbConfirmOk')
    grid = page.locator('table[data-wms-doc-primary-grid] tbody tr')
    expect(grid).to_have_count(2)
    plan = {row.locator('td').first.inner_text(): float(row.locator('td').nth(6).inner_text()) for row in grid.all()}
    assert plan == {'R': 12, 'S': 4}
    page.get_by_role('button', name='下推子工单').click()
    expect(page.locator('.wo-child-qty')).to_have_value('6')
    with page.expect_navigation():
        page.click('#btnWoSubmitChild')
    assert sent == [{'prefer_stock': True}, data['payload']], sent
    expect(grid).to_have_count(1)
    assert grid.first.locator('td').first.inner_text() == 'S'
    assert float(grid.first.locator('td').nth(6).inner_text()) == 10
    page.goto(origin + '/bom')
    page.click('.bom-kitting-btn')
    page.locator('#bomKittingWarehouse').select_option(str(data['warehouse_id']))
    page.fill('#bomKittingSets', '10')
    page.click('#bomKittingCalcBtn')
    body = page.locator('#bomKittingBody tr')
    expect(body).to_have_count(1)
    expect(body.locator('td')).to_have_count(13)
    expect(body.locator('td').nth(0)).to_have_text('R')
    expect(body.locator('td').nth(5)).to_have_text('20.00')
    assert [float(body.locator('td').nth(i).inner_text()) for i in range(6, 11)] == [32, 0, 12, 20, 0]
    return {'stock': 4, 'per_parent': plan, 'assigned_to_child': 6, 'parent_after_assignment': {'S': 10},
            'next_kit_raw_available': 20}


if __name__ == '__main__':
    from accuracy_browser_replay import replay
    replay('mrp', exercise)
