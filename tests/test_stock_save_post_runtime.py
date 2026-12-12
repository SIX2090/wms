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
let submit,posts=0,calls=[],issues=[];
const button={disabled:false},form={dataset:{url:'/save',returnAdd:'/new'},
    querySelectorAll:s=>s.startsWith('button')?[button]:[{dataset:{sourceId:'2'},value:'1'}],
    querySelector:s=>s==='[data-box-filter]'?{addEventListener(){}}:{},addEventListener:(name,fn)=>submit=fn};
const document={getElementById:()=>form},window={location:{href:'original'}};
class FormData extends Map{constructor(){super([['order_id','1']]);}}
function showDocumentCompletionIssue(url){issues.push(url);}
const WMS={api:{
    async post(){posts++;return {status:'success',id:mode==='missing'?null:8,revision:'signed',redirect_url:'/detail'};},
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
    assert.equal(calls.length,mode==='missing'?0:1);
    if(calls.length){
        assert.equal(calls[0].url,'/in_order/8/complete');
        assert.deepEqual(calls[0].body,{});
        assert.equal(calls[0].options.headers['X-WMS-Document-Revision'],'signed');
    }
    assert.equal(window.location.href,mode==='saved'?'/detail':mode==='new'?'/new':'original');
    assert.deepEqual(issues,['saved','new'].includes(mode)?[]:[mode==='missing'?'/in_order':'/in_order/8']);
    assert.equal(button.disabled,true);
})();
""", scenario)
