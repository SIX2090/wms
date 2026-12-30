"""货拉拉官方导出格式，合成订单，不向平台发请求。"""
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile
from decimal import Decimal

import pytest
from openpyxl import Workbook
from tests.test_sales_shipments import URL, menu_documents, shipped, soup, w  # noqa: F401

VIEW = URL + '/hll'
IMPORT = VIEW + '/import'
COMPANY = '001234567'
HEAD = ['订单状态', '企业ID', '企业名称', '订单号', '用车时间', '完成时间', '车型', '起始路线',
        '点位数', '里程（公里)', '收货人信息', '车牌号', '订单金额(元)', '实付金额(元)',
        '优惠金额', '支付方式', '可开票金额(元)）', '下单人(员工)', '订单类型', '订单服务类型']


def _row(i=0, **kw):
    data = dict(zip(HEAD, ['已完成', COMPANY, '合成企业', str(3000000000000000001+i), '2026-12-14 10:00:00',
                           '2026-12-14 11:00:00', '中货', '起点 至 测试客户', 1, 12.345,
                           '终点路8号\\张工\\13900001234', '粤A00000', 205, 199.22, -5.78,
                           '企业钱包', 199.22, '测试员工', '预付单', '承运']))
    data.update(kw)
    return data


def _file(rows, headers=HEAD):
    book = Workbook()
    sheet = book.active
    sheet.title = '订单导出'
    sheet.append(['  '+v+'  ' for v in headers])
    sheet.append(['说明：1、订单金额：订单实际支付的金额'] * len(headers))
    for d in rows:
        sheet.append([d.get(key) for key in headers])
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


@pytest.fixture
def hll(shipped, monkeypatch):
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', COMPANY)
    return shipped


def _post(client, content, **fields):
    return client.post(IMPORT, headers={'X-Requested-With': 'XMLHttpRequest'}, data={'file': (BytesIO(content), 'orders.xlsx'), **fields})


def _commit(client, content, **fields):
    preview = _post(client, content)
    assert preview.status_code == 200, preview.get_data(as_text=True)
    resp = _post(client, content, token=preview.json['data']['token'], **fields)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.json['data']


def test_parse_hll_export():
    from services.hll_import import parse_hll_export
    raw = _file([_row(), _row(1, 订单状态='已取消', 完成时间=None, **{'实付金额(元)': 0}),
                 _row(2, **{'实付金额(元)': None})], HEAD[::-1])
    import re
    fixed = BytesIO()
    with ZipFile(BytesIO(raw)) as src, ZipFile(fixed, 'w') as dst:
        for name in src.namelist():
            body = src.read(name)
            if name.endswith('sheet1.xml'):
                body = re.sub(rb'<dimension ref="[^"]+"', b'<dimension ref="A1"', body)
            dst.writestr(name, body)
    rows = parse_hll_export(fixed.getvalue(), COMPANY)
    assert len(rows) == 3 and rows[0]['waybill'] == '3000000000000000001'
    assert rows[0]['distance'] == Decimal('12.345')
    assert rows[0]['destination'] == '终点路8号' and rows[0]['phone'] == '13900001234'
    assert rows[1]['paid'] == 0 and rows[2]['paid'] is None


@pytest.mark.parametrize('bad', [dict(企业ID='888'), dict(订单号=3000000000000000001),
                                 dict(订单号='3.0E+18'), dict(订单号='=123'),
                                 {'实付金额(元)': 12.345}, dict(订单状态=None)])
def test_reject_bad_hll_data(hll, bad):
    c = hll[0]('sales')
    assert _post(c, _file([_row(2), _row(**bad)])).status_code == 400
    assert _post(c, _file([_row()], HEAD[1:])).status_code == 400
    assert _post(c, b'invalid').status_code == 400
    assert '3000000000000000003' not in soup(c.get(VIEW)).text


def test_hll_import(hll):
    from models.hll_waybill import HllWaybill
    clients, _, _ = hll
    c = clients('warehouse')
    original = [_row(i) for i in range(100)]
    f = _file(original)
    preview = _post(c, f).json['data']
    with w.app.app_context():
        assert HllWaybill.query.count() == 0
    assert _commit(c, f)['added'] == 100
    assert _post(c, f, token=preview['token']).status_code == 409
    for _ in range(3):
        assert _commit(c, f)['skipped'] == 100
    changed = _file(original[:95]+[_row(i, **{'实付金额(元)': 11}) for i in range(95, 105)])
    check = _post(c, changed).json['data']
    assert check['review'] == 5 and check['added'] == 5
    stats = _commit(c, changed, confirm_changes='1')
    assert (stats['updated'], stats['added'], stats['skipped']) == (5, 5, 95)
    assert _commit(c, f)['review'] == 5
    assert _commit(c, _file([_row(), _row()]))['skipped'] == 2
    assert _commit(c, _file([_row(), _row(订单状态='已取消')]))['review'] == 2
    with w.app.app_context():
        assert HllWaybill.query.count() == 105
        assert HllWaybill.query.filter_by(waybill=_row(99)['订单号']).one().paid == 11
        assert not w.SalesShipment.query.count()
    page = soup(c.get(VIEW))
    assert '1296.225' in page.text and '19035.90' in page.text
    assert len(page.select('#hllTable tbody tr')) == 30
    from urllib.parse import parse_qsl, urlsplit
    filters = dict(q='测试客户', status='已完成', linked='no', sort='old', embedded='1',
                   start='2026-12-14', end='2026-12-14', done_start='2026-12-14', done_end='2026-12-14')
    first = soup(c.get(VIEW, query_string=filters))
    link = first.find('a', string='下一页')['href']
    assert dict(parse_qsl(urlsplit(link).query)) == dict(filters, page='2')
    second = soup(c.get(link))
    assert len(second.select('#hllTable tbody tr')) == 30
    back = second.find('a', string='上一页')['href']
    assert dict(parse_qsl(urlsplit(back).query)) == dict(filters, page='1')


def test_register_hll_routes(hll):
    clients, _, data = hll
    c = clients('sales')
    assert soup(c.get(URL)).find('a', href=VIEW)
    f = _file([_row(), _row(1, 订单状态='已取消', **{'实付金额(元)': 0})])
    _commit(c, f)
    page = soup(c.get(VIEW))
    links = page.select('a[href*="hll_id="]')
    assert len(links) == 1
    form = soup(c.get(links[0]['href']))
    assert form.select_one('[name=carrier]')['value'] == '货拉拉'
    assert form.select_one('[name=freight]')['value'] == '199.22'
    data.update(carrier='货拉拉', waybill=_row()['订单号'], hll_id=int(form.select_one('#shipmentForm')['data-hll-id']),
                hll_version=form.select_one('#shipmentForm')['data-hll-version'])
    assert c.post(URL+'/save', json=dict(data, waybill=_row(1)['订单号'])).status_code == 409
    assert c.post(URL+'/save', json=data).status_code == 200
    assert c.post(URL+'/save', json=dict(data, key=uuid4().hex)).status_code == 409
    _commit(c, _file([_row(**{'实付金额(元)': 18})]), confirm_changes='1')
    assert '运费差异' in soup(c.get(VIEW)).text
    with w.app.app_context():
        row = w.SalesShipment.query.one()
        assert row.freight == Decimal('913.47') and len(row.notes) == 2
        assert not row.signed and not any(n.returned_on for n in row.notes)
    finance = clients('finance')
    assert finance.get(VIEW).status_code == 200
    assert finance.post(IMPORT, data={'file': (BytesIO(f), 'orders.xlsx')}).status_code == 302
    assert _post(finance, f).status_code == 403
    assert finance.get(VIEW+'/history').status_code == 403
    assert '导入文件' not in soup(finance.get(VIEW)).text
    with w.app.app_context():
        w.set_system_setting('shipment_freight_enabled', '0')
        w.db.session.commit()
    assert '913.47' not in finance.get(VIEW).get_data(as_text=True)


def test_hll_access_scope_and_preview(hll, monkeypatch):
    clients, _, data = hll
    owner, other = clients('sales'), clients('warehouse')
    f = _file([_row()])
    token = _post(owner, f).json['data']['token']
    assert _post(other, f, token=token).status_code == 409
    assert _post(owner, _file([_row(4)]), token=token).status_code == 409
    assert _post(owner, f, profile='invalid').status_code == 403
    assert clients('purchase').get(VIEW, headers={'X-Requested-With':'XMLHttpRequest'}).status_code == 403
    assert _post(clients('purchase'), f).status_code == 403
    _commit(owner, f)
    assert '文件导入' in soup(owner.get(VIEW+'/history')).text
    assert '测试客户' in soup(other.get(VIEW+'?q=1234&start=2026-12-14&end=2026-12-14')).text
    assert '测试客户' not in soup(other.get(VIEW+'?q=未匹配')).text
    monkeypatch.setenv('WMS_HLL_ENTERPRISE_ID', '999')
    assert '测试客户' not in soup(owner.get(VIEW)).text
    assert _post(owner, f).status_code == 400
    monkeypatch.delenv('WMS_HLL_ENTERPRISE_ID')
    assert _post(owner, f).status_code == 400


def test_hll_conflict_rollback_and_existing_shipment(hll, monkeypatch):
    from models import HllWaybill
    from sqlalchemy.exc import OperationalError
    clients, ids, data = hll
    c = clients('admin')
    data.update(carrier='货拉拉', waybill=_row()['订单号'])
    assert c.post(URL+'/save', json=data).status_code == 200
    f = _file([_row(), _row(1, 订单状态='待确认回单')])
    token = _post(c, f).json['data']['token']
    def fail():
        raise OperationalError('busy', (), RuntimeError('locked'))
    with monkeypatch.context() as patch:
        patch.setattr(w.db.session, 'commit', fail)
        assert _post(c, f, token=token).status_code == 503
    with w.app.app_context():
        assert HllWaybill.query.count() == 0
    _commit(c, f)
    assert '核对发货' in soup(c.get(VIEW+'?linked=yes')).text
    assert '待确认回单' in soup(c.get(VIEW+'?linked=no')).text
    with w.app.app_context():
        assert not w.SalesShipment.query.one().signed
        assert w.db.session.get(w.Material, ids['material']).stock == 0


def test_hll_desktop_must_match_all_orders(hll, monkeypatch):
    from routes import hll_enterprise
    monkeypatch.setattr(hll_enterprise, 'external_operations_paused', lambda: False)
    c = hll[0]('sales')
    profile = soup(c.get(VIEW)).select_one('#hllPanel')['data-profile']
    fields = dict(start='2026-12-14', end='2026-12-14', expected=_row()['订单号'], profile=profile)
    assert _post(c, _file([_row(1)]), **fields).status_code == 400
    assert _post(c, _file([_row(), _row(1)]), **fields).status_code == 400
    f = _file([_row()])
    preview = _post(c, f, **fields)
    assert preview.status_code == 200
    assert _post(c, f, token=preview.json['data']['token'], **fields).json['data']['added'] == 1
    assert '工作台同步' in soup(c.get(VIEW+'/history')).text


def test_hll_two_operators(hll, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import create_engine
    from models import HllWaybill
    # Two actual SQLite connections to a disposable copy of this test's synthetic fixture.
    engine = create_engine('sqlite:///' + (tmp_path / 'synthetic.db').as_posix())
    try:
        with w.app.app_context(), monkeypatch.context() as patch:
            assert str(w.db.engine.url) == 'sqlite:///:memory:'
            with w.db.engine.connect() as source, engine.connect() as target:
                source.connection.driver_connection.backup(target.connection.driver_connection)
            patch.setitem(w.db.engines, None, engine)
            clients = [hll[0](role) for role in ('sales', 'warehouse')]
            f = _file([_row(i) for i in range(100)])
            ready = Barrier(2, timeout=20)

            def import_all(client):
                token = _post(client, f).json['data']['token']
                ready.wait()
                return _post(client, f, token=token).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                assert sorted(pool.map(import_all, clients)) == [200, 409]
            assert HllWaybill.query.count() == 100
            assert len({b.waybill for b in HllWaybill.query.all()}) == 100
    finally:
        engine.dispose()


def test_hll_updates_review_and_session(hll, monkeypatch):
    from routes import hll_enterprise
    from models import HllWaybill
    monkeypatch.setattr(hll_enterprise, 'external_operations_paused', lambda: False)
    c = hll[0]('sales')
    assert c.get(VIEW+'/session').json['data']['profile'] == soup(c.get(VIEW)).select_one('#hllPanel')['data-profile']
    assert hll[0]('finance').get(VIEW+'/session').status_code == 403
    assert _post(c, b'broken').status_code == 400
    assert '无法读取 Excel' in soup(c.get(VIEW+'/history')).text
    assert _commit(c, _file([_row(订单状态='运输中', 完成时间='-')]))['added'] == 1
    assert _commit(c, _file([_row()]))['review'] == 1
    assert _commit(c, _file([_row()]), confirm_changes='1')['updated'] == 1
    assert _commit(c, _file([_row(1, 订单状态='未识别状态')]))['review'] == 1
    page = soup(c.get(VIEW))
    assert '未识别状态' in page.text and len(page.select('a[href*="hll_id="]')) == 1
    with w.app.app_context():
        bill = HllWaybill.query.filter_by(waybill=_row()['订单号']).one()
        assert bill.status == '已完成' and str(bill.finished) == _row()['完成时间']
        assert not w.SalesShipment.query.count()


def test_hll_controls():
    """Exercise our page controller offline. This does not emulate carrier responses."""
    from pathlib import Path
    import subprocess
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const code = require('node:fs').readFileSync('app/static/js/pages/hll-enterprise.js','utf8');
const byId = {}, el = id => byId[id] ??= {};
const sync = {dataset:{hll:'sync'}};
const session = {profile:'a',scope:'123',paused:false,price:true};
const panel = el('hllPanel');
panel.querySelectorAll = () => [sync];
panel.dataset = {profile:'a',scope:'123',paused:'0',price:'1'};
el('syncStart').value = el('syncEnd').value = el('syncEnd').max = '2026-12-14';
let sent=[], listener;
const webview={postMessage:v=>sent.push(v), addEventListener:(k,f)=>{listener=f;}};
const ctx = {
    document:{getElementById:el},window:{chrome:{webview},wmsHllSync:true,wmsHllSyncVersion:2,wmsHllCheck:true,
        wmsHllConfirmExport:true},
    WMS:{api:{get:async()=>session}}, crypto:require('node:crypto'),
    sessionStorage:{getItem(){},removeItem(){}},setTimeout:()=>1,clearTimeout(){}
};
require('node:vm').runInNewContext(code,ctx);
(async()=>{
    await Promise.all([sync.onclick(),sync.onclick()]);
    assert.equal(sent.length,1);
    const id = sent[0].split(':')[3];
    listener({data:{request:'another',done:true}});
    assert.equal(sync.disabled,true);
    listener({data:{request:id,done:true,message:'failed'}});
    assert.equal(sync.disabled,false);
    assert.equal(el('hllFile').disabled,false);
    session.profile='b';
    await sync.onclick();
    assert.equal(sent.length,1);
    assert.equal(el('hllFile').disabled,false);
})().catch(e=>{console.error(e); process.exitCode=1;});
"""], cwd=Path(__file__).resolve().parents[1], check=True)


def test_hll_sync_instructions(hll):
    clients, _, _ = hll
    panel = soup(clients('sales').get(VIEW)).select_one('#hllPanel')
    text = panel.get_text(' ', strip=True)
    for hint in (COMPANY, '自动返回', '导出记录', '确认新建一次导出', '归属', '自动保存', '不自动登记发货或签收'):
        assert hint in text
    assert not soup(clients('finance').get(VIEW)).select_one('#hllPanel')


@pytest.mark.parametrize('case', [
    'login', 'timeout', 'old', 'hidden', 'cancel', 'date', 'precheck', 'no_precheck',
    'replay', 'no_download_check', 'download_denied', 'no_transfer', 'transfer', 'save_error',
])
def test_hll_login_and_export_controls(case):
    """以本机消息和合成响应验证登录、导出前复查、文件回传与失败提示。"""
    from pathlib import Path
    import subprocess
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const mode=process.argv[1], nodes={}, el=id=>nodes[id]??={};
const [login,logout,sync]=['login','logout','sync'].map(hll=>({dataset:{hll}}));
const panel=el('hllPanel'), status=el('syncStatus'), state=el('loginState');
const session={profile:'sales',scope:'123',paused:false,price:mode!=='hidden'};
panel.dataset={profile:'sales',scope:'123',paused:'0',price:String(Number(session.price)),event:'/event',url:'/import'};
panel.querySelectorAll=()=>[login,logout,sync];
el('syncStart').value=el('syncEnd').value=el('syncEnd').max='2026-12-14';
el('syncStart')._flatpickr={altInput:{}};
el('syncEnd')._flatpickr={mobileInput:{}};
const sent=[], events=[], files=[];
let listen, expire, checks=0;
const webview={postMessage:m=>sent.push(m),addEventListener:(name,fn)=>{listen=fn;}};
const api={get:async()=>{checks++;return session;},post:async(path,data)=>{
    if(path==='/event'){events.push(data);return;}
    assert.equal(path,'/import');
    files.push(data);
    if(files.length===1) return {token:'preview',review:0,differences:[]};
    throw {status:503,message:'保存失败'};
}};
el('hllPreview').close=()=>{};
const ctx={window:{chrome:{webview},wmsHllSync:true,wmsHllSyncVersion:2,wmsHllCheck:true,
    wmsHllConfirmExport:mode!=='old'},document:{getElementById:el},WMS:{api},crypto:require('node:crypto'),
    sessionStorage:{getItem(){},removeItem(){}},setTimeout:fn=>{expire=fn;return 1;},clearTimeout(){},
    File:class {constructor(parts,name){this.name=name;this.size=parts[0].length;}},FormData:Map,atob};
require('node:vm').runInNewContext(require('node:fs').readFileSync('app/static/js/pages/hll-enterprise.js','utf8'),ctx);
(async()=>{
    if(['login','timeout','hidden','old'].includes(mode)){
        el('syncStart').value='2026-12-15';
        assert.equal(login.disabled,false);
        await login.onclick();
        const id=sent[0].split(':')[3];
        assert.equal(sent[0],'hll:login:sales:'+id+':123::');
        assert.match(status.textContent,/自动返回/);
        if(mode==='timeout'){
            expire();
            assert.doesNotMatch(status.textContent,/导出/);
            assert.equal(events[0].code,'login_network');
            assert.equal(events[0].start,null);
            await listen({data:{request:id,state:'已登录',done:true,code:'success'}});
            assert.doesNotMatch(state.textContent,/已登录/);
            return;
        }
        await listen({data:{request:id,state:'已登录',message:'已核对企业身份。',done:true,code:'success'}});
        assert.equal(state.textContent,'已登录，企业已核对');
        assert.equal(login.textContent,'重新核验');
        assert.match(status.textContent,/未同步/);
        assert.match(status.textContent,mode==='login'?/同步订单/:/导入文件/);
        assert.equal(sync.disabled,mode!=='login');
        assert.equal(el('hllFile').disabled,false);
        assert.equal(sent.length,1);
        await logout.onclick();
        const out=sent[1].split(':')[3];
        assert.equal(sent[1],'hll:logout:sales:'+out+':123::');
        await listen({data:{request:out,state:'未登录',done:true,code:'success'}});
        assert.equal(state.textContent,'未登录');
        assert.equal(login.textContent,'登录货拉拉');
        assert.equal(files.length,0);
        return;
    }
    await sync.onclick();
    const request=sent[0].split(':')[3], challenge='a'.repeat(32);
    const emit=data=>listen({data:{request,...data}});
    const check={check:true,carrier:'hll'};
    if(mode==='cancel'){
        assert.equal(el('syncStart').disabled,true);
        assert.equal(el('syncEnd').disabled,true);
        assert.equal(el('syncStart')._flatpickr.altInput.disabled,true);
        assert.equal(el('syncEnd')._flatpickr.mobileInput.disabled,true);
        assert.match(status.textContent,/确认新建一次导出/);
        await emit({done:true,code:'query_cancelled',message:'已取消查询'});
        assert.equal(events[0].code,'query_cancelled');
        assert.equal(el('syncStart').disabled,false);
        assert.equal(el('syncEnd')._flatpickr.mobileInput.disabled,false);
        assert.equal(sent.length,1);
        return;
    }
    if(mode==='no_precheck'){
        await emit(check);
        assert.equal(sent.at(-1),'hll-check:'+request+':0');
        return;
    }
    if(mode==='date') el('syncStart').value='2026-12-13';
    if(mode==='precheck') session.paused=true;
    await emit({...check,challenge});
    const denied=['date','precheck'].includes(mode);
    assert.equal(sent.at(-1),'hll-check:'+challenge+':'+Number(!denied));
    if(denied) return;
    if(mode!=='no_download_check'){
        const second=mode==='replay'?challenge:'b'.repeat(32);
        if(mode==='download_denied') session.scope='999';
        await emit({...check,challenge:second});
        assert.equal(sent.at(-1),'hll-check:'+second+':'+Number(!['replay','download_denied'].includes(mode)));
        session.scope='123';
    }
    if(mode!=='no_transfer'){
        if(mode==='transfer') session.price=false;
        await emit(check);
        assert.equal(sent.at(-1),'hll-check:'+request+':'+Number(mode==='save_error'));
        if(['transfer','save_error'].includes(mode)) assert.equal(checks,4);
    }
    await emit({done:true,code:'success',expected:'123',file:'UEsDBA=='});
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(files.length,mode==='save_error'?2:0);
    assert.match(status.textContent,/记录/);
    assert.match(status.textContent,/勿重复|不要重复/);
    assert.equal(sent.filter(m=>m.startsWith('hll:sync:')).length,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""", case], cwd=Path(__file__).resolve().parents[1], check=True, timeout=20)


def test_hll_two_trips_and_receipts(hll):
    clients, ids, data = hll
    c = clients('warehouse')
    _commit(c, _file([_row(), _row(1, 订单状态='待确认回单')]))
    page = soup(c.get(VIEW))
    for n, link in enumerate(page.select('a[href*="hll_id="]')):
        form = soup(c.get(link['href']))
        payload = dict(data, carrier='货拉拉', hll_id=int(form.select_one('#shipmentForm')['data-hll-id']),
                       hll_version=form.select_one('#shipmentForm')['data-hll-version'],
                       waybill=form.select_one('#shipmentWaybill')['value'], key=uuid4().hex,
                       freight='11.52' if n else '55.23', notes=data['notes'][:1] if n else data['notes'])
        assert c.post(URL+'/save', json=payload).status_code == 200
    history = soup(c.get(URL+'?source_id='+str(data['notes'][0]['source_id'])))
    assert history.text.count('55.23') == 1 and history.text.count('11.52') == 1
    with w.app.app_context():
        assert w.SalesShipment.query.count() == 2
        for trip in w.SalesShipment.query.all():
            assert not trip.signed and all(not note.returned_on for note in trip.notes)
        assert w.db.session.get(w.Material, ids['material']).stock == 0


def test_hll_schema_upgrade(tmp_path):
    import sqlite3
    from contextlib import closing
    from sqlalchemy import create_engine
    from schema_upgrade import plan_schema_upgrade, apply_schema_upgrade, load_schema_models
    path = tmp_path/'synthetic.db'
    metadata = load_schema_models()
    engine = create_engine('sqlite:///' + path.as_posix())
    metadata.create_all(engine, tables=[t for t in metadata.sorted_tables if not t.name.startswith('hll_')])
    engine.dispose()
    with closing(sqlite3.connect(path)) as conn:
        plan = plan_schema_upgrade(conn, metadata)
        assert not plan['blocked']
        sql = plan['statements']
        assert sum('CREATE TABLE' in statement for statement in sql) == 2
        assert all('hll_' in statement for statement in sql)
        apply_schema_upgrade(conn, metadata)
        assert plan_schema_upgrade(conn, metadata) == dict(statements=[], blocked=[])
        assert any(r[2] for r in conn.execute('PRAGMA index_list(hll_waybill)'))
