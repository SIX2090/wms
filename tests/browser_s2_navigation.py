"""F36. 在项目隔离浏览器镜像中显式运行 pytest tests/browser_s2_navigation.py。"""
import base64
import json
import threading
from datetime import date
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

import app as w
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot
from tests.test_project_equipment_http import _post, engineering_case, receipt_case


def test_blank_warehouse_navigation(engineering_case, record_property):
    client, keys = engineering_case
    vendor, materials, _, _, second = _masters(keys)
    depots = (keys[2], second)
    paths = {'in_order': '采购入库', 'other_in_order': '其他入库',
             'out_order': '领料单', 'other_out_order': '其他出库'}
    documents = {}
    for wh in depots:
        _post(client, '/opening_stock/save', dict(warehouse_id=wh, date=str(date.today()), items=[
            dict(material_id=materials['A'], warehouse_id=wh, quantity=100, price=1)]), f'open-{wh}')
        for route, kind in paths.items():
            module = route.removeprefix('other_')
            body = dict(warehouse_id=wh, business_type=kind, items=[dict(code='S2-A', quantity=3, price=1)])
            if module == 'out_order':
                body['purpose'] = '合成测试'
            elif route == 'in_order':
                body['supplier_id'] = vendor
            number = _post(client, f'/{module}/add', body, f'{route}-{wh}')['id']
            documents[route, wh] = f'/{module}/{number}'

    def state():
        with w.app.app_context():
            return [[(d.id, d.business_type, d.status, d.warehouse, d.remark)
                     for d in model.query.order_by(model.id)] for model in (w.InOrder, w.OutOrder)]

    before = state(), _snapshot()
    failures = []
    server = make_server('127.0.0.1', 0, w.app)
    base = f'http://127.0.0.1:{server.server_port}'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path='/usr/bin/chromium', headless=True)
            cookie = w.app.config['SESSION_COOKIE_NAME']
            for width, height in [(1366, 768), (1920, 1080)]:
                for route in paths:
                    for wh in depots:
                        key = f'{width}-{route}-{wh}'
                        ctx = browser.new_context(viewport=dict(width=width, height=height), locale='zh-CN')
                        ctx.add_cookies([dict(name=cookie, value=client.get_cookie(cookie).value, url=base)])
                        page = ctx.new_page()
                        page.set_default_timeout(8500)
                        page.on('pageerror', lambda error: failures.append(str(error)))
                        url = f'{base}/{route}/add?warehouse_id={wh}&embedded=1'
                        assert page.goto(url).status == 200
                        warehouse = page.locator('#addForm select[name="warehouse_id"]')
                        remark = page.locator('#addForm textarea[name="remark"]:visible').first
                        label = page.locator('#wmsTurnPosition')
                        prev = page.locator('[data-turn="prev"]:visible').first
                        dialog = page.locator('.wms-turn-dialog')
                        expect(warehouse).to_have_value(str(wh))
                        warehouse_name = warehouse.locator('option:checked').inner_text().strip()
                        expect(remark).to_have_value('')
                        expect(label).to_contain_text('共 1 张')
                        assert not any(page.locator('#materialTableBody .material-code').evaluate_all(
                            'fields => fields.map(field => field.value)'))
                        dirty = page.evaluate('WMS.activeDocumentDraft.isDirty()')
                        prev.click()
                        page.wait_for_function("""() => document.querySelector('.wms-turn-dialog') ||
                            document.querySelector('#wmsTurnPosition')?.textContent.includes('第 1 / 1 张')""")
                        warned = dialog.is_visible()
                        record_property('F36-' + key, json.dumps(dict(dirty=dirty, warned=warned)))
                        print('F36', key, 'draft', dirty, 'dialog', warned, flush=True)
                        if width == 1366:
                            record_property('screenshot-' + key, base64.b64encode(page.screenshot()).decode())
                        if dirty or warned:
                            failures.append(key)
                        if warned:
                            dialog.locator('[value=discard]').click()
                        expect(label).to_contain_text('第 1 / 1 张')
                        assert urlsplit(page.url).path == documents[route, wh]
                        assert parse_qs(urlsplit(page.url).query)['nav_wh'] == [str(wh)]
                        expect(warehouse).to_be_disabled()
                        expect(warehouse.locator("option:checked")).to_have_text(warehouse_name)
                        page.locator('[data-turn="next"]:visible').first.click()
                        expect(label).to_contain_text('共 1 张')
                        expect(warehouse).to_have_value(str(wh))
                        if page.evaluate('WmsDocumentBrowse.hasUnsavedChanges()'):
                            failures.append('return-' + key)
                        remark.fill('保留合成备注')
                        prev.click()
                        dialog.locator('[value=stay]').click()
                        expect(remark).to_have_value('保留合成备注')
                        remark.fill('')
                        target = str(second if wh != second else depots[0])
                        warehouse.select_option(target)
                        if not page.evaluate('WmsDocumentBrowse.hasUnsavedChanges()'):
                            failures.append('switch-' + key)
                        else:
                            prev.click()
                            dialog.locator('[value=stay]').click()
                        expect(warehouse).to_have_value(target)
                        ctx.close()
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    assert before == (state(), _snapshot())
    assert not failures, failures


def test_new_warehouse_draft_scope(engineering_case, record_property):
    """同一预选逻辑的其他表单。按入口验证预填不可冒充编辑。"""
    client, keys = engineering_case
    _, materials, _, _, second = _masters(keys)
    cid, customer, first, _ = keys
    _post(client, '/opening_stock/save', dict(warehouse_id=first, date=str(date.today()), items=[
        dict(material_id=materials['A'], warehouse_id=first, quantity=10, price=1)]), 'return-opening')
    sale = _post(client, '/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=first,
                 items=[dict(code='S2-A', quantity=2, price=2)]), 'return-sale')['id']
    _post(client, f'/sales/{sale}/confirm', {}, 'return-confirm')
    with w.app.app_context():
        line = w.SalesOrderItem.query.one().id
    shipment = _post(client, '/sales/create_outbound_from_selection', dict(items=[
        dict(sales_order_item_id=line, quantity=2)]), 'return-out')['id']
    _post(client, f'/out_order/{shipment}/complete', {}, 'return-complete')
    before = _snapshot()
    routes = ('/in_order/add?type=product', '/out_order/add?type=purchase_return',
              f'/sales/returns/new?shipment_id={shipment}', '/after_sale_out/add', '/sales/add', '/work_order/add',
              '/transfer/add', '/adjustment/add', '/check/add', '/requisition/add',
              '/subcontract_issue?mode=new', '/subcontract_receive?mode=new')
    server = make_server('127.0.0.1', 0, w.app)
    base = f'http://127.0.0.1:{server.server_port}'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    failures = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path='/usr/bin/chromium', headless=True)
            cookie = w.app.config['SESSION_COOKIE_NAME']
            for route in routes:
                ctx = browser.new_context(locale='zh-CN')
                ctx.add_cookies([dict(name=cookie, value=client.get_cookie(cookie).value, url=base)])
                page = ctx.new_page()
                key = 'from_warehouse' if route == '/transfer/add' else 'warehouse_id'
                value = '乙仓' if key == 'from_warehouse' else str(second)
                url = base + route + ('&' if '?' in route else '?') + f'{key}={value}&embedded=1'
                assert page.goto(url).status == 200
                field = 'issue_warehouse_id' if route == '/work_order/add' else key
                selector = f'select[name="{field}"]'
                page.wait_for_function("() => !!window.WmsDocumentBrowse", timeout=6000)
                result = page.evaluate("""selector => {
                    const field = document.querySelector(selector);
                    return {warehouse:field?.value, locked:field?.matches(':disabled'),
                        dirty:WmsDocumentBrowse.hasUnsavedChanges(), draft:WMS.activeDocumentDraft?.isDirty()};
                }""", selector)
                print('F36 adjacent', route, result, flush=True)
                record_property('F36-' + route, json.dumps(result))
                if not result.get('locked') and (result.get('warehouse') != value or result['dirty']):
                    failures.append((route, result))
                ctx.close()
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    assert before == _snapshot()
    assert not failures, failures


def test_preselected_warehouse_does_not_replace_unresolved_draft(engineering_case, record_property):
    client, keys = engineering_case
    *_, second = _masters(keys)
    server = make_server('127.0.0.1', 0, w.app)
    base = f'http://127.0.0.1:{server.server_port}'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path='/usr/bin/chromium', headless=True)
            ctx = browser.new_context(locale='zh-CN')
            cookie = w.app.config['SESSION_COOKIE_NAME']
            ctx.add_cookies([dict(name=cookie, value=client.get_cookie(cookie).value, url=base)])
            page = ctx.new_page()
            page.set_default_timeout(8000)
            page.on('dialog', lambda dialog: dialog.accept())
            assert page.goto(f'{base}/in_order/add?warehouse_id={second}&embedded=1').status == 200
            remark = page.locator('#addForm textarea[name="remark"]:visible').first
            warehouse = page.locator('#addForm select[name="warehouse_id"]')
            expect(warehouse).to_have_value(str(second))
            remark.fill('保留合成备注')
            page.wait_for_function("""() => Object.values(WMS.activeDocumentDraft.read()?.header || {})
                .includes('保留合成备注')""")
            restore = page.locator('.wms-doc-draft-restore')
            # 第二次刷新验证超过自动保存等待时间后仍能找回原输入。
            for _ in range(2):
                page.reload()
                expect(restore).to_be_visible()
                expect(remark).to_have_value('')
                page.wait_for_timeout(700)
            restore.click()
            expect(remark).to_have_value('保留合成备注')
            expect(warehouse).to_have_value(str(second))
            assert page.evaluate('WmsDocumentBrowse.hasUnsavedChanges()')
            record_property('screenshot-restored', base64.b64encode(page.screenshot()).decode())
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
