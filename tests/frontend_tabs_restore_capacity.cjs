const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const source = fs.readFileSync(require('path').join(__dirname,'..','app','static','js','app.js'),'utf8');
const start = source.indexOf('window.WmsTabs = (function()');
const end = source.indexOf('// 下拉框刷新',start);
assert(start >= 0 && end > start);
const script = source.slice(start,end);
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
 const window={addEventListener(){},location:{origin:'https://wms.fixture',pathname:urls[0],search:'',hash:''}};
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
