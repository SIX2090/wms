"""采购入库单一提交入口：执行实际模板函数，核对保存→完成及失败边界。"""
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from jinja2 import DictLoader, Environment

from tests.frontend_page_source import page_source
from tests.test_keyboard_save_semantics import _header

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'app/templates/in_order_add.html'


def node_binary():
    found = shutil.which('node')
    if found:
        return found
    bundled = Path(os.environ.get('USERPROFILE', '')) / '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe'
    if bundled.exists():
        return str(bundled)
    pytest.skip('Node.js required for runtime verification')


def test_purchase_toolbar_single_action():
    source = SOURCE.read_text(encoding='utf-8')
    rendered = _header(SOURCE.name, is_other_in=False, business_type='采购入库')
    save_button = BeautifulSoup(rendered, 'html.parser').select_one('button[data-wms-save-complete]')
    assert save_button.get_text(strip=True) == '确认入库'
    assert save_button['data-wms-save-complete-label'] == '确认入库'
    assert BeautifulSoup(rendered, 'html.parser').select_one('button[data-wms-save-new]').get_text(strip=True) == '确认入库并新增'
    assert 'data-order-click="submit-complete"' in rendered
    assert "case 'submit-complete': return submitForm(false, true);" in page_source(SOURCE)
    assert 'onclick="submitForm(false, false)"' not in rendered
    assert 'onclick="submitForm(true, false)"' not in rendered
    assert 'data-wms-save-complete="1"' in rendered

    env = Environment(loader=DictLoader({'base.html': '{% block body_class %}{% endblock %}'}))
    template = env.from_string(source)
    for role in ('admin', 'warehouse'):
        assert 'wms-no-global-actionbar' not in template.render(current_user=SimpleNamespace(role=role))
    finance = SimpleNamespace(role='finance')
    assert 'wms-no-global-actionbar' in template.render(current_user=finance)
    readonly = _header(SOURCE.name, is_other_in=False, business_type='采购入库', current_user=finance)
    assert not BeautifulSoup(readonly, 'html.parser').select('[data-wms-save-complete], [data-wms-save]')


@pytest.mark.parametrize('kind', ['产品入库', '销售退货入库'])
def test_other_receipts_post_both_save_actions(kind):
    rendered = _header(SOURCE.name, is_other_in=False, business_type=kind)
    assert 'data-order-click="submit-complete"' in rendered
    assert "case 'submit-complete': return submitForm(false, true);" in page_source(SOURCE)
    assert 'data-order-click="submit-new"' in rendered
    assert "case 'submit-new': return submitForm(true, true);" in page_source(SOURCE)


@pytest.mark.parametrize('scenario', [
    'success', 'save_error', 'save_network', 'complete_error', 'warning',
    'complete_network', 'double_click', 'invalid', 'partial',
    'existing_contract', 'lookup_unavailable', 'unbound_resolution', 'manual_contract',
])
@pytest.mark.parametrize('continuous', [False, True])
def test_submit_form_one_action(scenario, continuous):
    source = page_source(SOURCE)
    submit = 'function submitForm(' + source.split('function submitForm(', 1)[1].split("\n;(globalThis.WmsSheet?.events(document) || document).addEventListener('click'", 1)[0]
    from tests.test_document_validation_feedback import function
    submit += '\n' + function(source, 'receiptRowHasDetails')
    harness = r'''
const assert = require('assert');
const scenario = SCENARIO;
const continuous = CONTINUOUS;
const fields = {};
for (const [name,value] of Object.entries({date:'2026-10-20',supplier_id:'1',warehouse_id:'2',
  business_type:'采购入库',order_id:'',order_no:'IN-TEST',purpose:'',remark:''})) fields[name]={value};
if(scenario==='invalid') fields.warehouse_id.value='';
const contractInput = scenario==='existing_contract' ?
 {value:'HD261129',dataset:{archiveContractId:'29',archiveContractNo:'HD261129'}} :
 ['lookup_unavailable','unbound_resolution','manual_contract'].includes(scenario) ?
 {value:scenario==='manual_contract'?'NEW-NUMBER':'1129',dataset:{}} : null;
const row = {dataset:{},querySelector(s){
 if(s==='.line-contract-no')return contractInput;
 if(s==='.line-project-name'&&['existing_contract','manual_contract'].includes(scenario))return {value:'手输工程'};
 const values={'.material-code':'M-TEST','.material-qty':'2','.material-price':'1'};
 return s in values ? {value:values[s]} : null;
}};
const partial = {dataset:{},querySelector(s){
 const values={'.material-code':'','.material-qty':'0','.material-price':''};
 return s in values ? {value:values[s]} : null;
}};
const buttons=[{disabled:false}];
const document = {
 querySelector(s){const m=s.match(/name="([^"]+)"/);return m ? fields[m[1]]||null : null;},
 querySelectorAll(s){return s==='#materialTableBody tr' ? (scenario==='partial'?[row,partial]:[row]) : buttons;}
};
const window={location:{href:'original'}};
const messages=[];const calls=[];const issues=[];const archiveQueries=[];let releaseSave;
function showDocumentCompletionIssue(url,result){issues.push({url,result});}
function documentButtonsBusy(controls) {
 const previous=controls.map(button=>button.disabled);
 controls.forEach(button=>button.disabled=true);
 return locked=>controls.forEach((button,i)=>button.disabled=locked||previous[i]);
}
function showDocumentSavedToast(message){showToast(message);}
function showDocumentSaveUncertain(url, data){issues.push({url,data});}

const WMS={api:{postRaw(url,payload){
 calls.push({url,payload});
 if(url==='/in_order/add'){
   if(scenario==='save_network') return Promise.reject(Error('network'));
   if(scenario==='double_click')return new Promise(resolve=>{releaseSave=resolve;});
   return Promise.resolve({status:scenario==='save_error'?'error':'success',id:7,order_no:'IN-7',msg:'failed'});
 }
 if(scenario==='complete_network')return Promise.reject(Error('network'));
 return Promise.resolve({status:scenario==='warning'?'warning':scenario==='complete_error'?'error':'success',msg:'failed'});
}},ContractAutocomplete:{resolveReceiptNumber(number){
 archiveQueries.push(number);
 if(scenario==='lookup_unavailable')return Promise.reject(Error('network'));
 return Promise.resolve(scenario==='manual_contract'?null:{id:29,contract_no:'HD261129',project_name:'新工程'});
}}};
function fetch(url,options){return WMS.api.postRaw(url,options).then(data=>({json:()=>Promise.resolve(data)}));}
const partyField='supplier_id',partyLabel='供应商',supplierRequired=true,returnAddUrl='/in_order/add';
const receiptPage={pricesVisible:true};
let inOrderSubmitting=false;
function clearInOrderValidation(){}
function showInOrderValidation(errors){messages.push('validation');issues.push(...errors);}
function markRowError(){}
function findMaterialByCode(){return true;}
function showToast(message){messages.push(message);}
function alert(message){messages.push(message);}
function confirm(){return true;}
function clearDraft(){}
SUBMIT
async function main(){
 const pending=submitForm(continuous,true);
 if(scenario==='double_click'){
   submitForm(false,true);
   assert.equal(calls.length,1,'duplicate click must not save twice');
   releaseSave({status:'success',id:7,order_no:'IN-7'});
 }
 await pending;
 await new Promise(resolve=>setImmediate(resolve));
 if(scenario==='partial'){assert.equal(calls.length,0);assert.equal(issues[0].rowIndex,1);return;}
 if(scenario==='invalid'){assert.equal(calls.length,0);return;}
 if(scenario==='lookup_unavailable'){
   assert.deepEqual(archiveQueries,['1129']);assert.equal(calls.length,0);
   assert.equal(inOrderSubmitting,false);assert.equal(window.location.href,'original');
   assert.equal(issues[0].url,'/in_order');return;
 }
 assert.equal(calls[0].url,'/in_order/add');
 if(scenario==='existing_contract'){
   assert.deepEqual(archiveQueries,[]);
   assert.equal(calls[0].payload.items[0].contract_id,29);
   assert.equal(calls[0].payload.items[0].project_name,'手输工程');
 }
 if(scenario==='unbound_resolution'){
   assert.deepEqual(archiveQueries,['1129']);
   assert.equal(calls[0].payload.items[0].contract_id,29);
   assert.equal(calls[0].payload.items[0].contract_no,'HD261129');
   assert.equal(calls[0].payload.items[0].project_name,'新工程');
 }
 if(scenario==='manual_contract'){
   assert.deepEqual(archiveQueries,['NEW-NUMBER']);
   assert.equal(calls[0].payload.items[0].contract_id,undefined);
   assert.equal(calls[0].payload.items[0].project_name,'手输工程');
 }
 if(['save_error','save_network'].includes(scenario)){
   assert.equal(calls.length,1);assert.equal(window.location.href,'original');
   if(scenario==='save_network')assert.equal(issues[0].url,'/in_order');

 } else {
   assert.equal(calls.length,2);
   assert.equal(calls[1].url,'/in_order/7/complete');
   assert.equal(fields.order_id.value,7);
   if(['success','double_click','existing_contract','unbound_resolution','manual_contract'].includes(scenario))assert.equal(window.location.href,continuous?'/in_order/add':'/in_order/7');
   else {
     assert.equal(window.location.href,'original','keep the completion problem visible');
     assert.equal(issues.length,1);assert.equal(issues[0].url,'/in_order/7');
     assert.equal(issues[0].result.message||issues[0].result.msg,scenario==='complete_network'?'network':'failed');
     assert.equal(inOrderSubmitting,true);submitForm(false,true);assert.equal(calls.length,2);
   }
 }
 if(scenario==='save_error'||scenario==='save_network')assert.equal(inOrderSubmitting,false);
}
main().catch(e=>{process.stderr.write(e.stack);process.exitCode=1;});
'''.replace('CONTINUOUS', json.dumps(continuous)).replace('SCENARIO', json.dumps(scenario)).replace('SUBMIT', 'window.WMS=WMS;window.showToast=showToast;\n' + (ROOT / 'app/static/js/decimal-input.js').read_text(encoding='utf-8') + '\n' + submit)
    result = subprocess.run([node_binary(), '-e', harness], capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('combined,marker,label,ordinary_form', [
    (True, '1', None, None),
    (True, 'requisition', None, None),
    (False, '1', None, None),
    (False, 'requisition', None, None),
    (True, 'requisition', '保存完成并新增领料单', None),
    (False, 'requisition', None, 'production'),
    (True, 'out', '确认出库', 'sales'),
])
def test_global_toolbar_keeps_tools_and_routes_save(combined, marker, label, ordinary_form):
    native_save_label = None
    expected_ordinary_label = {'production': '保存草稿', 'sales': '确认出库'}.get(ordinary_form, '保存')
    if ordinary_form:
        draft_only = ordinary_form == 'production'
        rendered_header = _header(
            'out_order_add.html',
            current_user=SimpleNamespace(role='production' if draft_only else 'warehouse'),
            production_draft_only=draft_only,
            is_other_out=False,
            is_sale_order=ordinary_form == 'sales',
        )
        native_save = BeautifulSoup(rendered_header, 'html.parser').select_one('button[data-wms-save-complete]' if combined else 'button[data-wms-save]')
        native_save_label = native_save.get_text()
        assert native_save_label.strip() == expected_ordinary_label

    source = (ROOT / 'app/static/js/app.js').read_text(encoding='utf-8')
    helper_start = source.index('function escapeHtml(')
    helper = source[helper_start:source.index('\n}\n', helper_start) + 2]
    function = 'function insertGlobalActionBar() {' + source.split('function insertGlobalActionBar() {', 1)[1].split('// DOM加载完成后初始化', 1)[0]
    script = r'''
const assert=require('assert');
const combined=COMBINED;
let clicked=0,saved=0,rendered;
const primary={getAttribute(name){return name==='data-wms-save-complete'?MARKER:name==='data-wms-save-complete-label'?LABEL:null;},click(){clicked++;}};
// Share remains the unrelated-action sentinel: give that dependency an explicit
// supported module and saved record. Unsaved/unsupported contexts have their own
// production-handler capability matrix in test_bug_2026_11_03_browser_report.py.
const module={key:'in_order',printTemplateUrl:'/templates',deleteUrl:'/delete'};
function getCurrentRecordId(){return '7';}
const document={
 getElementById(){return null;},
 body:{classList:{contains(){return false;},add(){}}},
 querySelector(selector){
  if(selector==='.embedded-content')return {insertBefore(bar){rendered=bar;}};
  if(selector==='button[data-wms-save-complete]')return combined?primary:null;
  if(selector==='button[data-wms-save]'&&NATIVE_SAVE_LABEL!==null)return {textContent:NATIVE_SAVE_LABEL};
  return null;
 },
 createElement(tag){return {tag,children:[],classList:{add(){}},setAttribute(k,v){this[k]=v;},
  appendChild(child){this.children.push(child);},addEventListener(type,fn){this[type]=fn;}};}
};
const window={location:{pathname:'/in_order/add'}};
function isWmsEmbeddedPage(){return true;}
function getWmsActionModule(){return module;}
function isWmsListPage(){return false;}
function isFormPage(){return true;}
function pageHasOwnButton(){return false;}
function trimWmsActionbarDividers(buttons){return buttons;}
function saveCurrentPage(){saved++;}
function createDocumentNavigationGroup(){return {navigation:true};}
FUNCTION
insertGlobalActionBar();
const buttons=rendered.children.filter(x=>x.tag==='button');
for(const title of ['新增','导入','导出','导入导出模板','智能分享'])
 assert(buttons.some(x=>x.title===title),title+' must remain');
for(const hidden of ['打印设置','打印'])
 assert(!buttons.some(x=>x.title===hidden),hidden+' must be omitted on /add');
assert(rendered.children.some(x=>x.navigation),'document navigation must remain');
const expectedSaveTitle=combined?(LABEL||(MARKER==='requisition'?'保存并完成领料':'保存并完成入库')):EXPECTED_ORDINARY_LABEL;
const save=buttons.find(x=>x.title===expectedSaveTitle);
assert(save);save.click();
assert.equal(clicked,combined?1:0);assert.equal(saved,combined?0:1);
'''.replace('NATIVE_SAVE_LABEL', json.dumps(native_save_label)).replace(
        'EXPECTED_ORDINARY_LABEL', json.dumps(expected_ordinary_label)
    ).replace('MARKER', json.dumps(marker)).replace('LABEL', json.dumps(label)).replace(
        'COMBINED', json.dumps(combined)
    ).replace('FUNCTION', helper + '\n' + function)
    result = subprocess.run([node_binary(), '-e', script], capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
