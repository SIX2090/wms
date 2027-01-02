"""LPAC renders the two real screens. Replay their controls in Edge without network."""
from pathlib import Path

if __name__ != '__main__':
    from bs4 import BeautifulSoup
    from tests.accuracy_browser_replay import save_replay
    from tests.test_accuracy_alert import _add_late_purchase, _login_client, alert_case  # noqa: F401


def test_alert_followup_http(alert_case, tmp_path):
    fx = alert_case
    _add_late_purchase(fx)
    client = _login_client(fx['users']['purchase'])
    params = {'warehouse_id': fx['wh_a']}
    page = BeautifulSoup(client.get('/alert', query_string=params).text, 'html.parser')
    link = page.select_one('#alertFollowup')
    assert link and link['href'] == f'/purchase_order/followup?warehouse_id={fx["wh_a"]}'
    followup = BeautifulSoup(client.get(link['href']).text, 'html.parser')
    viewer = _login_client(fx['users']['viewer'])
    assert 'id="alertFollowup"' not in viewer.get('/alert', query_string=params).text
    assert 'WO-ALERT' not in viewer.get(link['href']).text
    controls = ['#selectNetShortageBtn', '#openCreatePrModalBtn', '#alertTable', '#alertCreatePrModal']
    html = str(link) + ''.join(str(page.select_one(selector)) for selector in controls)
    static = Path(__file__).resolve().parents[1] / 'app' / 'static'
    html += '<style>' + (static / 'cdn/bootstrap-5.3.0.min.css').read_text('utf-8') + '</style>'
    for src in ['cdn/bootstrap-bundle-5.3.0.min.js', 'js/pages/alert-replenish.js']:
        html += '<script>' + (static / src).read_text('utf-8') + '</script>'
    save_replay(tmp_path, 'alert', {'html': html, 'url': link['href'],
                                    'followup': str(followup.select_one('#purchaseWorkOrderFollowupTable'))})


def exercise(page, data):
    from playwright.sync_api import expect

    origin = 'https://wms.invalid'
    page.route(origin + '/**', lambda route: route.fulfill(
        content_type='text/html; charset=utf-8',
        body=data['followup'] if route.request.url == origin + data['url'] else data['html']))
    page.goto(origin + '/alert')
    row = page.locator('tr[data-code="M-LOW"]')
    expect(row.locator('[data-column-key="top_up_qty"]')).to_have_text('25')
    expect(row.locator('[data-column-key="suggested_qty"]')).to_contain_text('0')
    page.click('#selectNetShortageBtn')
    expect(row.locator('.alert-check')).not_to_be_checked()
    expect(page.locator('tr[data-code="M-DANGER"] .alert-check')).to_be_checked()
    row.locator('.alert-check').check()
    page.click('#openCreatePrModalBtn')
    modal = page.locator('#alertCreatePrBody tr').filter(has_text='M-LOW')
    expect(modal.locator('.alert-pr-qty')).to_have_value('')
    expect(modal).to_contain_text('6 / 4')
    page.locator('#alertCreatePrModal .modal-footer [data-bs-dismiss]').click()
    page.click('#alertFollowup')
    expect(page.locator('#purchaseWorkOrderFollowupTable tbody [data-column-key="shortage"]')).to_have_text('10')
    expect(page.locator('#purchaseWorkOrderFollowupTable tbody')).to_contain_text('预计迟到')
    return {'top_up': 25, 'request': 0, 'shortage': 10, 'purchase': 6, 'unplaced': 4}


if __name__ == '__main__':
    from accuracy_browser_replay import replay
    replay('alert', exercise)
