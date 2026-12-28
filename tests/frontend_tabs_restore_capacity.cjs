const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const source = fs.readFileSync(require('path').join(__dirname,'..','app','static','js','app.js'),'utf8');
const start = source.indexOf('window.WmsTabs = (function()');
const end = source.indexOf('// 下拉框刷新',start);
assert(start >= 0 && end > start);
const mobileStart = source.indexOf('function isMobileViewport()');
const mobileEnd = source.indexOf('\n}',mobileStart) + 2;
assert(mobileStart >= 0 && mobileEnd > mobileStart && mobileEnd <= start);
const script = source.slice(mobileStart,mobileEnd) + '\n' + source.slice(start,end);
const urls = ['/purchase_request/add','/purchase_order/add','/in_order/add','/out_order/add?type=purchase_return','/purchase_request','/purchase_order?view=list','/in_order?type=purchase_in','/supplier','/purchase_report','/report/view/purchase_order_execution','/report/view/supplier_purchase_summary','/report/view/material_purchase_summary','/report/view/purchase_price_analysis','/report/view/in_detail','/ai/replenishment'];
function makeRuntime(storage) {
 class Element {
   constructor(tag){this.tagName=tag;this.children=[];this.dataset={};this.classList={toggle(){},remove(){},add(){}};this.listeners={};this.style={};}
   setAttribute(k,v){this[k]=v;}
   addEventListener(k,fn){this.listeners[k]=fn;}
   appendChild(e){e.parentNode=this;this.children.push(e);}
   contains(e){return this===e||this.children.includes(e);}
   focus(){this.focused=true;}
   remove(){if(this.parentNode)this.parentNode.children=this.parentNode.children.filter(x=>x!==this);}
   querySelector(sel){if(sel==='.tab-close')return this.close||(this.close=new Element('button'));if(sel==='.tab-title')return this.titleNode||(this.titleNode=new Element('span'));return null;}
 }
 const nodes={tabBar:new Element('div'),tabFrameWrap:new Element('div')};
 const window={matchMedia(query){assert.equal(query,'(max-width: 768px)');return {matches:false};},addEventListener(){},focus(){this.focusCount=(this.focusCount||0)+1;},location:{origin:'https://wms.fixture',pathname:urls[0],search:'',hash:''}};
 const ctx={window,URL,URLSearchParams,Map,Array,JSON,setTimeout(){},localStorage:{getItem:k=>storage[k]||null,setItem:(k,v)=>storage[k]=v,removeItem:k=>delete storage[k]},document:{getElementById:k=>nodes[k]||null,querySelectorAll:()=>[],createElement:t=>new Element(t)}};
 vm.runInNewContext(script,ctx);
 return {tabs:window.WmsTabs,nodes,ctx};
}
function run(count){
 const storage={};const first=makeRuntime(storage);
 urls.slice(0,count).forEach((u,i)=>first.tabs.open(u,'页面'+i));
 const before=JSON.parse(storage.wms_open_tabs);
 const second=makeRuntime(storage);second.tabs.restore();
 const after=JSON.parse(storage.wms_open_tabs);
 const frame=second.nodes.tabFrameWrap.children[0];
 const button=second.nodes.tabBar.children[0];
 frame.contentDocument={title:'销售异常 <原样显示>',addEventListener(){}};
 assert.equal(typeof frame.listeners.load,'function');
 frame.listeners.load();
 assert.equal(button.querySelector('.tab-title').textContent,'销售异常 <原样显示>');
 assert.equal(JSON.parse(storage.wms_open_tabs).tabs[0].title,'销售异常 <原样显示>');
 return {requested:count,before:before.tabs.length,after:after.tabs.length,lost:before.tabs.map(t=>t.url).filter(u=>!after.tabs.some(t=>t.url===u)),persistedAfterReload:after};
}
const count=Number(process.argv[2]);const result=run(count);assert.equal(result.before,count);assert.equal(result.after,count);assert.equal(result.lost.length,0);console.log(JSON.stringify(result));

function checkHiddenProgressTab() {
 const storage={};
 const original=makeRuntime(storage);
 original.tabs.open(urls[0],'采购申请');
 original.tabs.open('/contract/progress?warehouse_id=1#detail','工程进度与缺料');
 original.tabs.open('/out_order/add','领料单');
 const restored=makeRuntime(storage);
 restored.tabs.restore();
 assert.deepEqual(JSON.parse(storage.wms_open_tabs).tabs.map(t=>t.url),[urls[0],'/out_order/add']);
 assert.equal(restored.nodes.tabFrameWrap.children.length,2);
}
checkHiddenProgressTab();

async function checkEditedTabs() {
 const web=makeRuntime({});
 const {tabs,nodes,ctx}=web;
 const warnings=[];
 ctx.showToast=message=>warnings.push(message);
 function edit(index) {
   const frame=nodes.tabFrameWrap.children[index];
   const listeners={};
   frame.contentDocument={title:'录入'+index,addEventListener(name,listener){listeners[name]=listener;}};
   frame.listeners.load();
   const field={closest:selector=>selector==='form'?null:field,matches:()=>false};
   listeners.input({target:field,isTrusted:true});
 }
 urls.forEach(url=>tabs.open(url,url));
 edit(0);
 tabs.open('/transfer','调拨');
 assert.equal(nodes.tabFrameWrap.children.length,15);
 assert.equal(nodes.tabFrameWrap.children[0].src,urls[0]+'?embedded=1');
 assert(!nodes.tabFrameWrap.children.some(frame=>frame.src.startsWith(urls[1]+'?')));
 const trigger=nodes.tabBar.children.at(-1).querySelector('.tab-title');
 trigger.listeners.keydown({key:'Home',preventDefault(){}});
 const first=nodes.tabBar.children[0].querySelector('.tab-title');
 assert.equal(first['aria-selected'],'true');
 assert.equal(first.tabIndex,0);
 assert.equal(first.focused,true);
 assert.equal(trigger.tabIndex,-1);
 for(let i=1;i<15;i++)edit(i);
 tabs.open('/report','报表');
 assert.equal(warnings.length,1);
 assert.equal(nodes.tabFrameWrap.children.length,15);
 ctx.confirmDialog=async()=>false;
 await tabs.closeAll();
 assert.equal(nodes.tabFrameWrap.children.length,15);
 ctx.confirmDialog=async()=>true;
 await tabs.closeAll();
 assert.equal(nodes.tabFrameWrap.children.length,0);
}
checkEditedTabs().catch(error=>{console.error(error);process.exitCode=1;});

// A live document workspace must be reused even for unrelated document URLs.
// Keep the independent non-document tab capacity checks above.
function checkDocumentWorkspace(){
 const storage={};
 function runtime(){
   const env=makeRuntime(storage);
   const file=require('path').join(__dirname,'..','app','static','js','document-workspace.js');
   env.ctx.location=env.ctx.window.location;
   env.ctx.document.addEventListener=()=>{};
   if(fs.existsSync(file))vm.runInNewContext(fs.readFileSync(file,'utf8'),env.ctx);
   return env;
 }
 const logistics=runtime();
 const shipping=['/sales/shipments/kye/track','/sales/shipments/kye/booking','/sales/shipments/kye/enterprise',
                 '/sales/shipments/3/kye/booking','/sales/shipments/kye/booking?repeat=123'];
 const frames=[];
 for(const url of shipping){
   logistics.tabs.open(url,'物流');
   frames.push(logistics.tabs.getActiveFrame());
   assert.equal(new Set(frames).size,frames.length,url);
 }
 logistics.tabs.open('/sales/shipments','发货信息');
 const general=logistics.tabs.getActiveFrame();
 assert(!frames.includes(general));
 shipping.forEach((url,i)=>{
    logistics.tabs.open(url,'物流','menu');
    assert.strictEqual(logistics.tabs.getActiveFrame(),frames[i]);
 });
 assert.equal(logistics.nodes.tabFrameWrap.children.length,6);
 const {tabs,nodes,ctx}=runtime();
 const menu = ctx.window.WmsWorkspace;
 assert.equal(menu.menuUrl('/in_order/add?type=product'),'/in_order?type=product_in');
 assert.equal(menu.menuUrl('/in_order/add'),'/in_order?type=purchase_in');
 assert.equal(menu.menuUrl('/out_order/add'),'/out_order?type=requisition');
 const calls=[];
 const work=makeRuntime({});work.ctx.location=work.ctx.window.location;
 work.ctx.document.addEventListener=()=>{};
 vm.runInNewContext(fs.readFileSync(require('path').join(__dirname,'..','app','static','js','document-workspace.js'),'utf8'),work.ctx);
 work.tabs.open('/in_order/7','原单');
 const frameForMenu=work.tabs.getActiveFrame();
 const child=work.ctx.window.WmsWorkspace;
 work.ctx.location.pathname='/in_order/7';
 work.ctx.location.href='https://wms.fixture/in_order/7?type=purchase_in';
 work.nodes.wmsDocumentPage={dataset:{kind:'产品入库'}};
 work.ctx.window.WmsDocumentBrowse={key:'in_order'};
 frameForMenu.contentWindow={WmsWorkspace:{...child,open:url=>calls.push(url)}};
 work.tabs.open('/in_order?type=product_in','产品入库','menu');
 assert.deepStrictEqual(calls,[]);
 for(const url of ['/in_order?type=purchase_in','/in_order?type=other_in','/in_order?type=sales_return'])
   work.tabs.open(url,'业务切换','menu');
 work.tabs.open('/in_order/add?type=product','明确新增');
 work.tabs.open('/in_order?type=product_in','明确查找');
 work.tabs.open('/in_order/11','原单');
 assert.deepStrictEqual(calls,['/in_order?type=purchase_in','/in_order?type=other_in','/in_order?type=sales_return',
   '/in_order/add?type=product','/in_order?type=product_in','/in_order/11']);
 tabs.open('/transfer','调拨');
 const frame=tabs.getActiveFrame(), turns=[];
 frame.contentWindow={WmsWorkspace:{open:url=>turns.push(url)}};
 for(const url of ['/check','/in_order?type=product','/sales/quotes/new','/subcontract/issue/4?full=1',
                   '/purchase_request/3/edit','/work_order/2','/mrp/1','/sales/shipments/3']){
   tabs.open(url,'单据');
   assert.equal(nodes.tabFrameWrap.children.length,1,url);
   assert.strictEqual(tabs.getActiveFrame(),frame);
   assert.equal(turns.at(-1),url);
 }
 for(const url of ['/report','/material/add','/sales/report','/transfer/1/print','/in_order/export',
                   '/work_order/1/items','/api/transfer','/sales/quotes/1/export','https://other.invalid/check'])
   assert(!ctx.window.WmsWorkspace.match(url),url);
 tabs.open('/report','报表');
 assert.equal(nodes.tabFrameWrap.children.length,2);
 const report=tabs.getActiveFrame();
 report.contentWindow={location:{href:'https://wms.fixture/report?embedded=1'}};
 report.isConnected=true;
 ctx.WMS_ACTION_MODULES={transfer:{listUrl:'/transfer'}};
 vm.runInNewContext(fs.readFileSync(require('path').join(__dirname,'..','app','static','js','document-return.js'),'utf8'),ctx);
 tabs.openFrom('/transfer/3','调拨',report.contentWindow);
 assert.strictEqual(tabs.getActiveFrame(),frame);
 frame.contentWindow.location={href:'https://wms.fixture/transfer/3?embedded=1'};
 frame.listeners['wms:sheet-changed']();
 assert.equal(frame.wmsReturnSource.url,'/report');
 assert(frame.wmsReturnSource.activate());
 assert.strictEqual(tabs.getActiveFrame(),report);
 storage.wms_open_tabs=JSON.stringify({tabs:['/transfer','/check','/supplier','/in_order/add'].map(url=>({url,title:url}))});
 const restored=runtime();
 restored.tabs.restore();
 assert.equal(restored.nodes.tabFrameWrap.children.length,2);
 assert.equal(restored.tabs.getActiveFrame().src,'/purchase_request/add?embedded=1');
}
checkDocumentWorkspace();

// Ordinary menu intents are a narrow subset of valid document navigation.
function checkMenuIntents() {
 const env=makeRuntime({});
 const {ctx,tabs,nodes}=env;
 ctx.location=ctx.window.location;
 ctx.document.addEventListener=()=>{};
 vm.runInNewContext(fs.readFileSync(require('path').join(__dirname,'..','app','static','js','document-workspace.js'),'utf8'),ctx);
 const workspace=ctx.window.WmsWorkspace;
 const turns=[];
 tabs.open('/opening_stock/add','期初新增');
 const frame=tabs.getActiveFrame();
 const ready={WmsWorkspace:{...workspace,open:url=>turns.push(url)}};
 nodes.wmsDocumentPage={dataset:{kind:''}};
 ctx.location.pathname='/opening_stock/add';
 ctx.window.WmsDocumentBrowse={key:'opening_stock'};
 for (const path of ['/opening_stock','/opening_stock/list']) {
   frame.contentWindow=ready;
   tabs.open(path,'期初库存','menu');
   assert.deepStrictEqual(turns,[],path+' must keep the live sheet');
   frame.contentWindow={};
   tabs.open(path,'期初库存','menu');
   frame.contentWindow=ready;
   frame.listeners.load();
   assert.deepStrictEqual(turns,[],path+' before frame load');
   assert.strictEqual(tabs.getActiveFrame(),frame);
 }
 for (const path of ['/opening_stock','/opening_stock/list','/opening_stock/4','/opening_stock/add?from_list=1'])
   tabs.open(path,'指定目标');
 for (const path of ['/opening_stock?warehouse_id=2','/opening_stock/list?page=2','/opening_stock#rows','/opening_stock/5','/transfer'])
   tabs.open(path,'带范围或异种','menu');
 assert.deepStrictEqual(turns,['/opening_stock','/opening_stock/list','/opening_stock/4','/opening_stock/add?from_list=1',
   '/opening_stock?warehouse_id=2','/opening_stock/list?page=2','/opening_stock#rows','/opening_stock/5','/transfer']);
 turns.length=0;
 frame.contentDocument={readyState:'loading',addEventListener(){}};
 delete ctx.window.WmsDocumentBrowse;
 tabs.open('/transfer','调拨','menu');
 tabs.open('/opening_stock','期初库存','menu');
 assert.deepStrictEqual(turns,[],'incomplete controller must not consume the menu');
 ctx.window.WmsDocumentBrowse={key:'opening_stock'};
 frame.contentDocument.readyState='complete';
 frame.listeners.load();
 assert.deepStrictEqual(turns,[],'last menu wins');
 assert.equal(ctx.window.focusCount,5,'only the active document should receive focus');
 frame.contentDocument.readyState='interactive';
 tabs.open('/opening_stock/list','期初库存','menu');
 tabs.open('/report','报表');
 frame.contentDocument.readyState='complete';
 frame.listeners.load();
 assert.equal(ctx.window.focusCount,5,'a delayed background tab must not steal focus');
 assert.deepStrictEqual(turns,[]);

 frame.contentWindow={};
 tabs.open('/opening_stock','明确查找');
 frame.contentWindow=ready;
 frame.listeners.load();
 assert.deepStrictEqual(turns,['/opening_stock']);
 ctx.window.WmsDocumentBrowse.key='out_order';
 nodes.wmsDocumentPage.dataset.kind='销售出库';
 turns.length=0;
 tabs.open('/sales/outbound_selection','销售单','menu');
 assert.deepStrictEqual(turns,[],'sales outbound menu');
 tabs.open('/sales/outbound_selection','明确选单');
 tabs.open('/sales/outbound_selection?order_id=3','指定来源','menu');
 for(const kind of ['领料单','其他出库','采购退货出库']){
   nodes.wmsDocumentPage.dataset.kind=kind;
   tabs.open('/sales/outbound_selection','销售单','menu');
 }
 assert.deepStrictEqual(turns,['/sales/outbound_selection','/sales/outbound_selection?order_id=3',
     '/sales/outbound_selection','/sales/outbound_selection','/sales/outbound_selection']);
}
checkMenuIntents();

// Exercise the real sidebar click handler, including its mobile/native href.
{
 const {ctx}=makeRuntime({});
 ctx.location=ctx.window.location;
 ctx.document.addEventListener=()=>{};
 vm.runInNewContext(fs.readFileSync(require('path').join(__dirname,'..','app','static','js','document-workspace.js'),'utf8'),ctx);
 const clicks=[],links=[];
 for(const [href,create,lookup] of [['/in_order/add'],['/out_order/add'],['/transfer','/transfer/add'],
     ['/in_order/add?type=product'],['/out_order?type=purchase_return',null,true],['/opening_stock']]){
   const attrs={href,'data-document-create':create,'data-document-lookup':lookup};
   const child={addEventListener(){},classList:{add(){}}};
   links.push({dataset:{documentCreate:create},classList:child.classList,querySelector:()=>child,
     getAttribute:k=>attrs[k],hasAttribute:k=>!!attrs[k],setAttribute:(k,v)=>attrs[k]=v,
     addEventListener(k,f){this[k]=f;},textContent:'菜单'});
 }
 ctx.document.querySelectorAll=sel=>sel.includes('[data-document-create]')?links.filter(l=>l.dataset.documentCreate):links;
 ctx.document.body={classList:{contains:()=>false}};
 ctx.isWmsEmbeddedPage=ctx.isMobileViewport=()=>false;
 ctx.window.WmsTabs={open:(url,title,intent)=>clicks.push([url,intent])};
 const code=source.slice(source.indexOf('function enableMultiOpenMenus()'),start);
 vm.runInNewContext(code+'\nprepareDocumentMenus(); enableMultiOpenMenus();',ctx);
 for(const link of links) link.click({preventDefault(){}});
 assert.deepStrictEqual(clicks,[['/in_order/add','menu'],['/out_order/add','menu'],['/transfer/add','menu'],
   ['/in_order/add?type=product','menu'],['/out_order?type=purchase_return',undefined],['/opening_stock','menu']]);
 assert.equal(links[2].getAttribute('href'),'/transfer/add');
}
