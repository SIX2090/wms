"""BUG-2026-12-18-020: return to the caller, within the current document tab."""
from pathlib import Path
import shutil
import subprocess

from services.document_detail import document_list_return

ROOT = Path(__file__).resolve().parents[1] / 'app'


def test_return_keeps_outbound_confirmation():
    url = '/out_order?confirm_status=qr_pending&warehouse_id=3'
    assert document_list_return(url + '&unknown=1', ('/out_order',)) == url


def test_document_return_navigation():
    # Run the actual shared asset in independent browser contexts, without a server.
    script = r"""
const assert = require('node:assert/strict'), vm = require('node:vm'), fs = require('node:fs');
const path = process.argv[1], asset = fs.existsSync(path) ? fs.readFileSync(path,'utf8') : '';
const app = fs.readFileSync(require('node:path').join(require('node:path').dirname(path), 'app.js'), 'utf8');
const config = app.match(/const WMS_ACTION_MODULES = \{[\s\S]*?\n\};/)[0];
const origin = 'https://wms.test';
function visit(frame, path, referrer, state = null, tabs = null) {
  const listeners = {}, location = new URL(path, origin);
  let dest = null;
  location.assign = url => dest = new URL(url, origin);
  const back = {target:'',dataset:{}, textContent:'返回列表',getAttribute:()=>'/default',hasAttribute:()=>false};
  const document = {referrer:referrer ? new URL(referrer,origin).href : '',
    querySelectorAll:()=>[back], getElementById:()=>({dataset:{tabOwner:'7'}}),
    addEventListener:(k,f)=>listeners[k]=f};
  const history = {state,replaceState(s){this.state=s;}};
  const ctx = {document, location, history, frameElement:frame, WmsTabs:tabs, URL, URLSearchParams,
    parent:{location:new URL('/',origin)},addEventListener:()=>{}};
  ctx.window=ctx;
  vm.runInNewContext(config + "\nWMS_ACTION_MODULES.example={listUrl:'/example'};\n" + asset,ctx);
  return {ctx,back,click(){
    listeners.click?.({target:{closest:()=>back},button:0,preventDefault(){}});
    if(!dest) return '/default';
    dest.searchParams.delete('embedded');
    return dest.pathname + dest.search;
  }};
}
const a={}, b={};
assert.equal(visit({},'/example/71','/example/add').click(),'/example/add');
const add='/in_order/add', list='/in_order?search=R%26D%2B1&page=2', doc='/in_order/71';
visit(a,add,'');
const received=visit(a,doc,add);
assert.equal(received.click(),add);
assert.equal(received.back.getAttribute('href'),'/default'); // Delete still uses the list
assert.equal(visit({},doc,'',received.ctx.history.state).click(),add);
visit(b,list,'');
assert.equal(visit(b,doc,list).click(),list);
assert.equal(visit(b,'/out_order/66',doc).click(),doc);
assert.equal(visit(b,doc,'/out_order/66').click(),list);
assert.equal(visit({},doc,'/purchase_order/5').click(),'/purchase_order/5');
assert.equal(visit({},'/out_order/7','/out_order/add?type=sale').click(),'/out_order/add?type=sale');
assert.equal(visit({},'/mobile/connect','/mobile/scan?mode=check').click(),'/mobile/scan?mode=check');
assert.equal(visit({},'/sales/outbound_selection','/sales/outbound').click(),'/sales/outbound');
assert.equal(visit({},'/work_order/1','/work_order?overdue=1').click(),'/work_order?overdue=1');
assert.equal(visit({},doc,'/pending_documents?search=ABC').click(),'/pending_documents?search=ABC');
const lookup={};
visit(lookup,add,'').ctx.WmsDocumentReturn.switching();
assert.equal(visit(lookup,doc,add).click(),add);
const switched={};
visit(switched,doc,list).ctx.WmsDocumentReturn.switching();
assert.equal(visit(switched,'/in_order/72',doc).click(),list);
const edit={};
visit(edit,'/sales/3/edit','/sales?status=draft');
assert.equal(visit(edit,'/sales/3','/sales/3/edit').click(),'/sales?status=draft');
// Opening the same destination from another tab replaces its live caller.
const source1={key:'one',url:list,isConnected:true,contentWindow:{location:new URL(list,origin)}};
const source2={key:'two',url:'/purchase_order/5',isConnected:true,contentWindow:{location:new URL('/purchase_order/5',origin)}};
const dest={key:'target',url:doc};
let active=source1, activated=null;
const tabs={getActiveFrame:()=>active,getActiveContext:()=>active,
  open:()=>{active=dest;},activate:k=>{activated=k;}};
visit(null,'/','',null,tabs);
tabs.openFrom(doc,'document',source1.contentWindow);
const reused=visit(dest,doc,'/');
reused.click();
assert.equal(activated,'one');
active=source2;
tabs.openFrom(doc,'document',source2.contentWindow);
reused.click();
assert.equal(activated,'two');
source2.isConnected=false;
assert.equal(reused.click(),'/purchase_order/5');
for(const ref of ['',doc,'https://other.test/in_order','/logout','/api/data','/out_order/7/delete','/sales?token=abc']){
  assert.equal(visit({},doc,ref).click(),'/default',ref);
}
"""
    result = subprocess.run([shutil.which('node') or 'node', '-e', script,
                             str(ROOT / 'static/js/document-return.js')],
                            text=True, encoding='utf8', capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert 'js/document-return.js' in (ROOT / 'templates/base.html').read_text(encoding='utf8')
