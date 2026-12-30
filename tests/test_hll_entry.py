"""销售菜单的网页登录、受控浏览和本地查询不能相互替代。"""
from pathlib import Path
import subprocess

import pytest
from tests.test_hll_enterprise import VIEW, hll, menu_documents, shipped, soup, w  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def test_hll_entry_page(hll):
    for role in ('sales', 'warehouse', 'admin'):
        page = soup(hll[0](role).get(VIEW))
        assert page.select_one('#hllPanel #hllPortal')
        assert '查询已保存运单' in page.text and 'WMS 已保存运单' in page.text
    assert not soup(hll[0]('finance').get(VIEW)).select_one('#hllPortal')


def test_hll_browser_profile_by_user_and_company(hll, monkeypatch):
    def session(role):
        return hll[0](role).get(VIEW + '/session').json['data']

    sales = session('sales')
    key = sales['browserProfile']
    assert len(key) == 64 and key != sales['profile']
    assert session('sales')['browserProfile'] == key
    assert session('warehouse')['browserProfile'] != key
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', '1234999')
    switched = session('sales')
    assert switched['profile'] == sales['profile']
    assert switched['browserProfile'] != key


@pytest.mark.parametrize('mode', ['browser', 'changed', 'paused', 'integrated', 'expired'])
def test_hll_entry_commands(mode):
    subprocess.run(['node', '-e', r"""
const assert=require('node:assert/strict'), mode=process.argv[1];
const nodes={}, el=id=>nodes[id]??={}, panel=el('hllPanel');
const [login,logout,sync]=['login','logout','sync'].map(hll=>({dataset:{hll},disabled:true}));
panel.dataset={profile:'abc',scope:'123',price:'1',paused:mode==='paused'?'1':'0',session:'/check'};
panel.querySelectorAll=()=>[login,logout,sync];
const portal=el('hllPortal'), sent=[], opened=[];
let listener,changed=mode==='changed';
const host={postMessage:m=>sent.push(m),addEventListener:(n,f)=>{listener=f;}};
const window={open:(url,target,flags)=>{
    assert.equal(target,'_blank');assert.match(flags,/noopener/);assert.match(flags,/noreferrer/);
    opened.push(url);
}};
const integrated=['integrated','expired'].includes(mode);
if(integrated)Object.assign(window,{chrome:{webview:host},wmsHllSync:true,wmsHllSyncVersion:2,
    wmsHllCheck:true,wmsHllBrowse:true,wmsHllConfirmExport:true});
const ctx={window,document:{getElementById:el},WMS:{api:{get:async path=>{
    assert.equal(path,'/check');return {profile:changed?'other':'abc',browserProfile:'corp',scope:'123',price:true,paused:false};
}}},sessionStorage:{getItem(){},removeItem(){}},crypto:require('node:crypto'),setTimeout(){},clearTimeout(){}};
require('node:vm').runInNewContext(require('node:fs').readFileSync('app/static/js/pages/hll-enterprise.js','utf8'),ctx);
(async()=>{
    if(mode==='paused'){assert.ok(portal.hidden||portal.disabled);assert.ok(login.disabled);return;}
    assert.equal(typeof portal.onclick,'function');
    const action=integrated?login:portal;
    await Promise.all([action.onclick(),action.onclick()]);
    if(!integrated){
        assert.deepEqual(opened,changed?[]:['https://bfe-epc-web-v.huolala.cn/#/order-center/order-list']);
        assert.equal(sent.length,0);assert.ok(sync.disabled);
        assert.doesNotMatch(el('loginState').textContent,/已登录/);
        return;
    }
    assert.equal(opened.length,0);assert.equal(sent.length,1);
    const id=sent[0].split(':')[3];
    assert.equal(sent[0],'hll:browse:corp:'+id+':123::');
    changed=mode==='expired';
    const challenge='b'.repeat(32);
    await listener({data:{request:id,check:true,carrier:'hll',challenge}});
    assert.equal(sent[1],'hll-check:'+challenge+':'+Number(!changed));
    await listener({data:{request:id,state:'已登录',code:'success',done:true}});
    assert.equal(el('loginState').textContent==='已登录，企业已核对',!changed);
    assert.equal(sent.length,2);
})().catch(e=>{console.error(e);process.exitCode=1;});
""", mode], cwd=ROOT, check=True, timeout=15)


def test_hll_entry_host():
    shell = (ROOT / 'tools/shipment_browser/ShipmentBrowser.cs').read_text(encoding='utf-8')
    host = (ROOT / 'tools/shipment_browser/HllSync.cs').read_text(encoding='utf-8')
    launcher = (ROOT / 'tools/wms_launcher.cs').read_text(encoding='utf-8')
    assert 'window.wmsHllBrowse = true;' in shell
    assert '--wms-port' in shell and '--wms-port' in launcher
    assert '127.0.0.1' in shell and 'WmsShipment.exe' in launcher
    assert 'mode == "browse"' in host
    assert '查看官网订单' in host and '返回制造业务' in host
    branch = host.split('state = companyVerified ?', 1)[1].split('if (mode == "login")', 1)[0]
    assert 'if (browse)' in branch and 'continue;' in branch and 'dialog.Close()' not in branch
    assert host.index('if (mode == "login")') < host.index('taskPage = pageId;')


def test_hll_entry_installed_by_windows_release():
    workflow = (ROOT / '.github/workflows/windows-release.yml').read_text(encoding='utf-8')
    assert './tools/build_portable_dist.ps1 -DistDir $package -IncludeShipmentWorkbench' in workflow


def test_hll_query_reports_failure_before_waiting_for_operator():
    host = (ROOT / 'tools/shipment_browser/HllSync.cs').read_text(encoding='utf-8')
    before = host.split('!PresentHllFailure(dialog,', 1)[0]
    assert 'query && code != "success" && !owner.Cancelled' in before
    assert 'new {request, code, queryFailure=message, done=false}' in before
    assert 'data["error"]' not in before
