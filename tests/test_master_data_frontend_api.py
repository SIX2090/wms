"""Run real master-data page listeners through the production API transport."""
import json
import hashlib
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
from tests.test_master_editor_lifecycle_runtime import shared_helpers

ROOT = Path(__file__).resolve().parents[1]
PAGES = "category customer department employee unit warehouse supplier".split()


def page_source(page):
    return (ROOT / f"app/templates/{page}.html").read_text(encoding="utf-8")


def page_scripts(page):
    chunks = []
    for match in re.finditer(r'<script([^>]*)>(.*?)</script>', page_source(page), re.S):
        if 'application/json' in match.group(1):
            continue
        asset = re.search(r"filename=['\"]([^'\"]+)", match.group(1))
        chunks.append((ROOT / 'app/static' / asset.group(1)).read_text(encoding='utf-8') if asset else match.group(2))
    return '\n'.join(chunks)


@pytest.mark.parametrize('page,digest', [
    ('department', '7cd2c4de0207ea638c40a2f219ca2489411a0f2f7dd30754907696c054f45cdc'),
    ('employee', 'ddceb565efc7e17ecd6ba4d4423ddd388b0ddc6c64d646ab642cf9e9b5f8f2c1'),
    ('warehouse', '93a5971d49dd8eabfadca1f5ed6deecfa1e6efd346d1a3fac948bfe378559350')])
def test_page_assets_preserve_script_and_load_once(page, digest):
    source = page_source(page)
    assert source.count(f"filename='js/pages/{page}.js'") == 1
    assert "?v={{ config.get('STATIC_VERSION', '1.0.0') }}" in source
    assert not any(body.strip() for body in re.findall(r'<script[^>]*>(.*?)</script>', source, re.S))
    asset = (ROOT / f'app/static/js/pages/{page}.js').read_text(encoding='utf-8')
    assert '{{' not in asset and '{%' not in asset
    assert hashlib.sha256(asset.strip().encode()).hexdigest() == digest


class Controls(HTMLParser):
    def __init__(self, text):
        super().__init__(); self.nodes = {}; self.forms = {}; self.form_buttons = {}; self.current = None
        self.feed(text)
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.nodes[a["id"]] = {"tag": tag, **a}
        if tag == "button" and a.get("form"):
            self.form_buttons[a["form"]] = a
        if tag == "form":
            self.current = a.get("id")
            if self.current:
                self.forms[self.current] = []
        if self.current and tag in ["input", "select", "textarea"]:
            self.forms[self.current].append(a)
    def handle_endtag(self, tag):
        if tag == "form":
            self.current = None


@pytest.mark.parametrize("page", PAGES)
def test_master_data_has_one_transport_and_prompt_style(page):
    text = page_source(page)
    scripts = page_scripts(page)
    assert not re.search(r"(?<![\w.])fetch\s*\(", scripts)
    assert not re.search(r"(?<![\w.])(?:alert|confirm)\s*\(", scripts)
    assert "WMS.api.postRaw(" in scripts


CASES = [(page, action) for page in PAGES for action in ["add", "edit", "import"]]
CASES += [("department", "deleteDepartment"), ("employee", "deleteEmployee"), ("employee", "batchDelete"), ("warehouse", "deleteWarehouse"), ("warehouse", "setDefaultWarehouse")]


@pytest.mark.parametrize("page,action", CASES)
@pytest.mark.parametrize("scenario", ["success", "failure", "cancel"])
def test_master_data_transport_runtime(page, action, scenario):
    if scenario == "cancel" and action in ["add", "edit", "import"]:
        pytest.skip("forms have no extra confirmation")
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required")
    text = page_source(page); controls = Controls(text)
    scripts = page_scripts(page)
    app_source = (ROOT / 'app/static/js/app.js').read_text(encoding='utf-8')
    helper_start = app_source.index('function escapeHtml(')
    helper = app_source[helper_start:app_source.index('\n}', helper_start) + 2]
    helper += '\n' + shared_helpers()
    payload = {"helper": helper, "page": page, "action": action, "scenario": scenario, "nodes": controls.nodes, "forms": controls.forms, "formButtons": controls.form_buttons, "source": scripts, "api": (ROOT / "app/static/js/api.js").read_text(encoding="utf-8")}
    program = r'''
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const p=JSON.parse(fs.readFileSync(0,'utf8'));
let ready=[],requests=[],messages=[],nativeAlerts=0,nativeConfirms=0,reloads=0,confirmCalls=0;
function field(a={}){return Object.assign({value:'7',checked:true,files:[{name:'audit.xlsx'}],dataset:{id:'7'},style:{},innerHTML:'',disabled:false,handlers:{},options:[{value:'',disabled:false}],classList:{add(){},remove(){}},addEventListener(t,fn){this.handlers[t]=fn;},checkValidity:()=>true,reportValidity(){},reset(){},getAttribute(k){return this[k]||'';},focus(){},select(){}},a);}
const nodes={};Object.entries(p.nodes).forEach(([id,a])=>nodes[id]=field({...a,value:'7'}));
if(p.page==='employee'){
 const save=p.formButtons.addForm;
 assert.equal(save?.type,'submit','the actual employee modal has a submit button associated with addForm');
 const button=field(save);
 nodes.addModal.querySelector=selector=>selector==='[form="addForm"]'?button:null;
}
if(['category','unit'].includes(p.page))nodes[p.page+'-page-data'].textContent=JSON.stringify({add:'/'+p.page+'/add',import:'/'+p.page+'/import',delete:'/'+p.page+'/delete'});
Object.entries(p.forms).forEach(([id,fields])=>{if(!nodes[id])return;const items=fields.map(a=>{const f=a.id&&nodes[a.id]||field(a);if(a.type==='file')f.files=[{name:'audit.xlsx'}];return f;});items.forEach(f=>{if(f.name)items[f.name]=f;});nodes[id].elements=items;nodes[id].querySelector=s=>{const m=s.match(/name=["']?([^"'\]]+)/);return m&&items[m[1]]||items.find(x=>s.includes('file')&&x.type==='file')||field();};nodes[id].action=nodes[id].action||'/audit-import';});
if(['department','warehouse'].includes(p.page)){
 for(const id of ['addForm','editForm']){
  const form=nodes[id];
  const required=Array.from(form.elements).filter(input=>Object.hasOwn(input,'required'));
  assert.deepEqual(required.map(input=>input.name),['code','name']);
  form.checkValidity=()=>required.every(input=>input.disabled || input.value!=='');
  form.reportValidity=()=>form.checkValidity();
 }
}
const importResult=field();
const meta={content:'fixture-token',getAttribute:()=> 'fixture-token'};
const document={getElementById:id=>nodes[id]||null,addEventListener:(t,fn)=>{if(t==='DOMContentLoaded')ready.push(fn);},querySelector:s=>s.startsWith('meta')?meta:s.includes('.import-result')?importResult:field(),querySelectorAll:()=>[field({value:'7'}),field({value:'8'})]};
class FormData{constructor(form){this.owner=form&&form.id;this.rows=Array.from(form&&form.elements||[]).filter(f=>f.name).map(f=>[f.name,f.value]);}append(k,v){this.rows.push([k,v]);}get(k){const row=this.rows.find(r=>r[0]===k);return row?row[1]:null;}}
const ctx={document,FormData,Headers,URLSearchParams,Promise,console,location:{search:'',origin:'http://test',reload(){reloads++;}},
 setTimeout(){},initCheckAll(){},initTableActions(){},getSelectedIds:()=>[7,8],showToast:(m,t)=>messages.push({m,t}),showConfirm:()=>{confirmCalls++;return Promise.resolve(p.scenario!=='cancel');},
 alert(){nativeAlerts++;},confirm(){nativeConfirms++;return p.scenario!=='cancel';},CustomEvent:class{},dispatchEvent(){},addEventListener(){},localStorage:{setItem(){}},
 bootstrap:{Modal:class{constructor(node){this.node=node;}show(){this.node?.handlers['show.bs.modal']?.();}hide(){}static getInstance(){return {hide(){}};}static getOrCreateInstance(node){return new this(node);}}},
 fetch:(url,options={})=>{requests.push({url,options});const failed=p.scenario==='failure';return Promise.resolve({ok:!failed,status:failed?400:200,json:()=>Promise.resolve({status:failed?'error':'success',msg:failed?'fixture failure':'fixture success',category:{id:7,code:'C',name:'cat'},supplier:{id:7},customer:{id:7},unit:{id:7},employee:{id:7},department:{id:7},warehouse:{id:7}})});}};
ctx.window=ctx;ctx.parent=ctx;vm.createContext(ctx);vm.runInContext(p.helper,ctx);vm.runInContext(p.api,ctx);vm.runInContext(p.source,ctx);ready.forEach(fn=>fn());
const flush=()=>new Promise(r=>setImmediate(r));
(async()=>{
 const id=p.action==='import'?(p.page==='customer'?'importCustomerForm':p.page==='supplier'?'importSupplierForm':'importForm'):p.action==='add'?'addForm':'editForm';
 if(['add','edit','import'].includes(p.action)){
  const form=nodes[id];assert(form,'missing fixture form '+id);
  if(['department','warehouse'].includes(p.page) && p.action!=='import'){
   const submit=p.action==='add'?ctx.submitAdd:ctx.submitEdit;
   for(const key of ['code','name']){
    const input=form.elements.find(item=>item.name===key),saved=input.value;
    input.value='';
    submit();
    assert.equal(requests.length,0,'invalid '+key+' must block transport');
    input.value=saved;
   }
  }
  if(p.page==='employee'&&p.action==='add'){
   ctx.showAddModal();
   const submit=form.handlers.submit;
   assert.equal(typeof submit,'function','employee add registers a form submit listener');
   submit.call(form,{preventDefault(){}});
   submit.call(form,{preventDefault(){}});
  } else if(form.handlers.submit)form.handlers.submit.call(form,{preventDefault(){}});
  else {const name={add:'submitAdd',edit:'submitEdit',import:'submitImport'}[p.action];assert.equal(typeof ctx[name],'function',name);ctx[name]();}
 } else {assert.equal(typeof ctx[p.action],'function');await ctx[p.action](7);}
 await flush();await flush();
 assert.equal(nativeAlerts,0,'use the common toast');assert.equal(nativeConfirms,0,'use the common asynchronous confirmation');
 if(p.scenario==='cancel'){assert.equal(confirmCalls,1);assert.equal(requests.length,0);return;}
 assert.equal(requests.length,1,'one user action must send one request');
 const req=requests[0];assert.equal(req.options.method,'POST');assert.equal(new Headers(req.options.headers).get('X-CSRFToken'),'fixture-token');
 if(p.page==='employee'&&p.action==='add')assert(new Headers(req.options.headers).get('X-Idempotency-Key'),'employee submit includes the modal intent key');
 if(['add','edit','import'].includes(p.action)){assert(req.options.body instanceof FormData,'preserve multipart payload');assert.equal(req.options.body.owner,id);}
 else if(p.page==='employee'){const body=JSON.parse(req.options.body);assert.deepEqual(body.ids,p.action==='batchDelete'?['7','8']:[7]);}
 if(p.scenario==='success')assert(!messages.some(x=>x.t==='danger'),'successful operations must not show an error toast');
 if(p.scenario==='failure'){assert.equal(reloads,0);assert(messages.some(x=>x.m.includes('fixture failure'))||importResult.innerHTML.includes('fixture failure'),'show structured API error');}
})().catch(e=>{process.stderr.write(e.stack);process.exitCode=1;});
'''
    result = subprocess.run([node, "-e", program], input=json.dumps(payload),
                            capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
