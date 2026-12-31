"""本地草稿须核对原往来单位和当前仓的物料。异步恢复不得覆盖干预后的表单。"""
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]

PARTY = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const scenario = process.argv[1];
const customer = scenario === 'customer';
const page = {partyField: customer ? 'customer_id' : 'supplier_id', suppliers: [
    {id: 11, name: '同名供方'}, {id: 33, name: '同名供方'}
]};
const choices = {value: '', name: page.partyField, type: 'hidden', tagName: 'INPUT', id: 'supplierIdHidden'};
const input = {id: 'supplierSearch', tagName:'INPUT', type:'text', value: '',
    dispatchEvent(e) { if (e.type === 'input') choices.value = ''; }};
const secret = {id:'session-secret',tagName:'INPUT',type:'hidden',value:'ignored'};
let ready, guard;
const form = Object.assign(new EventTarget(), {dataset:{},querySelectorAll(){return [input,choices,secret];}});
const byId = {supplierSearch:input,supplierIdHidden:choices,addForm:form,
    materialTableBody:{rows:[],contains(el){return this.rows.includes(el);}},'in-order-add-data':{textContent:JSON.stringify(page)}};
const document = {
    getElementById: k=>byId[k]||null, querySelectorAll: ()=>[],
    querySelector: k=>k.startsWith('#') ? byId[k.slice(1)]||null : null,
    addEventListener(k,fn){if(k==='DOMContentLoaded') ready=fn;}
};
const draft = require('./app/static/js/document-draft-autosave.js');
const store = new Map();
const storage = {getItem:key=>store.get(key),setItem:(key,v)=>store.set(key,v),removeItem:key=>store.delete(key)};
const win = {addEventListener(){},WMS:{DocumentDraft:{attach(cfg) {
    guard = draft.attach({...cfg,document,storage});
    return guard;
}}}};
const ctx = {window:win,document,Event,JSON,setInterval(){},showToast(){}};
vm.runInNewContext(fs.readFileSync('app/static/js/pages/in-order-draft.js','utf8'),ctx);
ready();
choices.value='33';
input.value='同名供方';
secret.value='not-to-store';
assert.equal(guard.saveNow(),true);
const saved=guard.read();
assert.equal(saved.header['#supplierSearch'],'同名供方');
assert(!JSON.stringify(saved).includes('not-to-store'));
if (scenario==='deleted') page.suppliers.pop();
if (scenario==='renamed') page.suppliers[1].name='已改名';
if (scenario==='other-kind') page.partyField='customer_id';
if (scenario==='legacy') saved.header={'#supplierSearch':'同名供方'};
if (scenario==='changed') saved.header['#supplierSearch']='其他名称';
if (scenario==='readonly') input.readOnly=true;
if (scenario==='legacy'||scenario==='changed') storage.setItem(guard.storageKey,JSON.stringify(saved));
byId['in-order-add-data'].textContent=JSON.stringify(page);
choices.value=scenario==='readonly'?'11':'';
input.value=scenario==='readonly'?'来源固定':'';
if (scenario==='other-kind') choices.name='customer_id';
assert.equal(guard.restore(),true);
if(scenario==='readonly') {
    assert.equal(input.value,'来源固定');
    assert.equal(choices.value,'11');
} else {
    assert.equal(input.value,scenario==='changed'?'其他名称':'同名供方');
    assert.equal(choices.value,['supplier','customer'].includes(scenario)?'33':'');
}
guard.destroy();
"""

MATERIALS = r"""
const assert = require('node:assert/strict');
const grid = require('./app/static/js/document-grid-clipboard.js');
const draft = require('./app/static/js/document-draft-autosave.js');
const scenario = process.argv[1];
let warehouse='备料仓 A';
const requests=[];
let respond;
const source = [{code:'a0',name:'旧件'}];
const records = Array.from({length:502},(_,i)=>({code:'M'+i,name:'原料'+i}));
const answers = new Map(records.map(r=>[r.code,r]));
global.WMS.api = {async get(url){
    const u=new URL(url,'https://wms.invalid');
    assert.equal(u.pathname,'/material/api/by_codes');
    assert.equal(u.searchParams.get('warehouse'),'备料仓 A');
    assert.equal(u.searchParams.get('quantity_only'),'1');
    const codes=u.searchParams.getAll('code');
    requests.push(codes);
    if (scenario==='failed' && requests.length===2) throw Error('network');
    if (['switch','edit','close','discard','double'].includes(scenario)) {
        await new Promise(resolve=>{ respond=resolve; });
    }
    return codes.map(k=>answers.get(k));
}};
const form = new EventTarget();
form.querySelectorAll=()=>[];
const doc = new EventTarget();
const table = new EventTarget();
table.dataset={};
const body={dataset:{},closest:k=>k==='table'?table:null,rows:[]};
table.tBodies=[body];
doc.getElementById=k=>k==='lines'?body:null;
const lookup=grid.createMaterialLookup({materials:source,getWarehouse:()=>warehouse,quantityOnly:true});
grid.attach({document:doc,table,bodyId:'lines',...lookup});
const many=scenario==='long'||scenario==='failed';
const codes=scenario==='cached'?['A0']:many?
    ['A0',...records.map(v=>v.code),'m0','M501']:['M500'];
let content;
const store={getItem:()=>content,removeItem:()=>{content=null;}};
const output=[];
const guard=draft.attach({document:doc,scope:'单据明细',bodyId:'lines',form,storage:store,
    captureHeader:()=>({}),captureRows:()=>[],createRow:()=>body.rows.push({querySelector:()=>null}),
    restoreMaterialCode(tr,code){
        const m=source.find(v=>v.code.toLowerCase()===code.toLowerCase());
        output.push(m?.name || '未找到');
    }
});
content=JSON.stringify({savedAt:Date.now(),rows:codes.map(material_code=>({material_code})),header:{},rowsChanged:true});
let finished=false;
process.once('beforeExit',()=>{if(!process.exitCode)assert(finished,'recovery still pending');});
(async()=>{
    const pending=guard.restore();
    if(scenario==='cached')assert.equal(pending,true);
    if(scenario==='double')assert.equal(await guard.restore(),false);
    if(scenario==='edit')form.dispatchEvent(new Event('input'));
    if(scenario==='switch')warehouse='二仓';
    if(scenario==='discard')guard.clear();
    if(scenario==='close')guard.destroy();
    if(respond)respond();
    const ok=await pending;
    if (['switch','failed','edit','close','discard'].includes(scenario)){
        assert.equal(ok,false);
        assert.deepEqual(output,[]);
        assert.equal(body.rows.length,0);
        if(['failed','switch'].includes(scenario)) assert.deepEqual(source,[{code:'a0',name:'旧件'}]);
        if(scenario==='discard')assert.equal(content,null);
        else assert.equal(JSON.parse(content).rows.length,codes.length);
    } else {
        assert.equal(ok,true);
        const expected=codes.map(code=>code==='A0'?'旧件':answers.get(code.toUpperCase()).name);
        assert.deepEqual(output,expected);
        assert.deepEqual(requests.map(a=>a.length),many?[200,200,102]:scenario==='cached'?[]:[1]);
        if(many)assert.equal(new Set(requests.flat()).size,502);
    }
    if(scenario!=='close')guard.destroy();
    finished=true;
})().catch(err=>{console.error(err);process.exitCode=1;});
"""


def _run(script, scenario):
    result = subprocess.run(["node", "-e", script, scenario], cwd=ROOT, text=True,
                            encoding="utf-8", capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("case", ["supplier", "customer", "deleted", "renamed", "other-kind", "legacy",
                                  "changed", "readonly"])
def test_receipt_recovery_requires_selected_party_and_unchanged_name(case):
    _run(PARTY, case)


@pytest.mark.parametrize("case", ["long", "cached", "failed", "switch", "edit", "close", "discard", "double"])
def test_draft_resolves_only_missing_codes_before_applying_saved_rows(case):
    _run(MATERIALS, case)


@pytest.mark.parametrize('kind', ['issue', 'receive'])
def test_subcontract_draft_keeps_manually_reselected_default_warehouse(kind):
    _run(r"""
const assert = require('node:assert/strict');
const draft = require('./app/static/js/document-draft-autosave.js');
const kind = process.argv[1];
function field(id, name, value) {
    return Object.assign(new EventTarget(), {id,name,value,tagName:'SELECT',type:'select-one',
        options:['','1','2'].map(value=>({value}))});
}
const order=field('subcontract_order_id','subcontract_order_id','');
const wh=field(kind+'Warehouse','warehouse_id','1');
order.addEventListener('change',()=>{ if (order.value==='2') wh.value='2'; });
const form=Object.assign(new EventTarget(),{dataset:{},querySelectorAll(){ return [order,wh]; }});
const document={getElementById(){return null;},querySelectorAll(){return [];}};
const store=new Map();
const storage={getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)};
const guard=draft.attach({scope:'subcontract_'+kind+':new',headersOnly:true,form,document,storage});
order.value='2';
order.dispatchEvent(new Event('change'));
assert.equal(wh.value,'2');
wh.value='1';
assert.equal(guard.saveNow(),true);
order.value='';
assert.equal(guard.restore(),true);
assert.equal(order.value,'2');
assert.equal(wh.value,'1');
""", kind)
