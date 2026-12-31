"""Execute the real H5 bindings and submit listener in four modes (BUG-2026-10-21-009)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("mode", ["in", "out"])
def test_batch_submit_preserves_context_and_recovers_after_failure(mode):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required")
    source = (ROOT / "app/templates/mobile_scan.html").read_text(encoding="utf-8")
    batch = source[source.index("    function renderBatchQueue()"):source.index("    function resetForNextScan(")]
    program = r'''
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
function element() {
    return {children: [], listeners: {}, attributes: {},
        set innerHTML(value) { this.children = []; },
        appendChild(child) { this.children.push(child); },
        querySelector(selector) { return this[selector] ??= element(); },
        setAttribute(name, value) { this.attributes[name] = value; },
        addEventListener(name, handler) { this.listeners[name] = handler; }};
}
const requests = [];
const ctx = {
    mode: process.argv[1], canWrite: true, batchQueue: [
        {code: 'SYN-1', quantity: '3', warehouse: '甲仓', location: 'A-07', target: ''}
    ], batchSubmitting: false, pendingBatchRequestId: null,
    newRequestId: () => 'batch-' + requests.length, setStatus() {}, addHistory() {},
    document: {createElement: element},
    WMS: {api: {postRaw(url, payload) {
        return new Promise((resolve, reject) => requests.push({url, payload, resolve, reject}));
    }}}
};
for (const name of ['batchCount', 'batchPanel', 'batchList', 'batchContext', 'batchMode',
    'batchSubmitBtn', 'warehouseInput', 'locationInput', 'remarkInput', 'submitBtn']) ctx[name] = element();
ctx.warehouseInput.value = '乙仓';
ctx.locationInput.value = 'B-02';
ctx.remarkInput.value = '';
vm.runInNewContext(fs.readFileSync(0, 'utf8'), ctx);
const tick = () => new Promise(resolve => setImmediate(resolve));
(async () => {
    ctx.renderBatchQueue();
    assert.equal(ctx.warehouseInput.readOnly, true);
    assert.equal(ctx.locationInput.readOnly, true);
    assert.match(ctx.batchContext.textContent, /甲仓.*A-07/);
    const summaries = () => ctx.batchList.children.flatMap(row =>
      row.children.filter(e => e.className === 'mobile-batch-repeat').map(e => e.textContent));
    const append = (line) => { ctx.batchQueue.push({...ctx.batchQueue[0], ...line}); ctx.renderBatchQueue(); };
    const removeLast = () => ctx.batchList.children.at(-1).querySelector('button').listeners.click();
    ctx.batchQueue[0].unit = '件';
    append({code:'SYN-9', quantity:'200'});
    append({quantity:'4', target:'机修'});
    assert.equal(ctx.batchQueue.length, 3);
    assert.deepEqual(summaries(), ['同码 2 行，合计 7 件']);
    append({quantity:'0.1'});
    append({quantity:'0.2'});
    assert.deepEqual(summaries(), ['同码 4 行，合计 7.3 件']);
    append({quantity:'0.012'});
    assert.deepEqual(summaries(), ['同码 5 行，数量待核对']);
    removeLast();
    append({quantity:'2',unit:'箱'});
    assert.deepEqual(summaries(), ['同码 5 行，数量待核对']);
    removeLast();
    assert.deepEqual(summaries(), ['同码 4 行，合计 7.3 件']);
    removeLast(); removeLast(); removeLast();
    assert.deepEqual(summaries(), []);
    removeLast();
    assert.equal(ctx.batchQueue.length, 1);
    assert.equal(ctx.batchQueue[0].quantity, '3');
    assert.equal(requests.length, 0);
    ctx.submitBatchQueue();
    ctx.submitBatchQueue();
    assert.equal(requests.length, 1);
    assert.equal(requests[0].payload.warehouse, '甲仓');
    assert.equal(requests[0].payload.location, 'A-07');
    assert.deepEqual(Object.keys(requests[0].payload.lines[0]).sort(), ['location', 'material_code', 'quantity', 'target']);
    assert.equal(ctx.submitBtn.disabled, true);
    assert.equal(ctx.batchList.children[0].querySelector('button').disabled, true);
    requests[0].reject(Error('network'));
    await tick();
    assert.equal(ctx.submitBtn.disabled, false);
    ctx.submitBatchQueue();
    assert.equal(requests[1].payload.request_id, requests[0].payload.request_id);
    requests[1].reject({status: 400, message: '校验失败'});
    await tick();
    ctx.batchList.children[0].querySelector('button').listeners.click();
    assert.equal(ctx.batchQueue.length, 0);
    assert.equal(ctx.submitBtn.disabled, false);
    assert.equal(ctx.warehouseInput.readOnly, false);
    assert.equal(ctx.locationInput.readOnly, false);
    ctx.batchQueue.push({code: 'SYN-2', quantity: '2', warehouse: '乙仓', location: 'B-02'});
    ctx.submitBatchQueue();
    assert.notEqual(requests[2].payload.request_id, requests[0].payload.request_id);
    assert.equal(requests[2].payload.warehouse, '乙仓');
    requests[2].resolve({status: 'success'});
    await tick();
    assert.equal(ctx.batchCount.textContent, '0');
    assert.equal(ctx.submitBtn.disabled, false);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    result = subprocess.run([node, "-e", program, mode], input=batch, capture_output=True,
                            text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("mode", ["in", "out", "query", "check"])
@pytest.mark.parametrize("scenario", ["success", "network", "prepare", "batch", "http", "html", "expired401", "expired419", "business"])
def test_scan_submit_runtime(mode, scenario):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required")
    source = (ROOT / "app/templates/mobile_scan.html").read_text(encoding="utf-8")
    bindings = source[source.index("    var mode = shell.dataset.mode"):source.index("    function newRequestId")]
    lookup = source[source.index("    function lookupMaterial()"):source.index("    function stopBarcodeScanner()")]
    render = (source[source.index("    function formatQty("):source.index("    function rememberScanWarehouse(")]
              + source[source.index("    function renderMaterial("):source.index("    function renderMatches(")])
    listener = source[source.index("    scanForm.addEventListener('submit'"):source.index("    var cameraBtn =")]
    script = r'''
const assert=require('node:assert/strict'),vm=require('node:vm');
const p=JSON.parse(require('node:fs').readFileSync(0,'utf8'));let handler,requests=[],messages=[],history=[],queueRenders=0,fail=p.scenario;
const query=p.mode==='query';
const button={disabled:false};
const fields={scanCode:{value:'AUD-M001'},submitBtn:button,
 scanForm:{addEventListener:(name,fn)=>{handler=fn;}},quantityInput:{value:'2'},
 warehouseInput:{value:'Audit A',closest:()=>({classList:{contains:()=>query}}),focus:()=>{}}, matchList:{},materialCard:{},
 remarkInput:{value:'memo'},targetInput:{value:'target'},
 batchMode:{checked:p.scenario==='batch' && ['in','out'].includes(p.mode)}};
if(p.mode==='check'){fields.scanAreaInput={value:'A1'};fields.scanReasonInput={value:'damaged'};}
const material={code:'AUD-M001'};
const ctx={shell:{dataset:{mode:p.mode,canWrite:query?'0':'1'}},document:{getElementById:id=>fields[id]??null,querySelector:()=>({content:'fixture-csrf'})},
 Promise,Headers,FormData:class{},confirm:()=>false,setTimeout(){},location:{href:'original'},checkOrderSelect:{value:'9'},checkOrderTip:null,
 lookupMaterial:()=>{ctx.renderMaterial(material);return Promise.resolve(material);},newRequestId:()=>{if(fail==='prepare')throw new Error('prepare failed');return 'req-1';},
 setStatus:(msg)=>messages.push(msg),csrfHeaders:x=>x,sessionExpiredError:()=>null,
 fetch:(url,options)=>{requests.push({url,method:options.method,data:options.body?JSON.parse(options.body):null});return fail==='network'?Promise.reject(new Error('offline')):Promise.resolve({ok:!['http','html','expired401','expired419'].includes(fail),status:fail==='http'?400:fail==='html'?503:fail==='expired401'?401:fail==='expired419'?419:200,json:()=>fail==='html'?Promise.reject(SyntaxError('HTML')):Promise.resolve({status:['http','business'].includes(fail)?'error':'success',msg:['http','business'].includes(fail)?'fixture failure':'ok',data:query?material:{material}})});},
 addHistory:(...entry)=>history.push(entry),resetForNextScan:()=>{},refreshCheckProgress:()=>{},
 renderBatchQueue:()=>{queueRenders++;}};
for(const id of ['materialCode','materialName','materialSpec','materialStock','materialUnit',
                'materialCategory','materialSupplier','materialPrice','locationList']) fields[id]={};
ctx.window=ctx;vm.createContext(ctx);vm.runInContext(p.api,ctx);vm.runInContext(p.bindings,ctx);
vm.runInContext(p.render,ctx);
if(query)vm.runInContext(p.lookup,ctx);
vm.runInContext(p.listener,ctx);
const flush=()=>new Promise(r=>setImmediate(r));
(async()=>{
 if(fields.batchMode.checked){
   for(const invalid of ['0', '', '-1']){
     fields.quantityInput.value=invalid;
     handler({preventDefault:()=>{}});await flush();await flush();
     assert.equal(ctx.batchQueue.length,0,'invalid quantity entered the queue');
     assert.equal(queueRenders,0);assert.equal(requests.length,0);
     assert.equal(button.disabled,false);assert.equal(fields.quantityInput.value,invalid);
     assert.match(messages.at(-1),/数量.*大于/);
   }
   fields.quantityInput.value='2';
 }
 handler({preventDefault:()=>{}});await flush();await flush();
 assert.equal(button.disabled,false,'submit must recover on success and exceptions');
 if(query){
  assert.deepEqual(requests,[{url:'/mobile/api/stock_lookup?code=AUD-M001&warehouse=Audit%20A',method:'GET',data:null}]);
  const errors={network:'offline',http:'fixture failure',business:'fixture failure',html:'请求失败 (503)',expired401:'登录已过期，请重新登录',expired419:'登录已过期，请重新登录'};
  assert.equal(messages.at(-1),errors[fail]||'查询成功');
  if(errors[fail]){
   assert.equal(history.length,0);fail='success';handler({preventDefault:()=>{}});await flush();await flush();
   assert.equal(requests.length,2);assert.equal(requests[1].method,'GET');assert.equal(messages.at(-1),'查询成功');
  }
  assert.deepEqual(history,[['查询成功',material]]);
  return;
 }
 const batch=fields.batchMode.checked;
 if(fail==='prepare'){assert.equal(requests.length,0);assert(messages.includes('prepare failed'));}
 else if(batch){assert.equal(requests.length,0);assert.equal(ctx.batchQueue.length,1);assert.equal(queueRenders,1);}
 else{assert.equal(requests.length,1,'real submit listener must send a request: '+JSON.stringify(messages));assert.equal(requests[0].data.area,p.mode==='check'?'A1':'');
  assert.equal(requests[0].data.reason,p.mode==='check'?'damaged':'');
  if(p.mode==='check')assert.equal(requests[0].data.check_id,'9');
  if(fail==='network')assert(messages.includes('offline'));else if(['http','business'].includes(fail))assert(messages.includes('fixture failure'));else if(fail==='html')assert(messages.includes('请求失败 (503)'));else if(fail.startsWith('expired'))assert(messages.includes('登录已过期，请重新登录'));else assert(messages.includes('ok'));}
 if(['network','prepare','http','html','expired401','expired419','business'].includes(fail)){fail='success';handler({preventDefault:()=>{}});await flush();await flush();assert.equal(button.disabled,false);assert(messages.includes('ok'),'retry must work after failure');}
})().catch(e=>{process.stderr.write(e.stack);process.exitCode=1;});
'''
    # Large fixtures exceed CreateProcess's argument limit on Windows.
    payload = dict(mode=mode, scenario=scenario, bindings=bindings, lookup=lookup, render=render,
                   listener=listener, api=(ROOT / "app/static/js/api.js").read_text(encoding="utf-8"))
    result = subprocess.run([node, "-e", script], input=json.dumps(payload), capture_output=True,
                            text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
