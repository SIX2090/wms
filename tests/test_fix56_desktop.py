"""Desktop regressions for the 1366 x 768 field audit (December 2026)."""
import re
import subprocess
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / 'app'


def source(name):
    return (APP / name).read_text(encoding='utf-8')


def test_purchase_dimension_switch_keeps_only_compatible_filters():
    page = source('templates/report_view.html')
    binding = re.search(r"document\.querySelectorAll\('[^']*\[data-purchase-view\]'\)\.forEach\(link => \{.*?\n\}\);", page, re.S)
    assert binding, '采购维度缺少筛选切换处理'
    block = binding.group()
    script = """
const assert = require('assert');
let clicked, destination;
const link = { href: 'http://test/report/view/supplier_purchase_summary?from=purchase_report',
    addEventListener(name, fn) { clicked=fn; } };
const document = {querySelectorAll(){return [link]}};
const window = {location: {href:'http://test/report/view/purchase_order_execution', search:'?embedded=1',
    assign(url){destination=new URL(url)}}};
const buildParams=()=>new URLSearchParams('warehouse_id=3&material_code=A%26B&supplier=S1&status=partial&hide_zero=1&contract_no=HT&start_date=2026-12-01&page=5&sort_field=bad&csrf_token=secret');
""" + block + """
clicked({preventDefault(){},stopPropagation(){}});
assert.deepStrictEqual(Object.fromEntries(destination.searchParams),
 {warehouse_id:'3',material_code:'A&B',supplier:'S1',status:'partial',hide_zero:'1',contract_no:'HT',start_date:'2026-12-01',embedded:'1',from:'purchase_report'});
"""
    subprocess.run(['node', '-e', script], check=True)
    assert page.count('data-purchase-view=') == 5


def test_picker_prefers_available_space_below_first_row():
    script = """
const assert=require('assert');
const window={innerHeight:652,innerWidth:1116,addEventListener(){},getComputedStyle(){return {minWidth:'320px'}}};
const document={addEventListener(){}};
""" + source('static/js/dropdown-position.js') + """
let input={getBoundingClientRect(){return {top:410,bottom:440,width:120,left:200}}};
let menu={style:{}};
window.WMS.positionDropdown(input,menu);
assert.equal(menu.style.top,'445px');
assert.equal(menu.style.maxHeight,'199px');
"""
    subprocess.run(['node', '-e', script], check=True)


def test_desktop_focused_tab_and_entry_controls():
    js = source('static/js/app.js')
    assert 'activeTab.button.scrollIntoView' in js
    css = source('static/css/custom.css')
    assert re.search(r'body\.embedded-page \.page-header \[data-wms-back\][^{]*\{\s*display: inline-flex', css)
    assert 'scroll-padding-bottom' in css
    assert 'overflow: clip' in source('static/css/shell.css')


def test_transfer_filter_applies_to_query_export_and_pager():
    routes = source('routes/transfer.py')
    assert routes.count('TransferOrder.from_warehouse == warehouse') == 2
    assert routes.count('TransferOrder.to_warehouse == warehouse') == 2
    page = source('templates/transfer.html')
    assert 'name="warehouse"' in page
    assert "'warehouse': filters.warehouse" in page
    assert 'warehouse={{ filters.warehouse|urlencode }}' in page


def test_archive_validation_and_empty_state():
    for name in ['warehouse', 'department']:
        js = source('static/js/pages/' + name + '.js')
        for action in ['submitAdd', 'submitEdit']:
            fn = js.split('function ' + action + '()', 1)[1].split('\n}', 1)[0]
            assert fn.index('reportValidity()') < fn.index('new FormData(form)')
    assert '没有符合筛选条件的合同' in source('templates/contract.html')
    assert '历史角色' in source('templates/user.html').split('全部角色')[1].split('</select>')[0]



def test_legacy_urls_use_current_authenticated_views():
    stock = source('routes/opening_stock.py')
    assert "@app.route('/opening_stock/list')\n    @app.route('/opening_stock')\n    @login_required" in stock
    reports = source('routes/report.py').split('def report_view(report_type):', 1)[1]
    assert "if report_type == 'stock_ledger':\n            report_type = 'ledger'" in reports
    assert reports.index("'stock_ledger'") < reports.index('_get_report_definition(report_type,')


def test_all_stock_entry_paths_offer_a_return_after_save():
    toolbar = source('templates/_other_order_toolbar.html')
    assert 'data-wms-back' in toolbar and '返回列表' in toolbar
    assert toolbar.count('data-action="save-and-new"') == 1
    for name in ('static/js/pages/in-order-add.js', 'static/js/pages/out-order-add.js'):
        script = source(name)
        assert re.search(r"if \(action === 'save-and-new'\) \{\s*submitForm\(true, true\)", script)
        assert '.other-order-toolbar [data-action="save-and-new"]' in script
    assert 'data-wms-save-new' in source('templates/out_order_add.html').split('data-wms-save-complete="requisition"', 1)[1].split('{% else %}')[0]


def test_archive_selected_count_ignores_disabled_records():
    for name in ('customer', 'warehouse', 'supplier'):
        page = source('templates/' + name + '.html')
        assert 'data-selection-count aria-live="polite"' in page
        assert '批量导入向导' in page
    assert "table.querySelectorAll('.check-item:checked:not(:disabled)')" in source('static/js/app.js')


def test_workspace_starts_when_phone_becomes_desktop():
    script = source('static/js/app.js')
    start = script.index('function startWorkspace()')
    end = script.index('else startWorkspace();', start) + len('else startWorkspace();')
    block = script[start:end]
    subprocess.run(['node', '-e', """
const assert = require('assert');
let listener, mobile=true, starts=0;
const window={addEventListener(k,f){listener=f},removeEventListener(k,f){assert.equal(f,listener);listener=null},
              WmsTabs:{restore(){starts++}}};
const enableMultiOpenMenus=()=>{}, isMobileViewport=()=>mobile, setTimeout=f=>f();
""" + block + """
listener(); assert.equal(starts,0);
mobile=false; listener(); assert.equal(starts,1); assert.equal(listener,null);
"""], check=True)


def test_order_tables_preserve_explicit_widths_and_summary_precision():
    script = source('static/js/table-enhancements.js')
    assert "if (!width && ['purchaseRequestTable', 'purchaseOrderTable', 'inOrderTable', 'outOrderTable']" in script
    assert "field === 'request_no'" in script
    assert 'summary.pending_receipt_qty|quantity(2)' in source('templates/purchase_order.html')


def test_request_actions_wait_for_initial_items():
    request = source('templates/purchase_request_add.html')
    assert request.count('inert data-entry-init') == 2
    setup = request.split(";(globalThis.WmsSheet?.events(document) || document).addEventListener('DOMContentLoaded'", 1)[1]
    assert setup.index('initialItems.forEach') < setup.index('button.inert = false')
    assert setup.index('i < 30') < setup.index('button.inert = false')


def test_stock_after_sales_shows_the_actual_warehouse_balance():
    for file in ['static/js/pages/in-order-add.js', 'static/js/pages/out-order-add.js',
                 'templates/in_order_detail.html', 'templates/out_order_detail.html',
                 'templates/sales_order_add.html', 'templates/sales_order_edit.html']:
        body = source(file)
        start = body.index('var formatStock = function' if 'var formatStock = function' in body else 'function formatStock(')
        fn = body[start:body.index('}', body.index("'0.00'", start)) + 1]
        subprocess.run(['node', '-e', fn + """;
const assert = require('assert');
assert.equal(formatStock(8.765), '8.765');
assert.equal(formatStock(0.0001), '0.0001');
assert.equal(formatStock(2), '2.00');
"""], check=True)
    assert 'wh_stock|quantity(2)' in source('templates/stock_query.html')
    for suffix in ('add', 'edit'):
        assert 'class="form-control qty" type="number" min="0.01" step="0.01"' in source('templates/sales_order_' + suffix + '.html')
