"""Offline document switching regression. Run with Python, Playwright and Chrome."""
from pathlib import Path

from playwright.sync_api import sync_playwright


SCRIPT = Path(__file__).resolve().parents[1] / "app/static/js/document-sheet.js"
TEST = """
async () => {
    const check = (ok, reason) => { if (!ok) throw Error(reason); };
    const frame = (id, token, owner = 1, extra = '') => `
        <meta name="document-revision" content="rev-${id}">
        <meta id="sheetStyles"><meta id="sheetStylesEnd">
        <div id="wmsDocumentPage" data-layout="form" data-role="warehouse"
             data-sheet-token="${token}" data-sheet-owner="${owner}">
            <div class="wms-turn-bar"><span id="wmsTurnPosition"></span></div>
        </div>
        <section id="wmsDocumentBody">
            <form id="addForm"><div class="row"><input value="${id}"></div>
                <table id="materialTable"><tbody><tr><td>${id}</td></tr></tbody></table>
            </form>
            ${extra}
        </section>
        <template id="sheetModules"></template>
        <!--controller:${token}--><script>
            const recordId = ${id};
            WmsSheet.listen(document, 'DOMContentLoaded', () => {
                WmsSheet.listen(document.querySelector('form'), 'submit', e => {
                    e.preventDefault();
                    window.actions.push(recordId);
                });
            });
        </script>
        <template id="sheetModulesEnd"></template>`;
    document.body.innerHTML = frame(1, '');
    window.actions = [];
    let reply, commits = 0;
    window.WMS = {api:{getResponse: async (_, options) => new Response(
        reply(options.headers['X-WMS-Sheet']), {headers:{'Content-Type':'text/html'}})}};
    for (const name of ['initDocumentEntryMode', 'insertGlobalActionBar', 'setupDetailRowSorting', 'WmsMountDocument']) {
        window[name] = () => {};
    }
    WmsSheet.bind('out_order');
    const nodes = ['#wmsDocumentPage','.wms-turn-bar','form','.row','table'].map(s => document.querySelector(s));
    const grid = nodes.at(-1);
    const previousController = {setOrder() { throw Error('不得操作已经脱离的列'); }};
    grid._wmsDetailColumnController = previousController;
    const turn = id => WmsSheet.turn('/out_order/'+id, 'out_order', () => commits++);
    const original = document.querySelector('input');
    original.value = '8';
    for (const invalid of [() => '<h1>登录</h1>', () => frame(2,'wrong'),
        token => frame(2,token,2), token => frame(2,token,1,'<script>window.unsafe=true</script>')]) {
        reply = invalid;
        let rejected = false;
        try { await turn(2); } catch { rejected = true; }
        check(rejected && !window.unsafe && commits === 0 && original.isConnected &&
            original.value === '8', '异常响应覆盖了未保存的输入');
        check(grid._wmsDetailColumnController === previousController, '错误响应释放了当前明细的列控制器');
    }
    for (const id of [2, 3, 2, 1]) {
        reply = token => frame(id, token);
        await turn(id);
        check(nodes.every(node => node.isConnected), '表单或表格被替换');
        check(!grid._wmsDetailColumnController, '旧明细的列控制器未随切换释放');
        check(document.querySelector('input').value === String(id), '表头未切换');
        check(document.querySelector('td').textContent === String(id), '明细未切换');
        check(document.querySelector('[name=document-revision]').content === 'rev-'+id, '版本未切换');
        document.querySelector('form').dispatchEvent(new Event('submit',{cancelable:true}));
    }
    check(commits === 4 && actions.join(',') === '2,3,2,1', '旧表单监听器仍在执行');
    reply = token => frame(7, token);
    await WmsSheet.turn('/in_order/7','in_order',()=>{});
    check(nodes[0] === document.querySelector('#wmsDocumentPage'), '跨单种丢失工作区');
    check(nodes[2] !== document.querySelector('form'), '跨单种复用了上一种表单');
    reply = token => frame(8, token)
        .replace('wmsDocumentPage','wmsLookupPage').replace('wmsDocumentBody','wmsLookupBody');
    await WmsSheet.turn('/in_order','in_order',()=>{});
    check(nodes[0] === document.querySelector('#wmsLookupPage'), '查找未复用工作区');
    check(!document.querySelector('#wmsDocumentBody'), '查找区留有上一张单据');
    reply = token => frame(9, token);
    await WmsSheet.turn('/out_order/9','out_order',()=>{});
    check(nodes[0] === document.querySelector('#wmsDocumentPage'), '查找后丢失工作区');
    document.querySelector('form').dispatchEvent(new Event('submit',{cancelable:true}));
    check(actions.join(',') === '2,3,2,1,9', '跨单种回调未正确清理');
}
"""


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(offline=True, service_workers="block")
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<body></body>"))
        page.goto("https://wms.invalid/out_order/1")
        page.add_script_tag(path=str(SCRIPT))
        page.evaluate(TEST)
        assert not errors, errors
        browser.close()
    print("Document form continuity, response guards and single submission passed.")


if __name__ == "__main__":
    main()
