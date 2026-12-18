"""Offline regression. Run python tests/mobile_requisition_switch_browser.py with Playwright and Chrome."""
from pathlib import Path

from jinja2 import DictLoader, Environment
from playwright.sync_api import expect, sync_playwright


APP = Path(__file__).resolve().parents[1] / "app"
API = """
window.WMS = {api: {
    get: async url => {
        const req = {id: 1, req_no: 'REQ1', warehouse: 'W', status: 'pending',
                     items: [{id: 7, quantity: 5, material_code: 'A'}]};
        if (url.endsWith('/tasks')) return {pending_requisitions: [req],
            work_orders: [{id: 2, work_order_no: 'WO2'}]};
        if (url.endsWith('/requisition/1')) return req;
        throw Error('unexpected GET ' + url);
    },
    postRaw: (url, body) => new Promise((resolve, reject) => {
        if (url.endsWith('/1/complete')) {
            window.conflict = () => reject({code:'DOCUMENT_EDIT_CONFLICT'});
            return;
        }
        if (!url.endsWith('/resolve_scan') || body.code !== 'WO2' || window.respond)
            throw Error('unexpected POST ' + url);
        window.respond = (success = true) => {
            window.respond = null;
            if (success) resolve({kind:'work_order', data:{id:2, work_order_no:'WO2'}});
            else reject(Error('工单请求失败'));
        };
    })
}};
"""


def exercise(page):
    env = Environment(loader=DictLoader({"base.html": "{% block content %}{% endblock %}"}),
                      autoescape=True)
    template = env.from_string((APP / "templates/mobile_requisition.html").read_text("utf-8"))
    page.set_content(template.render(current_user={"username": "tester"}, initial_req_id=1))
    page.add_script_tag(content=API)
    page.add_script_tag(path=APP / "static/js/mobile-requisition.js")
    qty = page.locator("#detailLinesList .mreq-qty-input")
    dialog = page.locator("#reqDiscard")
    work_order = page.locator("#woPushPanel")
    open_order = page.get_by_role("button", name="打开工单领料操作")
    stay = dialog.locator("[value=stay]")
    discard = dialog.locator("[value=discard]")
    expect(qty).to_have_value("5")
    page.locator("#tabBtnWorkOrders").click()
    open_order.click()
    page.wait_for_function("!!window.respond")
    qty.fill("8")
    page.evaluate("window.respond()")
    expect(dialog).to_be_visible()
    expect(work_order).to_be_hidden()
    stay.click()
    expect(qty).to_be_visible()
    expect(qty).to_have_value("8")
    expect(page.locator("#detailReqNo")).to_have_text("REQ1")

    # An approved switch that fails must leave the original changes protected.
    open_order.click()
    discard.click()
    page.wait_for_function("!!window.respond")
    page.evaluate("window.respond(false)")
    expect(page.locator("#reqScanFeedback")).to_have_text("工单请求失败")
    expect(qty).to_have_value("8")
    open_order.click()
    discard.click()
    page.wait_for_function("!!window.respond")
    page.locator("#detailLinesList button").first.click()
    page.evaluate("window.respond()")
    stay.click()
    expect(page.locator("#detailLinesList .mreq-pill")).to_contain_text("已核 1 / 8")

    page.locator("#detailCompleteBtn").click()
    page.wait_for_function("!!window.conflict")
    assert qty.evaluate("el => !!el.closest('[inert]')")
    page.evaluate("window.conflict()")
    expect(page.locator("#reqScanFeedback")).to_contain_text("重新打开原单")
    expect(qty).to_have_value("8")

    open_order.click()
    discard.click()
    page.wait_for_function("!!window.respond")
    qty.fill("9")
    page.evaluate("window.respond()")
    discard.click()
    expect(work_order).to_be_visible()
    expect(page.locator("#woPushNo")).to_have_text("WO2")
    expect(qty).to_be_hidden()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        context = browser.new_context(offline=True, viewport={"width": 390, "height": 844})
        exercise(context.new_page())
        browser.close()
    print("H5 requisition switch passed")
