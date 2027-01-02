"""离线 Edge 回放隔离服务渲染的跨工单缺料表，所有外部请求均拦截。"""
import base64
from urllib.parse import parse_qs, urlsplit

if __name__ != '__main__':
    from bs4 import BeautifulSoup
    from tests.accuracy_browser_replay import save_replay
    from tests.test_batch2_demand import PAGE, _order, assembly, demand_case, receipt_case  # noqa: F401


def test_demand_report_pages(demand_case, tmp_path):
    client, ids = demand_case
    _order(demand_case)
    wh = ids['warehouse']
    params = dict(warehouse_id=wh)

    def render(path, selector, **options):
        response = client.get(path, query_string=options)
        assert response.status_code == 200
        node = BeautifulSoup(response.text, 'html.parser').select_one(selector)
        assert node, (path, selector)
        return str(node)

    menu = render('/mrp', f'a[href="{PAGE}"]')
    pages = {name: render(PAGE, '#workDemand', **query) for name, query in (
        ('empty', {}), ('first', params), ('remote', dict(warehouse_id=ids['remote'])),
        ('page1', dict(params, page_size=1)), ('page2', dict(params, page_size=1, page=2)),
        ('filtered', dict(params, work_order='DEMAND-B')), ('print', dict(params, format='print')),
    )}
    original = f"/work_order/{ids['a']}"
    work = render(original, 'title')
    excel = client.get(PAGE, query_string=dict(params, format='xlsx'))
    assert excel.status_code == 200 and excel.data[:2] == b'PK'
    assert excel.headers['Content-Disposition'].startswith('attachment;')
    save_replay(tmp_path, 'demand', dict(path=PAGE, warehouse=wh, remote=ids['remote'],
                pages=pages, menu=menu, original=original, work=work, number=ids['a_no'],
                disposition=excel.headers['Content-Disposition'], excel=base64.b64encode(excel.data).decode('ascii')))


def exercise(page, data):
    from playwright.sync_api import expect

    origin = 'https://wms.invalid'
    report = origin + data['path']
    wh, remote = str(data['warehouse']), str(data['remote'])
    delayed = []

    def respond(route):
        url = urlsplit(route.request.url)
        assert route.request.method == 'GET'
        args = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == '/mrp':
            html = data['menu']
        elif url.path == data['original']:
            html = data['work']
        elif url.path == data['path']:
            if args.get('format') == 'xlsx':
                assert args['warehouse_id'] == wh
                payload = base64.b64decode(data['excel'])
                return route.fulfill(
                    content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': data['disposition'],
                             'Content-Length': str(len(payload))}, body=payload)
            if 'warehouse_id' not in args:
                key = 'empty'
            elif args['warehouse_id'] == remote:
                key = 'remote'
            else:
                assert args['warehouse_id'] == wh
                if args.get('work_order') == 'SLOW':
                    delayed.append(route)
                    return
                if args.get('format') == 'print':
                    key = 'print'
                elif args.get('work_order') == 'DEMAND-B':
                    key = 'filtered'
                elif args.get('page_size') == '1':
                    key = 'page' + args.get('page', '1')
                else:
                    key = 'first'
            html = data['pages'][key]
        else:
            return route.abort()
        return route.fulfill(content_type='text/html; charset=utf-8', body=html)

    page.context.route(origin + '/**', respond)
    page.goto(origin + '/mrp')
    page.get_by_text('跨工单缺料分析').click()
    store = page.get_by_label('发料仓', exact=True)
    store.select_option(wh)
    page.get_by_role('button', name='试算', exact=True).click()
    rows = page.locator('#demandRows tbody tr')
    expect(rows).to_have_count(2)
    expect(rows.last.locator('[data-column-key="shortage"]')).to_have_text('3')
    page.locator('#demandSupply summary').first.click()
    expect(page.locator('#demandSupply')).to_contain_text('PO-B')
    with page.expect_popup() as source:
        page.locator('#demandRows').get_by_text(data['number'], exact=True).click()
    expect(source.value).to_have_url(origin + data['original'])
    assert data['number'] in source.value.title()
    source.value.close()
    with page.expect_download() as transfer:
        page.get_by_text('导出 Excel').click()
    download = transfer.value
    assert download.url == page.get_by_text('导出 Excel').evaluate('a => a.href')
    assert not download.failure(), (download.url, download.suggested_filename, download.failure())
    assert download.suggested_filename == '跨工单缺料分析.xlsx'
    assert download.path().read_bytes() == base64.b64decode(data['excel'])
    with page.expect_popup() as preview:
        page.get_by_text('打印全部').click()
    expect(preview.value.locator('#demandRows tbody tr')).to_have_count(2)
    page.goto(report + '?warehouse_id=' + wh + '&page_size=1')
    expect(rows).to_have_count(1)
    page.get_by_text('下一页', exact=True).click()
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text('DEMAND-B')
    page.locator('input[name="work_order"]').fill('DEMAND-B')
    page.get_by_role('button', name='试算', exact=True).click()
    expect(rows.first.locator('[data-column-key="shortage"]')).to_have_text('3')
    page.locator('input[name="work_order"]').fill('SLOW')
    # 在第一个原生表单请求尚未返回时由当前文档发起第二次提交。
    # 两次提交均走浏览器导航，避免测试驱动等待前一笔导航完成。
    with page.expect_request(lambda req: 'warehouse_id=' + remote in req.url):
        page.evaluate("""warehouse => {
            const form = document.querySelector('#demandForm');
            window.setTimeout(() => {
                form.elements.work_order.value = '';
                form.elements.warehouse_id.value = warehouse;
                form.requestSubmit();
            }, 500);
            form.requestSubmit();
        }""", remote)
    expect(store).to_have_value(remote)
    assert len(delayed) == 1
    delayed.pop().fulfill(content_type='text/html', body=data['pages']['first'])
    expect(rows).to_have_count(0)
    expect(preview.value.locator('#demandRows tbody tr')).to_have_count(2)
    preview.value.close()
    return dict(stock=10, confirmed=3, shortage=3, other_warehouse_rows=0, page_size=1,
                printed_rows=2, original=data['number'], export_bytes=len(base64.b64decode(data['excel'])))


if __name__ == '__main__':
    from accuracy_browser_replay import replay
    replay('demand', exercise)
