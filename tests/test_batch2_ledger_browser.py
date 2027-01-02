"""用隔离页自身的表格渲染器、真实分页响应与原单链接做离线浏览器验收。"""
import json
from pathlib import Path


def test_ledger_replay_inputs(receipt_case, tmp_path):
    from tests.accuracy_browser_replay import save_replay
    from tests.test_batch2_ledger import _details, _report, _two

    client, params, did, _ = _two(receipt_case)
    page = client.get('/report/view/ledger', query_string=params)
    assert page.status_code == 200
    body = page.text
    scripts = (Path(__file__).resolve().parents[1] / 'app/static/js/app.js').read_text(encoding='utf8')
    html = ('<div id="reportTableSection"><table id="reportTable"><thead><tr></tr></thead>'
            '<tbody></tbody></table></div><script>const reportType="ledger";'
            'const tableHeaderRow=document.querySelector("tr"),tableBody=document.querySelector("tbody");'
            'let currentRows=[],currentColumns=[];')
    html += scripts[scripts.index('function escapeHtml('):].split('\n}', 1)[0] + '\n}\n'
    html += body[body.index('function formatValue('):body.index('function renderSummary(')]
    html += body[body.index('function renderTable('):body.index('function renderTruncation(')]
    report = _report(client, params)
    lines = _details(report['data'])
    assert [r['project_name'] for r in lines] == ['工程甲', '工程乙']
    url = lines[0]['reference_url']
    assert 'from_result=' in url and url.startswith(f'/in_order/{did}?')
    doc = client.get(url)
    assert doc.status_code == 200 and 'RK-TRACE' in doc.text
    pages = [_report(client, params, page=p, page_size=1)['data'] for p in (1, 2)]
    assert all(len(rows) == 1 for rows in pages)
    html += 'const columns=' + json.dumps(report['columns']) + ';</script>'
    from bs4 import BeautifulSoup
    save_replay(tmp_path, 'ledger', dict(html=html, url=url, pages=pages,
                                         doc=BeautifulSoup(doc.text, 'html.parser').get_text(' ', strip=True)))


def exercise(page, data):
    from playwright.sync_api import expect

    origin = 'https://wms.invalid'
    page.context.route(origin + '/**', lambda route: route.fulfill(
        content_type='text/plain; charset=utf-8', body=data['doc']) if route.request.url == origin + data['url']
        else route.fulfill(content_type='text/html; charset=utf-8', body=data['html']))
    page.goto(origin + '/report/view/ledger')
    page.evaluate("""localStorage.setItem('wms:field-settings:v3:/report/view/ledger:reportTable',
                  JSON.stringify({order:['trace_text','project_name','contract_no']}))""")
    for suffix, rows in zip('甲乙', data['pages'], strict=True):
        page.evaluate('rows => renderTable(columns, rows)', rows)
        expect(page.locator('tbody [data-column-key="trace_text"]')).to_contain_text('过账')
        expect(page.locator('tbody [data-column-key="contract_no"]')).to_have_text('HT-' + suffix)
        expect(page.locator('tbody [data-column-key="project_name"]')).to_have_text('工程' + suffix)
        expect(page.locator('tbody [data-column-key="balance_quantity"]')).to_have_text('3' if suffix == '甲' else '6')
    with page.expect_popup() as link:
        page.click('a.report-doc-link')
    expect(link.value.locator('body')).to_contain_text('RK-TRACE')
    expect(page.locator('tbody [data-column-key="contract_no"]')).to_have_text('HT-乙')
    return dict(projects=['工程甲', '工程乙'], balances=[3, 6], original='RK-TRACE')


if __name__ == '__main__':
    from accuracy_browser_replay import replay
    replay('ledger', exercise)
else:
    from tests.test_web_document_idempotency import receipt_case
