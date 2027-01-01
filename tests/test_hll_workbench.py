"""Exercise the exact embedded script on synthetic visible rows. No portal or WebView is opened."""
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
WORKBENCH = ROOT / 'tools' / 'shipment_browser'


@pytest.mark.parametrize('scenario', [
    'two_pages', 'short_list', 'wrong_company', 'changed_page', 'duplicate_id',
    'ambiguous', 'replaced', 'timeout', 'failed', 'unexpected_error',
    'missing_total', 'pre_export_total', 'pre_export_page', 'pre_export_next',
    'pre_download_total', 'pre_download_page', 'pre_download_next',
    'query_only', 'history_pages', 'changed_while_checking', 'permission_lost_after_review',
    'approval_replaced', 'approval_new_history', 'approval_changed_first',
    'approval_route', 'approval_roundtrip', 'download_route', 'download_other_task',
    'browser_two_pages', 'browser_price_change', 'browser_price_missing', 'browser_nothing',
    'browser_id_match', 'browser_id_changed', 'browser_id_wrong', 'browser_id_reused',
    'browser_relay_current', 'browser_relay_changed', 'browser_relay_close', 'browser_relay_missing',
    'browser_relay_icon', 'browser_relay_hidden', 'browser_relay_multi', 'browser_relay_stuck',
    'browser_relay_svg_close', 'browser_relay_svg_bubble', 'browser_relay_svg_multi',
    'browser_relay_solo_owner', 'browser_relay_completed_prior', 'browser_relay_pending_prior',
    'browser_relay_prior_evicted', 'browser_relay_late_time', 'browser_relay_export_notice',
    'browser_id_missing', 'browser_id_stale',
])
def test_hll_workbench_export(scenario):
    # The page clock and all DOM elements are local fixtures. Simulating timers
    # lets us check the retry bound without sleeping or sending an HTTP request.
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const code = require('node:fs').readFileSync('tools/shipment_browser/hll-export.js','utf8');
const scenario = process.argv[1], day = '2026-12-14', company = '321';
const browser = scenario.startsWith('browser_');
const relay = scenario.startsWith('browser_relay_');
const identified = scenario.startsWith('browser_id_');
const notice = {innerText:'导出任务编号：job-12345678'};
const ids = ['1234567890000000001','1234567890000000002'];
const counters = {exports:0, downloads:0, svgHits:0, btnHits:0};
let page=1, open=false, exportNotice=false, now=Date.parse(day+'T08:00:00+08:00'), fresh=[];
let inspected=false;
const drift=part=>inspected && scenario==='pre_export_'+part ||
    counters.exports>0 && scenario==='pre_download_'+part;
const element = (innerText='', props={}) => ({
    getClientRects:()=>[1], classList:{contains:()=>false}, focus(){}, dispatchEvent(){},
    click(){}, innerText, querySelectorAll(){return [];}, ...props
});
const button = (label,click) => element(label, {click});
const row = (...values) => element('',{cells:values.map(v=>element(v))});
function record(time, status='已完成') {
    const key = time.endsWith('07:00:00') && scenario!=='browser_id_reused' ? 'job-98765432' :
        scenario==='browser_id_wrong'?'job-11111111':'job-12345678';
    const result=identified ? row(time,status,key) : row(time,status);
    result.querySelectorAll = sel => sel==='button' ?
        [button('下载',()=>counters.downloads++)] : [];
    return result;
}
const old = record(day+' 07:00:00', scenario==='browser_relay_pending_prior' ? '导出中' : '已完成');
let exportPolls = 0;
const noticeModal = element('数据处理中... 稍后请在【导出记录】中下载。 查看导出记录 我知道了');
const modal = element('导出记录 导出时间 状态 暂无数据', {querySelectorAll(sel) {
    if(sel==='th' && identified && scenario!=='browser_id_missing')return ['导出时间','状态','任务编号'].map(v=>element(v));
    if(sel==='tbody tr.ant-table-row') {
        if(['browser_relay_solo_owner','browser_relay_export_notice'].includes(scenario)) return [...fresh];
        if(scenario==='browser_relay_prior_evicted' && counters.exports>0) return [...fresh];
        if(scenario==='browser_relay_late_time' && counters.exports>0) {
            exportPolls++;
            if(exportPolls < 4) return [old];
            const late = new Date(now + 8*3600000).toISOString().slice(0,19).replace('T',' ');
            return [record(late, '已完成'), old];
        }
        return [...fresh,old];
    }
    if(sel==='button[aria-label="Close"]') {
        if(['browser_relay_close','browser_relay_icon'].includes(scenario))return [];
        if(['browser_relay_svg_close','browser_relay_svg_bubble','browser_relay_svg_multi'].includes(scenario)) {
            let btn;
            const makeSvg = () => element('', {
                closest: q => q.includes('button') ? btn : null,
                dispatchEvent(ev) {
                    assert.equal(ev.type, 'click');
                    assert.equal(ev.bubbles, true);
                    counters.svgHits++;
                    if(scenario==='browser_relay_svg_close') open=false;
                    if(scenario==='browser_relay_svg_bubble') btn.click();
                    return true;
                }
            });
            const svgs = scenario==='browser_relay_svg_multi' ? [makeSvg(), makeSvg()] : [makeSvg()];
            btn = element('', {
                click(){ counters.btnHits++; if(scenario==='browser_relay_svg_bubble') open=false; },
                contains: node => svgs.includes(node),
                querySelectorAll: q => q==='svg' ? svgs : []
            });
            return [btn];
        }
        return [button('',()=>{
            if(scenario==='browser_relay_stuck')return;
            if(scenario==='browser_relay_hidden')modal.checkVisibility=()=>false;
            else open=false;
        })];
    }
    if(sel.includes('.ant-modal-close') && ['browser_relay_icon','browser_relay_multi'].includes(scenario))
        return [button('',()=>{open=false;})];
    return [];
}});
let refreshed=false;
const table=element('企业ID 订单号 用车时间',{closest:()=>null,querySelectorAll(sel) {
    if(browser && sel==='th') return ['企业ID','订单号','用车时间','订单状态','实付金额（元）'].map(s=>element(s));
    if(sel==='th') return ['企业ID','订单号','用车时间'].map(s=>element(s));
    if(sel==='tbody tr.ant-table-row') {
        const wrong=scenario==='wrong_company' && page===2;
        const id=scenario==='duplicate_id'?ids[0]:ids[page-1];
        if(browser) return [row(company,refreshed?id:'old',day+' 12:00:00',
            page===2 || scenario==='browser_nothing'?'待确认回单':'已完成',
            scenario==='browser_price_missing'?'-':inspected&&scenario==='browser_price_change'?'9.98':'9.99')];
        return [row(wrong?'999':company, id, day+' 12:00:00')];
    }
    return [];
}});
const inputs=[element('',{value:day}),element('',{value:day})];
const range = element('',{querySelectorAll:sel=>sel==='input'?inputs:[]});
const document = {
    querySelector(sel) {
        if(sel==='#useCarTimeRange') return {closest:()=>range};
        if(sel==='input[type=radio]:checked') return {closest:()=>element('发货单')};
        return {value:''};
    },
    querySelectorAll(sel) {
        if(sel==='button') return [
            button('重置',()=>{}),button('查询',()=>{if(refreshed && scenario==='browser_relay_changed')ids[0]='1000000000000000000';page=1;refreshed=true;}),
            button('导出记录',()=>{modal.checkVisibility=()=>true;open=true;inspected=true;}),
            button('导出',()=>{
                counters.exports++;
                if(scenario==='unexpected_error') throw Error('private-platform-address');
                if(scenario==='browser_relay_export_notice') exportNotice=true;
                const date=new Date(now+8*3600000).toISOString().slice(0,19).replace('T',' ');
                fresh=[record(date,scenario==='failed'?'导出失败':'已完成')];
                if(scenario==='ambiguous') fresh.push(record(date));
            }),
            ...(scenario==='timeout'||(browser && !counters.exports && scenario!=='browser_id_stale')?[]:
              [Object.assign(button('查看导出记录',()=>{
                  if(scenario==='browser_relay_export_notice') {
                      queueMicrotask(()=>{exportNotice=false;modal.checkVisibility=()=>true;open=true;});
                  } else {
                      modal.checkVisibility=()=>true;open=true;
                  }
              }),{closest:()=>identified?notice:null})])
        ];
        if(sel==='[role=dialog]') return [...(exportNotice?[noticeModal]:[]), ...(open?[modal]:[])];
        if(sel==='[role=tab][aria-selected=true]') return [element('同城货运')];
        if(sel==='.ant-picker-content'||sel.startsWith('td.ant-picker-cell-in-view')) return [element()];
        if(sel==='table') return [table];
        if(sel==='li.ant-pagination-item-active') return [element('',{title:String(drift('page')?1:page)}),
            ...(open && scenario==='history_pages'?[element('',{title:'1',closest:()=>modal})]:[])];
        if(sel==='.ant-pagination-total-text') return scenario==='missing_total'?[]:
            [element(drift('total')?'共 3 条':'共 2 条')];
        if(sel==='li[title="下一页"]') return [element('',{
            classList:{contains:()=>!drift('next')&&(page===2||scenario==='short_list')},
            click(){if(scenario!=='changed_page') page++;}
        })];
        return [];
    }
};
const listeners={};
const window={addEventListener:(name,fn)=>{listeners[name]=fn;}}, context={window,document,
    location:{href:'https://bfe-epc-web-v.huolala.cn/#/order-center/order-list'},
    Date:class extends Date {static now(){return now;}},
    MouseEvent:class {constructor(type,init={}){this.type=type;Object.assign(this,init);}},
    setTimeout:(fn,ms)=>{now+=ms;queueMicrotask(fn);}
};
const run=vm.runInNewContext(code,context);
assert.equal(run(company,day,day,false,true,browser,relay),true);
assert.equal(run(company,day,day),false);
setImmediate(async()=>{
    const task=window.wmsHllTask;
    assert.equal(counters.exports,0,'query must not create an export');
    assert.equal(counters.downloads,0);
    if(scenario==='browser_nothing'){ assert.equal(task.empty,true);return; }
    if(scenario==='browser_price_missing'){assert.match(task.error,/实付金额/);return;}
    if(relay){
        assert.equal(inspected,false,'no history before comparing both passes');
        if(scenario==='browser_relay_changed'){
            assert.ok(task.error);assert.equal(task.compareReady,undefined);
            assert.equal(task.syncStep,'verify_orders');return;
        }
        assert.equal(task.compareReady,true);
        assert.equal(task.completed,ids[0]+':999');
        assert.equal(task.numbers,ids.join(','));
        assert.equal(task.createExport,undefined);
        if(scenario==='browser_relay_current')return;
        assert.equal(task.checkHistory(),true);
        assert.equal(task.checkHistory(),false);
        await new Promise(resolve=>setImmediate(resolve));
        assert.ok(inspected && task.readyCount);
    }
    if (task.readyCount) {
        assert.equal(task.readyCount,'2');
        assert.equal(task.historyCount, ['browser_relay_solo_owner','browser_relay_export_notice'].includes(scenario) ? '0' : '1');
        if(scenario==='browser_relay_completed_prior') assert.equal(task.prior, 0);
        if(scenario==='browser_relay_pending_prior') assert.equal(task.prior, 1);
        assert.equal(open,true);
        if(scenario==='query_only')return;
        if(scenario==='approval_replaced') window.wmsHllTask={};
        if(scenario==='approval_new_history') fresh.push(record(day+' 07:30:00'));
        if(scenario==='approval_route') context.location.href+='-other';
        if(scenario==='approval_roundtrip') listeners.hashchange();
        if(scenario==='approval_changed_first') ids[0]='1000000000000000000';
        const review=task.reviewExport;
        assert.equal(typeof review,'function');
        const accepted=review();
        assert.equal(review(),false,'old approval cannot be reused');
        await new Promise(resolve=>setImmediate(resolve));
        if(['browser_relay_close','browser_relay_multi','browser_relay_stuck','browser_relay_svg_multi'].includes(scenario)){
            assert.equal(open,true);
            assert.ok(task.error);assert.equal(task.syncStep,'history_close');
            if(scenario==='browser_relay_svg_multi') { assert.equal(counters.svgHits,0); assert.equal(counters.btnHits,0); }
            assert.equal(counters.exports,0);assert.equal(counters.downloads,0);return;
        }
        if(['browser_relay_svg_close','browser_relay_svg_bubble'].includes(scenario)) {
            assert.equal(counters.svgHits, 2);
            if(scenario==='browser_relay_svg_close') assert.equal(counters.btnHits, 0);
        }
        if(scenario==='browser_price_change'){
            assert.match(task.error,/实付金额/);
            assert.equal(counters.exports,0);
            return;
        }
        if(scenario.startsWith('approval_')) {
            assert.ok(!accepted||task.error);
            assert.equal(counters.exports,0);
            assert.equal(counters.downloads,0);
            return;
        }
        assert.equal(accepted,true);
        assert.equal(task.canCreate,'1');
        assert.equal(counters.exports,0,'cannot click while awaiting the final permission check');
        if(scenario==='permission_lost_after_review') return;
        if(scenario==='changed_while_checking') ids[1]='1000000000000000011';
        const create=task.createExport;
        assert.equal(create(),true);
        assert.equal(create(),false,'creation cannot be replayed');
        await new Promise(resolve=>setImmediate(resolve));
        if(scenario==='changed_while_checking'){
            assert.equal(counters.exports,0);
            assert.ok(task.error);
            return;
        }
    }
    if(['short_list','wrong_company','changed_page','duplicate_id','missing_total'].includes(scenario)
        || scenario.startsWith('pre_export_')) {
        assert.equal(counters.exports,0);
        assert.equal(task.code,scenario==='wrong_company'?'company_mismatch':'query_failed');
        assert.ok(task.error);
        return;
    }
    if(scenario==='browser_id_stale'){
        assert.ok(task.error);
        assert.equal(counters.exports,0);
        return;
    }
    assert.equal(counters.exports,1);
    if(['browser_id_wrong','browser_id_missing','browser_id_reused',
        'browser_relay_prior_evicted','browser_relay_late_time'].includes(scenario)){
        assert.equal(task.code,'owner_unknown');
        assert.ok(task.error);
        assert.equal(typeof task.download,'undefined');
        assert.equal(counters.downloads,0);
        return;
    }
    if(['ambiguous','timeout','failed','unexpected_error'].includes(scenario)) {
        assert.ok(task.error);
        assert.ok(!task.error.includes('private-platform-address'));
        assert.equal(task.code,scenario==='ambiguous'?'owner_unknown':
                     scenario==='failed'?'export_failed':'export_unknown');
        assert.equal(typeof task.download,'undefined');
        return;
    }
    assert.equal(task.expected,ids.join(','));
    if(identified || ['browser_relay_solo_owner','browser_relay_completed_prior','browser_relay_export_notice'].includes(scenario))assert.equal(task.ownerVerified,true);
    if(scenario==='browser_two_pages' || scenario==='browser_relay_pending_prior')assert.equal(task.ownerVerified,false);
    if(scenario==='browser_id_changed'){
        fresh[0].cells[2].innerText='job-12345679';
        assert.equal(task.download(),false);
        assert.equal(counters.downloads,0);
        return;
    }
    if(scenario==='download_route' || scenario==='download_other_task'){
        if(scenario==='download_route')context.location.href+='-other';
        else window.wmsHllTask={};
        assert.equal(task.download(),false);
        assert.equal(counters.downloads,0);
        return;
    }
    if(scenario.startsWith('pre_download_')) {
        assert.equal(task.download(),false);
        assert.equal(counters.downloads,0);
        return;
    }
    if(scenario==='replaced') {
        // Even an identical timestamp does not prove it is the same row.
        fresh=[record(fresh[0].cells[0].innerText)];
        assert.equal(task.download(),false);
        assert.equal(counters.downloads,0);
        return;
    }
    assert.equal(task.download(),true);
    if(browser) {
        assert.equal(task.completed,ids[0]+':999');
        assert.equal(task.verifyDownload(),true);
        if(['browser_relay_solo_owner','browser_relay_completed_prior'].includes(scenario)) {
            fresh.push(record(day+' 07:30:00'));
            assert.equal(task.verifyDownload(),false);
            fresh.pop();
        }
        fresh=[record(fresh[0].cells[0].innerText)];
        assert.equal(task.verifyDownload(),false);
    }
    assert.equal(task.download(),false);
    assert.equal(counters.downloads,1);
});
""", scenario], cwd=ROOT, check=True, timeout=20)


@pytest.mark.parametrize('scenario', [
    'two_pages', 'same_day', 'no_initial_company', 'explicit_empty', 'date_only',
    'unknown_status', 'other_status_column', 'late_response', 'no_refresh',
    'wrong_company', 'duplicate', 'out_of_range', 'invalid_time', 'unverified_empty',
    'ambiguous_empty', 'empty_with_total', 'missing_total', 'changed_total', 'early_end',
    'wrong_page', 'left_during_read', 'lost_task', 'returned_route', 'changed_dates',
    'changed_status', 'changed_id', 'changed_count', 'changed_last', 'changed_company',
    'single_no_pager', 'short_no_pager', 'no_total_no_pager',
    'pager_only', 'pager_two', 'pager_prev', 'pager_next', 'pager_extra', 'pager_partial',
    'pager_mixed', 'changed_pager_size', 'changed_pager_next', 'pager_foreign',
    'foreign_spinner', 'transient_placeholder', 'order_error', 'order_warning',
    'changed_warning', 'late_pagination',
    'wrong_filter', 'wrong_dates', 'missing_column', 'page_control_missing', 'portal_exception',
])
def test_hll_workbench_direct_query(scenario):
    """Run the embedded query on synthetic portal rows without any export surface."""
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const script = require('node:fs').readFileSync('tools/shipment_browser/hll-export.js', 'utf8');
const mode = process.argv[1], company = '00123', first = '2026-12-12';
const last = mode === 'same_day' ? first : '2026-12-14';
const a = '1234567890000000001', b = '1234567890000000002';
const empty = mode.includes('empty'), verified = !['unverified_empty','no_initial_company'].includes(mode);
const noPager = mode.endsWith('_no_pager');
const pagerOnly = mode.includes('pager_') && !mode.endsWith('_no_pager');
const two = ['pager_two','pager_partial','pager_mixed'].includes(mode);
const clicks = [], events = {};
let now = 0, requested = false, page = 1, changed = '', flippedAt = 0;
const noRows = () => empty || (mode === 'transient_placeholder' && requested);
const pendingPage = () => mode === 'late_pagination' && page === 2 && now - flippedAt < 2000;
const busy = () => requested && !['no_refresh','foreign_spinner','transient_placeholder'].includes(mode) &&
    (now < (mode === 'late_response' ? 3500 : 1200) || (pendingPage() && now - flippedAt >= 750));
const el = (innerText='', rest={}) => ({
    innerText, getClientRects:()=>[1], classList:{contains:()=>false}, focus(){}, dispatchEvent(){}, click(){},
    querySelectorAll(){return [];}, ...rest
});
const inputs = [el('',{value:first}), el('',{value:last})];
if (mode === 'wrong_dates') inputs[1].value='2026-12-13';
const range = el('',{querySelectorAll:()=>inputs});
const headers = ['费用','企业ID',mode==='other_status_column'?'物流状态':'订单状态','用车时间','订单号','电话'];
if (mode === 'missing_column') headers[3]='完成时间';
const wrapper = el('', {querySelectorAll(sel) {
    if (sel === '.ant-spin-spinning') return busy() ? [el()] : [];
    return [];
}});
const table = el(headers.join(' '), {
    closest:sel=>sel.includes('.ant-spin-nested-loading') || sel.includes('.ant-table-wrapper') ? wrapper : null,
    querySelectorAll(sel) {
    if (sel === 'th') return headers.map(k=>el(k));
    if (noRows() && mode !== 'ambiguous_empty' && ['.ant-empty-description','tbody tr.ant-table-placeholder'].includes(sel))
        return [el('暂无数据')];
    if (sel !== 'tbody tr.ant-table-row' || noRows()) return [];
    if (pendingPage()) return [
        el('', {cells:['private-value',company,'已完成',first+' 07:05',a,'private-value'].map(v=>el(v))})
    ];
    if (noPager || (pagerOnly && !two)) return [
        el('', {cells:['private-value',company,'已完成',first+' 07:05',a,'private-value'].map(v=>el(v))}),
        el('', {cells:['private-value',company,'运输中',last+' 19:05:41',b,'private-value'].map(v=>el(v))})
    ];
    const wrong = (mode === 'wrong_company' && page === 2) || changed === 'changed_company';
    const id = busy() || changed === 'changed_id' ? '1234567890000000099' :
        (page === 1 || mode === 'duplicate' ? a : b);
    const date = page === 1 ? first+' 07:05' : mode === 'out_of_range' ? '2026-12-15' :
        mode === 'date_only' ? last : mode === 'invalid_time' ? last+' 25:00:00' : last+' 19:05:41';
    const status = mode === 'unknown_status' ? 'private-value' : changed === 'changed_status' ?
        '待确认回单' : page === 1 ? '已完成' : '运输中';
    return [el('', {cells:['private-value', wrong?'999':company,status,date,id,'private-value'].map(v=>el(v))})];
}});
const pager=el();
const prev=el('',{parentElement:pager,classList:{contains:()=>page===1 && mode!=='pager_prev'}});
const next=el('',{parentElement:pager,classList:{contains:()=>mode!=='pager_next' &&
    changed!=='changed_pager_next' && (!two || page===2)},click(){page++;}});
const pageButtons=[1,2].slice(0,two||mode==='pager_extra'?2:1).map(n=>el(String(n),{title:String(n),parentElement:pager}));
const document = {
    querySelector(sel) {
        if (sel === '#useCarTimeRange') return {closest:()=>range};
        if (sel === 'input[type=radio]:checked') return {closest:()=>el('发货单')};
        return {value:''};
    },
    querySelectorAll(sel) {
        if (sel === 'button') return ['重置','查询','导出记录','导出','查看导出记录','下载'].map(name=>
            el(name,{click(){
                clicks.push(name);
                if(name==='查询') {
                    if(mode==='portal_exception') throw Error('private-value');
                    requested=true; now=0;
                }
            }}));
        if (sel === '.ant-select-selection-item' && mode === 'wrong_filter') return [el('private-value')];
        if (sel === '.ant-spin-spinning')
            return busy() || (mode==='foreign_spinner' && requested && now<1500) ? [el()] : [];
        if (requested && ((mode==='order_error' && sel.includes('.ant-message-error')) ||
            (mode==='order_warning' && sel.includes('.ant-notification-notice-warning')) ||
            (changed==='changed_warning' && sel.includes('.ant-alert-warning'))))
            return [el('private-value')];
        if (sel === '[role=tab][aria-selected=true]') return [el('同城货运')];
        if (sel === '.ant-picker-content' || sel.startsWith('td.ant-picker-cell-in-view')) return [el()];
        if (sel === 'table') return [table];
        if (pagerOnly) {
            if (sel === '.ant-pagination-total-text') return mode==='pager_mixed' && page===2 ? [el('共 2 条')] : [];
            if (sel === 'li[title="上一页"]') return [prev];
            if (sel === 'li[title="下一页"]') return [next];
            if (sel === 'li.ant-pagination-item-active') return [pageButtons[page-1]];
            if (sel === 'li.ant-pagination-item') return pageButtons;
            if (sel === '.ant-pagination') return mode==='pager_foreign'?[el()]:[pager];
            if (sel === '.ant-pagination .ant-select-selection-item')
                return [el(changed==='changed_pager_size'?'20 条/页':two && mode!=='pager_partial'?'1 条/页':'10 条/页')];
        }
        if (sel === '.ant-pagination-total-text') {
            if (mode === 'short_no_pager') return [el('共 3 条')];
            if (mode === 'no_total_no_pager') return [];
            if (mode === 'missing_total') return [];
            if ((mode === 'changed_total' && page === 2) || changed === 'changed_count') return [el('共 3 条')];
            return [el(noRows() && mode !== 'empty_with_total' ? '共 0 条' : '共 2 条')];
        }
        if (noRows() || noPager) return [];
        if (sel === 'li.ant-pagination-item-active') return [el('',{title:String(mode==='wrong_page'?2:page)})];
        if (sel === 'li[title="下一页"]' && mode === 'page_control_missing') return [];
        if (sel === 'li[title="下一页"]') return [el('',{
            classList:{contains:()=>changed!=='changed_last' && (page===2 || mode==='early_end')},
            click(){page++; flippedAt=now; if(mode==='left_during_read') events.hashchange();}
        })];
        return [];
    }
};
const window = {addEventListener:(name,fn)=>{events[name]=fn;}};
const run = vm.runInNewContext(script, {window,document,MouseEvent:class {},
    location:{href:'https://bfe-epc-web-v.huolala.cn/#/order-center/order-list'},
    Date:class extends Date {static now(){return now;}},setTimeout:(fn,ms)=>{now+=ms;queueMicrotask(fn);}
});
assert.equal(run(company,first,last,true,verified),true);
assert.equal(run(company,first,last,true,verified),false);
setImmediate(()=>{
    const task=window.wmsHllTask;
    const stages = {
        wrong_filter:'filters', wrong_dates:'dates', portal_exception:'refresh',
        no_refresh:'refresh', foreign_spinner:'refresh', transient_placeholder:'refresh',
        order_error:'refresh', order_warning:'refresh', missing_column:'rows',
        wrong_company:'company', out_of_range:'rows', invalid_time:'rows',
        unverified_empty:'empty', ambiguous_empty:'empty', empty_with_total:'empty',
        no_total_no_pager:'total', short_no_pager:'total', missing_total:'total',
        changed_total:'total', early_end:'total', wrong_page:'page', page_control_missing:'page'
    };
    if (stages[mode]) {
        assert.equal(task.queryStep,stages[mode]);
        assert.ok(task.error && !JSON.stringify(task).includes('private-value'));
    }
    if (mode==='wrong_filter' || mode==='wrong_dates') {
        assert.deepEqual(clicks,['重置']);
        assert.equal(task.code,'query_failed');
        assert.equal(task.readQuery,undefined);
        return;
    }
    assert.deepEqual(clicks,['重置','查询'],'must not open history, export, or download');
    for(const field of ['reviewExport','createExport','download','readyCount','expected','historyCount'])
        assert.equal(task[field],undefined,field);
    if (['missing_column','page_control_missing','portal_exception'].includes(mode)) {
        assert.equal(task.code,'query_failed');
        assert.equal(task.queryReady,undefined);
        assert.equal(task.readQuery,undefined);
        return;
    }
    if (['foreign_spinner','transient_placeholder','order_error','order_warning'].includes(mode)) {
        assert.ok(task.error && !task.error.includes('private-value'));
        assert.equal(task.code,'query_failed');
        assert.equal(task.queryReady,undefined);
        assert.equal(task.readQuery,undefined);
        return;
    }
    if (mode === 'short_no_pager' || mode === 'no_total_no_pager' ||
        ['pager_prev','pager_next','pager_extra','pager_partial','pager_mixed','pager_foreign'].includes(mode)) {
        assert.ok(task.error);
        assert.equal(task.code,'query_failed');
        assert.equal(task.queryReady,undefined);
        assert.equal(task.readQuery,undefined);
        return;
    }
    if(['no_refresh','wrong_company','duplicate','out_of_range','invalid_time','unverified_empty',
        'ambiguous_empty','empty_with_total','missing_total','changed_total','early_end',
        'wrong_page','left_during_read'].includes(mode)){
        assert.ok(task.error);
        assert.equal(task.code,mode==='wrong_company'?'company_mismatch':'query_failed');
        assert.equal(task.queryReady,undefined);
        assert.equal(task.readQuery,undefined);
        return;
    }
    assert.equal(task.queryReady,'1');
    assert.equal(task.queryStep,'verify');
    const read=task.readQuery;
    changed=mode;
    if(mode==='returned_route') events.hashchange();
    if(mode==='lost_task') window.wmsHllTask={};
    if(mode==='changed_dates') inputs[0].value='2026-12-01';
    const result=read();
    assert.equal(task.queryStep,'verify');
    if(mode.startsWith('changed_') || mode==='lost_task' || mode==='returned_route') {
        assert.equal(result,null);
    } else {
        const hide=['unknown_status','other_status_column'].includes(mode);
        assert.deepEqual(JSON.parse(JSON.stringify(result)),empty ? [] : [
            [a,first+' 07:05',hide?'':'已完成'],
            [b,mode==='date_only'?last:last+' 19:05:41',hide?'':'运输中']
        ]);
    }
    changed=''; inputs[0].value=first; window.wmsHllTask=task;
    assert.equal(read(),null,'old result cannot be replayed');
    assert.deepEqual(clicks,['重置','查询']);
});
""", scenario], cwd=ROOT, check=True, timeout=20)


def test_hll_confirm_export_before_download():
    host = (WORKBENCH / 'HllSync.cs').read_text(encoding='utf-8')
    shell = (WORKBENCH / 'ShipmentBrowser.cs').read_text(encoding='utf-8')
    assert 'window.wmsHllConfirmExport = true;' in shell
    assert 'Guid.NewGuid().ToString("N")' in shell
    assert 'challenge=check.Request' in shell and 'check.Answer = null;' in shell
    assert '核验成功后自动返回工作台' in host and '已返回工作台，未同步订单' in host
    for code in ('query_cancelled', 'login_network', 'workbench_error'):
        assert f'"{code}"' in host
    assert 'navigation.Cancelled' in host and '页面加载已取消' in host
    before = host.index('while (!createApproved)')
    create = host.index('window.wmsHllTask.createExport()')
    confirm = host.index('while (!approved)')
    download = host.index('window.wmsHllTask.download()')
    assert before < create < confirm < download
    assert before < host.index('window.wmsHllTask.reviewExport()') < host.index('data.ContainsKey("canCreate")') < host.index('await CheckHllReply(request, reply, true)') < create
    for segment in (host[before:create], host[confirm:download]):
        assert 'await CheckHllReply(request, reply, true)' in segment
        assert '!currentTask()' in segment
    assert 'core.SourceChanged +=' in host
    assert 'navigation.IsCurrent(taskPage)' in host
    assert host.count('captureDownload(ev.Uri)') == 2
    assert 'captureDownload(ev.DownloadOperation.Uri)' in host
    fetch = host.index('await ReadExport(download, token)')
    assert '!currentTask()' in host[download:fetch]
    assert '!currentTask()' in host[fetch:host.index('code = "success"', fetch)]


def test_hll_window_failure_is_not_login_or_logout():
    host = (WORKBENCH / 'HllSync.cs').read_text(encoding='utf-8')
    shell = (WORKBENCH / 'ShipmentBrowser.cs').read_text(encoding='utf-8')
    for source in (host, shell):
        assert 'core.ProcessFailed +=' in source
        assert 'CoreWebView2ProcessFailedKind.BrowserProcessExited' in source
        assert 'CoreWebView2ProcessFailedKind.RenderProcessExited' in source
    assert '工作台页面异常退出' in shell and '勿重复提交' in shell
    assert '货拉拉窗口异常退出' in host
    assert 'attempted ? "export_unknown" : "workbench_error"' in host
    assert 'ex is HttpRequestException' in host


def test_hll_workbench_host_contract():
    host = (WORKBENCH / 'HllSync.cs').read_text(encoding='utf-8')
    shell = (WORKBENCH / 'ShipmentBrowser.cs').read_text(encoding='utf-8')
    assert 'CreateView(dialog, "hll-" + scope)' in host
    assert 'Environment.SpecialFolder.LocalApplicationData' in shell
    assert 'Encoding.UTF8.GetBytes(origin)' in shell
    assert 'window.wmsHllSync = true;' in shell
    assert 'window.wmsHllSyncVersion = 2;' in shell
    assert 'core.Profile.ClearBrowsingDataAsync()' in host
    assert 'AllowAutoRedirect = false, UseCookies = false' in host
    assert 'uri.IdnHost == "oimg.huolala.cn"' in host
    assert 'if (core.Source != OrderPage)' in host
    assert 'confirm.Click +=' in host and 'while (!approved)' in host
    assert 'request, state, message, code, file, expected, done=true' in host
    for code in ('login_cancel', 'login_expired', 'company_mismatch', 'owner_unknown',
                 'download_failed', 'download_timeout', 'file_invalid', 'cancelled',
                 'network', 'export_unknown', 'success'):
        assert f'"{code}"' in host


def test_hll_workbench_navigation_ownership():
    """A superseded order page can finish with ConnectionAborted after login starts."""
    host = (WORKBENCH / 'HllSync.cs').read_text(encoding='utf-8')
    shell = (WORKBENCH / 'ShipmentBrowser.cs').read_text(encoding='utf-8')
    single = shell.split('private Dictionary<string, string> PickOrder', 1)[1]
    for code in (host, single):
        assert 'var navigation = new PortalNavigation();' in code
        start = code.split('core.NavigationStarting +=', 1)[1].split('};', 1)[0]
        assert start.index('!Portal(ev.Uri)') < start.index('navigation.Start(ev.NavigationId)')
        complete = code.split('core.NavigationCompleted +=', 1)[1].split('};', 1)[0]
        assert 'navigation.Complete(ev.NavigationId, ev.IsSuccess' in complete
        assert 'navigation.IsCurrent(' in code
    tracker = shell.split('private sealed class PortalNavigation', 1)[1].split('\n    }', 1)[0]
    assert tracker.index('if (id != Id) return false;') < tracker.index('Ready = success;')
    assert 'Failed = !success && !cancelled;' in tracker
    assert 'return Ready && id == Id;' in tracker
    assert 'CoreWebView2WebErrorStatus.OperationCanceled' in host
    assert 'ConnectionAborted' not in host
    assert host.index('if (navigation.Failed)') < host.index('if (!navigation.Ready) continue;') < host.index('var info =')
    assert 'if (!navigation.IsCurrent(pageId) || current != core.Source) continue;' in host
    assert 'if (core.Source != OrderPage)' in host and '!navigation.IsCurrent(pageId)' in host.split('while (!approved)', 1)[1]
    pick = single.split('pick.Click +=', 1)[1]
    assert pick.index('!navigation.IsCurrent(pageId)') < pick.index('dialog.Tag = order')
    assert 'pick.Enabled = true;' not in pick


def test_hll_workbench_lost_session_after_export():
    host = (WORKBENCH / 'HllSync.cs').read_text(encoding='utf-8')
    redirected = host.split('if (data == null)', 1)[1].split('resume.Enabled = true;', 1)[0]
    assert 'state = login ? "登录已失效" : "无法确认登录状态";' in redirected
    assert 'code = "export_unknown";' in redirected
    assert '勿重复提交' in redirected


def test_hll_workbench_cancelled_login_terminal_state():
    host = (WORKBENCH / 'HllSync.cs').read_text(encoding='utf-8')
    terminal = host.split('dialog.ShowDialog(this);', 1)[1].split('reply(json.Serialize', 1)[0]
    assert 'if (state == "正在检查登录") state = "无法确认登录状态";' in terminal


def test_hll_workbench_reply_check_bound_to_source():
    shell = (WORKBENCH / 'ShipmentBrowser.cs').read_text(encoding='utf-8')
    assert 'window.wmsHllCheck = true;' in shell
    assert 'Receive(core, msg,' in shell and 'Receive(frame, msg,' in shell
    assert 'hll-check:([a-f0-9]{32}):(0|1)' in shell
    assert 'ReferenceEquals(check.Sender, sender)' in shell
    assert 'check.Source == msg.Source' in shell and 'SameServer(msg.Source)' in shell
    assert 'check.Request == response.Groups[1].Value' in shell
    assert 'check.Clock.ElapsedMilliseconds < 15000' in shell
    assert 'check.Answer.TrySetResult(' in shell
    assert 'Task.Delay(15000)' in shell
    assert 'new {request, check=true, carrier="hll"}' in shell
    assert 'CancelHllCheck(core)' in shell and 'CancelHllCheck(frame)' in shell


def test_hll_workbench_single_and_batch_withhold_data():
    shell = (WORKBENCH / 'ShipmentBrowser.cs').read_text(encoding='utf-8')
    host = (WORKBENCH / 'HllSync.cs').read_text(encoding='utf-8')
    single = shell.split('var result = PickOrder', 1)[1].split('private Dictionary', 1)[0]
    assert '(0|1)(:check)?' in shell
    assert 'carrier == "hll" && request.Groups[5].Success' in single
    assert single.index('await CheckHllReply(') < single.index('order = result')
    assert 'order = (object)null' in single
    batch = host.split('dialog.ShowDialog(this);', 1)[1]
    assert 'if (file != null)' in batch
    assert batch.index('await CheckHllReply(') < batch.index('file = null; expected = null;')
    assert batch.index('file = null; expected = null;') < batch.index('file, expected, done=true')
    assert 'account_changed' in shell and 'network' in shell


def test_hll_workbench_installation():
    tools = ROOT / 'tools'
    build = (tools / 'build_portable_dist.ps1').read_text(encoding='utf-8')
    installer = (tools / 'wms_installer.iss').read_text(encoding='utf-8')
    smoke = (tools / 'build_windows_installer.ps1').read_text(encoding='utf-8')
    assert '[switch]$IncludeShipmentWorkbench' in build
    assert "if ($IncludeShipmentWorkbench) { $releaseArgs += @('--include', 'shipment') }" in build
    assert r'#if FileExists(SourceDir + "\shipment\WmsShipment.exe")' in installer
    assert r"Join-Path $dist 'tools\shipment_browser\build.ps1'" in build
    assert build.index('shipment_browser\\build.ps1') < build.index('manage_release_manifest.py')
    assert "'shipment'" in build[build.index('foreach ($entry in'):]
    assert r'Filename: "{app}\shipment\WmsShipment.exe"' in installer
    for required in (r'shipment\WmsShipment.exe', r'shipment\driver\node.exe',
                     r'shipment\WebView2Loader.dll', r'shipment\kye-edge.cjs'):
        assert required in smoke


def test_hll_workbench_manifest(tmp_path):
    """Verify the existing release seal covers the workbench and nested driver."""
    from services.release_manifest import build_release_manifest, verify_release_manifest

    files = {'app/app.py', 'shipment/WmsShipment.exe', 'shipment/Microsoft.Web.WebView2.Core.dll',
             'shipment/driver/package/index.js', 'shipment/driver/node.exe', 'shipment/kye-edge.cjs'}
    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'synthetic file')
    manifest = build_release_manifest(
        tmp_path, source_sha='a'*40, ui_sha='a'*40, application_root='app',
        includes=['app', 'shipment'], overlay_roots=[], external_operations_paused=True,
        runtime_report={'success': True, 'python_version': '3.11.9', 'packages': []})
    assert {r['path'] for r in verify_release_manifest(tmp_path, manifest)['files']} == files
    (tmp_path / 'shipment/driver/node.exe').write_bytes(b'synthetic replacement')
    with pytest.raises(ValueError, match='发布制品完整性不一致'):
        verify_release_manifest(tmp_path, manifest)
