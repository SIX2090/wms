'use strict';
// Exercise the shipped browsing controller with no network or browser storage.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const code = fs.readFileSync(path.resolve(__dirname, '../app/static/js/document-browse.js'), 'utf8');
const origin = 'https://wms.invalid';
function load(address, referrer = '', scratch = {}) {
    const location = new URL(address, origin);
    let target;
    location.replace = url => { target = new URL(url, origin); };
    const sandbox = {
        URL, URLSearchParams, location, history:{}, addEventListener() {},
        document:{
            referrer,
            querySelector(selector) {
                if (selector === '#wmsDocumentPage') return {};
                return selector.startsWith('#pasteModal') ? (scratch.paste || null) : null;
            },
            querySelectorAll(selector) {
                return selector.includes('input[type=file]') ? (scratch.files || []) : [];
            }
        },
        WMS_ACTION_MODULES:{
            check:{navigator:true, addUrl:'/check/add'},
            sales:{navigator:true, addUrl:'/sales/add'},
            requisition:{navigator:true, addUrl:'/requisition/add'},
            in_order:{navigator:true, addUrl:'/in_order/add'},
            out_order:{navigator:true, addUrl:'/out_order/add'}
        },
        getDocumentBusinessType:() => '领料单',
        getDocumentDetailUrl:(mod,id,row) => row?.url || mod.listUrl + '/' + id,
        preserveEmbeddedUrl:url => url
    };
    sandbox.window = sandbox;
    vm.runInNewContext(code, sandbox);
    const controller = sandbox.WmsDocumentBrowse;
    return {controller, params:(...args) => new URL(controller.query(...args), origin).searchParams,
        target:() => target};
}

const list = '/out_order?page=7&warehouse_id=2&order=desc&sort=date&search=a%26b';
const detail = load('/out_order/91', origin + list);
assert.equal(detail.params().get('current_id'), '91');
assert.equal(detail.params().get('search'), 'a&b');
assert.equal(detail.params().get('page'), null);
assert.equal(detail.params().get('nav_list'), '1');
assert.equal(detail.params('件', 3).get('nav_page'), '3');
detail.controller.open(17, null, '件');
assert.equal(detail.target().searchParams.get('from_list'), list);
const next = load(detail.target());
assert.equal(next.params().get('nav_q'), '件');
assert.equal(next.params().get('warehouse_id'), '2');
assert.equal(next.params().get('order'), 'desc');
assert.equal(next.params('').has('nav_q'), false);
next.controller.open(91, {url:'https://outside.invalid/out_order/91'});
assert.equal(next.target(), undefined);

const blank = load('/out_order/add?warehouse_id=2', origin + list);
assert.equal(blank.params().get('nav_scope'), '1');
blank.controller.open(91);
assert.equal(blank.target().searchParams.get('nav_new'), '/out_order/add');
assert.equal(blank.target().searchParams.get('nav_wh'), '2');
assert.equal(load('/out_order/add?order_id=37').params().get('current_id'), '37');
assert.equal(load('/sales/returns/new?shipment_id=14').params().get('current_id'), null);
assert.equal(load('/sales/returns/new?order_id=91').params().get('current_id'), '91');
assert.equal(load('/sales/shipments/new?source_id=91').params().get('current_id'), null);
const dated = load('/sales/shipments/91', origin + '/sales/shipments?start=2026-12-22&end=2026-12-23&pending_fee=1');
assert.equal(dated.params().get('start'), '2026-12-22');
assert.equal(dated.params().get('end'), '2026-12-23');
assert.equal(dated.params().get('pending_fee'), '1');
assert.equal(load('/sales/quotes/87').controller.key, 'sales_quote');
assert.equal(load('/other_in_order/add').params().get('business_type'), '其他入库');
assert.equal(load('/out_order/1?from_list=https://example.org/out_order').params().has('nav_list'), false);
assert.equal(load('/out_order/1/print').controller, undefined);
assert.equal(load('/out_order').controller, undefined);

// Pending editable clipboard/file data is protected even before entering the form.
const visible = () => [1];
const hidden = () => [];
assert.equal(load('/out_order/add').controller.hasUnsavedChanges(),false);
assert.equal(load('/out_order/add','',{paste:{value:'A001\t2',getClientRects:visible}}).controller.hasUnsavedChanges(),true);
assert.equal(load('/out_order/add','',{paste:{value:'A001\t2',getClientRects:hidden}}).controller.hasUnsavedChanges(),false);
assert.equal(load('/in_order/add','',{files:[{files:[{}],getClientRects:visible}]}).controller.hasUnsavedChanges(),true);
assert.equal(load('/in_order/add','',{files:[{files:[],getClientRects:visible}]}).controller.hasUnsavedChanges(),false);

// The original work order picking URL still renders a form, while /requisition is a list.
for (const path of ['/production_requisition', '/production_requisition/add']) {
    const old = load(path + '?warehouse_id=2&embedded=1');
    assert.equal(old.controller?.key, 'requisition');
    assert.equal(old.controller.query(), load('/requisition/add?warehouse_id=2').controller.query());
}
assert.equal(load('/requisition').controller, undefined);

for (const path of ['/inventory_check', '/inventory_check/add']) {
    const old = load(path + '?warehouse_id=2&embedded=1');
    assert.equal(old.controller?.key, 'check');
    assert.equal(old.controller.query(), load('/check/add?warehouse_id=2').controller.query());
}
assert.equal(load('/check').controller, undefined);
assert.equal(load('/sales/1/amend').controller, undefined);
assert.equal(load('/sales/1/edit').controller.key, 'sales');
