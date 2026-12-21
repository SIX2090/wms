"""Exercise the real one-click handlers without importing WMS or opening a database."""
import json
from pathlib import Path
import subprocess

import pytest


APP = Path(__file__).resolve().parents[1] / 'app'


def _run(source, scenario):
    subprocess.run(['node', '-e', "const assert=require('node:assert/strict');const scenario=" +
                    json.dumps(scenario) + ";\n" + source], check=True, timeout=15)


@pytest.mark.parametrize('scenario', ['in', 'out', 'partial', 'missing', 'denied', 'lost'])
def test_mobile_batch_save(scenario):
    source = (APP / 'templates/mobile_scan.html').read_text(encoding='utf-8')
    start = source.index('    function submitBatchQueue()')
    source = source[start:source.index('\n    }', start) + 6]
    _run(source + r"""
const mode=scenario==='out'?'out':'in';
let canWrite=scenario!=='denied',batchQueue=[{code:'M',quantity:2,warehouse:'W'}],batchSubmitting=false;
let pendingBatchRequestId=null,remarkInput=null,last='',history=0,calls=[];
function newRequestId(){return 'request-'+calls.length;}
function setStatus(msg){last=msg;}
function renderBatchQueue(){}
function addHistory(){history++;}
const WMS={api:{async postRaw(url,body,options){
    calls.push({url,body,options});
    if(calls.length===1)return {status:'success',data:{order_type:mode,order_id:7,
        order_no:'M7',item_count:scenario==='partial'?0:1,document_revision:scenario==='missing'?'':'signed'}};
    if(scenario==='lost')throw new Error('lost');
    return {status:'success'};
}}};
submitBatchQueue();submitBatchQueue();
setImmediate(()=>{
    const reject=['partial','missing'].includes(scenario);
    assert.equal(batchSubmitting,false);
    assert.equal(calls.length,scenario==='denied'?0:reject?1:2);
    assert.equal(history,['in','out'].includes(scenario)?1:0);
    assert.equal(batchQueue.length,scenario==='denied'?1:0);
    if(calls.length===2){
        assert.equal(calls[1].url,'/mobile/api/scan_draft_confirm/7');
        assert.equal(calls[1].options.headers['X-WMS-Document-Revision'],'signed');
        assert.equal(calls[1].body.document_revision,'signed');
        assert.notEqual(calls[0].body.request_id,calls[1].body.request_id);
    }
    if(reject||scenario==='lost')assert.match(last,/M7.*待核对/);
});
""", scenario)


@pytest.mark.parametrize('scenario', ['saved', 'new', 'error', 'lost', 'missing'])
def test_sales_return_save(scenario):
    helper = (APP / 'static/js/document-save-feedback.js').read_text(encoding='utf-8')
    handler = (APP / 'static/js/pages/sales-return.js').read_text(encoding='utf-8')
    _run(helper + r"""
const mode=scenario;
let submit,posts=0,calls=[],issues=[],saves=[];
const field={dataset:{sourceId:'2'},type:'number',value:'1',closest:()=>row};
const row={dataset:{returnBox:'004-L'},querySelector:s=>s==='[data-source-id]'?field:null};
const filter={value:'',addEventListener(){}},summary={classList:{toggle(){}}};
const controls={'[data-box-filter]':filter,'[data-return-summary]':summary,
    '[data-show-all-returns]':{addEventListener(){}},'[data-error]':{}};
const button={type:'submit',disabled:false},again={type:'submit',disabled:false};
const form={dataset:{url:'/save',returnAdd:'/new'},
    elements:Object.assign([button,again],{namedItem:()=>null}),
    querySelectorAll:s=>s.startsWith('button')?[]:s==='[data-return-box]'?[row]:[field],
    querySelector:s=>controls[s]||null,
    addEventListener:(name,fn)=>{if(name==='submit')submit=fn;}};
const document={querySelector:s=>s==='#addForm[data-return-add]'?form:null};
const window={location:{href:'original'},addEventListener(){}};
class FormData extends Map{constructor(){super([['order_id','1'],['shipment_id','6'],['warehouse_id','3']]);}}
function showDocumentCompletionIssue(url){issues.push(url);}
const WMS={api:{
    async post(url,body,options){posts++;saves.push({url,body,options});return {status:'success',id:mode==='missing'?null:8,revision:'signed',redirect_url:'/detail'};},
    async postRaw(url,body,options){
        calls.push({url,body,options});
        if(mode==='lost')throw new Error('lost');
        return {status:mode==='error'?'error':'success'};
    }
}};
""" + handler + r"""
(async()=>{
    const event={preventDefault(){},submitter:{value:mode}};
    await Promise.all([submit(event),submit(event)]);
    await submit(event);
    assert.equal(posts,1);
    assert.equal(saves[0].url,'/save');
    assert.equal(saves[0].body.order_id,1);
    assert.equal(saves[0].body.shipment_id,6);
    assert.equal(saves[0].body.warehouse_id,3);
    assert.equal(saves[0].body.save_and_complete,true);
    assert.deepEqual(saves[0].body.items,[{source_id:2,quantity:1}]);
    assert.match(saves[0].options.headers['X-Idempotency-Key'],/^sales-return-/);
    assert.equal(calls.length,mode==='missing'?0:1);
    if(calls.length){
        assert.equal(calls[0].url,'/in_order/8/complete');
        assert.deepEqual(calls[0].body,{});
        assert.equal(calls[0].options.headers['X-WMS-Document-Revision'],'signed');
    }
    assert.equal(window.location.href,mode==='saved'?'/detail':mode==='new'?'/new':'original');
    assert.deepEqual(issues,['saved','new'].includes(mode)?[]:[mode==='missing'?'/in_order':'/in_order/8']);
    assert.equal(button.disabled,true);
    assert.equal(again.disabled,true);
})();
""", scenario)

@pytest.mark.parametrize('scenario', ['checkbox', 'number'])
def test_sales_return_hidden_selection(scenario):
    handler = (APP / 'static/js/pages/sales-return.js').read_text(encoding='utf-8')
    _run(r"""
const rows=['004-L','003-L'].map((returnBox,i)=>({dataset:{returnBox},querySelector:s=>s==='[data-source-id]'?inputs[i]:null}));
const inputs=rows.map((row,i)=>({dataset:{sourceId:String(i+1)},type:scenario,checked:true,
    value:'1',closest:()=>row,matches:()=>true}));
let events={},calls=[],focused=false;
const filter={value:'003',addEventListener:(k,f)=>events.filter=f,focus(){}};
const clear={addEventListener:(k,f)=>events.clear=f,focus(){focused=true;}};
const summary={classList:{toggle(){}}};
const form={dataset:{url:'/save'},addEventListener:(k,f)=>events[k]=f,
    elements:{namedItem:()=>null},
    querySelectorAll:s=>s.startsWith('button')?[]:s==='[data-return-box]'?rows:inputs,
    querySelector:s=>({'[data-box-filter]':filter,'[data-return-summary]':summary,
        '[data-show-all-returns]':clear}[s]||{})};
const document={querySelector:s=>s==='#addForm[data-return-add]'?form:null};
const window={addEventListener(){}};
class FormData extends Map{constructor(){super();}}
const WMS={api:{async post(url,data){calls.push(data.items);throw Error('stop');}}};
""" + handler + r"""
(async()=>{
    assert.equal(rows[0].hidden,true);
    assert.match(summary.textContent,/已选 2 行.*1 行被筛选隐藏/);
    for(const value of ['','new'])await events.submit({preventDefault(){},submitter:{value}});
    assert.equal(focused,true);
    assert.equal(calls.length,0);
    events.clear();
    assert.equal(rows[0].hidden,false);
    assert.equal(inputs[0].value,'1');
    assert.equal(inputs[0].checked,true);
    inputs[0].checked=false;
    inputs[0].value='';
    events.input({target:inputs[0]});
    assert.equal(summary.textContent,'已选 1 行');
    await events.submit({preventDefault(){}});
    assert.deepEqual(calls,[[{source_id:2,quantity:1}]]);
})();
""", scenario)
