// Ordinary same-family list clicks stay in this tab. Explicit new tabs and linked
// records from another module retain their normal handling.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const read = name => fs.readFileSync(__dirname + '/../app/static/js/' + name, 'utf8');
const app = read('app.js');
const registry = app.slice(app.indexOf('const WMS_ACTION_MODULES ='), app.indexOf('function getCurrentRecordId()'));
const code = new vm.Script(registry + '\n' + read('document-browse.js'));
function click(list, href, options={}) {
    const location = new URL(list, 'https://fixture.invalid');
    let actual;
    location.assign = value => { actual = value; };
    let handler;
    const ctx = {URL, URLSearchParams, location, preserveEmbeddedUrl:url => url,
        document:{querySelector:()=>null, addEventListener(type,fn){if(type==='click') handler=fn;}}};
    ctx.window = ctx;
    code.runInNewContext(ctx);
    const link = {href:new URL(href,location).href,
        hasAttribute:name=>name==='data-sheet-edit' && options.edit, closest:()=>null};
    handler?.({button:0,target:{closest:()=>link},preventDefault(){this.defaultPrevented=true;},...options});
    return actual;
}
for (const root of ['transfer','adjustment','check','bom','requisition','opening_stock','in_order','out_order',
    'after_sale_out','purchase_order','purchase_request','sales','sales/quotes','sales/shipments','work_order',
    'subcontract','subcontract_issue','subcontract_receive','mrp']) {
    const target = '/' + root + '/7?from_list=%2F' + encodeURIComponent(root) + '&full=1';
    assert.equal(click('/'+root, target),target);
    assert.equal(click('/'+root, target, {ctrlKey:true}),undefined);
    assert.equal(click('/'+root, target, {button:1}),undefined);
    assert.equal(click('/'+root, '/'+root+'/7/print'),undefined);
}
for (const [source,target] of [['/other_out_order','/out_order/7'],['/other_in_order','/in_order/7'],
    ['/subcontract/issue','/subcontract_issue/7?full=1'],['/opening_stock/list','/opening_stock/7'],
    ['/sales/quotes','/sales/quotes/new'],['/transfer','/transfer/add'],['/sales','/sales/7/edit']]) {
    assert.equal(click(source,target),target);
}
for (const target of ['/check/7','/transfer/1/export','https://other.invalid/transfer/7']) {
    assert.equal(click('/transfer',target),undefined);
}
for (const root of ['in_order','adjustment','check','transfer','bom','requisition']) {
    const href='/'+root+'/7?from_list=%2F'+root;
    assert.equal(click('/'+root,href,{edit:true}),href+'&mode=edit');
    assert.equal(click('/'+root,href),href);
}
