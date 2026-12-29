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
 const sameWindow={...storage};
 const otherOperator=makeRuntime({...storage});
 otherOperator.nodes.tabBar.dataset.tabOwner='another-operator';
 otherOperator.ctx.window.performance={getEntriesByType:()=>[{type:'reload'}]};
 otherOperator.tabs.restore();
 assert.equal(otherOperator.nodes.tabFrameWrap.children.length,1);
 assert.equal(otherOperator.tabs.getActiveContext().url,urls[0]);
 const refreshed=makeRuntime({});
 refreshed.ctx.window.sessionStorage={getItem:k=>sameWindow[k],setItem:(k,v)=>sameWindow[k]=v};
 refreshed.ctx.window.performance={getEntriesByType:()=>[{type:'reload'}]};
 refreshed.tabs.restore();
 assert.equal(refreshed.nodes.tabFrameWrap.children.length,3);
 assert.equal(refreshed.tabs.getActiveContext().url,'/out_order/add');
 assert(refreshed.nodes.tabFrameWrap.children.some(frame=>frame.src.startsWith('/contract/progress?warehouse_id=1')));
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
 assert.equal(nodes.tabFrameWrap.children[1].src,urls[1]+'?embedded=1');
 assert.equal(warnings.length,1);
 assert(!nodes.tabFrameWrap.children.some(frame=>frame.src.startsWith('/transfer?')));
 const trigger=nodes.tabBar.children.at(-1).querySelector('.tab-title');
 trigger.listeners.keydown({key:'Home',preventDefault(){}});
 const first=nodes.tabBar.children[0].querySelector('.tab-title');
 assert.equal(first['aria-selected'],'true');
 assert.equal(first.tabIndex,0);
 assert.equal(first.focused,true);
 assert.equal(trigger.tabIndex,-1);
 for(let i=1;i<15;i++)edit(i);
 tabs.open('/report','报表');
 assert.equal(warnings.length,2);
 assert.equal(nodes.tabFrameWrap.children.length,15);
 ctx.confirmDialog=async()=>false;
 await tabs.closeAll();
 assert.equal(nodes.tabFrameWrap.children.length,15);
 ctx.confirmDialog=async()=>true;
 await tabs.closeAll();
 assert.equal(nodes.tabFrameWrap.children.length,0);
}
checkEditedTabs().catch(error=>{console.error(error);process.exitCode=1;});

// One live frame per saved document. A change of scope must not lose another sheet.
// Keep the independent non-document tab capacity checks above.
function checkDocumentWorkspace(){
 const storage={};
 function runtime(){
   const env=makeRuntime(storage);
   const file=require('path').join(__dirname,'..','app','static','js','document-workspace.js');
   env.ctx.location=env.ctx.window.location;
   env.ctx.document.addEventListener=()=>{};
   vm.runInNewContext(fs.readFileSync(file,'utf8'),env.ctx);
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
 assert.deepStrictEqual(calls,[]);
 assert.equal(work.nodes.tabFrameWrap.children.length,7);
 work.tabs.open('/in_order/add?order_id=7','旧编辑地址');
 assert.strictEqual(work.tabs.getActiveFrame(),frameForMenu);
 assert.equal(work.nodes.tabFrameWrap.children.length,7);
 tabs.open('/transfer','调拨');
 const frame=tabs.getActiveFrame(), turns=[];
 frame.contentWindow={WmsWorkspace:{open:url=>turns.push(url)}};
 const originals=new Map();
 for(const url of ['/check','/in_order?type=product','/sales/quotes/new','/subcontract/issue/4?full=1',
                   '/purchase_request/3/edit','/work_order/2','/mrp/1','/sales/shipments/3']){
   tabs.open(url,'单据');
   originals.set(url,tabs.getActiveFrame());
   assert.notStrictEqual(tabs.getActiveFrame(),frame);
   assert.equal(new Set(originals.values()).size,originals.size);
   assert.equal(nodes.tabFrameWrap.children.length,originals.size+1,url);
 }
 assert.deepStrictEqual(turns,[]);
 for (const [url,first] of [['/purchase_request/3?mode=edit&from_list=/purchase_request','/purchase_request/3/edit'],
   ['/subcontract_issue/4?full=1','/subcontract/issue/4?full=1'],['/work_order/2#detail','/work_order/2']]) {
   tabs.open(url,'别名');
   assert.strictEqual(tabs.getActiveFrame(),originals.get(first));
 }
 assert.equal(nodes.tabFrameWrap.children.length,9);
 for(const url of ['/report','/material/add','/sales/report','/transfer/1/print','/in_order/export',
                   '/work_order/1/items','/api/transfer','/sales/quotes/1/export','https://other.invalid/check'])
   assert(!ctx.window.WmsWorkspace.match(url),url);
 tabs.open('/report','报表');
 assert.equal(nodes.tabFrameWrap.children.length,10);
 const report=tabs.getActiveFrame();
 report.contentWindow={location:{href:'https://wms.fixture/report?embedded=1'}};
 report.isConnected=true;
 ctx.WMS_ACTION_MODULES={transfer:{listUrl:'/transfer'}};
 vm.runInNewContext(fs.readFileSync(require('path').join(__dirname,'..','app','static','js','document-return.js'),'utf8'),ctx);
 tabs.openFrom('/transfer/3','调拨',report.contentWindow);
 const doc=tabs.getActiveFrame();
 assert.notStrictEqual(doc,frame);
 doc.contentWindow={location:{href:'https://wms.fixture/transfer/3?embedded=1'}};
 doc.listeners['wms:sheet-changed']();
 assert.equal(doc.wmsReturnSource.url,'/report');
 assert(doc.wmsReturnSource.activate());
 assert.strictEqual(tabs.getActiveFrame(),report);
 tabs.openFrom('/transfer/3?from_list=/transfer','调拨',report.contentWindow);
 assert.strictEqual(tabs.getActiveFrame(),doc);
 assert.equal(nodes.tabFrameWrap.children.length,11);

 // An ID is local to a business family. View, edit and query variants share it.
 tabs.open('/in_order/3','入库');const receipt=tabs.getActiveFrame();
 tabs.open('/out_order/3','领料');const picking=tabs.getActiveFrame();
 tabs.open('/out_order/4','领料');const next=tabs.getActiveFrame();
 assert.equal(new Set([doc,receipt,picking,next]).size,4);
 tabs.open('/out_order/3?nav_q=A&embedded=1','再次打开');
 assert.strictEqual(tabs.getActiveFrame(),picking);
 const restored=runtime();
 restored.ctx.window.performance={getEntriesByType:()=>[{type:'reload'}]};
 restored.tabs.restore();
 assert.equal(restored.nodes.tabFrameWrap.children.length,14);
 assert.equal(restored.tabs.getActiveFrame().src,'/out_order/3?embedded=1');
 assert.deepStrictEqual(restored.nodes.tabFrameWrap.children.map(f=>f.src),nodes.tabFrameWrap.children.map(f=>f.src));
 storage.wms_open_tabs=JSON.stringify({tabs:['/transfer','/check','/supplier','/in_order/add'].map(url=>({url,title:url}))});
 const direct=runtime();
 direct.tabs.restore();
 assert.equal(direct.nodes.tabFrameWrap.children.length,5);
 assert.equal(direct.tabs.getActiveFrame().src,'/purchase_request/add?embedded=1');
}
checkDocumentWorkspace();

async function checkPendingAndBoundDocuments(){
 const storage={};
 const {tabs,ctx,nodes}=makeRuntime(storage);
 ctx.location=ctx.window.location;
 ctx.document.addEventListener=()=>{};
 vm.runInNewContext(fs.readFileSync(require('path').join(__dirname,'..','app','static','js','document-workspace.js'),'utf8'),ctx);
 const warnings=[], pending=[];
 ctx.showToast=message=>warnings.push(message);
 const id=ctx.window.WmsWorkspace.documentId;
 assert.equal(id('/other_in_order/add?order_id=007'),id('/in_order/7'));
 assert.equal(id('/sales/returns/new?order_id=7'),id('/in_order/7'));
 assert.equal(id('/sales/returns/new?review=1&order_id=7'),'');
 assert.equal(id('/out_order/add?from_order_id=7'),'');
 assert.equal(id('/sales/shipments/7/kye/booking'),'');
 const project='/contract/2/project-bom?work_order=3';
 assert.equal(id(project+'&from_list=/contract'),id(project));
 assert.notEqual(id(project),id('/contract/2/project-bom?work_order=4'));
 assert.notEqual(id(project),id(project+'&version=8'));
 assert.notEqual(id(project),id('/contract/2/project-bom/workbench?work_order=3'));
 const session={};
 ctx.window.sessionStorage={getItem:k=>session[k],setItem:(k,v)=>session[k]=v};
 const page=number=>({dataset:{sheetOwner:'1',role:'admin',number}});
 const create=ctx.document.createElement;
 ctx.document.createElement=tag=>tag==='template'?{
   set innerHTML(value){this.content={getElementById:key=>key==='wmsDocumentPage'?page(value):null};}
 }:create(tag);
 ctx.WMS={api:{getResponse:url=>new Promise(resolve=>pending.push({url,resolve}))}};
 const response=number=>({ok:true,headers:{get:()=>'text/html'},text:async()=>number});
 const add=n=>{
   tabs.open('/out_order/'+n,'领料');
   const frame=tabs.getActiveFrame();
   frame.contentDocument={getElementById:()=>page('OU'+n)};
   return frame;
 };
 const a=add(1),b=add(2);
 tabs.open('/report','来源');
 const source=tabs.getActiveFrame();
 a.wmsTurningTo='out_order:3';
 assert.equal(tabs.open('/out_order/3','翻单目标'),false);
 assert.equal(tabs.open('/out_order/1','翻单原单'),false);
 assert.strictEqual(tabs.getActiveFrame(),source);
 assert.equal(warnings.length,2);
 delete a.wmsTurningTo;
 const p=tabs.open('/out_order/1?from_push=old','先点击');
 const q=tabs.open('/out_order/2?from_result=current','后点击');
 assert.equal(pending[0].url,'/out_order/1?from_push=old&embedded=1');
 pending[0].resolve(response('OU1'));
 assert.equal(await p,false);
 assert.strictEqual(tabs.getActiveFrame(),source);
 pending[1].resolve(response('OU2'));
 await q;
 assert.strictEqual(tabs.getActiveFrame(),b);
 for (const denied of [{ok:false,status:409},response('OU-new')]) {
   const request=tabs.open('/out_order/1?from_result=stale','回执');
   pending.at(-1).resolve(denied);
   assert.equal(await request,false);
   assert.strictEqual(tabs.getActiveFrame(),b);
 }
 assert.equal(warnings.length,4);
 assert.equal(nodes.tabFrameWrap.children.length,3);
 // A different window has changed local storage. F5 must restore this window.
 const full=JSON.stringify({tabs:urls.map(url=>({url,title:url}))});
 storage.wms_open_tabs=full;
 const other=makeRuntime(storage);
 other.ctx.window.location.pathname='/report/view/ledger';
 other.tabs.restore();
 assert.equal(other.nodes.tabFrameWrap.children.length,1);
 assert.equal(other.tabs.getActiveContext().url,'/report/view/ledger');
 const restored=makeRuntime(storage);
 restored.ctx.window.sessionStorage=ctx.window.sessionStorage;
 restored.ctx.window.performance={getEntriesByType:()=>[{type:'reload'}]};
 restored.tabs.restore();
 assert.equal(restored.tabs.getActiveContext().url,'/out_order/2');
 assert.equal(restored.nodes.tabFrameWrap.children.length,3);
}
checkPendingAndBoundDocuments().catch(error=>{console.error(error);process.exitCode=1;});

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
 frame.contentWindow=ready;
 for (const path of ['/opening_stock','/opening_stock/list']) {
   tabs.open(path,'期初库存','menu');
   assert.deepStrictEqual(turns,[],path+' must keep the live sheet');
   assert.strictEqual(tabs.getActiveFrame(),frame);
 }
 assert.equal(ctx.window.focusCount,2);
 for (const path of ['/opening_stock','/opening_stock/list','/opening_stock/4','/opening_stock/add?from_list=1'])
   tabs.open(path,'指定目标');
 for (const path of ['/opening_stock?warehouse_id=2','/opening_stock/list?page=2','/opening_stock#rows','/opening_stock/5','/transfer'])
   tabs.open(path,'带范围或异种','menu');
 assert.equal(nodes.tabFrameWrap.children.length,10);
 assert.deepStrictEqual(turns,[]);
 frame.contentDocument={readyState:'loading',addEventListener(){}};
 delete ctx.window.WmsDocumentBrowse;
 tabs.open('/opening_stock/add','期初库存','menu');
 assert.strictEqual(tabs.getActiveFrame(),frame);
 tabs.open('/transfer','调拨','menu');
 const transfer=tabs.getActiveFrame();
 ctx.window.WmsDocumentBrowse={key:'opening_stock'};
 frame.contentDocument.readyState='complete';
 frame.listeners.load();
 assert.strictEqual(tabs.getActiveFrame(),transfer,'last menu wins');
 assert.equal(ctx.window.focusCount,2,'a delayed background tab must not steal focus');
 tabs.open('/opening_stock','明确查找');
 assert.notStrictEqual(tabs.getActiveFrame(),frame);
 tabs.open('/opening_stock/add','回填');
 ctx.window.WmsDocumentBrowse.key='out_order';
 nodes.wmsDocumentPage.dataset.kind='销售出库';
 tabs.open('/sales/outbound_selection','销售单','menu');
 assert.strictEqual(tabs.getActiveFrame(),frame);
 tabs.open('/sales/outbound_selection','明确选单');
 const selection=tabs.getActiveFrame();
 assert.notStrictEqual(selection,frame);
 tabs.open('/sales/outbound_selection?order_id=3','指定来源','menu');
 assert.notStrictEqual(tabs.getActiveFrame(),selection);
 for(const kind of ['领料单','其他出库','采购退货出库']){
   nodes.wmsDocumentPage.dataset.kind=kind;
   tabs.open('/opening_stock/add','回填');
   tabs.open('/sales/outbound_selection','销售单','menu');
   assert.strictEqual(tabs.getActiveFrame(),selection);
 }
 assert.deepStrictEqual(turns,[]);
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
