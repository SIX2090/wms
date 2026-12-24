"""Execute field-settings keyboard handlers, focus restoration and row naming."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _function(source, name):
    start = source.index('function ' + name + '(')
    opening = source.index('{', start)
    depth = 0
    for end in range(opening, len(source)):
        depth += (source[end] == '{') - (source[end] == '}')
        if not depth:
            return source[start:end + 1]
    raise AssertionError(name)


@pytest.mark.parametrize('case', ['close', 'removed', 'controls', 'forward', 'backward', 'outside', 'escape', 'nested', 'focus', 'row', 'parent', 'report-batch'])
def test_field_settings_keyboard_runtime(case):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    source = (ROOT / 'app/static/js/field-settings.js').read_text(encoding='utf-8')
    module = source
    # Use the production listeners without running unrelated global application setup.
    key = re.search(r"document.addEventListener\('keydown', function\(event\) \{(.*?)\n        \}, true\);", module, re.S)
    focus = re.search(r"document.addEventListener\('focusin', function\(event\) \{(.*?)\n        \}\);", module, re.S)
    assert key and focus, 'field settings must bind keyboard and focus handlers'
    functions = '\n'.join(_function(module, name) for name in ['closeFieldSettings', 'fieldSettingsControls', 'settingsEscapeHtml', 'currentRegion', 'renderRows', 'open', 'showController', 'renderAdapterOptions', 'extraColumns'])
    script = r'''
const assert=require('node:assert/strict'),vm=require('node:vm'),p=JSON.parse(process.argv[1]);
let restored=0; const document={activeElement:null,createElement(){const text={attrs:{},value:'',setAttribute(k,v){this.attrs[k]=v;},addEventListener(){}};const checkbox={attrs:{},setAttribute(k,v){this.attrs[k]=v;},addEventListener(){}};return {dataset:{},cells:Array.from({length:4},()=>({dataset:{}})),handlers:{},querySelector:q=>q.includes('checkbox')?checkbox:text,classList:{add(){this.selected=true;},remove(){this.selected=false;}},addEventListener(k,v){this.handlers[k]=v;}};}};
const control=()=>({disabled:false,tabIndex:0,getClientRects:()=>[{}],focus(){document.activeElement=this;}});
const first=control(),last=control(),disabled=control(),hidden=control(),negative=control();disabled.disabled=true;hidden.getClientRects=()=>[];negative.tabIndex=-1;
const tbody={rows:[],get children(){return this.rows;},appendChild(row){this.rows.push(row);},querySelectorAll(){return this.rows;}};
const host={hidden:false,querySelectorAll:()=>[first,disabled,hidden,negative,last],contains:n=>n===first||n===last,querySelector:q=>q==='[data-fs-options]'||q==='[data-fs-empty]'?null:q.includes('body')?tbody:first};first.value='';
const ctx={host,document,activeController:{table:{}},fieldSettingsReturnFocus:{isConnected:true,focus(){restored++;}},activeConfirm:null,adapterReturnFocus:null};
vm.createContext(ctx);vm.runInContext(p.functions,ctx);vm.runInContext('var keyHandler=function(event){'+p.key+'};var focusHandler=function(event){'+p.focus+'};',ctx);
let prevented=0,stopped=0;const event={key:'Tab',shiftKey:false,preventDefault(){prevented++;},stopImmediatePropagation(){stopped++;}};
if(p.case==='close'||p.case==='removed'){ctx.fieldSettingsReturnFocus.isConnected=p.case==='close';ctx.closeFieldSettings(host);assert(host.hidden);assert.equal(ctx.activeController,null);assert.equal(restored,p.case==='close'?1:0);assert.equal(ctx.fieldSettingsReturnFocus,null);}
if(p.case==='controls')assert.deepEqual(Array.from(ctx.fieldSettingsControls(host)),[first,last]);
if(p.case==='forward'||p.case==='backward'||p.case==='outside'){document.activeElement=p.case==='forward'?last:p.case==='backward'?first:{};event.shiftKey=p.case==='backward';ctx.keyHandler(event);assert.equal(prevented,1);assert.equal(document.activeElement,p.case==='backward'?last:first);}
if(p.case==='escape'){event.key='Escape';ctx.keyHandler(event);assert(host.hidden);assert.equal(restored,1);assert.equal(stopped,1);}
if(p.case==='nested'){ctx.activeConfirm={};event.key='Escape';ctx.keyHandler(event);ctx.focusHandler({target:{}});assert(!host.hidden);assert.equal(document.activeElement,null);assert.equal(prevented,0);}
if(p.case==='focus'){ctx.focusHandler({target:{}});assert.equal(document.activeElement,first);document.activeElement=last;ctx.focusHandler({target:last});assert.equal(document.activeElement,last);}
if(p.case==='parent'){const parent={appendChild(n){n.parentElement=this;}},body={};ctx.document.body=body;host.parentElement=body;ctx.findGrid=()=>({});ctx.columnsOf=()=>[];ctx.readState=()=>({});ctx.ensureModal=()=>host;ctx.renderRows=()=>{};first.click=()=>{};ctx.open({closest:()=>parent});assert.equal(host.parentElement,parent);assert.equal(document.activeElement,first);}
if(p.case==='report-batch'){
  document.documentElement={dataset:{batchManagement:'off'}};
  const columns=[{key:'batch_no',defaultLabel:'批次号',captions:[{}]}];
  const state={order:['batch_no'],labels:{},hidden:[]};
  ctx.renderRows(host,{columns,state});
  assert.equal(tbody.rows.length,0);
  ctx.renderRows(host,{regions:{report:true,head:columns},regionDraft:{head:state},tab:'head'});
  assert.equal(tbody.rows.length,1,'报表已有的批次查询条件可设置');
}
if(p.case==='row'){ctx.renderRows(host,{state:{order:['memo'],labels:{},hidden:[]},columns:[{key:'memo',defaultLabel:'备注'}]});const row=tbody.rows[0];assert.equal(row.querySelector('input[type=text]').attrs['aria-label'],'备注显示名称');assert.equal(row.querySelector('input[type=checkbox]').attrs['aria-label'],'显示备注');assert.equal(row.cells[2].dataset.fsLabel,'显示名称');row.handlers.focusin();assert(row.classList.selected);}
'''
    result = subprocess.run([node, '--max-old-space-size=64', '-e', script, json.dumps(dict(case=case, functions=functions, key=key[1], focus=focus[1]))], capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_mobile_field_settings_preserves_hidden_search_rows():
    css = (ROOT / 'app/static/css/field-settings.css').read_text(encoding='utf-8')
    assert '.wms-field-settings__table tr[hidden]{display:none}' in css
    assert 'max-height:calc(100dvh - 16px)' in css


def test_observer_reloads_saved_order_instead_of_reverting_it():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    source = (ROOT / 'app/static/js/field-settings.js').read_text(encoding='utf-8')
    functions = '\n'.join(_function(source, name) for name in ['legacySettingsKey', 'storageKey', 'readPreferenceRecord', 'readState', 'refreshSavedFieldSettings'])
    script = r'''
const assert=require('node:assert/strict'),vm=require('node:vm'),p=JSON.parse(process.argv[1]);let applied;
const saved={order:['memo','quantity'],hidden:['memo'],labels:{memo:'已保存备注'}};
const controller={table:{id:'fixture',dataset:{}},columns:[{key:'quantity',locked:true},{key:'memo',locked:false}],state:{order:['quantity','memo'],hidden:[],labels:{}}};
const ctx={location:{pathname:'/isolated'},localStorage:{getItem:()=>JSON.stringify(saved)},applyState:c=>applied=c.state};vm.createContext(ctx);vm.runInContext(p,ctx);ctx.refreshSavedFieldSettings(controller);assert.equal(JSON.stringify(applied),JSON.stringify(saved));
'''
    result = subprocess.run([node, '--max-old-space-size=64', '-e', script, json.dumps(functions)], capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr

def test_document_modal_uses_its_grid_and_explicit_list_does_not_inherit_document_regions():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    source = (ROOT / 'app/static/js/field-settings.js').read_text(encoding='utf-8')
    functions = '\n'.join(_function(source, name) for name in ['showController', 'extraColumns'])
    script = r'''
const assert=require('node:assert/strict'),vm=require('node:vm'),p=JSON.parse(process.argv[1]);
const controls=new Map();
const modal={hidden:true,querySelector(key){
  if(!controls.has(key))controls.set(key,{hidden:false,click(){},focus(){}});
  return controls.get(key);
}};
const document={body:{appendChild(n){n.parentElement=this;}}};
const button={closest(){return null;}};
const ctx={document,ensureModal:()=>modal,renderAdapterOptions(){},renderRows(){}};
vm.createContext(ctx);vm.runInContext(p,ctx);
for(const kind of ['list','master','report']){
  const actual=ctx.extraColumns({dataset:{wmsColumnContext:kind},closest(){assert.fail('table must not inspect the containing form');}});
  assert.equal(actual,null,kind);
}
const grid={dataset:{}},regions={head:[],summary:[],foot:[]},draft={head:{}};
ctx.activeController={table:grid};
ctx.extraColumns=t=>{assert.equal(t,grid);return regions;};
ctx.extraState=(t,r)=>{assert.equal(t,grid);assert.equal(r,regions);return draft;};
ctx.showController(button);
assert.equal(ctx.activeController.regionDraft,draft);
assert.equal(modal.hidden,false);
assert.equal(controls.get('[data-fs-tab=head]').hidden,false);
assert.equal(controls.get('[data-fs-tab=summary]').hidden,false);
assert.equal(controls.get('[data-fs-tab=foot]').hidden,false);
'''
    result = subprocess.run([node, '--max-old-space-size=64', '-e', script, json.dumps(functions)],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr

def test_reconcile_refreshes_current_columns_without_registering_another_observer():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    source = (ROOT / 'app/static/js/field-settings.js').read_text(encoding='utf-8')
    function = _function(source, 'reconcileTable')
    script = r'''
const assert=require('node:assert/strict'),vm=require('node:vm'),source=JSON.parse(process.argv[1]);
const table={},parent={};table.parentElement=parent;
const base={table,columns:[{key:'amount'}]},fresh=[{key:'supplier'}];
const initialized=[],applied=[];
const ctx={initializeTables:scope=>initialized.push(scope),
  columnsOf:scope=>{assert.equal(scope,table);return fresh;},
  refreshSavedFieldSettings:controller=>applied.push(controller)};
vm.createContext(ctx);vm.runInContext(source,ctx);
ctx.reconcileTable(null);
ctx.reconcileTable(table);
assert.deepEqual(initialized,[parent]);
table._wmsFieldSettingsController=base;
ctx.reconcileTable(table);
assert.equal(initialized.length,1);
assert.deepEqual(applied,[base]);
assert.equal(base.columns,fresh);
'''
    result = subprocess.run([node, '--max-old-space-size=64', '-e', script, json.dumps(function)],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_report_filter_regions():
    """Report tables share one filter layout. Form and detail permissions stay independent."""
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    script = r"""
const assert = require('node:assert/strict'), vm = require('node:vm'), fs = require('node:fs');
const src = fs.readFileSync('app/static/js/field-settings.js','utf8');
const actor = {content:'alice',dataset:{role:'warehouse'}};
const store = new Map();
const labels = [];
function field(name, title, required=false) {
  const input={name,required,type:'text',disabled:false,value:'keep'};
  const box={dataset:{},querySelector:()=>input, classList:{toggle(cls,hidden){box.hidden=hidden;}}};
  const label={dataset:{},childNodes:[{nodeType:3,textContent:title}],closest:()=>box,control:input};
  labels.push(label);
  return {input,label,box};
}
const warehouse=field('warehouse_id','仓库'), month=field('start_month','开始月份',true);
const supplier=field('supplier','供应商');
const date=field('start_date','开始日期');
date.label.control={name:''};
date.box.querySelector=selector=>selector.includes('flatpickr-input')?date.input:null;
const form={querySelectorAll:()=>labels};
const document={addEventListener(){},querySelector:s=>s.startsWith('meta')?actor:form};
const ctx={document,window:{},location:{pathname:'/report/view/warehouse_monthly'},
 localStorage:{getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v)}};
vm.runInNewContext(src.replace('window.WmsFieldSettings =', 'window.api={extraColumns, extraState, saveRegions, extraKey, storageKey}; window.WmsFieldSettings ='),ctx);
const api=ctx.window.api;
const table={id:'one',dataset:{wmsColumnContext:'report'},ownerDocument:document};
const second={...table,id:'two'};
const regions=api.extraColumns(table);
assert.ok(regions,'报表应有表头设置');
assert.deepEqual(Array.from(regions.head,c=>c.key),['warehouse_id','start_month','supplier','start_date']);
assert.deepEqual(Array.from(regions.head,c=>c.locked),[true,true,false,false]);
assert.equal(api.extraKey(table),api.extraKey(second));
assert.notEqual(api.storageKey(table),api.storageKey(second));
const state=api.extraState(table,regions);
state.head.hidden=['warehouse_id','start_month','supplier'];
state.head.labels.supplier='供货单位';
api.saveRegions({table,regions,regionDraft:state,regionDirty:{head:true}});
assert.equal(warehouse.box.hidden,false);
assert.equal(month.box.hidden,false);
assert.equal(supplier.box.hidden,true);
assert.equal(supplier.input.value,'keep');
assert.equal(supplier.input.disabled,false);
assert.equal(supplier.label.childNodes[0].textContent,'供货单位');
assert.equal(api.extraColumns(second).head[2].defaultLabel,'供应商');
assert.deepEqual(Array.from(api.extraState(second,regions).head.hidden),['supplier']);
actor.content='bob';
assert.equal(api.extraState(table,regions).head.hidden.length,0);
actor.content='alice'; actor.dataset.role='finance';
assert.equal(api.extraState(table,regions).head.hidden.length,0);
actor.dataset.role='warehouse'; ctx.location.pathname='/report/view/in_detail';
assert.equal(api.extraState(table,regions).head.hidden.length,0);
"""
    subprocess.run([node, '-e', script], cwd=ROOT, check=True)
