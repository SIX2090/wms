"""受管 Chromium 入口单独运行。合成账号只访问容器回环。"""
import base64
import json
import threading
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

import app as w
from tests.test_project_equipment_http import engineering_case, receipt_case
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot
from tests.test_n2_warehouse import _receive, _second, _stores


def test_completed_receipt_and_warehouse_browser(engineering_case, record_property):
    client, keys = engineering_case
    vendor, _, _, uid, wh = _masters(keys)
    ids = {wid: [_receive(client, vendor, wid, q) for q in (11, 12)] for wid in _stores()}
    with w.app.app_context():
        numbers = {doc.id: doc.order_no for doc in w.InOrder.query.all()}
        assert all(doc.status == 'completed' for doc in w.InOrder.query.all())
    before = _snapshot()
    server = make_server('127.0.0.1', 0, w.app)
    base = f'http://127.0.0.1:{server.server_port}'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path='/usr/bin/chromium', headless=True)
            for role, actor, width in [('admin', client, 1366), ('warehouse', _second(uid), 1920)]:
                ctx = browser.new_context(viewport=dict(width=width, height=900), locale='zh-CN')
                cookie = w.app.config['SESSION_COOKIE_NAME']
                ctx.add_cookies([dict(name=cookie, value=actor.get_cookie(cookie).value, url=base)])
                page = ctx.new_page()
                page.set_default_timeout(9000)
                errors, deletes = [], []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.on('request', lambda req: deletes.append(req.url) if 'delete' in req.url else None)

                def capture(stage):
                    record_property('screenshot-'+role+'-'+stage, base64.b64encode(page.screenshot()).decode())

                oid, next_id = ids[wh]
                listing = f'/in_order?type=purchase_in&warehouse_id={wh}&status=completed&embedded=1&sort=order_no&order=asc'
                assert page.goto(base+listing).status == 200
                table = page.locator('#inOrderTable')
                check = table.locator(f'.check-item[data-output-only][value="{oid}"]')
                expect(table.locator('.check-item')).to_have_count(2)
                check.check()
                page.locator('#inOrderListMore').click()
                delete = page.locator('[data-document-list-action="in-order-batch-delete"]')
                expect(delete).to_be_visible()
                capture('menu')
                delete.click()
                expect(page.get_by_text('已完成单据只可打印或导出，请取消勾选后重试').first).to_be_visible()
                expect(check).to_be_checked()
                capture('rejected')
                table.get_by_text(numbers[oid], exact=True).first.click()
                label = page.locator('#wmsTurnPosition')
                expect(label).to_contain_text('第 1 / 2 张')
                assert urlsplit(page.url).path == f'/in_order/{oid}'
                assert '删除' not in [b.strip() for b in page.locator('button:visible,a:visible').all_text_contents()]
                capture('form')
                page.locator('[data-turn="next"]:visible').first.click()
                expect(label).to_contain_text('第 2 / 2 张')
                assert urlsplit(page.url).path == f'/in_order/{next_id}'
                page.locator('[data-turn="prev"]:visible').first.click()
                expect(label).to_contain_text('第 1 / 2 张')
                assert urlsplit(page.url).path == f'/in_order/{oid}'
                assert page.goto(base+'/report/view/supplier_reconciliation?embedded=1').status == 200
                for scope in [wh, 0]:
                    page.locator('#warehouse_id').select_option(str(scope))
                    with page.expect_response(lambda r: '/report/api/supplier_reconciliation?' in r.url and
                            parse_qs(urlsplit(r.url).query).get('warehouse_id') == [str(scope)]) as got:
                        page.locator('#filterForm [type=submit]').click()
                    result = got.value.json()
                    expected = {numbers[k] for k in ids[wh]} if scope else set(numbers.values())
                    assert result['total'] == len(expected)
                    report = page.locator('#reportTable tbody')
                    for number in expected:
                        expect(report).to_contain_text(number)
                    assert {n for n in numbers.values() if n in report.inner_text()} == expected
                    capture('scope-'+str(scope))
                    record_property('browser', json.dumps([role, width, oid, next_id, scope, sorted(expected)]))
                assert not errors and not deletes, (errors, deletes)
                assert before == _snapshot()
                ctx.close()
            browser.close()
    finally:
        server.shutdown()
        thread.join(5)
        server.server_close()
