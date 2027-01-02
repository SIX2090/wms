'use strict';
// Verify the real container boundary before loading drivers or opening sockets.
const boundary = require('node:child_process').spawnSync(process.env.PYTHON || 'python',
 ['-I', '-S', '-B', require('node:path').join(__dirname, '../scripts/linux_test_runtime.py')], {encoding:'utf8'});
if (boundary.status !== 0) throw new Error('浏览器验证已阻止：隔离能力尚未证明；' + (boundary.stderr || ''));
// CI-only real Chrome; every server and database is owned by an OS temp folder.
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),net=require('node:net');
const {spawn,spawnSync}=require('node:child_process');
const {randomUUID}=require('node:crypto');
const {chromium}=require('../tools/browser_checks/node_modules/playwright-core');
const repo=path.resolve(__dirname,'..'), output=path.join(repo,'output/browser-material');
fs.mkdirSync(output,{recursive:true});
const scratch=fs.mkdtempSync(path.join(os.tmpdir(),'wms-browser-'));
const proof={scope:'Real Chrome,synthetic temporary databases only;no production/hardware/external requests',phases:[]};
const password='AuditOnly2026!';
let activePage;
function check(value,message){if(!value)throw new Error(message);}
function benchmarkName(index){return '同场景合成录入-'+index;}
async function submitAndObserve(page, pathname, trigger) {
 const origin = new URL(page.url()).origin;
 const matches = url => url.origin === origin && url.pathname === pathname;
 let resolveSnapshot,rejectSnapshot,forwarded=0;
 const snapshot = new Promise((resolve,reject)=>{resolveSnapshot=resolve;rejectSnapshot=reject;});
 const relay = async route => {
  if(route.request().method()!=='POST')return route.fallback();
  let upstream;
  try{
   forwarded++;
   upstream=await route.fetch({maxRedirects:0,maxRetries:0});
   const captured={status:upstream.status(),text:await upstream.text()};
   resolveSnapshot(captured);
   await route.fulfill({response:upstream});
  }catch(error){rejectSnapshot(error);await route.abort().catch(()=>{});}
  finally{if(upstream)await upstream.dispose();}
 };
 await page.route(matches,relay);
 try{
  const [captured,response]=await Promise.all([
   snapshot,page.waitForResponse(r=>matches(new URL(r.url()))&&r.request().method()==='POST'),
   Promise.resolve().then(trigger)
  ]);
  check(forwarded===1,'Expected one upstream write without retries');
  check(response.status()===captured.status,'Delivered status differs from upstream response');
  return captured;
 }finally{
  if(!page.isClosed())await page.unroute(matches,relay).catch(error=>{if(!page.isClosed())throw error;});
 }
}
async function ordinarySaveControl(page) {
 // Bootstrap icons can prefix the accessible name with a private-use glyph.
 const control = page.getByRole('button', {name: /^[\s\uE000-\uF8FF]*保存(?:草稿)?$/u});
 check(await control.count() === 1, 'Expected exactly one visible ordinary save control');
 check(await control.getAttribute('data-wms-save-complete') === null &&
       await control.getAttribute('data-wms-save-complete-proxy') === null,
       'Refusing a save-and-complete action');
 return control;
}
function git(args){const r=spawnSync('git',args,{cwd:repo,encoding:'utf8'});check(r.status===0,'Git verification failed: '+args[0]);return r.stdout.trim();}
async function server(source,label){
 const root=path.join(scratch,label);fs.mkdirSync(root);let port=0;const instance=randomUUID();
 const log=fs.createWriteStream(path.join(output,'server-'+label+'.log'));
 const child=spawn(process.env.PYTHON||'python',[path.join(repo,'tests/material_browser_server.py'),'--root',root,'--source-root',source,'--port',String(port),'--instance',instance],{cwd:repo,stdio:['ignore','pipe','pipe'],windowsHide:true});
 child.stderr.on('data',data=>log.write(data));let buffer='',ready=false;
 await new Promise((resolve,reject)=>{
  const timer=setTimeout(()=>reject(Error('Isolated server startup timed out')),45000);
  child.once('error',reject);child.once('exit',code=>{if(!ready){clearTimeout(timer);reject(Error('Isolated server exited '+code));}});
  child.stdout.on('data',data=>{log.write(data);buffer+=data.toString();let end;
   while((end=buffer.indexOf('\n'))>=0){const line=buffer.slice(0,end);buffer=buffer.slice(end+1);let receipt;
    try{receipt=JSON.parse(line);}catch{continue;}
    if(receipt.ready===true&&receipt.instance===instance&&receipt.pid===child.pid&&Number.isInteger(receipt.port)&&receipt.port>=10240&&receipt.port<=65535){
     port=receipt.port;ready=true;clearTimeout(timer);resolve();}
   }
  });
 }).catch(error=>{child.kill();throw error;});
 return {origin:'http://127.0.0.1:'+port,instance,root,async close(){if(child.exitCode===null){child.kill();await new Promise(resolve=>{child.once('exit',resolve);setTimeout(resolve,5000);});}log.end();}};
}
async function login(context,fixture,username,tab='管理员',existingPage=null){
 const page=existingPage || await context.newPage();const response=await page.goto(fixture.origin+'/login');
 check(await response.headerValue('x-wms-isolated-test')===fixture.instance,'Wrong server;refusing credentials');
 await page.getByRole('tab',{name:tab,exact:true}).click();
 await page.getByRole('textbox',{name:'用户名',exact:true}).fill(username);
 await page.getByRole('textbox',{name:'密码',exact:true}).fill(password);
 await page.getByRole('button',{name:'登录',exact:true}).click();await page.waitForURL(url=>url.pathname!='/login');return page;
}
function materialDialogFits(dialog) {
 const body=dialog.querySelector('.modal-body');
 const rect=selector=>dialog.querySelector(selector).getBoundingClientRect();
 const header=rect('.modal-header'), footer=rect('.modal-footer'), box=rect('.modal-content');
 body.scrollTop=body.scrollHeight;
 const remark=rect('textarea[name=remark]');
 const wideSpec=innerWidth<768 || rect('input[name=spec]').width>=rect('input[name=name]').width-1;
 return wideSpec && header.top>=0 && footer.bottom<=innerHeight && footer.bottom<=box.bottom+1 &&
        body.scrollTop>0 && body.scrollWidth<=body.clientWidth+1 &&
        remark.top>=header.bottom-1 && remark.bottom<=footer.top+1 &&
        rect('.modal-header').top===header.top && rect('.modal-footer').bottom===footer.bottom;
}
async function exercise(browser,fixture,migrated){
 const label=migrated?'current':'baseline',record={label,controls:[],posts:[],timings:[],pageErrors:[]};proof.phases.push(record);
 const context=await browser.newContext({viewport:{width:1180,height:900}});
 await context.route('**/*',route=>route.request().url().startsWith(fixture.origin+'/')?route.continue():route.abort());
 await context.addInitScript(()=>{window.__normalCspViolations=[];document.addEventListener('securitypolicyviolation',event=>window.__normalCspViolations.push(event.effectiveDirective));});
 const page=await login(context,fixture,'browser-a');activePage=page;
 page.on('pageerror',e=>record.pageErrors.push(e.message));page.on('dialog',d=>d.accept().catch(()=>{}));
 page.on('request',r=>{if(r.method()==='POST')record.posts.push(new URL(r.url()).pathname);});
 let response=await page.goto(fixture.origin+'/material/add?embedded=1');
 record.policyCount=(await response.headersArray()).filter(h=>h.name.toLowerCase()==='content-security-policy').length;
 check(record.policyCount===(migrated?2:1),'Unexpected page policy profile');
 for(let i=0;i<3;i++){
  record.stage='dialog-control-'+i;
  await page.getByTitle('新增单位',{exact:true}).click();await page.locator('#addUnitModal').waitFor({state:'visible'});
  await page.locator('#addUnitModal').getByRole('button',{name:'取消',exact:true}).click();
  check(await page.locator('#addUnitModal').count()===0,'Cancel did not close dialog');record.controls.push({url:page.url(),closed:true});
 }
 await page.getByTitle('新增单位',{exact:true}).click();await page.keyboard.press('Escape');
 record.escapeStillOpen=await page.locator('#addUnitModal').isVisible();check(record.escapeStillOpen===!migrated,'Escape behavior mismatch');
 if(record.escapeStillOpen)await page.locator('#addUnitModal').getByRole('button',{name:'取消',exact:true}).click();
 else check(await page.getByTitle('新增单位',{exact:true}).evaluate(el=>el===document.activeElement),'Escape did not restore focus');
 await page.getByTitle('新增单位',{exact:true}).click();
 await page.locator('#addUnitForm input[name=code]').fill('CI-UNIT');await page.locator('#addUnitForm input[name=name]').fill('合成浏览器单位');
 const unitsBefore=record.posts.filter(p=>p==='/unit/add').length;
 await page.locator('#addUnitForm button[type=submit]').dblclick();await page.waitForTimeout(900);
 record.unitDoublePosts=record.posts.filter(p=>p==='/unit/add').length-unitsBefore;
 check(record.unitDoublePosts===(migrated?1:2),'Repeated unit submit was not handled as expected');
 check(await page.locator('#unitSearch').inputValue()==='合成浏览器单位','New unit was not selected');
 if(migrated){
  await page.getByTitle('新增单位',{exact:true}).click();await page.locator('#addUnitForm input[name=code]').fill('PCS');
  await page.locator('#addUnitForm input[name=name]').fill('失败后保留单位输入');
  await page.locator('#addUnitForm button[type=submit]').click();await page.waitForTimeout(600);
  check(await page.locator('#addUnitForm input[name=name]').inputValue()==='失败后保留单位输入','Unit failure lost input');
  check(await page.locator('#addUnitForm button[type=submit]').isEnabled(),'Unit failure left save disabled');
  await page.keyboard.press('Escape');check(await page.locator('#addUnitModal').count()===0,'Unit retry dialog did not close');
 }
 await page.locator('#addMaterialForm input[name=code]').fill('CI-MATERIAL');await page.locator('#addMaterialForm input[name=name]').fill('合成物料重复点击');
 const materialBefore=record.posts.filter(p=>p==='/material/add').length;
 await page.locator('#addMaterialForm button[type=submit]').dblclick();await page.waitForTimeout(900);
 record.materialDoublePosts=record.posts.filter(p=>p==='/material/add').length-materialBefore;
 check(record.materialDoublePosts===(migrated?1:2),'Repeated material submit was not handled as expected');
 await page.goto(fixture.origin+'/material/add?embedded=1');
 await page.locator('#addMaterialForm input[name=code]').fill('SYN-M');await page.locator('#addMaterialForm input[name=name]').fill('保留物料输入');
 if(migrated){
  await page.locator('#addMaterialForm button[type=submit]').click();await page.waitForTimeout(650);
  check(await page.locator('#addMaterialForm input[name=name]').inputValue()==='保留物料输入','Material failure lost input');
  check(await page.locator('#addMaterialForm button[type=submit]').isEnabled(),'Material failure left save disabled');
 }
 await page.locator('#addMaterialForm input[name=code]').fill('CI-KEYBOARD');
 await page.locator('#unitSearch').fill('KG');await page.keyboard.press('ArrowDown');await page.keyboard.press('Enter');
 check(await page.locator('#unitIdHidden').inputValue()==='2','Unit keyboard identity changed');
 const shortcutBefore=record.posts.filter(p=>p==='/material/add').length;
 await page.keyboard.press('Control+s');await page.waitForTimeout(750);
 record.shortcutPosts=record.posts.filter(p=>p==='/material/add').length-shortcutBefore;
 check(record.shortcutPosts===(migrated?1:0),'Ordinary save shortcut mismatch');
 if(migrated)await page.waitForURL(url=>url.pathname==='/material');
 for(let i=0;i<3;i++){
  record.stage='material-timing-'+i;
  await page.goto(fixture.origin+'/material/add?embedded=1');
  await page.locator('#addMaterialForm input[name=code]').fill('BENCH-'+label+'-'+i);
  await page.locator('#addMaterialForm input[name=name]').fill(benchmarkName(i));
  const begin=Date.now();
  const saved=await submitAndObserve(page,'/material/add',()=>page.locator('#addMaterialForm button[type=submit]').click());
  check(saved.status===200,'Benchmark material save failed: '+saved.status+' '+saved.text.slice(0,200));
  await page.waitForURL(url=>url.pathname==='/material');record.timings.push({flow:'material-create',milliseconds:Date.now()-begin});
 }
 for(const family of ['in_order','out_order'])for(let i=0;i<2;i++){
  record.stage=family+'-timing-'+i;
  const id=i+1,detail='/'+family+'/'+id,action=detail+'/complete';
  await page.goto(fixture.origin+(family==='out_order'?'/other_out_order/add':'/in_order/add')+'?order_id='+id+'&embedded=1');
  if(migrated && i===0) await require('./document_toolbar_check.cjs')(page);
  await page.locator('[name="remark"]').fill('同场景草稿-'+label+'-'+i);
  const control=migrated?page.locator('button[data-wms-save-complete]:visible, button[data-wms-save-complete-proxy]:visible'):await ordinarySaveControl(page);
  if(migrated){
   check(await control.count()===1,'Expected one save-and-post control');
   const expectedPostingLabel=family==='in_order'?'确认入库':'确认出库';
   check((await control.innerText()).trim()===expectedPostingLabel,'Unexpected posting label');
   check(await control.getAttribute('data-wms-save-complete')!==null ||
         await control.getAttribute('data-wms-save-complete-proxy')!==null,'Missing stock posting action');
  }
  const begin=Date.now();
  const before=record.posts.length;
  const saved=await submitAndObserve(page,'/'+family+'/add',()=>control.click());
  const body=JSON.parse(saved.text);
  check(saved.status===200&&body.status==='success','Core draft save failed');
  check(body.id===id,'Core draft save changed the document identity');
  if(migrated)check(body.completed===true,'Single save request must finish posting '+detail);
  await page.waitForURL(url=>url.pathname===detail);
  if(migrated){
   // replaceState may precede the policy reload. Observe the posted order itself
   // before navigating away, not just the URL or the outgoing edit form.
   await page.waitForFunction(path=>{
    const sheet=document.getElementById('wmsDocumentPage');
    return location.pathname===path && document.readyState==='complete' &&
     sheet?.dataset.layout==='view' && sheet.dataset.status==='completed' &&
     !!sheet.dataset.number && document.getElementById('wmsDocumentBody')?.inert===false;
   },detail);
   check(await page.locator('#wmsDocumentPage').count()===1,'Multiple posted sheets '+detail);
  }
  check(record.posts.slice(before).filter(p=>p==='/'+family+'/add').length===1,'Unexpected save count');
  check(!record.posts.includes(action),'Duplicate completion outside save transaction');
  const snapshot=await (await page.request.get(fixture.origin+'/__lab/state',{headers:{'X-Lab-Instance':fixture.instance},maxRedirects:0})).json();
  const expected=migrated?(family==='in_order'?[26,28]:[27,25])[i]:25;
  check(snapshot.stock===expected&&snapshot.transaction_stock===expected&&snapshot.location_stock===25,
        'Unexpected inventory after '+detail);
  record.timings.push({flow:family+'-draft-edit',milliseconds:Date.now()-begin});
 }
 if(migrated){
  record.stage='material-csp-and-second-account';
  await page.goto(fixture.origin+'/material/add?embedded=1');
  record.normalCspViolations=await page.evaluate(()=>window.__normalCspViolations);
  check(record.normalCspViolations.length===0,'CSP blocked a normal page operation');
  record.privateModule=await page.evaluate(()=>typeof window.showAddUnitModal==='undefined'&&typeof window.resolveMaterialRelation==='undefined');
  check(record.privateModule,'Material module leaked page globals');
  await page.evaluate(()=>{
   window.__violations=[];document.addEventListener('securitypolicyviolation',e=>window.__violations.push(e.effectiveDirective));
   const script=document.createElement('script');script.textContent='window.__probeInline=true';document.body.appendChild(script);
   const button=document.createElement('button');button.id='csp-inline-probe';button.textContent='安全探针';button.setAttribute('onclick','window.__probeAttribute=true');document.body.appendChild(button);
  });
  await page.locator('#csp-inline-probe').click();
  await page.addScriptTag({url:fixture.origin+'/__lab/csp-probe.js?instance='+fixture.instance});await page.waitForTimeout(200);
  record.csp=await page.evaluate(()=>({inline:!!window.__probeInline,attribute:!!window.__probeAttribute,eval:!!window.__probeEval,
    loaded:!!window.__probeLoaded,evalError:window.__probeEvalError,violations:window.__violations}));
  check(record.csp.loaded&&!record.csp.inline&&!record.csp.attribute&&!record.csp.eval&&record.csp.evalError==='EvalError','CSP did not block unapproved execution');
  await page.screenshot({path:path.join(output,'material-current.png')});
  const other=await browser.newContext();await other.route('**/*',route=>route.request().url().startsWith(fixture.origin+'/')?route.continue():route.abort());const otherPage=await login(other,fixture,'browser-b');
  const otherResponse=await otherPage.goto(fixture.origin+'/material/add?embedded=1');
  check((await otherResponse.headersArray()).filter(h=>h.name.toLowerCase()==='content-security-policy').length===2,'Second account lost page policy');
  await otherPage.locator('#unitSearch').fill('合成浏览器单位');await otherPage.keyboard.press('ArrowDown');await otherPage.keyboard.press('Enter');
  check(await otherPage.locator('#unitIdHidden').inputValue()!=='','Saved unit was not persistent for another account');await other.close();
  await page.getByRole('link',{name:/返回$/}).click();await page.waitForURL(url=>url.pathname==='/material');record.returnNavigation=true;
 }
 const state=await (await page.request.get(fixture.origin+'/__lab/state',{headers:{'X-Lab-Instance':fixture.instance},maxRedirects:0})).json();
 check(state.stock===25&&state.location_stock===25&&state.transaction_stock===25,'Entry actions changed inventory');
 const expectedStatus=migrated?'completed':'pending';
 for(const documents of [state.inbound,state.outbound]){
  check(documents.length===2&&documents.every(r=>r.status===expectedStatus),'Unexpected stock document status');
  for(const i of [0,1])check(documents.some(r=>r.remark==='同场景草稿-'+label+'-'+i),'Edited remark was lost');
 }
 for(const code of ['CI-MATERIAL','BENCH-'+label+'-0'])check(state.materials.filter(r=>r.code===code).length===1,'Duplicate material rows');
 check(state.units.filter(r=>r.code==='CI-UNIT').length===1,'Duplicate unit rows');record.state=state;
 if(migrated)check(state.materials.filter(r=>r.code==='CI-KEYBOARD'&&r.unit_id===2).length===1,'Ordinary keyboard save did not persist the selected unit');
 if(migrated){
  record.stage='material-desktop-resize';
  await page.goto(fixture.origin+'/material?embedded=1');
  for(const width of [1647,1360,1116,710,1647]){
   await page.setViewportSize({width,height:810});
   const tree=await page.locator('.material-category-panel').boundingBox();
   const list=await page.locator('.material-list-panel').boundingBox();
   check(tree&&list&&tree.width===240&&tree.x+tree.width<=list.x&&tree.y===list.y,
         'Material category tree moved above the list at embedded width '+width);
  }
  record.stage='material-dialog-scroll';
  for(const [trigger,modal] of [['[data-material-action="editMaterialRow"]','#editModal'],['#toolbarAddBtn','#addModal']]){
   await page.setViewportSize({width:1366,height:620});
   await page.locator(trigger).first().click();
   const dialog=page.locator(modal+'.show');
   await dialog.locator('input[name=code]').waitFor({state:'visible'});
   await dialog.locator('.modal-header .btn-close').click({trial:true});
   for(const width of [1366,815,390]){
    await page.setViewportSize({width,height:620});
    check(await dialog.evaluate(materialDialogFits),modal+' overflow at '+width);
   }
   await dialog.locator('.modal-footer [data-bs-dismiss]').click();
   await page.locator(modal).waitFor({state:'hidden'});
  }
  record.h5=[];record.stage='h5-native-navigation';
  for(const width of [320,375,414]){
   await page.setViewportSize({width,height:820});
   await page.goto(fixture.origin+'/');
   await page.waitForURL(url=>url.pathname==='/mobile');
   check(await page.title()==='WMS · 首页','H5 browser title differs from app name');
   check(await page.locator('.h5-app-brand').innerText()==='WMS','H5 visible app name is wrong');
   check(JSON.stringify(await page.locator('.h5-section-title').allTextContents())===JSON.stringify(['开始作业','查询与报表','资料与工具']),'H5 workbench groups differ from native');
   const nav=page.getByRole('navigation',{name:'手机端主导航',exact:true});
   await nav.waitFor({state:'visible'});
   check(await nav.locator('a').count()===5,'H5 main navigation lost an entry');
   const layout=await page.evaluate(()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,
    nav:document.querySelector('.h5-app-nav').getBoundingClientRect().toJSON(),
    cards:[...document.querySelectorAll('.h5-function-card')].map(e=>e.getBoundingClientRect().toJSON())}));
   check(layout.scroll<=layout.width+1,'H5 home overflows phone viewport');
   check(layout.cards.length===10,'H5 home is missing a card or shows a duplicate');
   check(layout.cards.every(c=>c.width>0&&c.x>=-1&&c.right<=layout.width+1),'H5 home cards are clipped');
   check(JSON.stringify(await page.locator('.h5-function-card strong').allTextContents())===JSON.stringify(['入库','出库','查库存','盘点','期初库存','库存台账','报表中心','物料档案','识别单据','识物']),'H5 card names or entry order changed');
   check(Math.abs(layout.cards[0].y-layout.cards[1].y)<2&&layout.cards[2].width>layout.cards[0].width*1.7,'H5 primary tasks must share a row and stock query must span the row');
   await page.screenshot({path:path.join(output,'h5-home-'+width+'.png'),fullPage:true});
   await nav.getByRole('link',{name:'入库',exact:true}).click();
   await page.waitForURL(url=>url.pathname==='/mobile/scan'&&url.searchParams.get('mode')==='in');
   check(await page.locator('#barcodeBtn').isVisible()&&await page.locator('#cameraBtn').isVisible(),'H5 camera or recognition entry is hidden');
   check(await page.getByRole('navigation',{name:'手机端主导航',exact:true}).locator('[aria-current="page"]').getAttribute('data-mobile-tab')==='in','H5 active tab is wrong');
   await page.getByRole('navigation',{name:'手机端主导航',exact:true}).getByRole('link',{name:'我的',exact:true}).click();
   await page.waitForURL(url=>url.pathname==='/mobile/me');
   check(await page.locator('.h5-profile-account').innerText().then(text=>text.includes('browser-a')),'H5 account does not match the authenticated actor');
   await page.getByRole('navigation',{name:'手机端主导航',exact:true}).getByRole('link',{name:'首页',exact:true}).click();
   await page.waitForURL(url=>url.pathname==='/mobile'||url.pathname==='/mobile/');
   await page.getByRole('link',{name:'业务流程',exact:true}).click();
   await page.waitForURL(url=>url.pathname==='/workflow/sales-to-delivery'&&url.searchParams.get('mobile')==='1');
   check(await page.getByRole('heading',{name:'报价、送货与退货工作流程'}).isVisible(),'H5 workflow heading is hidden');
   const diagram=page.locator('img[src$="/sales-delivery-workflow.png"]');
   const image=await diagram.evaluate(async img=>{
    await img.decode();
    return {width:img.naturalWidth,right:img.getBoundingClientRect().right,viewport:innerWidth};
   });
   check(image.width===1680&&image.right<=image.viewport+1,'H5 workflow diagram is missing or clipped');
   check(await nav.isVisible(),'H5 chrome was lost on workflow navigation');
   await nav.getByRole('link',{name:'首页',exact:true}).click();
   await page.waitForURL(url=>url.pathname==='/mobile'||url.pathname==='/mobile/');
   await page.locator('.h5-function-card').filter({hasText:'物料档案'}).click();
   await page.waitForURL(url=>url.pathname==='/material'&&url.searchParams.get('mobile')==='1');
   check(await page.getByRole('navigation',{name:'手机端主导航',exact:true}).isVisible(),'H5 chrome was lost on material navigation');
   const tree=await page.locator('.material-category-panel').boundingBox();
   const list=await page.locator('.material-list-panel').boundingBox();
   check(tree&&list&&tree.y+tree.height<=list.y,'H5 material categories should stay above the list');
   record.h5.push({width,layout,navigation:true});
   console.log(JSON.stringify({h5_width:width,navigation:true,no_horizontal_overflow:true,account_matches:true}));
  }
 }
 check(record.pageErrors.length===0,'Unexpected page script error');await context.close();
}
module.exports = {chromium, server, login, repo};
if (require.main === module) (async()=>{
 let browser,fixture;
 try{
  const request=JSON.parse(fs.readFileSync('/opt/wms-ci-request.json','utf8'));
  proof.sha=request.sha;const base=request.baseline;
  check(/^[0-9a-f]{40}$/.test(base),'Missing exact baseline checked by source exporter');
  const migratedBefore=fs.existsSync('/opt/wms-baseline/app/static/js/pages/material-add.js');
  browser=await chromium.launch({executablePath:'/usr/bin/chromium',headless:true});proof.browser=browser.version();
  if(!migratedBefore){
   const old=path.join(scratch,'old-source');fs.cpSync('/opt/wms-baseline',old,{recursive:true,errorOnExist:true,force:false});
   proof.physicalBaseline=base;fixture=await server(old,'baseline-data');await exercise(browser,fixture,false);await fixture.close();fixture=null;
  }else proof.baselineNote='Parent already migrated;current regression remains mandatory. Earlier R8 baseline evidence retained.';
  fixture=await server(repo,'current-data');await exercise(browser,fixture,true);
  await fixture.close();fixture=null;
  fixture=await server(repo,'workspace');
  const context=await browser.newContext({viewport:{width:1366,height:768}});
  try {
   await context.route('**/*',route=>route.request().url().startsWith(fixture.origin+'/')?route.continue():route.abort());
   const page=await login(context,fixture,'browser-a');
   page.setDefaultTimeout(12000);
   await require('./workspace_script_policy.cjs')(page,fixture.origin);
   proof.workspaceScriptPolicy=true;
  } finally {
   await context.close();
  }
  proof.success=true;
 }catch(error){
  proof.success=false;proof.failure=String(error.stack||error).replaceAll(password,'[synthetic-test-password]');process.exitCode=1;
  if(activePage&&!activePage.isClosed()){
   try{
    proof.failurePage={url:activePage.url(),title:await activePage.title(),buttons:await activePage.locator('button').evaluateAll(nodes=>nodes.map(node=>({text:node.textContent.trim(),visible:!!node.getClientRects().length,disabled:node.disabled,ordinary:node.hasAttribute('data-wms-save'),complete:node.hasAttribute('data-wms-save-complete')||node.hasAttribute('data-wms-save-complete-proxy')})))};
    await activePage.screenshot({path:path.join(output,'failure-page.png'),timeout:5000});
   }catch(snapshotError){proof.failureSnapshotError=String(snapshotError.message);}
  }
 }
 finally{if(fixture)await fixture.close();if(browser)await browser.close();fs.writeFileSync(path.join(output,'proof.json'),JSON.stringify(proof,null,2));}
 console.log(JSON.stringify({success:proof.success,browser:proof.browser,phases:proof.phases.map(p=>p.label),failure:proof.failure}));
})().catch(error=>{console.error(String(error).replaceAll(password,'[synthetic-test-password]'));process.exitCode=1;});
