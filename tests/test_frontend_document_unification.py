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
    assert 'WmsSalesOrderShared.attachDocumentGrid' in add_src
    assert 'WmsSalesOrderShared.attachDocumentGrid' in edit_src
    assert 'WmsSalesOrderShared.attachDocumentDraft' in add_src
    assert 'WmsSalesOrderShared.attachDocumentDraft' in edit_src
    # 编辑页复用父模板 sales_entry_actions，不再重复定义按钮栏
    assert '{% block sales_entry_actions %}' not in edit_src
    # 两页通过统一 data-prices 契约与共享模块隐藏价格列，避免模板分裂与内联样式漂移
    assert 'data-prices="{{ \'1\' if price_dimension_enabled else \'0\' }}"' in add_src
    assert 'applyPriceVisibility' in shared_js.read_text(encoding='utf-8')


def test_sheet_managed_documents_have_no_bare_navigation_settimeout():
    bare_re = re.compile(r'(?<![.\w])setTimeout\(')
    offenders = []
    for path in SHEET_MANAGED_DOCS:
        for line_no, line in enumerate(path.read_text(encoding='utf-8').splitlines(), start=1):
            if bare_re.search(line) and any(k in line for k in ('location.', 'reload', 'href', 'window.location')):
                offenders.append(f'{path.relative_to(ROOT)}:{line_no}: {line.strip()}')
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
let gridCalls = 0, draftCalls = 0, colCalls = 0;
const ctx = {
    window: null,
    setupDynamicDetailColumnControls(opts) { colCalls++; return { opts }; },
    WMS: {
        DocumentGrid: {
            createMaterialLookup: () => ({ beforeMaterialLookup(){}, captureContext(){}, contextUnchanged(){ return true; }, lookupMaterials(){ return []; } }),
            attach(opts) { gridCalls++; assert.equal(opts.columns.length, 15); return { destroy(){} }; }
        },
        DocumentDraft: {
            attach(opts) { draftCalls++; return { opts, destroy(){} }; }
        }
    }
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(payload.shared, ctx);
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
assert.equal(colCalls, 1);
assert.equal(gridCalls, 1);
assert.equal(draftCalls, 1);
assert.ok(ctx.salesOrderColumnController);
assert.ok(ctx.salesOrderDocumentGrid);
assert.ok(ctx.salesOrderDraftGuard);
'''
    res = subprocess.run(
        [node, '-e', script],
        input=json.dumps({'shared': shared_src}),
        text=True, capture_output=True, timeout=15,
    )
    assert res.returncode == 0, res.stderr
