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
])
def test_hll_workbench_export(scenario):
    # The page clock and all DOM elements are local fixtures. Simulating timers
    # lets us check the retry bound without sleeping or sending an HTTP request.
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const code = require('node:fs').readFileSync('tools/shipment_browser/hll-export.js','utf8');
const scenario = process.argv[1], day = '2026-12-14', company = '321';
const ids = ['1234567890000000001','1234567890000000002'];
const counters = {exports:0, downloads:0};
let page=1, open=false, now=Date.parse(day+'T08:00:00+08:00'), fresh=[];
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
    const result=row(time,status);
    result.querySelectorAll = sel => sel==='button' ?
        [button('下载',()=>counters.downloads++)] : [];
    return result;
}
const old = record(day+' 07:00:00');
const modal = element('导出记录 导出时间 状态', {querySelectorAll(sel) {
    if(sel==='tbody tr.ant-table-row') return [...fresh,old];
    if(sel==='button[aria-label="Close"]') return [button('',()=>{open=false;})];
    return [];
}});
const table=element('企业ID 订单号 用车时间',{querySelectorAll(sel) {
    if(sel==='th') return ['企业ID','订单号','用车时间'].map(s=>element(s));
    if(sel==='tbody tr.ant-table-row') {
        const wrong=scenario==='wrong_company' && page===2;
        const id=scenario==='duplicate_id'?ids[0]:ids[page-1];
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
            button('重置',()=>{}),button('查询',()=>{page=1;}),
            button('导出记录',()=>{open=true;inspected=true;}),
            button('导出',()=>{
                counters.exports++;
                if(scenario==='unexpected_error') throw Error('private-platform-address');
                const date=new Date(now+8*3600000).toISOString().slice(0,19).replace('T',' ');
                fresh=[record(date,scenario==='failed'?'导出失败':'已完成')];
                if(scenario==='ambiguous') fresh.push(record(date));
            }),
            ...(scenario==='timeout'?[]:[button('查看导出记录',()=>{open=true;})])
        ];
        if(sel==='[role=dialog]') return open?[modal]:[];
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
    Date:class extends Date {static now(){return now;}}, MouseEvent:class {},
    setTimeout:(fn,ms)=>{now+=ms;queueMicrotask(fn);}
};
const run=vm.runInNewContext(code,context);
assert.equal(run(company,day,day),true);
assert.equal(run(company,day,day),false);
setImmediate(async()=>{
    const task=window.wmsHllTask;
    assert.equal(counters.exports,0,'query must not create an export');
    assert.equal(counters.downloads,0);
    if (task.readyCount) {
        assert.equal(task.readyCount,'2');
        assert.equal(task.historyCount,'1');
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
    assert.equal(counters.exports,1);
    if(['ambiguous','timeout','failed','unexpected_error'].includes(scenario)) {
        assert.ok(task.error);
        assert.ok(!task.error.includes('private-platform-address'));
        assert.equal(task.code,scenario==='ambiguous'?'owner_unknown':
                     scenario==='failed'?'export_failed':'export_unknown');
        assert.equal(typeof task.download,'undefined');
        return;
    }
    assert.equal(task.expected,ids.join(','));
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
    assert.equal(task.download(),false);
    assert.equal(counters.downloads,1);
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
