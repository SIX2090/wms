"""Offline Playwright regression for real toolbar layout, action ownership and sheet replacement."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


STATIC = Path(__file__).resolve().parents[1] / "app/static"
URL = "https://toolbar.invalid/opening_stock/1"
SHEET = """<!doctype html><meta charset="utf-8"><meta name="document-revision" content="fixture">
<div id="wmsDocumentPage" data-sheet-owner="fixture" data-role="warehouse" data-mode="编辑">
  <div class="wms-document-heading">
    <button data-doc-create>新增</button><button data-doc-edit hidden>编辑</button>
    <button data-doc-view hidden>取消编辑</button>
    <button data-wms-sheet-field-settings>栏目设置</button>
  </div>
  <div class="wms-turn-bar">
    <button data-turn="search">查找</button>
    <button data-turn="first" disabled>首张</button>
    <button data-turn="next">下一张</button><button data-turn="last">末张</button>
  </div>
</div>
<div id="wmsDocumentBody">
  <fieldset disabled><button data-doc-submit id="blocked">限制提交</button></fieldset>
  <div inert class="wms-action-bar"><button id="inertAction">不可操作</button></div>
  <dialog><div class="wms-action-bar"><button id="dialogAction">弹窗操作</button></div></dialog>
  <div class="modal"><div class="wms-action-bar"><button id="modalAction">审批</button></div></div>
  <form data-sheet-form id="real">
    <button type="submit" data-doc-submit>确认</button>
    <button type="submit" data-doc-continue value="next">确认并新增</button>
  </form>
  <div class="opening-doc"><div class="toolbar-left">
    <a href="/print" class="btn" data-wms-document-print>打印</a>
  </div></div>
  <div class="wms-action-bar">
    <button type="button" id="copy">复制</button><button type="button" id="export">导出</button>
  </div>
</div>
<div id="sheetModulesEnd"></div>"""


def resize(page, width):
    page.set_viewport_size({"width": width, "height": 800})
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    bar = page.locator("#wmsDocumentActions")
    expect(bar).to_have_count(1)
    assert bar.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    for control in ["[data-wms-document-print]", "#copy", "#export"]:
        expect(bar.locator(control)).to_have_count(1)
        location = "[data-doc-more] " if width == 390 else ":scope > "
        expect(bar.locator(location + control)).to_have_count(1)
    expect(page.locator("#wmsDocumentBody #blocked")).to_be_disabled()
    for item in ["[inert] #inertAction", "dialog #dialogAction", ".modal #modalAction"]:
        expect(page.locator("#wmsDocumentBody " + item)).to_have_count(1)


def exercise(page):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=SHEET)
               if route.request.url == URL else route.abort())
    page.goto(URL)
    page.add_style_tag(path=STATIC / "css/document-sheet.css")
    page.add_script_tag(path=STATIC / "js/document-sheet.js")
    page.add_script_tag(path=STATIC / "js/document-toolbar.js")
    # Use the real listener scope and sheet turn. Only transport and unrelated page initializers are fixtures.
    page.evaluate("""sheet => {
        window.calls = [];
        window.setupDetailRowSorting = window.initDocumentEntryMode = window.insertGlobalActionBar = () => {};
        window.WMS = {api:{getResponse: async (url, opts) => {
            const root = new DOMParser().parseFromString(sheet, 'text/html');
            const head = root.querySelector('#wmsDocumentPage');
            head.dataset.sheetToken = opts.headers['X-WMS-Sheet'];
            head.dataset.mode = '查看';
            head.querySelector('[data-wms-sheet-field-settings]').hidden = true;
            const form = root.querySelector('#real');
            form.classList.add('wms-doc-preview');
            form.querySelectorAll('button').forEach(button => { button.hidden = true; });
            return new Response(root.documentElement.outerHTML, {headers:{'Content-Type':'text/html'}});
        }}};
        window.WmsMountDocument = () => {
            const head = document.querySelector('#wmsDocumentPage');
            const body = document.querySelector('#wmsDocumentBody');
            const mount = () => WmsDocumentToolbar.mount(head,body,null,'opening_stock','/opening_stock');
            WmsSheet.listen(body.querySelector('#real'),'submit',event=>{
                event.preventDefault(); calls.push(event.submitter.value || 'confirm');
            });
            WmsSheet.listen(body.querySelector('#copy'),'click',()=>calls.push('copy'));
            mount();
            mount();
        };
        WmsMountDocument();
    }""", SHEET)
    resize(page, 1900)
    expect(page.locator("#wmsDocumentActions > [data-doc-primary]")).to_have_count(1)
    page.locator("[data-doc-primary]").click()
    assert page.evaluate("calls") == ["confirm"]

    resize(page, 390)
    turns = page.locator("[data-doc-turns] summary")
    turns.press("ArrowDown")
    expect(page.locator("[data-turn=next]")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(page.locator("[data-turn=last]")).to_be_focused()
    page.keyboard.press("ArrowUp")
    expect(page.locator("[data-turn=next]")).to_be_focused()
    page.keyboard.press("Escape")
    expect(turns).to_be_focused()
    expect(page.locator("[data-doc-turns][open]")).to_have_count(0)
    menu = page.locator("#wmsDocumentActions [data-doc-more] summary")
    menu.click()
    page.locator("[data-doc-continue]").click()
    assert page.evaluate("calls") == ["confirm", "next"]
    resize(page, 1900)
    page.locator("#copy").click()

    # The next sheet is read-only. Its toolbar must not unlock the old form or duplicate its callbacks.
    page.evaluate("""async () => {
        const old = WmsSheet.signal;
        const form = document.querySelector('#real');
        await WmsSheet.turn('/opening_stock/2', 'opening_stock', () => {});
        if (!old.aborted || form !== document.querySelector('#real')) throw Error('sheet lifecycle');
        document.querySelector('#wmsDocumentPage').inert = false;
        document.querySelector('#wmsDocumentBody').inert = false;
    }""")
    resize(page, 390)
    expect(page.locator("#wmsDocumentActions [data-doc-submit],#wmsDocumentActions [data-doc-continue]")).to_have_count(0)
    expect(page.locator("#real button[hidden]")).to_have_count(2)
    expect(page.locator("#wmsDocumentActions [data-wms-sheet-field-settings]")).to_have_count(0)
    menu.click()
    page.locator("#copy").click()
    assert page.evaluate("calls") == ["confirm", "next", "copy", "copy"]
    assert not errors, errors


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        with browser.new_context(offline=True, service_workers="block") as context:
            exercise(context.new_page())
        browser.close()
    print("Toolbar layout, keyboard access, restricted controls and sheet lifecycle passed")
