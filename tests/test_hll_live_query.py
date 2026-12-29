"""合成官网历史订单。只运行正式网页控制器，不登录或访问外部平台。"""
import json
from pathlib import Path
import subprocess

import pytest
from tests.test_hll_enterprise import VIEW, hll, menu_documents, shipped, soup, w  # noqa: F401


def test_hll_live_query_page(hll):
    from services.hll_import import KNOWN
    for role in ('warehouse', 'sales', 'admin'):
        page = soup(hll[0](role).get(VIEW))
        panel = page.select_one('#hllPanel')
        query = panel.select_one('button[type=button][data-hll=query][disabled]')
        assert query and query.get_text(strip=True) == '查询官网历史订单'
        assert set(json.loads(query['data-statuses'])) == set(KNOWN)
        help_text = panel.select_one('#hllQueryHelp').get_text(' ', strip=True)
        assert '用车日期' in help_text and '不导出' in help_text and '不导入' in help_text
        assert 'https://bfe-epc-web-v.huolala.cn/#/order-center/order-list' in help_text
        assert not panel.select_one('#hllQueryHelp a')
        assert panel.select_one('#hllLive[hidden] tbody#hllLiveBody')
        for control in ('hllLivePrev', 'hllLiveNext', 'hllLiveClear'):
            assert panel.select_one(f'button[type=button]#{control}')
        assert page.select_one('form[method=get] input[name=start]')
        assert panel.select_one('button[data-hll=sync]') and panel.select_one('#hllFile')
    assert not soup(hll[0]('finance').get(VIEW)).select_one('[data-hll=query],#hllLive')


@pytest.mark.parametrize('mode', [
    'query', 'empty', 'browser', 'old', 'unchecked', 'hidden', 'paused', 'bad_range',
    'before_company', 'before_price', 'company', 'account', 'price', 'pause', 'date',
    'lost', 'no_check', 'challenge', 'replay', 'wrong_request', 'cancel', 'timeout',
    'late_date', 'invalid', 'duplicate', 'numeric', 'unknown', 'html', 'extra', 'time',
    'bad_day', 'outside', 'limit', 'no_login', 'wrong_file', 'change', 'logout',
    'pagehide', 'hashchange', 'route_pending', 'visibility', 'native_popup', 'workspace_tab',
    'query_failed', 'workbench_error', 'login_network', 'network',
    'before_network', 'before_expired', 'query_verified', 'query_unverified',
    'query_denied', 'portal_expired', 'untrusted_login', 'late_hidden', 'whole_window_blur',
])
def test_hll_live_query_controls(mode):
    subprocess.run(['node', '-e', r"""
const assert=require('node:assert/strict'), mode=process.argv[1];
const nodes={}, events={}, el=id=>nodes[id]??=node();
function node(){
    return {children:[],dataset:{},hidden:false,textContent:'',
        addEventListener(name,fn){this['on'+name]=fn;},
        append(...items){this.children.push(...items);},
        replaceChildren(...items){this.children=items;}};
}
const panel=el('hllPanel'), status=el('syncStatus'), live=el('hllLive'), body=el('hllLiveBody');
live.hidden=true;
const [query,sync,login,logout]=['query','sync','login','logout'].map(hll=>({dataset:{hll},disabled:true}));
query.dataset.statuses=JSON.stringify(['运输中','待确认回单','已完成','已取消','待接单','已接单']);
const profile='a'.repeat(64), scope='00123', start='2026-02-27', end='2026-03-01';
const session={profile,scope,price:mode!=='hidden',paused:mode==='paused'};
panel.dataset={profile,scope,price:String(+session.price),paused:String(+session.paused),
    session:'/session',event:'/event',url:'/import'};
panel.querySelectorAll=()=>[query,sync,login,logout];
el('syncStart').value=start;
el('syncEnd').value=el('syncEnd').max=end;
const sent=[], gets=[], writes=[];
let expire, listen;
const api={
    async get(path,options){
        gets.push([path,options.cache]);
        if(mode==='before_network'||(mode==='lost'&&gets.length>1)) throw Error();
        if(mode==='before_expired') throw {status:401,code:'SESSION_EXPIRED',message:'登录已过期，请重新登录'};
        return session;
    },
    async post(...data){writes.push(data);throw Error('unexpected write');}
};
const webview={postMessage:v=>sent.push(v),addEventListener:(name,fn)=>{listen=fn;}};
const window={chrome:mode==='browser'?{}:{webview},wmsHllSync:true,wmsHllSyncVersion:2,
    wmsHllCheck:mode!=='unchecked',wmsHllConfirmExport:true,wmsHllQuery:mode!=='old',
    addEventListener:(name,fn)=>{events[name]=fn;}};
let focused=true;
const document={getElementById:el,createElement:node,hidden:false,hasFocus:()=>focused,
    addEventListener:(name,fn)=>{events['document-'+name]=fn;}};
window.document=document;
let active=true, onFrameChange;
if(mode==='workspace_tab')window.frameElement={classList:{contains:key=>key==='tab-frame'||(key==='active'&&active)}};
class MutationObserver {
    constructor(fn){this.fn=fn;}
    disconnect(){onFrameChange=undefined;}
    observe(frame,options){
        assert.equal(frame,window.frameElement);
        assert.equal(options.attributes,true);
        assert.ok(options.attributeFilter.includes('class'));
        onFrameChange=this.fn;
    }
}
const ctx={window,document,MutationObserver,WMS:{api},crypto:require('node:crypto'),
    sessionStorage:{getItem(){},removeItem(){},setItem(...data){writes.push(data);}},
    setTimeout:fn=>{expire=fn;return 1;},clearTimeout(){}};
require('node:vm').runInNewContext(require('node:fs').readFileSync('app/static/js/pages/hll-enterprise.js','utf8'),ctx);
function cleared(){
    assert.equal(live.hidden,true);
    assert.equal(body.children.length,0);
}
async function run(){
    if(['old','browser','unchecked','paused','hidden'].includes(mode)){
        assert.equal(query.disabled,true);
        assert.match(el('hllQueryHint').textContent,mode==='hidden'?/价格/:mode==='paused'?/暂停/:/工作台/);
        assert.equal(el('hllFile').disabled,false);
        assert.deepEqual(sent,[]);
        return;
    }
    assert.equal(query.disabled,false);
    if(mode==='before_company') session.scope='456';
    if(mode==='before_price') session.price=false;
    if(mode==='bad_range') el('syncStart').value='2026-03-02';
    await Promise.all([query.onclick(),query.onclick()]);
    if(mode==='before_network'||mode==='before_expired'){
        assert.deepEqual(sent,[]);
        assert.equal(query.disabled,false);
        if(mode==='before_network'){
            assert.match(status.textContent,/网络|连接/);
            assert.doesNotMatch(status.textContent,/重新登录|登录已失效/);
        }else assert.match(status.textContent,/重新登录制造业务系统|重新登录 WMS/);
        assert.equal(login.textContent,'核验登录');
        cleared();
        return;
    }
    if(['before_company','before_price','bad_range'].includes(mode)){
        assert.deepEqual(sent,[]);
        assert.equal(query.disabled,false);
        return;
    }
    assert.equal(sent.length,1);
    const id=sent[0].split(':')[3], check={check:true,carrier:'hll'};
    assert.match(id,/^[a-f0-9]{32}$/);
    assert.equal(sent[0],['hll','query',profile,id,scope,start,end].join(':'));
    assert.equal(el('syncStart').disabled,true);
    assert.equal(sync.disabled,true);
    const emit=data=>listen({data:{request:id,...data}});
    const row=['0000000000000000001',start+' 07:12:59','已完成'];
    const result={done:true,state:'已登录',code:'success',orders:[row]};
    if(['query_verified','query_unverified','query_denied','portal_expired','untrusted_login'].includes(mode)){
        if(mode==='query_denied'){
            session.profile='other';
            await emit(check);
            assert.equal(sent.at(-1),'hll-check:'+id+':0');
        }
        const code=mode==='portal_expired'?'login_expired':mode==='untrusted_login'?'workbench_error':'query_failed';
        const state=mode==='query_unverified'?'无法确认登录状态':mode==='portal_expired'?'登录已失效':'已登录';
        await emit({done:true,code,state,message:'private-host-error',orders:null});
        cleared();
        assert.equal(query.disabled,false);
        assert.doesNotMatch(status.textContent,/private-host-error|0\s*单/);
        if(mode==='query_verified'){
            assert.equal(el('loginState').textContent,'已登录，企业已核对');
            assert.equal(login.textContent,'重新核验');
            assert.match(status.textContent,/手动查询/);
            assert.doesNotMatch(status.textContent,/重新登录|登录企业/);
        }else if(mode==='portal_expired'){
            assert.equal(el('loginState').textContent,'登录已失效');
            assert.equal(login.textContent,'重新登录');
            assert.match(status.textContent,/重新登录货拉拉/);
        }else{
            assert.doesNotMatch(el('loginState').textContent,/已登录|登录已失效/);
            assert.equal(login.textContent,'核验登录');
            assert.doesNotMatch(status.textContent,/重新登录/);
        }
        return;
    }
    if(['query_failed','workbench_error','login_network','network'].includes(mode)){
        await emit({done:true,code:mode,message:'private-host-error',orders:[]});
        cleared();
        assert.equal(query.disabled,false);
        assert.equal(el('syncEnd').disabled,false);
        assert.doesNotMatch(status.textContent,/private-host-error|0\s*单|没有订单|已导出|已导入/);
        if(mode==='query_failed'){
            for(const word of ['企业','页面','数量','手动查询'])assert.ok(status.textContent.includes(word),word);
        }else if(mode==='workbench_error'){
            assert.match(status.textContent,/工作台.*重新打开/);
            assert.doesNotMatch(status.textContent,/数量/);
        }else{
            assert.match(status.textContent,/网络/);
            assert.doesNotMatch(status.textContent,/数量|工作台已退出/);
        }
        return;
    }
    if(mode==='native_popup'){
        focused=false;
        events.blur?.();
        document.hidden=true;
        events['document-visibilitychange']?.();
        assert.equal(query.disabled,true);
        document.hidden=false;
        focused=true;
        events['document-visibilitychange']?.();
    }
    if(mode==='company') session.scope='123';
    if(mode==='account') session.profile='other';
    if(mode==='price') session.price=false;
    if(mode==='pause') session.paused=true;
    if(mode==='date') el('syncStart').value=end;
    if(mode==='route_pending') events.pagehide();
    if(mode==='timeout') expire();
    if(mode==='cancel') await emit({done:true,code:'query_cancelled'});
    if(mode==='wrong_request') await emit({...check,request:'b'.repeat(32)});
    else if(mode==='challenge') await emit({...check,challenge:'c'.repeat(32)});
    else if(mode!=='no_check') await emit(check);
    if(['company','account','price','pause','date','lost'].includes(mode)){
        assert.equal(sent.at(-1),'hll-check:'+id+':0');
    }
    if(mode==='replay') await emit(check);
    if(['company','account','price','pause','date','lost','route_pending','timeout','cancel',
        'no_check','wrong_request','challenge','replay'].includes(mode)){
        assert.equal(sent.filter(m=>m.endsWith(':1')).length,mode==='replay'?1:0);
        await emit(result);
        cleared();
        return;
    }
    assert.equal(sent.at(-1),'hll-check:'+id+':1');
    assert.deepEqual(gets,[['/session','no-store'],['/session','no-store']]);
    if(mode==='late_hidden'){
        document.hidden=true;
        events['document-visibilitychange']?.();
        await emit(result);
        document.hidden=false;
        events['document-visibilitychange']?.();
        cleared();
        assert.equal(query.disabled,false);
        assert.match(status.textContent,/重新查询/);
        return;
    }
    if(mode==='late_date') el('syncEnd').value=start;
    if(mode==='empty') result.orders=[];
    if(mode==='invalid') row[0]='123';
    if(mode==='numeric') row[0]=3000000000000000001;
    if(mode==='duplicate') result.orders.push(row);
    if(mode==='unknown') row[2]='待支付';
    if(mode==='html') row[2]='<img onerror=alert(1)>';
    if(mode==='extra') row.push('private');
    if(mode==='time') row[1]=start+' 24:00:00';
    if(mode==='bad_day') row[1]='2026-02-29';
    if(mode==='outside') row[1]='2026-02-26';
    if(mode==='no_login') result.state='登录已失效';
    if(mode==='wrong_file') {result.file='UEsDBA==';result.expected=row[0];}
    if(mode==='query'||mode==='limit'){
        for(let i=2;i<=(mode==='query'?31:10001);i++)
            result.orders.push([String(i).padStart(19,'0'),i===2?end:end+' 23:59',i===2?'':'待确认回单']);
    }
    await emit(result);
    assert.equal(query.disabled,false);
    assert.equal(el('syncEnd').disabled,false);
    if(!['query','empty','change','logout','pagehide','hashchange','visibility','native_popup',
        'workspace_tab','whole_window_blur'].includes(mode)){
        cleared();
        assert.match(status.textContent,/重新|失败|核对|异常/);
        return;
    }
    assert.equal(live.hidden,false);
    const title=el('hllLiveTitle').textContent;
    assert.ok(title.includes(start)&&title.includes(end)&&title.includes('未导入'));
    if(mode==='empty'){
        assert.match(title,/0\s*单/);
        assert.equal(body.children.length,0);
        return;
    }
    assert.deepEqual(body.children[0].children.map(c=>c.textContent),row);
    if(mode==='query'){
        assert.equal(body.children.length,30);
        assert.equal(el('hllLivePrev').disabled,true);
        events.blur?.();
        assert.equal(live.hidden,false);
        el('hllLiveNext').onclick();
        assert.equal(body.children.length,1);
        assert.equal(body.children[0].children[0].textContent,result.orders.at(-1)[0]);
        assert.equal(el('hllLiveNext').disabled,true);
        el('hllLivePrev').onclick();
        assert.equal(body.children[0].children[0].textContent,row[0]);
        el('hllLiveClear').onclick();
    }else if(mode==='visibility'){
        events['document-visibilitychange']?.();
        assert.equal(live.hidden,false);
        document.hidden=true;
        events['document-visibilitychange']?.();
    }else if(mode==='workspace_tab'){
        active=false;
        onFrameChange?.([{attributeName:'class'}]);
        assert.equal(onFrameChange,undefined);
    }else if(mode==='whole_window_blur'){
        focused=false;
        events.blur?.();
    }else if(mode==='native_popup') el('hllLiveClear').onclick();
    else if(mode==='change') {el('syncEnd').value=start;el('syncEnd').onchange();}
    else if(mode==='logout') await logout.onclick();
    else events[mode]();
    cleared();
}
run().then(()=>{
    assert.deepEqual(writes,[]);
    assert.ok(!sent.some(m=>m.startsWith('hll:sync:')||m.startsWith('hll:login:')));
}).catch(e=>{console.error(e);process.exitCode=1;});
""", mode], cwd=Path(__file__).resolve().parents[1], check=True, timeout=20)
