"""N2B：在项目隔离运行器内用 Chromium 走真实表单。"""
import base64
import threading
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

import app as w
from tests.test_project_equipment_http import _post, engineering_case, receipt_case
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot
from tests.test_n2_warehouse import _second
from tests.test_n2b_return import _return_draft
from tests.test_n2b_inactive import _disable


@pytest.fixture
def desktop(record_property):
    server = make_server('127.0.0.1', 0, w.app)
    base = f'http://127.0.0.1:{server.server_port}'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path='/usr/bin/chromium', headless=True)
            errors = []

            def open_page(actor, path):
                ctx = browser.new_context(viewport=dict(width=1440, height=930), locale='zh-CN')
                cookie = w.app.config['SESSION_COOKIE_NAME']
                ctx.add_cookies([dict(name=cookie, value=actor.get_cookie(cookie).value, url=base)])
                page = ctx.new_page()
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.set_default_timeout(7000)
                assert page.goto(base+path).status == 200
                return page

            def capture(page, key):
                record_property('screenshot-'+key, base64.b64encode(page.screenshot()).decode())

            yield open_page, capture
            browser.close()
            assert not errors, errors
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_return_browser(engineering_case, desktop):
    client, _ = engineering_case
    rid, wo, number, uid, _, _, wh, _ = _return_draft(engineering_case)
    _post(client, f'/in_order/{rid}/complete', {}, 'returned')
    with w.app.app_context():
        receipt = w.db.session.get(w.InOrder, rid).order_no
        w.set_system_setting('price_dimension_enabled', '0')
    before = _snapshot()
    open_page, capture = desktop
    page = open_page(_second(uid), f'/other_in_order?warehouse_id={wh}&status=completed&embedded=1')
    try:
        page.locator('#inOrderTable').get_by_text(receipt, exact=True).first.click()
        link = page.get_by_role('link', name=number, exact=True)
        expect(link).to_be_visible()
        assert urlsplit(page.url).path == f'/in_order/{rid}'
        expect(page.locator('#detailHeaderTotalAmount')).to_have_count(0)
        capture(page, 'receipt')
        # 嵌入列表按项目约定在当前页打开关联单据。
        link.click()
        page.wait_for_url(lambda url: urlsplit(url).path == f'/work_order/{wo}')
        target = page
        assert urlsplit(target.url).path == f'/work_order/{wo}' and 'from_result=' in target.url
        expect(target.locator('body')).to_contain_text('生产工单：'+number)
        capture(target, 'work')
        assert _snapshot() == before
    finally:
        capture(page, 'return-end')


def test_inactive_browser(engineering_case, desktop, record_property):
    client, keys = engineering_case
    vendor, mid, _, uid, wh = _masters(keys)
    open_page, capture = desktop
    page = open_page(_second(uid), f'/in_order/add?warehouse_id={wh}&embedded=1')
    try:
        page.locator('select[name="warehouse_id"]').select_option(str(wh))
        page.locator('#supplierSearch').fill('合成供应商')
        page.locator(f'.supplier-item[data-id="{vendor}"]').first.click()
        rows = page.locator('#materialTableBody tr')
        for n, code in [(0, 'S2-A'), (2, 'S2-B')]:
            row = rows.nth(n)
            row.locator('.material-code').fill(code)
            page.locator(f'.material-dropdown-item[data-code="{code}"]:visible').first.click()
            row.locator('.material-qty').fill('2')
        _disable(client, mid['B'])
        before = _snapshot()
        for position in [3, 2]:
            if position == 2:
                rows.nth(1).locator('.material-code').press('Alt+4')
            expect(rows.nth(position-1).locator('.material-code')).to_have_value('S2-B')
            expect(rows.nth(position-1).locator('.row-num')).to_have_text(str(position))
            with page.expect_response(lambda r: r.request.method == 'POST' and urlsplit(r.url).path == '/in_order/add') as posted:
                page.locator('[data-wms-save-complete-proxy]:visible, [data-order-click="submit-complete"]:visible').first.click()
            response = posted.value
            record_property('result', str((position, response.status, response.json())))
            assert response.status == 400
            assert response.json()['msg'] == '第 2 行物料 S2-B 已停用，不能新增明细'
            expect(page.get_by_text(f'第 {position} 行物料 S2-B 已停用，不能新增明细').first).to_be_visible()
            capture(page, f'line-{position}')
            assert _snapshot() == before
            with w.app.app_context():
                assert not w.InOrder.query.count()
    finally:
        capture(page, 'entry-end')
