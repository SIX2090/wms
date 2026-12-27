'use strict';
// BUG-2026-10-25-011: execute real production functions and request layers.
// All requests, DOM, timers and navigation are isolated; no application/server is started.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const ROOT=process.argv[2];assert(ROOT,'Repository root is required');
const app=fs.readFileSync(ROOT+'/app/static/js/app.js','utf8').replace(/\r\n/g,'\n');
const api=fs.readFileSync(ROOT+'/app/static/js/api.js','utf8').replace(/\r\n/g,'\n');
const base=fs.readFileSync(ROOT+'/app/templates/base.html','utf8').replace(/\r\n/g,'\n');
const names=['isWmsEmbeddedPage','withEmbeddedParam','getCurrentRecordId','buildModuleUrl','preserveEmbeddedUrl','openUrl','getDocumentBusinessType','getDocumentNavigationApiUrl','fetchDocumentNavigation','getDocumentDetailUrl','openDocumentById','findDocumentRow','navigateDocument','formatDocumentStatus','renderDocumentSearchResults','showDocumentSearchModal','escapeHtml'];
function extract(name){const a=app.indexOf('function '+name+'(');assert(a>=0,'actual helper exists: '+name);const b=app.indexOf('\nfunction ',a+10);return app.slice(a,b<0?undefined:b);}
const a=base.indexOf('    (function() {\n        var csrfToken =');assert(a>=0,'actual base interceptor');
const baseLayer=base.slice(a,base.indexOf('    })();',a)+'    })();'.length);
const row=(id,title='物料'+id,url)=>({id,no:'IN'+id,title,status:'pending',date:'2026-10-25',...(url?{url}:{})});
const data=rows=>({status:'success',list:rows,total:rows.length});

function fixture(useBootstrap=true){
 const requests=[],opened=[],toasts=[],globalErrors=[],confirms=[],promptCalls=[],promptAnswers=[],instances=[],timers=new Map();let timerId=0;
 const nodes=new Map();let ctx;
 class Element{
  constructor(id,tag='div',owner=null){this.id=id;this.tagName=tag.toUpperCase();this.ownerDocument=document;this.value='';this.innerHTML='';this.textContent='';this.dataset={};this.handlers={};this.isConnected=true;this.disabled=false;this.hidden=false;this.owner=owner;this.children=[];this.attrs={id};this.classes=new Set();this.classList={add:(...x)=>x.forEach(v=>this.classes.add(v)),remove:(...x)=>x.forEach(v=>this.classes.delete(v)),contains:x=>this.classes.has(x),toggle:(x,yes)=>yes?this.classes.add(x):this.classes.delete(x)};}
  addEventListener(name,fn){(this.handlers[name]||=[]).push(fn);}
  removeEventListener(name,fn){this.handlers[name]=(this.handlers[name]||[]).filter(x=>x!==fn);}
  dispatchEvent(event){if(typeof event==='string')event={type:event};event.target||=this;event.defaultPrevented||=false;event.preventDefault||=function(){this.defaultPrevented=true;};for(const fn of this.handlers[event.type]||[])fn(event);return !event.defaultPrevented;}
  setAttribute(k,v){this.attrs[k]=String(v);if(k==='class')this.classes=new Set(String(v).split(/\s+/));}
  getAttribute(k){return this.attrs[k]??null;}
  getClientRects(){return this.isConnected&&!this.hidden?[{}]:[];}
  contains(node){return node===this||this.children.includes(node)||node?.owner===this;}
  querySelector(selector){if(selector.startsWith('#'))return this.children.find(x=>x.id===selector.slice(1))||null;return null;}
  querySelectorAll(selector){const one=this.querySelector(selector);return one?[one]:[];}
  focus(){document.activeElement=this;}
  select(){}
  remove(){for(const node of [this,...this.children]){node.isConnected=false;if(nodes.get(node.id)===node)nodes.delete(node.id);}}
 }
 const body={classList:{contains:c=>c==='embedded-page'},insertAdjacentHTML(where,html){assert.equal(where,'beforeend');const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);assert(ids.includes('cbDocumentSearchModal'),'actual function inserted modal HTML');const modal=new Element('cbDocumentSearchModal');modal.classList.add('modal');modal.originalMarkup=html;nodes.set(modal.id,modal);for(const id of ids.filter(x=>x!==modal.id)){const e=new Element(id,id==='cbDocumentSearchInput'?'input':'div',modal);nodes.set(id,e);modal.children.push(e);}}};
 const document={body,activeElement:null,querySelector:s=>s==='meta[name="csrf-token"]'?{content:'fixture-token'}:s.startsWith('#')?nodes.get(s.slice(1))||null:null,querySelectorAll:()=>[],getElementById:id=>nodes.get(id)||null,createElement:tag=>new Element('',tag)};
 let href='/in_order/9?embedded=1';const location={origin:'http://fixture',pathname:'/in_order/9',search:'?embedded=1'};Object.defineProperty(location,'href',{get:()=>href,set:v=>{href=String(v);opened.push(href);}});
 class Modal{constructor(target){this.target=target;instances.push(this);}show(){this.target.classList.add('show');this.target.dispatchEvent({type:'shown.bs.modal'});}hide(){if(!this.target.dispatchEvent({type:'hide.bs.modal'}))return;this.target.classList.remove('show');this.target.dispatchEvent({type:'hidden.bs.modal'});}dispose(){}}
 ctx={document,location,URL,URLSearchParams,FormData,Headers,Promise,console,Event:class{constructor(type){this.type=type;}},setTimeout(fn,delay){let id=++timerId;timers.set(id,{fn,delay});return id;},clearTimeout:id=>timers.delete(id),prompt(message){promptCalls.push(message);assert(promptAnswers.length,'queued prompt answer');return promptAnswers.shift();},confirm(message){confirms.push(message);return false;},wmsGlobalErrorToast:m=>globalErrors.push(m),showToast:(...x)=>toasts.push(x),open:(...x)=>opened.push(x[0]),fetch(url,options){return new Promise((resolve,reject)=>requests.push({url,options,resolve,reject}));}};
 ctx.window=ctx;ctx.self=ctx;ctx.top=ctx;ctx.parent=ctx;ctx.bootstrap=useBootstrap?{Modal}:undefined;
 vm.createContext(ctx);vm.runInContext(baseLayer,ctx);vm.runInContext(api,ctx);vm.runInContext(names.map(extract).join('\n'),ctx);
 const module={key:'in_order',detailUrl:'/in_order/{id}',listUrl:'/in_order'};
 const get=id=>document.getElementById(id);
 async function settle(){for(let n=0;n<24;n++)await Promise.resolve();}
 async function reply(index,body,options={}){assert(requests[index],'actual request exists at '+index);const r=requests[index];assert(!r.settled,'single network completion');r.settled=true;if(options.network)r.reject(Error(options.network));else {const status=options.status||200;r.resolve({status,ok:status>=200&&status<300,headers:new Headers({'Content-Type':'application/json'}),json:()=>options.badJson?Promise.reject(SyntaxError('bad JSON')):Promise.resolve(body)});}await settle();}
 function open(){ctx.showDocumentSearchModal(module);return {modal:get('cbDocumentSearchModal'),input:get('cbDocumentSearchInput'),meta:get('cbDocumentSearchMeta'),results:get('cbDocumentSearchResults')};}
 function type(value,flush=true){get('cbDocumentSearchInput').value=value;get('cbDocumentSearchInput').dispatchEvent({type:'input'});if(flush)flushDebounce();}
 function flushDebounce(){for(const[id,t]of [...timers])if(t.delay===180){timers.delete(id);t.fn();}}
 function click(id,target=get('cbDocumentSearchResults')){const rowEl={dataset:{id:String(id)},closest:s=>s==='.cb-doc-search-row'?rowEl:null};target.dispatchEvent({type:'click',target:{closest:s=>s==='.cb-doc-search-row'?rowEl:null}});}
 function hide(){instances.at(-1).hide();}
 function prompt(answer,mod=module){promptAnswers.push(answer);ctx.showDocumentSearchModal(mod);}
 function toggleBootstrap(enabled){ctx.bootstrap=enabled?{Modal}:undefined;}
 return {ctx,requests,opened,toasts,globalErrors,confirms,promptCalls,instances,timers,get,open,type,flushDebounce,click,hide,prompt,toggleBootstrap,reply,settle,module};
}
const cases=[];const add=(name,kind,run)=>cases.push({name,kind,run});
const goodUrl=id=>'http://fixture/in_order/'+id+'?embedded=1';
const displayed=(f,id,target=f.get('cbDocumentSearchResults'))=>target.innerHTML.includes('data-id="'+id+'"');
add('sheet-search-requires-input-and-clears-stale-rows','control',async()=>{
 const f=fixture();
 f.ctx.WmsDocumentBrowse={};
 const {results}=f.open();
 assert.equal(f.requests.length,0,'打开查找时不得预载历史列表');
 f.type('A001');
 await f.reply(0,data([row(1)]));
 assert(displayed(f,1));
 f.type('A002');
 f.type('   ',false);
 await f.reply(1,data([row(2)]));
 assert.equal(f.requests.length,2);
 assert.equal(results.innerHTML,'');
 assert.equal(f.opened.length,0);
});

add('normal-success-original-url-and-headers','control',async()=>{const f=fixture();f.open();await f.reply(0,data([row(10)]));assert(displayed(f,10));assert.equal(new Headers(f.requests[0].options.headers).get('X-Requested-With'),'XMLHttpRequest');assert.equal(new Headers(f.requests[0].options.headers).get('Accept'),'application/json');assert.equal(f.requests[0].url,'/api/document_navigation/in_order?current_id=9');f.click(10);assert.deepEqual(f.opened,[goodUrl(10)]);});
add('normal-empty-result','control',async()=>{const f=fixture();f.open();await f.reply(0,data([]));assert.match(f.get('cbDocumentSearchMeta').textContent,/未找到/);assert.equal(f.opened.length,0);});
add('status-label-matches-current-document-module','business',async()=>{
 for(const [key, expected] of [['in_order','草稿'],['purchase_request','待审批'],['out_order','未审核/待完成']]){
  const f=fixture();
  f.module.key=key;
  const {results}=f.open();
  await f.reply(0,data([row(10),{...row(11),status:'completed'}]));
  assert.deepEqual([...results.innerHTML.matchAll(/cb-doc-search-status">([^<]+)/g)].map(m=>m[1]),[expected,'已完成']);
 }
});
add('normal-limit80-total81-preserved','control',async()=>{const f=fixture();f.open();await f.reply(0,{status:'success',list:Array.from({length:80},(_,i)=>row(i+1)),total:81});assert.match(f.get('cbDocumentSearchMeta').textContent,/共匹配 81 张单据，显示前 80 张/);assert.equal((f.get('cbDocumentSearchResults').innerHTML.match(/data-id=/g)||[]).length,80);});
add('normal-literal-text-escaping','control',async()=>{const f=fixture();f.open();await f.reply(0,data([row(10,'<img src=x onerror="bad"> O\'Reilly &中文')]));const html=f.get('cbDocumentSearchResults').innerHTML;assert(!html.includes('<img'));assert(html.includes('&lt;img'));assert(html.includes('O&#39;Reilly'));});
for(const [name,body,options]of [['http500',{status:'success',list:[row(11)]},{status:500}],['business',{status:'error',msg:'业务拒绝'},{}],['json',null,{badJson:true}],['network',null,{network:'current offline'}]])add('normal-current-'+name+'-failure','control',async()=>{const f=fixture();f.open();await f.reply(0,body,options);assert(!displayed(f,11));assert.equal(f.opened.length,0);assert(f.get('cbDocumentSearchMeta').textContent);});
add('normal-session-error-global-handler-preserved','control',async()=>{const f=fixture();f.open();await f.reply(0,{status:'error',msg:'expired'},{status:401});assert.equal(f.confirms.length,1);assert.equal(f.opened.length,0);});
add('normal-current-error-then-user-retry','control',async()=>{const f=fixture();f.open();await f.reply(0,null,{network:'current offline'});f.type('螺母');await f.reply(1,data([row(22)]));assert(displayed(f,22));f.click(22);assert.deepEqual(f.opened,[goodUrl(22)]);});
add('normal-row-server-url-preserved','control',async()=>{const f=fixture();f.open();await f.reply(0,data([row(22,'螺母','/other_in_order/22?foo=bar')]));f.click(22);assert.deepEqual(f.opened,['http://fixture/other_in_order/22?foo=bar&embedded=1']);});
add('actual-api-getRaw-and-base-stack-control','control',async()=>{const f=fixture();const work=f.ctx.WMS.api.getRaw('/fixture');await f.reply(0,{status:'success',data:{id:7},total:81});const res=await work;assert.equal(res.total,81);assert.equal(res.data.id,7);assert.equal(new Headers(f.requests[0].options.headers).get('X-Requested-With'),'XMLHttpRequest');});
add('independent-navigation-keeps-first-last-contract','control',async()=>{const f=fixture();f.ctx.navigateDocument(f.module,'next');await f.reply(0,{status:'success',first_id:1,last_id:80,next_id:22,list:[row(22)],total:81});assert.deepEqual(f.opened,[goodUrl(22)]);});

add('normal-out-of-order-success','bug-lock',async()=>{const f=fixture();f.open();await f.reply(0,data([]));f.type('轴承');f.type('螺母');await f.reply(2,data([row(22)]));await f.reply(1,data([row(11)]));assert(displayed(f,22),'current B results must remain after stale A success');assert(!displayed(f,11));});
add('normal-old-network-failure-must-not-clear-new-results','bug-lock',async()=>{const f=fixture();f.open();await f.reply(0,data([]));f.type('轴承');f.type('螺母');await f.reply(2,data([row(22)]));await f.reply(1,null,{network:'old offline'});assert(displayed(f,22),'stale failure must preserve current results');});
add('normal-input-debounce-invalidates-immediately','bug-lock',async()=>{const f=fixture();f.open();await f.reply(0,data([]));f.type('轴承');f.type('螺母',false);await f.reply(1,data([row(11)]));assert(!displayed(f,11),'A cannot publish while B debounce is waiting');});
add('normal-input-clears-selectable-old-row','bug-lock',async()=>{const f=fixture();f.open();await f.reply(0,data([row(10)]));f.type('螺母',false);assert(!displayed(f,10),'old displayed candidate must disappear synchronously');f.click(10);assert.equal(f.opened.length,0,'old candidate cannot open after input change');});
add('normal-same-keyword-new-generation','bug-lock',async()=>{const f=fixture();f.open();await f.reply(0,data([]));f.type('轴承');f.type('螺母');f.type('轴承');await f.reply(1,data([row(11)]));assert(!displayed(f,11),'matching query text cannot bypass a newer generation');await f.reply(3,data([row(33)]));assert(displayed(f,33));});
add('normal-clear-input-invalidates-old-search','bug-lock',async()=>{const f=fixture();f.open();await f.reply(0,data([]));f.type('轴承');f.type('',false);await f.reply(1,data([row(11)]));assert(!displayed(f,11),'cleared input must invalidate pending A');});
add('normal-hide-cancels-debounce','bug-lock',async()=>{const f=fixture();f.open();await f.reply(0,data([]));f.type('轴承',false);f.hide();f.flushDebounce();assert.equal(f.requests.length,1,'closed modal must not issue queued search');});
add('normal-hide-ignores-pending-success','bug-lock',async()=>{const f=fixture();const old=f.open();f.hide();await f.reply(0,data([row(11)]));assert(!displayed(f,11,old.results),'hidden modal must not accept pending success');});
add('normal-hide-ignores-pending-failure','bug-lock',async()=>{const f=fixture();const old=f.open();f.hide();const text=old.meta.textContent;await f.reply(0,null,{network:'old hidden offline'});assert.equal(old.meta.textContent,text,'hidden modal must not accept pending failure');});
add('normal-detached-dom-rejects-old-response','bug-lock',async()=>{const f=fixture();const old=f.open();old.modal.remove();await f.reply(0,data([row(11)]));assert(!displayed(f,11,old.results),'detached original DOM must reject stale response');});
add('normal-reopen-does-not-mutate-old-dom','bug-lock',async()=>{const f=fixture();const old=f.open();const current=f.open();await f.reply(1,data([row(22)]));await f.reply(0,data([row(11)]));assert(displayed(f,22,current.results));assert(!displayed(f,11,old.results),'replaced modal must invalidate old callback');});

add('fallback-current-success-opens-first-original-url','control',async()=>{const f=fixture(false);f.prompt('螺母');await f.reply(0,data([row(22),row(33)]));assert.deepEqual(f.opened,[goodUrl(22)]);assert.equal(f.promptCalls.length,1);});
add('fallback-cancel-without-previous-request','control',async()=>{const f=fixture(false);f.prompt(null);assert.equal(f.requests.length,0);assert.equal(f.opened.length,0);});
add('fallback-current-empty-keeps-warning','control',async()=>{const f=fixture(false);f.prompt('无结果');await f.reply(0,data([]));assert.equal(f.opened.length,0);assert.match(f.toasts[0][0],/未找到/);});
for(const [name,body,options]of [['http500',{status:'success',list:[row(11)]},{status:500}],['business',{status:'error',msg:'业务拒绝'},{}],['network',null,{network:'current fallback offline'}]])add('fallback-current-'+name+'-failure','control',async()=>{const f=fixture(false);f.prompt('螺母');await f.reply(0,body,options);assert.equal(f.opened.length,0);assert.equal(f.toasts.length,1);});
add('fallback-two-queries-old-success','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt('螺母');await f.reply(1,data([row(22)]));await f.reply(0,data([row(11)]));assert.deepEqual(f.opened,[goodUrl(22)],'old A cannot override new fallback navigation');});
add('fallback-same-query-old-success','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt('轴承');await f.reply(1,data([row(22)]));await f.reply(0,data([row(11)]));assert.deepEqual(f.opened,[goodUrl(22)],'same keyword still needs entry generation');});
add('fallback-second-cancel-invalidates-success','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt(null);await f.reply(0,data([row(11)]));assert.equal(f.opened.length,0,'cancel is a newer user intent');});
add('fallback-second-cancel-invalidates-failure','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt(null);await f.reply(0,null,{network:'old fallback offline'});assert.equal(f.toasts.length,0,'old local error must not survive cancellation');});
add('fallback-old-failure-after-current-success','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt('螺母');await f.reply(1,data([row(22)]));await f.reply(0,null,{network:'old fallback offline'});assert.deepEqual(f.opened,[goodUrl(22)]);assert.equal(f.toasts.length,0,'old local error must not overwrite current success');});
add('fallback-old-empty-after-current-success','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt('螺母');await f.reply(1,data([row(22)]));await f.reply(0,data([]));assert.equal(f.toasts.length,0,'old empty result must not show warning');});
add('fallback-to-normal-invalidates-old-navigation','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.toggleBootstrap(true);f.open();await f.reply(1,data([row(22)]));await f.reply(0,data([row(11)]));assert(displayed(f,22));assert.equal(f.opened.length,0,'old fallback cannot navigate over new modal');});
add('normal-to-fallback-invalidates-old-render','bug-lock',async()=>{const f=fixture();const old=f.open();f.toggleBootstrap(false);f.prompt('螺母');await f.reply(0,data([row(11)]));assert(!displayed(f,11,old.results),'new fallback entry invalidates old modal query');await f.reply(1,data([row(22)]));assert.deepEqual(f.opened,[goodUrl(22)]);});
add('normal-to-fallback-cancel-invalidates-old-render','bug-lock',async()=>{const f=fixture();const old=f.open();f.toggleBootstrap(false);f.prompt(null);await f.reply(0,data([row(11)]));assert(!displayed(f,11,old.results),'fallback cancellation invalidates old modal query');assert.equal(f.opened.length,0);});
add('fallback-cancel-then-current-fallback-works','control',async()=>{const f=fixture(false);f.prompt(null);f.prompt('螺母');await f.reply(0,data([row(22)]));assert.deepEqual(f.opened,[goodUrl(22)]);});


add('fallback-old-success-before-current-response','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt('螺母');await f.reply(0,data([row(11)]));assert.equal(f.opened.length,0,'superseded A cannot navigate while B is pending');await f.reply(1,data([row(22)]));assert.deepEqual(f.opened,[goodUrl(22)]);});
add('fallback-old-failure-before-current-response','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt('螺母');await f.reply(0,null,{network:'old fallback offline'});assert.equal(f.toasts.length,0,'superseded A failure is silent while B is pending');await f.reply(1,data([row(22)]));assert.deepEqual(f.opened,[goodUrl(22)]);});
add('fallback-current-failure-then-old-success','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt('螺母');await f.reply(1,null,{network:'current fallback offline'});await f.reply(0,data([row(11)]));assert.equal(f.opened.length,0,'current B failure cannot reactivate stale A');assert.equal(f.toasts.length,1);assert.match(f.toasts[0][0],/current fallback/);});
add('fallback-current-empty-then-old-success','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt('螺母');await f.reply(1,data([]));await f.reply(0,data([row(11)]));assert.equal(f.opened.length,0,'current B empty cannot reactivate stale A');assert.equal(f.toasts.length,1);assert.match(f.toasts[0][0],/未找到/);});
add('fallback-second-cancel-invalidates-business-failure','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt(null);await f.reply(0,{status:'error',msg:'old business rejection'});assert.equal(f.toasts.length,0,'cancel invalidates business rejection as well as network failure');});
add('fallback-new-module-invalidates-old-module','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.prompt('螺母',{key:'out_order',detailUrl:'/out_order/{id}',listUrl:'/out_order'});await f.reply(1,data([row(22,'螺母','/out_order/22')]));await f.reply(0,data([row(11)]));assert.deepEqual(f.opened,['http://fixture/out_order/22?embedded=1'],'entry generation is shared across modules');});
add('fallback-to-normal-old-error-is-local-silent','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.toggleBootstrap(true);f.open();await f.reply(1,data([row(22)]));await f.reply(0,null,{network:'old fallback offline'});assert(displayed(f,22));assert.equal(f.toasts.length,0,'old fallback error cannot interrupt new modal');});
add('fallback-to-normal-old-empty-is-local-silent','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.toggleBootstrap(true);f.open();await f.reply(1,data([row(22)]));await f.reply(0,data([]));assert(displayed(f,22));assert.equal(f.toasts.length,0,'old fallback empty warning cannot interrupt new modal');});
add('normal-to-fallback-old-error-does-not-render','bug-lock',async()=>{const f=fixture();const old=f.open();f.toggleBootstrap(false);f.prompt('螺母');const text=old.meta.textContent;await f.reply(0,null,{network:'old modal offline'});assert.equal(old.meta.textContent,text,'fallback entry invalidates old modal failure');await f.reply(1,data([row(22)]));assert.deepEqual(f.opened,[goodUrl(22)]);});
add('normal-to-fallback-cancel-old-error-does-not-render','bug-lock',async()=>{const f=fixture();const old=f.open();f.toggleBootstrap(false);f.prompt(null);const text=old.meta.textContent;await f.reply(0,null,{network:'old modal offline'});assert.equal(old.meta.textContent,text,'cancelled fallback entry invalidates old modal failure');});
add('fallback-to-normal-hide-still-invalidates-old-navigation','bug-lock',async()=>{const f=fixture(false);f.prompt('轴承');f.toggleBootstrap(true);f.open();f.hide();await f.reply(0,data([row(11)]));assert.equal(f.opened.length,0,'closing the newer modal never reactivates old fallback');});
add('fallback-two-cancellations-no-request','control',async()=>{const f=fixture(false);f.prompt(null);f.prompt(null);assert.equal(f.requests.length,0);assert.equal(f.opened.length,0);});
add('fallback-cancel-then-normal-works','control',async()=>{const f=fixture(false);f.prompt(null);f.toggleBootstrap(true);f.open();await f.reply(0,data([row(22)]));f.click(22);assert.deepEqual(f.opened,[goodUrl(22)]);});

(async()=>{const chosen=process.argv[3]?cases.filter(c=>c.name===process.argv[3]):cases;assert(chosen.length,'known case');const results=[];for(const c of chosen){try{await c.run();results.push({name:c.name,kind:c.kind,status:'passed'});}catch(error){results.push({name:c.name,kind:c.kind,status:'failed',classification:error.name==='AssertionError'?'business assertion':'harness/setup error',message:error.message,stack:error.stack});}}const summary={checked_at:new Date().toISOString(),source_sha256:crypto.createHash('sha256').update(fs.readFileSync(ROOT+'/app/static/js/app.js')).digest('hex'),api_sha256:crypto.createHash('sha256').update(fs.readFileSync(ROOT+'/app/static/js/api.js')).digest('hex'),base_sha256:crypto.createHash('sha256').update(fs.readFileSync(ROOT+'/app/templates/base.html')).digest('hex'),total:results.length,passed:results.filter(r=>r.status==='passed').length,failed:results.filter(r=>r.status==='failed').length,business_failures:results.filter(r=>r.classification==='business assertion').length,harness_errors:results.filter(r=>r.classification==='harness/setup error').length,results};console.log(JSON.stringify({total:summary.total,passed:summary.passed,failed:summary.failed,business_failures:summary.business_failures,harness_errors:summary.harness_errors,failures:results.filter(r=>r.status==='failed').map(r=>({name:r.name,classification:r.classification,message:r.message}))},null,2));process.exitCode=summary.harness_errors?2:summary.failed?1:0;})().catch(error=>{console.error(error);process.exitCode=2;});
