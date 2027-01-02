"""Replay real, isolated Flask workbench responses with all other requests blocked."""
from pathlib import Path
from urllib.parse import urlsplit

if __name__ != '__main__':
    from bs4 import BeautifulSoup
    import app as w
    from tests.accuracy_browser_replay import save_replay
    from tests.test_accuracy_purchase import _seed_followup_parties, _split, query_case


def test_followup_workbenches_http(query_case, tmp_path):
    client = query_case[0]
    w.set_system_setting('price_dimension_enabled', '0')
    _split(query_case, days=0)
    _seed_followup_parties(query_case, 'purchase')
    _seed_followup_parties(query_case, 'sales')

    def html(path):
        response = client.get(path)
        assert response.status_code == 200
        return BeautifulSoup(response.get_data(as_text=True), 'html.parser')

    menu = html('/')
    js = Path(__file__).resolve().parents[1] / 'app/static/js'
    api = (js / 'api.js').read_text(encoding='utf-8')
    app_source = (js / 'app.js').read_text(encoding='utf-8')
    start = app_source.index('function escapeHtml(')
    escape = app_source[start:app_source.index('\n}', start) + 2]
    pages = {'/': ''}
    responses = {}
    for module, section, count in [('purchase', 'supplier_followup_list', 22), ('sales', 'customer_followup_list', 21)]:
        path = f'/ai/{module}_workbench'
        link = menu.select_one(f'a[href="{path}"]')
        assert link is not None
        pages['/'] += str(link)
        source = html(path)
        main = source.select_one('#summaryCards').parent
        controller = next(s for s in source.find_all('script') if 'async function loadWorkbench()' in s.get_text())
        pages[path] = f'{main}<script>{api}\n{escape}</script>{controller}'
        api_path = f'/api/ai/{module}_followup_workbench'
        response = client.get(api_path)
        assert response.status_code == 200
        responses[api_path] = response.get_json()
        result = responses[api_path]['workbench']
        target = next(row for row in result['sections'] if row['key'] == section)
        assert target['count'] == count and len(result[section]) == 20
        for suffix in ('', '&page=2'):
            detail_path = target['jump_url'] + suffix
            detail = html(detail_path).select_one('[data-wms-ai-workbench-detail="true"]')
            assert int(detail.select_one('h1 .badge').get_text()) == count
            pages[detail_path] = str(detail)
    save_replay(tmp_path, 'followup', {'pages': pages, 'responses': responses})


def exercise(page, data):
    from playwright.sync_api import expect

    origin = 'https://wms.invalid'
    requests = []

    def respond(route):
        url = urlsplit(route.request.url)
        if route.request.method == 'GET':
            key = url.path + ('?' + url.query if url.query else '')
            if key in data['pages']:
                return route.fulfill(content_type='text/html; charset=utf-8', body=data['pages'][key])
            if key in data['responses']:
                requests.append(key)
                return route.fulfill(json=data['responses'][key])
        return route.abort()

    page.context.route(origin + '/**', respond)
    result = {}
    for module, section, count in [('purchase', 'supplier_followup_list', 22), ('sales', 'customer_followup_list', 21)]:
        page.goto(origin + '/')
        page.locator(f'a[href="/ai/{module}_workbench"]').click()
        top = page.locator('#summaryCards .h4.text-success').first
        expect(top).to_have_text(str(count))
        page.get_by_role('button', name='刷新').click()
        expect(top).to_have_text(str(count))
        assert requests.count(f'/api/ai/{module}_followup_workbench') == 2
        if module == 'purchase':
            expect(page.locator('[data-wms-ai-workbench-section="pending_arrival"] tbody')).to_contain_text('待收 4.0')
            expect(page.locator('[data-wms-ai-workbench-section="delayed_arrival"] tbody')).to_contain_text('待收 6.0')
            expect(page.locator('#wbPendingReceiptQty')).to_have_text('31.00')
            expect(page.locator('#wbRemainingToPushQty')).to_have_text('28.00')
        group = page.locator(f'[data-wms-ai-workbench-section="{section}"]')
        expect(group.locator('.badge')).to_have_text(str(count))
        expect(group.locator('tbody tr')).to_have_count(20)
        with page.context.expect_page() as opened:
            group.locator('a[aria-label^="查看全部"]').click()
        detail = opened.value
        expect(detail.locator('h1 .badge')).to_have_text(str(count))
        expect(detail.locator('tbody tr')).to_have_count(20)
        detail.get_by_role('link', name='下一页').click()
        expect(detail.locator('tbody tr')).to_have_count(count - 20)
        expect(detail.locator('h1 .badge')).to_have_text(str(count))
        detail.close()
        result[module] = {'total': count, 'preview': 20, 'page_2': count - 20}
    return result


if __name__ == '__main__':
    from accuracy_browser_replay import replay
    replay('followup', exercise)
