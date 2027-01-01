"""阶段二前端单据统一性回归测试：销售双表单共用共享模块、单据翻单页无裸导航 setTimeout、WmsSheet 卸载清理验证。"""
import json
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TPL_DIR = ROOT / 'app' / 'templates'
JS_DIR = ROOT / 'app' / 'static' / 'js'

SHEET_MANAGED_DOCS = [
    TPL_DIR / 'document_table_form.html',
    TPL_DIR / 'in_order_detail.html',
    TPL_DIR / 'out_order_detail.html',
    TPL_DIR / 'sales_order_add.html',
    TPL_DIR / 'sales_order_edit.html',
    TPL_DIR / 'sales_order_detail.html',
    TPL_DIR / 'purchase_order_add.html',
    TPL_DIR / 'purchase_order_detail.html',
    TPL_DIR / 'purchase_request_add.html',
    TPL_DIR / 'subcontract.html',
    TPL_DIR / 'subcontract_detail.html',
    TPL_DIR / 'subcontract_issue.html',
    TPL_DIR / 'subcontract_receive.html',
    TPL_DIR / 'after_sale_out_add.html',
    TPL_DIR / 'after_sale_out_detail.html',
    TPL_DIR / 'adjustment_add.html',
    JS_DIR / 'pages' / 'opening-stock.js',
]


def test_sales_order_add_and_edit_share_single_form_and_shared_js():
    add_src = (TPL_DIR / 'sales_order_add.html').read_text(encoding='utf-8')
    edit_src = (TPL_DIR / 'sales_order_edit.html').read_text(encoding='utf-8')
    shared_js = JS_DIR / 'pages' / 'sales-order-shared.js'

    assert shared_js.is_file(), '缺少共用模块 sales-order-shared.js'
    assert 'js/pages/sales-order-shared.js' in add_src
    assert 'js/pages/sales-order-shared.js' in edit_src
    assert 'WmsSalesOrderShared.attachColumnControls' in add_src
    assert 'WmsSalesOrderShared.attachColumnControls' in edit_src
    assert 'WmsSalesOrderShared.buildGridOptions' in add_src
    assert 'WmsSalesOrderShared.buildGridOptions' in edit_src
    assert 'WmsSalesOrderShared.buildDraftOptions' in add_src
    assert 'WmsSalesOrderShared.buildDraftOptions' in edit_src
    # 编辑页通过 super() 复用父模板 sales_entry_actions，不再重复定义按钮 HTML
    assert '{{ super() }}' in edit_src and 'id="batchAddBtn"' not in edit_src
    # 两页通过统一 data-prices 契约与共享模块隐藏价格列，避免模板分裂与内联样式漂移
    assert 'data-prices="{{ \'1\' if price_dimension_enabled else \'0\' }}"' in add_src
    assert 'applyPriceVisibility' in shared_js.read_text(encoding='utf-8')


def test_sheet_managed_documents_have_no_bare_navigation_settimeout():
    bare_re = re.compile(r'(?<![.\w])setTimeout\(')
    # Include multi-line callbacks, stopping at their own delay argument.
    callback_re = re.compile(
        r'(?<![.\w])setTimeout\s*\(\s*(?:function\s*\(\s*\)|\(\s*\)\s*=>)\s*'
        r'\{(.*?)\}\s*,\s*\w+\s*\)', re.DOTALL,
    )
    offenders = []
    for path in SHEET_MANAGED_DOCS:
        source = path.read_text(encoding='utf-8')
        for line_no, line in enumerate(source.splitlines(), start=1):
            if bare_re.search(line) and any(k in line for k in ('location.', 'reload', 'href', 'window.location')):
                offenders.append(f'{path.relative_to(ROOT)}:{line_no}: {line.strip()}')
        for match in callback_re.finditer(source):
            if '\n' in match[0] and re.search(r'\b(?:location\.|WmsTabs\b)', match[1]):
                line_no = source.count('\n', 0, match.start()) + 1
                offenders.append(f'{path.relative_to(ROOT)}:{line_no}: 多行导航回调')
    assert offenders == [], f'单据翻单页存在未托管的裸导航 setTimeout: {offenders}'


def test_wms_sheet_timeout_and_sales_shared_runtime_cleanup():
    node = shutil.which('node')
    assert node, '需要 node 运行时验证 WmsSheet.timeout 清理与 sales-order-shared.js'
    shared_src = (JS_DIR / 'pages' / 'sales-order-shared.js').read_text(encoding='utf-8')
    sheet_src = (JS_DIR / 'document-sheet.js').read_text(encoding='utf-8')
    assert 'salesOrderColumnController = null' in sheet_src
    assert 'salesOrderDraftGuard = null' in sheet_src
    assert 'salesOrderEditDraftGuard = null' in sheet_src
    assert 'sales-order-shared' in sheet_src

    script = r'''
const vm = require('vm'), assert = require('assert/strict');
const fs = require('fs');
const payload = JSON.parse(fs.readFileSync(0, 'utf8'));
let gridCalls = 0, draftCalls = 0, colCalls = 0, gridDestroyed = 0, draftDestroyed = 0;

function makeEl(id = '', dataset = {}) {
    return {
        id, tagName: 'DIV', dataset: { ...dataset }, attributes: [], childNodes: [],
        nextElementSibling: null, className: '', inert: false, scrollTop: 0,
        removeAttribute() {}, setAttribute() {}, remove() {}, before() {}, append() {},
        replaceChildren() {}, replaceWith() {}, querySelector() { return null; },
        querySelectorAll() { return []; }, hasAttribute() { return false; },
        matches() { return false; }, contains() { return false; },
    };
}
const pageEl = makeEl('wmsDocumentPage', { sheetOwner: 'u1', role: 'admin' });
const bodyEl = makeEl('wmsDocumentBody', {});
const revMeta = makeEl('rev');
const modulesEnd = makeEl('sheetModulesEnd');
const stylesEnd = makeEl('sheetStylesEnd');
const byId = {
    wmsDocumentPage: pageEl, wmsDocumentBody: bodyEl,
    sheetModulesEnd: modulesEnd, sheetStylesEnd: stylesEnd,
};
const ctx = {
    window: null, globalThis: null, console, setTimeout, clearTimeout, setInterval, clearInterval,
    AbortController, URL, Event: class Event { constructor(t) { this.type = t; } },
    Node: { COMMENT_NODE: 8, TEXT_NODE: 3 },
    Uint32Array,
    crypto: { getRandomValues(arr) { arr.fill(0xabc); return arr; } },
    location: { origin: 'http://wms.offline.local', href: 'http://wms.offline.local/sales/add' },
    history: { state: {}, replaceState() {} },
    scrollTo() {},
    initDocumentEntryMode() {},
    insertGlobalActionBar() {},
    setupDetailRowSorting() {},
    WmsMountDocument() {},
    document: {
        body: { className: '' },
        documentElement: { dataset: {} },
        head: { append() {} },
        getElementById(id) { return byId[id] || null; },
        querySelector(sel) {
            if (sel.startsWith('#')) return byId[sel.slice(1)] || null;
            if (sel === 'meta[name="document-revision"]') return revMeta;
            return null;
        },
        querySelectorAll() { return []; },
        createElement() { return makeEl(); },
    },
    DOMParser: class DOMParser {
        parseFromString(html) {
            const m = /data-sheet-token="([^"]+)"/.exec(html);
            const tok = m ? m[1] : '';
            const incPage = makeEl('wmsDocumentPage', { sheetToken: tok, sheetOwner: 'u1', role: 'admin' });
            const incBody = makeEl('wmsDocumentBody', {});
            const incEnd = makeEl('sheetModulesEnd');
            const incRev = makeEl('rev2');
            const map = { wmsDocumentPage: incPage, wmsDocumentBody: incBody, sheetModulesEnd: incEnd };
            return {
                scripts: [],
                body: { className: 'sheet-next' },
                documentElement: { dataset: {} },
                querySelector(sel) {
                    if (sel.startsWith('#')) return map[sel.slice(1)] || null;
                    if (sel === 'meta[name="document-revision"]') return incRev;
                    return null;
                },
            };
        }
    },
    setupDynamicDetailColumnControls(opts) { colCalls++; return { opts }; },
    WMS: {
        api: {
            async getResponse(_u, opts) {
                const tok = opts.headers['X-WMS-Sheet'];
                return {
                    redirected: false,
                    headers: { get(k) { return k.toLowerCase() === 'content-type' ? 'text/html' : null; } },
                    async text() { return `<div id="wmsDocumentPage" data-sheet-token="${tok}"></div>`; },
                };
            },
        },
        DocumentGrid: {
            createMaterialLookup: () => ({ beforeMaterialLookup(){}, captureContext(){}, contextUnchanged(){ return true; }, lookupMaterials(){ return []; } }),
            attach(opts) {
                gridCalls++;
                assert.deepEqual(Array.from(opts.columns, col => col.key), [
                    'material_code', 'material_name', 'spec', 'unit', 'quantity', 'price', 'tax_rate',
                    'untaxed', 'tax', 'included', 'batch_no', 'serial_no', 'contract_no',
                    'project_name', 'line_delivery', 'remark'
                ]);
                assert.equal(opts.columns[14].type, 'date');
                return { destroy(){ gridDestroyed++; } };
            }
        },
        DocumentDraft: {
            attach(opts) { draftCalls++; return { opts, destroy(){ draftDestroyed++; } }; }
        }
    }
};
ctx.window = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(payload.sheet, ctx);
vm.runInContext(payload.shared, ctx);
assert.ok(ctx.WmsSheet);
assert.ok(ctx.WmsSalesOrderShared);

ctx.WmsSalesOrderShared.attachColumnControls();
ctx.WmsSalesOrderShared.attachDocumentGrid({
    body: { contains(){ return false; }, querySelectorAll(){ return []; } },
    materials: [], addRow(){}, renumber(){}, recalcRow(){}, recalc(){}, fillRow(){}, findMaterial(){}, rememberRecent(){}
});
ctx.WmsSalesOrderShared.attachDocumentDraft({
    scope: 'sales_order:new:priced', guardKey: 'salesOrderDraftGuard',
    addRow(){}, renumber(){}, recalcRow(){}, recalc(){}, fillRow(){}, findMaterial(){}
});
ctx.WMS.activeDocumentDraft = ctx.salesOrderDraftGuard;
assert.equal(colCalls, 1);
assert.equal(gridCalls, 1);
assert.equal(draftCalls, 1);
assert.ok(ctx.salesOrderColumnController);
assert.ok(ctx.salesOrderDocumentGrid);
assert.ok(ctx.salesOrderDraftGuard);

(async () => {
    let leakedFired = 0;
    ctx.WmsSheet.timeout(() => { leakedFired++; }, 25);
    const turned = await ctx.WmsSheet.turn('/sales/edit/10', 'sales', () => {});
    assert.equal(turned, true);
    assert.equal(ctx.salesOrderColumnController, null);
    assert.equal(ctx.salesOrderDocumentGrid, null);
    assert.equal(ctx.salesOrderDraftGuard, null);
    assert.equal(ctx.salesOrderEditDraftGuard, null);
    assert.equal(gridDestroyed, 1);
    assert.equal(draftDestroyed, 1);
    await new Promise(r => setTimeout(r, 70));
    assert.equal(leakedFired, 0, 'WmsSheet.turn 触发 unload 后挂起的托管定时器不得再执行');
})().catch(err => { console.error(err); process.exit(1); });
'''
    res = subprocess.run(
        [node, '-e', script],
        input=json.dumps({'shared': shared_src, 'sheet': sheet_src}),
        text=True, capture_output=True, timeout=15,
    )
    assert res.returncode == 0, res.stderr


def test_bulk_mutating_microtask_order_and_first_row_purpose_preserved():
    """验证批量粘贴微任务释放 _wmsBulkMutating 严格排在 appendChild 之后，且入库快速路径保留首行用途回填。"""
    in_js = (JS_DIR / 'pages' / 'in-order-add.js').read_text(encoding='utf-8')
    from tests.frontend_page_source import page_source
    out_tpl = page_source(TPL_DIR / 'out_order_add.html')

    for name, src in [('in-order-add.js', in_js), ('out_order_add.html', out_tpl)]:
        pos_true = src.find('table._wmsBulkMutating = true;')
        pos_append = src.find('tbody.appendChild(batch.fragment);', pos_true)
        pos_false = src.find('table._wmsBulkMutating = false;', pos_true)
        assert pos_true > 0 and pos_append > pos_true and pos_false > pos_append, (
            f'{name}: _wmsBulkMutating 复位微任务必须排在 tbody.appendChild(batch.fragment) 之后'
        )

    assert 'if (successCount === 0 && typeof fillPurposeFromMaterial === \'function\')' in in_js
