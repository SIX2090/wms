'use strict';
// BUG-2026-12-27-001. Exercise the shipped callbacks and the actual WmsSheet
// lifetime. The clock and the transport are deterministic, without a server.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = file => fs.readFileSync(path.join(__dirname, '../app', file), 'utf8');
const lists = {
    'templates/adjustment.html':6, 'templates/base.html':2, 'templates/check.html':7,
    'templates/opening_stock_list.html':2, 'templates/purchase_order.html':5,
    'templates/purchase_request.html':9, 'templates/requisition.html':4,
    'templates/sales_order.html':2, 'templates/transfer.html':4,
    'static/js/pages/after-sale-out-list.js':2, 'static/js/pages/in-order-list.js':4,
    'static/js/pages/out-order-list.js':4, 'static/js/app.js':1, 'static/js/excel-import-export.js':1,
};
const callbacks = [];
for (const [file,count] of Object.entries(lists)) {
    const source = read(file);
    const timers = source.match(/(?:\bsetTimeout|\(globalThis\.WmsSheet\?\.timeout \|\| setTimeout\))\((?:function\(\)|\(\) =>)\s*\{?\s*(?:window\.)?location\.(?:href|reload)[^;]*?(?:;\s*\})?,\s*(?:\w+ \? \d+ : )?\d+\);/g) || [];
    assert.equal(timers.length,count,file);
    callbacks.push(...timers.map(code => new vm.Script(code, {filename:file})));
}

const timers = new Map();
let sequence = 0, navigations = 0, imports = 0, shown = 0;
const lookup = (sheetToken='') => ({
    id:'wmsLookupPage', dataset:{sheetOwner:'synthetic',role:'admin',sheetToken}, attributes:[],
    childNodes:[], querySelector:()=>null, querySelectorAll:()=>[], replaceChildren(){},
});
function view(token) {
    const nodes = {wmsLookupPage:lookup(token), wmsLookupBody:lookup(), sheetModulesEnd:lookup()};
    return {
        scripts:[], body:{}, documentElement:{dataset:{}}, querySelectorAll:()=>[],
        getElementById:id => nodes[id] || null,
        querySelector:s => s==='meta[name="document-revision"]' ? lookup() : nodes[s.slice(1)] || null,
        nodes,
    };
}
const document = view();
document.body.insertAdjacentHTML = () => {
    document.nodes.cbGlobalImportModal = {remove(){delete document.nodes.cbGlobalImportModal;}};
    document.nodes.cbGlobalImportFile = {files:[new Blob(['synthetic'])]};
    document.nodes.cbGlobalImportSubmit = {addEventListener(event,fn){this[event]=fn;}};
};
const ctx = vm.createContext({
    document, URL, AbortController, FormData, Event, crypto:require('node:crypto').webcrypto,
    history:{replaceState(){}}, initDocumentEntryMode(){}, insertGlobalActionBar(){},
    setupDetailRowSorting(){}, scrollTo(){}, showToast(){},
    bootstrap:{Modal:class {show(){shown++;} hide(){}}},
    location:{origin:'https://fixture.invalid', reload(){navigations++;}, set href(value){navigations++;}},
    setTimeout(fn,ms){timers.set(++sequence,{fn,ms});return sequence;},
    clearTimeout(id){timers.delete(id);},
    DOMParser:class {parseFromString(token){return view(token);}},
    WMS:{api:{
        async getResponse(url,opts){
            return {headers:{get:()=>'text/html'},text:async()=>opts.headers['X-WMS-Sheet']};
        },
        async postRaw(){imports++;return {status:'success'};},
    }},
    data:{id:37}, d:{id:37}, continueUrl:'/requisition/add', isPartial:false, hasConflicts:false,
});
ctx.window = ctx;
function schedule() {
    for (const script of callbacks) script.runInContext(ctx);
    assert.equal(timers.size,53);
    return Array.from(timers.values(),t=>t.ms);
}
function fire() {
    for (const {fn} of timers.values()) fn();
    timers.clear();
}
async function run() {
    const delays = schedule(); // No workspace on ordinary pages.
    fire();
    assert.equal(navigations,53);
    vm.runInContext(read('static/js/document-sheet.js'),ctx);
    assert.deepEqual(schedule(),delays);
    fire();
    assert.equal(navigations,106,'a user who stays on the list still receives the result');
    ctx.isPartial = ctx.hasConflicts = true;
    assert.equal(schedule().filter(ms=>ms===2200).length,3);
    assert.equal(await ctx.WmsSheet.turn('/check','check',()=>{}),true);
    fire();
    assert.equal(navigations,106,'the previous list must never navigate the next page');

    const app = read('static/js/app.js');
    vm.runInContext(app.slice(app.indexOf('function showImportModalForModule('),app.indexOf('function openSettings(')),ctx);
    const config = {key:'sales',importUrl:'/sales/import'};
    ctx.showImportModalForModule(config);
    await document.nodes.cbGlobalImportSubmit.click();
    await document.nodes.cbGlobalImportSubmit.click();
    ctx.showImportModalForModule(config);
    assert.deepEqual([imports,shown,timers.size],[1,1,1],'keep the duplicate submit lock until unload');
    await ctx.WmsSheet.turn('/sales','sales',()=>{});
    fire();
    assert.equal(navigations,106);
    ctx.showImportModalForModule(config);
    assert.equal(shown,2,'a new sheet can import again');
}
run().catch(error=>{console.error(error); process.exitCode=1;});
