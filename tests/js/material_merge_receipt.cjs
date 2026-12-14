// Execute the real page script against a small DOM fixture, with no browser/network.
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const script = process.argv[2], mode = process.argv[3], nodes = new Map(), calls = [], pending = [], searchUrls = [];
function element() {
  return {checked:false, value:'', disabled:false, hidden:false, textContent:'', dataset:{}, children:[], events:{},
    addEventListener(name, fn){this.events[name]=fn;}, replaceChildren(){this.children=[];},
    appendChild(child){this.children.push(child);}, querySelectorAll(){return [];}, focus(){}};
}
const document = {getElementById(id){if(!nodes.has(id))nodes.set(id,element());return nodes.get(id);},createElement:element};
const source = {id:2,code:'QA-S',name:'same',spec:'',brand:'',unit:'piece',stock:0,status:'active'};
const target = {id:1,code:'QA-T',name:'same',spec:'',brand:'',unit:'piece',stock:0,status:'active'};
function plan(t, token){return {source,target:t,stock_after:0,tables:{},total_rows:0,...(token?{preview_token:token}:{})};}
const WMS = {api:{getRaw:async(url)=>{
    searchUrls.push(url);
    return {status:'success',data:[target],page:1,total_pages:1,total:1};
  },
  postRaw(url,payload){
    if(url==='/material/merge_preview') {
      if(mode==='late-preview')return new Promise(resolve=>pending.push(resolve));
      const src = payload.source_code === target.code ? target : source;
      const dst = payload.target_code === source.code ? source : target;
      return Promise.resolve({status:'success',data:{source:src,target:dst,stock_after:0,tables:{},total_rows:0,
        ...(mode==='no-receipt'?{}:{preview_token:'SIGNED-QA-RECEIPT'})}});
    }
    calls.push({url,payload});return Promise.resolve({status:'error',msg:'QA_STOP_WITHOUT_MERGE'});
  }}};
vm.runInNewContext(fs.readFileSync(script,'utf8'),{document,WMS,bootstrap:{Modal:{getOrCreateInstance(){return {show(){}};}}},
    URLSearchParams,showToast(){},window:{location:{reload(){throw new Error('No successful merge is allowed in this fixture');}}}});
(async()=>{
  if (mode === 'picker-filter') {
    const picker = document.getElementById('mergePickerSection');
    const toggle = document.getElementById('mergeTogglePickerBtn');
    const searchInput = document.getElementById('mergeSearch');
    const searchBtn = document.getElementById('mergeSearchBtn');
    const swapBtn = document.getElementById('mergeSwapBtn');
    const candidates = document.getElementById('mergeCandidates');

    // 1) Pre-selected pair hides candidate search and makes zero empty-keyword queries.
    WMS.MaterialMerge.open(source, target);
    await new Promise(setImmediate);
    assert.equal(picker.hidden, true);
    assert.equal(toggle.hidden, false);
    assert.equal(toggle.textContent, '更换保留物料');
    assert.equal(searchUrls.length, 0);

    // 2) Toggle picker open and closed manually.
    toggle.events.click();
    assert.equal(picker.hidden, false);
    assert.equal(toggle.textContent, '收起选择');
    toggle.events.click();
    assert.equal(picker.hidden, true);

    // 3) Swapping direction refreshes preview without fetching unrelated materials.
    swapBtn.events.click();
    await new Promise(setImmediate);
    assert.equal(picker.hidden, true);
    assert.equal(searchUrls.length, 0);

    // 4) Single-item open shows picker but still does not fetch on empty keyword.
    WMS.MaterialMerge.open(source, null);
    await new Promise(setImmediate);
    assert.equal(picker.hidden, false);
    assert.equal(toggle.hidden, true);
    assert.equal(searchUrls.length, 0);
    searchBtn.events.click();
    await new Promise(setImmediate);
    assert.equal(searchUrls.length, 0);
    assert.equal(candidates.children.length, 0);

    // 5) Non-empty keyword fetches matching candidates; selecting one collapses picker.
    searchInput.value = 'QA-T';
    searchBtn.events.click();
    await new Promise(setImmediate);
    assert.equal(searchUrls.length, 1);
    assert.ok(searchUrls[0].includes('kw=QA-T'));
    assert.equal(candidates.children.length, 1);
    const selectBtn = candidates.children[0].children[6].children[0];
    selectBtn.events.click();
    await new Promise(setImmediate);
    assert.equal(picker.hidden, true);
    assert.equal(toggle.hidden, false);
    process.stdout.write(JSON.stringify({mode,passed:true,actual_merges:0,network_requests:0}));
    return;
  }
  WMS.MaterialMerge.open(source,target);
  if(mode==='late-preview'){
    const second={...target,id:3,code:'QA-T2'};
    WMS.MaterialMerge.open(source,second);
    pending[1]({status:'success',data:plan(second,'SIGNED-NEW-RECEIPT')});
    await new Promise(setImmediate);
    pending[0]({status:'success',data:plan(target,'SIGNED-STALE-RECEIPT')});
  }
  await new Promise(setImmediate);
  const checkbox=document.getElementById('mergeHumanConfirmed');checkbox.checked=true;checkbox.events.change();
  const button=document.getElementById('mergeExecuteBtn');
  assert.equal(button.disabled,mode==='no-receipt');
  document.getElementById('materialMergePassword').value='synthetic-admin-password';
  button.events.click();await new Promise(setImmediate);
  assert.equal(document.getElementById('materialMergePassword').value,mode==='no-receipt'?'synthetic-admin-password':'');
  if(mode==='no-receipt')assert.equal(calls.length,0);
  else {
    assert.equal(calls.length,1);
    assert.equal(calls[0].payload.admin_password,'synthetic-admin-password');
    assert.equal(calls[0].payload.preview_token,mode==='late-preview'?'SIGNED-NEW-RECEIPT':'SIGNED-QA-RECEIPT');
    assert.equal(calls[0].payload.target_code,mode==='late-preview'?'QA-T2':'QA-T');
    assert.equal(document.getElementById('mergeHumanConfirmed').checked,false);
    if (mode === 'retry') {
      const retry = document.getElementById('mergeRetryBtn');
      assert.equal(retry.hidden, false);
      assert.equal(button.disabled, true);
      assert.equal(document.getElementById('mergePreview').hidden, false);
      retry.events.click();
      await new Promise(setImmediate);
      assert.equal(retry.hidden, true);
      assert.equal(document.getElementById('mergePreview').hidden, false);
      assert.equal(checkbox.checked, false);
      assert.equal(button.disabled, true);
      assert.equal(calls.length, 1);
    }
  }
  process.stdout.write(JSON.stringify({mode,passed:true,actual_merges:0,network_requests:0}));
})().catch(error=>{process.stderr.write(error.stack);process.exitCode=1;});
