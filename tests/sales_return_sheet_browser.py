"""Offline regression for return form JS: stock races, totals and single save."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


STATIC = Path(__file__).resolve().parents[1] / "app/static/js"


def exercise(page, *, continue_from_toolbar=False):
    page.set_content("""<form id="addForm" method="dialog" data-return-add="/sales/returns/new"
      data-url="/sales/returns/new">
      <input name="shipment_id" value="2"><input name="revision" value="revision-fixture">
      <input name="order_id" value="9"><input name="date" value="2026-12-18">
      <select name="warehouse_id"><option value="1">A</option><option value="2">B</option><option value="3">C</option></select>
      <input data-box-filter><output data-return-summary></output><output data-return-quantity></output>
      <output data-return-total></output><button type="button" data-show-all-returns>Show all</button>
      <table><tr data-return-box="BOX"><td><input type="number" step="0.0001" data-source-id="7"></td>
      <td data-return-stock="7">10</td><td data-return-amount data-unit-price="1.23"></td></tr></table>
      <output data-error></output><button type="submit">Save</button></form>""")
    page.add_script_tag(path=STATIC / "money.js")
    page.add_script_tag(content="""window.requests = []; window.saves = [];
    window.WMS = {api: {
        getRaw: url => new Promise(resolve => requests.push({url, resolve})),
        post: (url, payload, options) => new Promise(resolve => saves.push({url, payload, options, resolve}))
    }};
    window.completeSavedStockDocument = async () => true;
    window.WmsDocumentBrowse = {saved: url => { window.savedUrl = url; }};
    """)
    if continue_from_toolbar:
        page.set_viewport_size({"width": 390, "height": 844})
        page.add_script_tag(path=STATIC / "document-toolbar.js")
        page.evaluate("""() => {
            const form = document.getElementById('addForm');
            form.elements.order_id.value = '';
            form.elements.revision.value = '';
            form.querySelector('[type=submit]').dataset.docSubmit = '';
            form.insertAdjacentHTML('beforeend',
                '<button data-doc-continue type="submit" value="new">Continue</button>');
            form.insertAdjacentHTML('beforebegin',
                '<div id="wmsDocumentPage"><div class="wms-document-heading"><button data-doc-create hidden>New</button></div>' +
                '<div class="wms-turn-bar"></div><button data-wms-sheet-field-settings>Columns</button></div>');
            window.WmsSheet = {events: el=>el, signal:new AbortController().signal,
                listen:(el,...args)=>el.addEventListener(...args)};
            const mount = () => WmsDocumentToolbar.mount(
                document.getElementById('wmsDocumentPage'),form,null,'in_order','/in_order');
            mount();
            mount();
        }""")
    page.add_script_tag(path=STATIC / "pages/sales-return.js")
    page.locator('[name=warehouse_id]').select_option('2')
    page.locator('[name=warehouse_id]').select_option('3')
    page.evaluate("requests[1].resolve({stock:{7:31}}); requests[0].resolve({stock:{7:22}});")
    expect(page.locator('[data-return-stock]')).to_have_text('31')
    page.locator('[data-source-id]').fill('2.5')
    expect(page.locator('[data-return-quantity]')).to_have_text('2.5')
    expect(page.locator('[data-return-total]')).to_have_text('3.08')
    # Chromium restores form controls without firing input/change when going
    # back. Deliver the same lifecycle event after restoring only control values.
    page.evaluate("""() => {
        document.querySelector('[data-source-id]').value = '3';
        document.querySelector('[name=warehouse_id]').value = '2';
        window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}));
    }""")
    expect(page.locator('[data-return-quantity]')).to_have_text('3')
    expect(page.locator('[data-return-total]')).to_have_text('3.69')
    page.wait_for_function("requests.length === 3")
    assert 'stock_warehouse_id=2' in page.evaluate('requests[2].url')
    page.evaluate('requests[2].resolve({stock:{7:24}})')
    expect(page.locator('[data-return-stock]')).to_have_text('24')
    page.locator('[name=warehouse_id]').select_option('3')
    page.evaluate('requests[3].resolve({stock:{7:31}})')
    page.locator('[data-source-id]').fill('2.5')
    if continue_from_toolbar:
        page.locator('#wmsDocumentActions [data-doc-more] summary').click()
        page.get_by_role('button', name='Continue').click()
        expect(page.locator('#wmsDocumentActions button[type=submit]:disabled')).to_have_count(2)
    else:
        page.get_by_role('button', name='Save').click()
    page.eval_on_selector('form', 'form => form.dispatchEvent(new SubmitEvent("submit", {cancelable:true}))')
    assert page.evaluate("saves.length") == 1
    assert page.evaluate("""saves[0].payload""") == {
        'order_id': None if continue_from_toolbar else 9, 'shipment_id': 2,
        'revision': '' if continue_from_toolbar else 'revision-fixture',
        'date': '2026-12-18', 'warehouse_id': 3, 'location': '', 'remark': '',
        'items': [{'source_id': 7, 'quantity': 2.5}], 'save_and_complete': True,
    }
    assert page.evaluate("!!saves[0].options.headers['X-Idempotency-Key']")
    page.evaluate("saves[0].resolve({redirect_url:'/in_order/9'})")
    page.wait_for_function("url => window.savedUrl === url",
                           arg="/sales/returns/new" if continue_from_toolbar else "/in_order/9")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        with browser.new_context(offline=True, service_workers="block") as context:
            exercise(context.new_page())
            exercise(context.new_page(), continue_from_toolbar=True)
        browser.close()
    print("Sales return stock order, totals, browser restoration and single save passed")
