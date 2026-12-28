"""查件核实弹窗的自动查证、人工回退和慢响应隔离，不请求外部服务。"""
import subprocess
from pathlib import Path


def test_track_all_checks_return_separately():
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const src = require('node:fs').readFileSync('app/static/js/pages/kye-track.js','utf8');
const start = src.indexOf("const records = byId('trackRecords')");
const end = src.indexOf("const verify = byId('verifyBooking')", start);
assert.ok(start > 0 && end > start);
const els = {}, calls = [], pending = [], photos = [];
const byId = id => els[id] ??= {replaceChildren(){}, addEventListener(){}};
const form = {dataset:{}}, number = {}, status = {};
const details = {clear(){}, receipt(id){photos.push(id);}};
const WMS = {api:{post(url, {action,waybill}){
    calls.push([action,waybill]);
    return new Promise(resolve=>{if (action==='paper') pending.push(resolve);});
}}};
eval(src.slice(start,end));
(async()=>{
    for(const id of ['KY1000001','KY1000002']){
        number.value = id;
        number.oninput();
        els.trackAll.onclick();
        assert.deepEqual(calls.splice(0), [['records',id],['lookup',id],['paper',id]]);
        assert.equal(photos.pop(),id);
    }
    pending[1]({waybill:'KY1000002', status:'仅回单照片',events:[]});
    await Promise.resolve();
    pending[0]({waybill:'KY1000001', number:'KY9999999',status:'回寄件已签收',events:[]});
    await Promise.resolve();
    assert.match(els.paperStatus.textContent,/KY1000002.*仅回单照片/);
    assert.doesNotMatch(els.paperStatus.textContent,/KY9999999|已签收/);
    number.value = '';
    els.trackAll.onclick();
    assert.equal(els.paperStatus.textContent,'');
    assert.equal(calls.length,0);
    assert.equal(photos.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
"""], cwd=Path(__file__).resolve().parents[1], check=True)


def test_booking_proof_dialog():
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const src = require('node:fs').readFileSync('app/static/js/pages/kye-track.js','utf8');
const start = src.indexOf("const verify = byId('verifyBooking')");
const end = src.indexOf("const review = byId('bindReview')", start);
assert.ok(start > 0 && end > start);
const fields = {evidence:{},outcome:{},waybill:{},confirm:{}};
const labels = {};
const select = key => labels[key] ??= {};
const check = {
    elements:fields, querySelector:select,
    reset(){ for (const field of Object.values(fields)) { field.value=''; field.checked=false; } }
};
const dialog = {
    querySelector:key=>key==='form'?check:select(key),
    showModal(){ this.open=true; },
    close(){ this.open=false; }
};
const byId = id=>{assert.equal(id,'verifyBooking');return dialog;};
const buttons = ['a','b','c','d'].map((id,i)=>({dataset:{
    verify:'/save/'+id,order:id.repeat(32),state:'待确认',info:'合成订单',
    bill:i===0?'KY123456789':'',...(i<2?{proof:'/proof/'+id}:{})
}}));
const document={querySelectorAll:s=>{assert.equal(s,'[data-verify]');return buttons;}};
const requests=[];
global.AbortSignal={timeout:ms=>({ms})};
const WMS={api:{post:(path,data,options)=>new Promise((resolve,reject)=>requests.push({path,data,options,resolve,reject}))}};
let reloaded=0;
const window={location:{reload(){reloaded++;}}};
eval(src.slice(start,end));
const proof = (i,waybill)=>({order_no:buttons[i].dataset.order,waybill,step:'已揽件',occurred_at:'2026-12-26 18:50:00'});
const el=fields, status=select('[data-proof-status]'), retry=select('[data-proof-retry]');
const online=select('[value="online"]');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const submit=()=>check.onsubmit({preventDefault(){}});
let completed=false;
process.once('beforeExit',()=>assert.ok(completed,'弹窗核实验收未走完'));
(async()=>{
    buttons[0].onclick();
    buttons[0].onclick();
    assert.equal(requests.length,1,'打开核实弹窗应自动只读查证');
    assert.equal(requests[0].path,'/proof/a');
    assert.deepEqual(requests[0].data,{order_no:buttons[0].dataset.order,state:'待确认'});
    assert.ok(retry.disabled && online.disabled);
    retry.onclick();
    assert.equal(requests.length,1);
    select('[data-back]').onclick();
    buttons[1].onclick();
    requests[0].resolve(proof(0,'KY123456789'));
    await tick();
    assert.equal(el.evidence.value,'');
    assert.equal(el.waybill.value,'');
    requests[1].resolve(proof(1,'KY111222333'));
    await tick();
    assert.equal(el.evidence.value,'online');
    assert.equal(el.outcome.value,'effective');
    assert.equal(el.waybill.value,'KY111222333');
    assert.ok(el.waybill.readOnly && !el.confirm.checked && !online.disabled);
    for(const msg of ['已揽件','KY111222333','18:50:00']) assert.ok(status.textContent.includes(msg));
    const unconfirmed=submit();
    assert.equal(requests.length,2,'无确认不得提交');
    await unconfirmed;
    el.evidence.value='carrier';
    el.evidence.onchange();
    assert.ok(online.disabled && !el.confirm.checked && !el.outcome.value && !el.waybill.value);
    retry.onclick();
    el.evidence.value='service';
    el.evidence.onchange();
    el.outcome.value='effective';
    el.outcome.onchange();
    el.waybill.value='KY444555666';
    el.waybill.oninput();
    requests[2].resolve(proof(1,'KY111222333'));
    await tick();
    assert.equal(el.evidence.value,'service');
    assert.equal(el.waybill.value,'KY444555666');
    select('[data-back]').onclick();
    buttons[2].onclick();
    assert.equal(requests.length,3,'关价且无候选不应查询');
    assert.ok(retry.hidden && online.disabled && !el.outcome.value);
    assert.match(status.textContent,/价格/);
    const saveButton=select('[type=submit]');
    for(const [i,failure] of [[2,new TypeError('offline')],[1,{name:'TimeoutError'}],[3,{status:502}]]){
        if(i!==2) buttons[i].onclick();
        if (i>=2) {
            el.evidence.value='service';
            el.evidence.onchange();
            el.outcome.value='effective';
            el.outcome.onchange();
            el.waybill.value='KY555555555';
            el.waybill.oninput();
        } else {
            requests.at(-1).resolve(proof(i,'KY111222333'));
            await tick();
        }
        el.confirm.checked=true;
        const waiting=submit();
        const write=requests.at(-1);
        assert.equal(write.path,buttons[i].dataset.verify);
        assert.equal(write.options.signal?.ms,35000,'保存核实结果须有有限等待时间');
        select('[data-back]').onclick();
        assert.ok(dialog.open,'正在保存不可中途切换订单');
        write.reject(failure);
        await waiting;
        assert.ok(!el.confirm.checked && saveButton.disabled && !retry.disabled && !retry.hidden);
        assert.match(status.textContent,/刷新查件/);
        assert.match(retry.textContent,/刷新查件/);
        const count=requests.length;
        el.confirm.checked=true;
        await submit();
        select('[data-back]').onclick();
        assert.ok(!dialog.open,'未知结果不能锁住弹窗');
        buttons[i].onclick();
        assert.ok(saveButton.disabled);
        el.confirm.checked=true;
        await submit();
        assert.equal(requests.length,count,'本页再次打开同一订单不得重查或重提');
        retry.onclick();
        assert.equal(requests.length,count);
        select('[data-back]').onclick();
    }
    assert.equal(reloaded,3,'未知结果提供刷新查件入口');
    reloaded=0;
    buttons[0].onclick();
    assert.ok(!saveButton.disabled,'不能连带锁住其他订单');
    requests.at(-1).reject(new Error('timeout'));
    await tick();
    assert.ok(!retry.disabled && !el.evidence.value && !el.outcome.value && online.disabled);
    for(const bad of [proof(1,'KY123456789'),proof(0,'KY999999999'),{...proof(0,'KY123456789'),step:''}]){
        retry.onclick();
        requests.at(-1).resolve(bad);
        await tick();
        assert.ok(!el.evidence.value && !el.outcome.value && online.disabled);
    }
    retry.onclick();
    requests.at(-1).resolve(proof(0,'KY123456789'));
    await tick();
    el.confirm.checked=true;
    const saving=submit();
    const last=requests.at(-1);
    assert.equal(last.path,'/save/a');
    assert.deepEqual(last.data,{order_no:buttons[0].dataset.order,state:'待确认',waybill:'KY123456789',
        evidence:'online',outcome:'effective',confirm:true});
    submit();
    retry.onclick();
    assert.equal(requests.at(-1),last,'重复提交或提交期间重新查证');
    last.reject({status:409,message:'凭证已变化'});
    await saving;
    assert.ok(!el.confirm.checked && !el.evidence.value && online.disabled);
    retry.onclick();
    requests.at(-1).resolve(proof(0,'KY123456789'));
    await tick();
    el.confirm.checked=true;
    const unavailable=submit();
    assert.equal(requests.at(-1).path,'/save/a');
    requests.at(-1).reject({status:502,data:{status:'error'},message:'查证未完成'});
    await unavailable;
    assert.ok(!saveButton.disabled && !el.confirm.checked && online.disabled);
    assert.equal(select('[role=alert]').textContent,'查证未完成');
    el.evidence.value='carrier';
    el.evidence.onchange();
    el.outcome.value='effective';
    el.outcome.onchange();
    assert.equal(el.waybill.value,'KY123456789');
    assert.ok(el.waybill.readOnly);
    el.confirm.checked=true;
    const manual=submit();
    assert.equal(requests.at(-1).data.evidence,'carrier');
    requests.at(-1).resolve({});
    await manual;
    assert.equal(reloaded,1);
    completed=true;
})().catch(e=>{ console.error(e); process.exitCode = 1; });
"""], cwd=Path(__file__).resolve().parents[1], check=True)
