"""保存隔离页面和服务端实测响应，Edge 断网回放手工录入及工作台双标签冲突。"""
from pathlib import Path
from urllib.parse import urlsplit

if __name__ != '__main__':
    from bs4 import BeautifulSoup
    from tests.accuracy_browser_replay import save_replay
    from tests.test_batch2_impact import _plan, _post, _sheet, engineering_case, receipt_case


def test_impact_replay(engineering_case, tmp_path):
    client, root, rev, wid, _ = _plan(engineering_case, issued=8, returned=2, pending=3)
    suffix = f'?work_order={wid}'

    def fragments(path, selectors):
        page = client.get(path)
        assert page.status_code == 200
        doc = BeautifulSoup(page.get_data(as_text=True), 'html.parser')
        elements = [doc.select_one(selector) for selector in selectors.split()]
        assert all(elements), selectors
        return ''.join(map(str, elements))

    before = fragments(root + suffix, '#projectBom')
    previews = {}
    for qty in ('8', '7'):
        response = client.post(root + '/preview' + suffix, json=dict(
            mode='patch', revision_id=rev, items=[dict(code='RETRY', unit='工程测试件', quantity=qty)]))
        assert response.status_code == 200 and 'impact' in response.json
        previews[qty] = response.json
    issued = next(doc for doc in previews['7']['impact']['rows'][0]['documents'] if doc['kind'] == '领料')
    req = client.get(issued['url'])
    assert req.status_code == 200 and issued['number'] in req.get_data(as_text=True)
    doc = BeautifulSoup(req.get_data(as_text=True), 'html.parser')
    label = doc.find('label', string='工单领料单号')
    assert label is not None
    field = label.find_next_sibling('input')
    assert field['value'] == issued['number'] and field.has_attr('readonly')
    assert doc.select_one('#docForm input[name=order_no]')['value'] == field['value']
    # 单号显示在只读输入框。保留实际标签及输入框，排除表单中的会话字段。
    req_field = str(label.parent)
    sheet = _sheet(rev, 3, 5)
    sheet['token'] = _post(client, root + '/draft' + suffix, sheet, 'ui-draft')['token']
    workbench = fragments(root + '/workbench' + suffix, '#app #popover #suggest #dlg #toast #paper #sheetData')
    review = _post(client, root + '/impact' + suffix, sheet, 'ui-review')
    saved = _post(client, root + '/save' + suffix, previews['7']['payload'], 'ui-save')
    after = fragments(root + suffix, '#projectBom')
    stale = client.post(root + '/publish' + suffix, json=dict(sheet, impact_token=review['impact_token']))
    assert stale.status_code == 409 and stale.json['impact']['revision_id'] == saved['id']
    save_replay(tmp_path, 'impact', dict(root=root, suffix=suffix, before=before, after=after,
                previews=previews, saved=saved, issued=issued, req_field=req_field, workbench=workbench,
                review=review, stale=stale.json, sheet=sheet))


def exercise(page, data):
    from playwright.sync_api import expect

    origin = 'https://wms.invalid'
    root, suffix = data['root'], data['suffix']
    static = Path(__file__).resolve().parents[1] / 'app/static'
    common = ['api', 'document-material-picker', 'document-grid-clipboard', 'pages/project-bom-impact']
    parts = {key: (static / 'js' / (key + '.js')).read_text(encoding='utf-8')
             for key in common + ['pages/project-bom', 'pages/project-bom-workbench']}
    saved, conflicts, slow = [], [], []

    def render(route, html, script):
        tags = ''.join(f'<script src="/{name}.js"></script>' for name in common + [script])
        return route.fulfill(content_type='text/html; charset=utf-8', body=f'<body>{html}{tags}</body>')

    def respond(route):
        req = route.request
        path = urlsplit(req.url).path
        if path.endswith('.js') and path[1:-3] in parts:
            return route.fulfill(content_type='text/javascript; charset=utf-8', body=parts[path[1:-3]])
        if req.url == origin + data['issued']['url']:
            return route.fulfill(content_type='text/html; charset=utf-8', body=data['req_field'])
        assert req.url.endswith(suffix), req.url
        if path == root:
            return render(route, data['after' if saved else 'before'], 'pages/project-bom')
        if path == root + '/workbench':
            return render(route, data['workbench'], 'pages/project-bom-workbench')
        body = req.post_data_json
        if path == root + '/preview':
            qty = body['items'][0]['quantity']
            if qty == '8':
                slow.append(route)
                return
            return route.fulfill(json=data['previews'][qty])
        if path == root + '/save':
            assert body == data['previews']['7']['payload']
            saved.append(req.headers['x-idempotency-key'])
            return route.fulfill(json=data['saved'])
        if path == root + '/impact':
            assert [row['qty'] for row in body['rows']] == ['3', '5']
            return route.fulfill(json=data['review'])
        if path == root + '/publish':
            assert body['impact_token'] == data['review']['impact_token']
            assert body['token'] == data['sheet']['token'] and body['note'] == '分柜核对'
            conflicts.append(body)
            return route.fulfill(json=data['stale'], status=409)
        return route.abort()

    page.context.route(origin + '/**', respond)
    page.goto(origin + root + suffix)
    second = page.context.new_page()
    second.goto(origin + root + '/workbench' + suffix)
    second.click('[data-a=review]')
    expect(second.locator('#sheetImpact')).to_contain_text('仍需领 2')
    qty = page.locator('#projectBomRows .bom-quantity').first
    qty.fill('8')
    with page.expect_request('**/preview?*'):
        page.click('#bomPreview')
    qty.fill('7')
    page.click('#bomPreview')
    panel = page.locator('#bomImpact')
    expect(panel).to_contain_text('仍需领 1')
    with page.expect_response('**/preview?*'):
        slow[0].fulfill(json=data['previews']['8'])
    expect(panel).to_contain_text('草稿超出 2')
    panel.locator('details[data-material] summary').first.click()
    with page.context.expect_page() as opened:
        panel.get_by_role('link', name=data['issued']['number'], exact=True).click()
    expect(opened.value).to_have_url(origin + data['issued']['url'])
    number = opened.value.locator('label:has-text("工单领料单号") + input[type=text][readonly]')
    expect(number).to_be_visible()
    expect(number).to_have_value(data['issued']['number'])
    opened.value.close()
    with page.expect_navigation():
        page.click('#bomSave')
    expect(qty).to_have_value('7')
    second.fill('#reason', '分柜核对')
    second.click('#dlg [data-a=ok]')
    expect(second.locator('#feedback')).to_contain_text('刷新')
    expect(second.locator('#reason')).to_have_value('分柜核对')
    expect(second.locator('#sheetImpact')).to_contain_text('V2')
    assert len(saved) == len(conflicts) == 1
    return dict(revision=data['saved']['number'], source=data['issued']['number'], draft_excess=2,
                stale_tab=409, older_response_ignored=True)


if __name__ == '__main__':
    from accuracy_browser_replay import replay
    replay('impact', exercise)
