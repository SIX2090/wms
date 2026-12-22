"""Offline Chrome check for lost alert receipts, review and deliberate new requests."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def exercise(page, js):
    page.route('**/*', lambda route: route.abort())
    page.set_content("""<table id="alertTable">
    <tr data-material-id="1" data-code="A" data-unit="个" data-suggested-qty="40" data-status="low">
    <td><input type=checkbox checked class=alert-check></td></tr></table>
    <button id="openCreatePrModalBtn">open</button>
    <div id="alertCreatePrModal" data-warehouse-id="1" data-warehouse-name="甲仓">
    <table><tbody id="alertCreatePrBody"></tbody></table>
    <button id="confirmAlertCreatePrBtn">submit</button></div>
    <script>
    window.sent = [];
    window.fetch = async (url, opts) => {
        const body = JSON.parse(opts.body);
        const key = opts.headers['X-Idempotency-Key'];
        sent.push({key, body, url});
        if (sent.length === 1) await new Promise(resolve => { window.releaseRequest = resolve; });
        if (sent.length <= 2) throw Error('simulated lost receipt');
        if (!opts.headers['X-WMS-Decimal-Confirmation']) {
            return new Response(JSON.stringify({code:'DECIMAL_REVIEW', confirmation:'review',
                msg:'3.125 → 3.13', action:'生成申请'}), {status:409, headers:{'X-WMS-Decimal-Review':'1'}});
        }
        return new Response(JSON.stringify({status:'success',id:2}));
    };
    </script>""" + ''.join('<script>' + (js / name).read_text(encoding='utf8') + '</script>'
                            for name in ['api.js', 'entry-precision.js', 'pages/alert-replenish.js']))
    submit = page.locator('#confirmAlertCreatePrBtn')
    page.click('#openCreatePrModalBtn')
    submit.click()
    page.wait_for_function('typeof releaseRequest === "function"')
    expect(submit).to_be_disabled()
    submit.dispatch_event('click')
    assert page.evaluate('sent.length') == 1
    page.evaluate('releaseRequest()')
    expect(submit).to_be_enabled()
    submit.click()
    expect(submit).to_be_enabled()
    first, retry = page.evaluate('sent')
    assert first == retry and first['key']
    assert first['body']['warehouse_id'] == 1
    page.click('#openCreatePrModalBtn')
    page.fill('.alert-pr-qty', '3.125')
    submit.click()
    expect(page.locator('dialog')).to_contain_text('3.125 → 3.13')
    page.click('dialog [value=cancel]')
    expect(submit).to_be_enabled()
    assert page.evaluate('sent.length') == 3
    submit.click()
    page.click('dialog [value=proceed]')
    page.wait_for_function('sent.length === 5')
    _, _, cancelled, preview, confirmed = page.evaluate('sent')
    assert preview == confirmed and preview['key'] != first['key']
    assert float(cancelled['body']['items'][0]['quantity']) == 3.125


if __name__ == '__main__':
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True)
        for width in (1280, 390):
            exercise(browser.new_page(viewport={'width': width, 'height': 860}),
                     Path(__file__).resolve().parents[1] / 'app/static/js')
        browser.close()
