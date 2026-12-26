'use strict';
// Compare Flask's registered endpoints to the toolbar, sheet and workspace controllers.
// No service is started here. A synthetic number replaces each dynamic id.
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.resolve(__dirname, '../app/static/js');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const app = read('app.js');
const registry = app.slice(app.indexOf('const WMS_ACTION_MODULES ='), app.indexOf('function getCurrentRecordId()'));
const ctx = {window:{location:{}}};
vm.runInNewContext(registry + '\nthis.modules = WMS_ACTION_MODULES;', ctx);
const browse = new vm.Script(read('document-browse.js'));
const sheet = {dataset:{}};
const workspace = {URL, location:new URL('https://fixture.invalid/'), document:{
    addEventListener(){}, getElementById:id => id === 'wmsDocumentPage' ? sheet : null
}};
workspace.window = workspace;
vm.runInNewContext(read('document-workspace.js'), workspace);
const {match, keepsMenu} = workspace.WmsWorkspace;
const sheets = {
    adjustment:'adjustment_detail adjustment_add_page', bom:'bom_detail bom_add_page',
    after_sale_out:'after_sale_out_detail after_sale_out_edit_page after_sale_out_add_page',
    check:'check_detail check_legacy_page', in_order:'in_order_detail in_order_add_page sales_return_new',
    mrp:'mrp_detail', opening_stock:'opening_stock_doc_detail opening_stock_doc_add',
    out_order:'out_order_detail out_order_add_page', requisition:'requisition_detail requisition_legacy_page',
    purchase_order:'purchase_order_detail purchase_order_edit_page purchase_order_add_page',
    purchase_request:'purchase_request_detail purchase_request_edit_page purchase_request_add_page',
    sales:'sales_order_detail sales_order_edit_page sales_order_add_page',
    sales_quote:'sales_quote_detail', sales_shipment:'sales_shipment_form',
    subcontract:'subcontract_detail', subcontract_issue:'subcontract_issue_detail_fragment',
    subcontract_receive:'subcontract_receive_detail_fragment', transfer:'transfer_detail transfer_add_page',
    work_order:'work_order_detail work_order_add_page'
};
const owner = new Map(Object.entries(sheets).flatMap(([k,v])=>v.split(' ').map(name=>[name,k])));
const delegated = new Set(['subcontract_list','subcontract_issue_list','subcontract_receive_list']);
// A shared in/out URL must retain only the currently mounted business type.
const menus = {
    in_order: {'采购入库':'/in_order?type=purchase_in','产品入库':'/in_order?type=product_in',
        '其他入库':'/other_in_order','销售退货入库':'/in_order?type=sales_return'},
    out_order: {'领料单':'/out_order?type=requisition','销售出库':'/sales/outbound_selection',
        '其他出库':'/other_out_order','采购退货出库':'/out_order?type=purchase_return'},
};
function probe(address,hasForm) {
    const box = {URL,URLSearchParams, location:new URL(address,'https://fixture.invalid'),
        WMS_ACTION_MODULES:ctx.modules, addEventListener(){}, document:{
            querySelector:selector => selector === '#wmsDocumentPage' && hasForm ? {} : null
        }};
    box.window = box;
    browse.runInNewContext(box);
    return box.WmsDocumentBrowse?.key || '';
}
const cases = JSON.parse(fs.readFileSync(0,'utf8'));
const seen = new Set(), problems = [], report = [];
for (const [rule, endpoint] of cases) {
    seen.add(endpoint);
    const url = rule.replace(/<int:[^>]*>/g,'37').replace(/<[^>]*>/g,'fixture');
    ctx.window.location.pathname = url;
    const matched = Object.keys(ctx.modules).filter(key=>ctx.modules[key].match.test(url));
    const mod = ctx.getWmsActionModule()?.key || '';
    const expected = owner.get(endpoint) || '';
    const key = delegated.has(endpoint) ? endpoint.slice(0,-5) : expected;
    if (key) {
        const address = delegated.has(endpoint) ? url+'?mode=new' : url;
        const embedded = address + (address.includes('?') ? '&' : '?') + 'embedded=1';
        for (const target of [address,embedded]) {
            const resolved = match(target);
            if (resolved !== key) problems.push(['workspace',target,key,resolved]);
        }
        for (const suffix of ['/print','/export','?download=1','?export=1']) {
            if (match(url+suffix)) problems.push(['workspace child',url+suffix]);
        }
    }
    const actual = probe(url+'?embedded=1',Boolean(expected));
    if (actual !== expected || probe(url,Boolean(expected)) !== expected) problems.push(['sheet',rule,expected,actual]);
    if (expected && (probe(url,false) || probe(url+'?embedded=1',false))) problems.push(['no form',rule]);
    if (matched.length>1) problems.push(['overlap',rule,matched]);
    if (mod) {
        // The line JSON endpoint is a legacy import target and never renders HTML.
        const valid = expected===mod || endpoint.endsWith('_list') ||
            ['sales_outbound_selection_page','add_material','get_opening_stock'].includes(endpoint);
        if (!valid) problems.push(['global',rule,mod]);
        if (expected && ctx.modules[mod].match.test(url+'/child')) problems.push(['prefix',rule,mod]);
    }
    const modes = [];
    if (endpoint === 'sales_return_new') {
        for (const suffix of ['?review=1','?review=1&embedded=1']) {
            if (probe(url+suffix,false)) problems.push(['review',url+suffix]);
        }
    }
    if (delegated.has(endpoint)) {
        for (const embedded of ['', '&embedded=1']) {
            const address = url+'?mode=new'+embedded;
            const allowed = probe(address,true), denied = probe(address,false);
            if (allowed!==endpoint.slice(0,-5) || denied) problems.push(['mode',address,allowed,denied]);
            modes.push([allowed,denied]);
        }
    }
    report.push([rule,endpoint,mod,expected,actual,modes]);
}
for(const name of [...owner.keys(),...delegated]) if(!seen.has(name)) problems.push(['missing endpoint',name]);
const paths = new Set(cases.map(([rule])=>rule));
for (const key of Object.keys(sheets)) {
    const list = {sales_quote:'/sales/quotes',sales_shipment:'/sales/shipments'}[key] || '/'+key;
    const choices = menus[key] || {'':list};
    workspace.WmsDocumentBrowse = {key};
    for (const [kind, target] of Object.entries(choices)) {
        sheet.dataset.kind = kind;
        const aliases = key === 'opening_stock' ? [target,'/opening_stock/list'] : [target];
        for (const url of aliases) {
            if (!paths.has(url.split('?')[0]) || !keepsMenu(url)) problems.push(['menu',key,kind,url]);
            const filtered = url + (url.includes('?') ? '&' : '?') + 'warehouse_id=37';
            if (keepsMenu(filtered)) problems.push(['filtered menu',key,kind,filtered]);
        }
        for (const other of Object.values(choices)) {
            if (other !== target && keepsMenu(other)) problems.push(['wrong business',kind,other]);
        }
    }
}
process.stdout.write(JSON.stringify({problems, report}));
