"""跨越企业运单只保存平台快照，实际发货仍由经办人核对。"""
from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from tests.test_sales_shipments import URL, shipped, menu_documents, w, soup  # noqa: F401

VIEW = URL + '/kye/enterprise'
SYNC = VIEW + '/sync'
DAY = date.today()
RANGE = dict(start=str(DAY), end=str(DAY))


@pytest.fixture
def enterprise(shipped, monkeypatch):
    from services import kye_api, runtime_status
    clients, _, data = shipped
    for k in ('APP_KEY', 'APP_SECRET', 'CUSTOMER_CODE', 'PLATFORM_FLAG'):
        monkeypatch.setenv('WMS_KYE_' + k, 'fixture')
    monkeypatch.setenv('WMS_KYE_ENV', 'sandbox')
    monkeypatch.setenv('WMS_KYE_SYNC_ENV', 'sandbox')
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: False)
    rows = [dict(waybillNumber=f'KY1100000{i:03}', pickupTime=f'{DAY} 11:20:00',
                 sendPerson=f'寄件员{i}', sendMobile='13800000001', collectMobile='13900000002',
                 address='合成起点', collectAddress='合成终点', totalAmount='876.54',
                 waybillSource='20' if i else '10', receiptFlag='10') for i in range(21)]
    calls = []

    def query(self, method, payload):
        if method == 'open.api.standard.reconciliation':
            assert self.key == 'fixture' and payload['pageSize'] == 100
            return dict(rowTotal=0, esWaybills=[])
        assert method == 'open.api.openCommon.queryWaybillInfo' and self.key == 'fixture'
        calls.append(payload)
        size, page = payload['pageSize'], payload['page']
        return dict(rowTotal=len(rows), pageTotal=(len(rows)+size-1)//size, page=page, pageSize=size,
                    esWaybills=rows[(page-1)*size:page*size])

    monkeypatch.setattr(kye_api._Client, '_call', query)
    return clients, data, rows, calls


def test_sales_shipment_enterprise_sync(enterprise):
    clients, data, rows, calls = enterprise
    c = clients('sales')
    assert soup(c.get(URL)).find('a', href=VIEW)
    r = c.post(SYNC, json=RANGE)
    assert r.status_code == 200 and r.json['data']['added'] == 21
    assert [x['page'] for x in calls] == [1, 2]
    assert c.post(SYNC, json=RANGE).json['data']['added'] == 0
    assert c.post(SYNC, json={**RANGE, 'start': str(DAY-timedelta(days=7))}).status_code == 400
    assert c.post(SYNC, json={**RANGE, 'customerCode':'other'}).status_code == 400
    assert c.post(SYNC, json={**RANGE, 'end': str(DAY+timedelta(days=1))}).status_code == 400
    page = c.get(VIEW).get_data(as_text=True)
    for text in ('寄件员20', '寄件员0', '系统对接', '非系统对接', '合成终点', '13900000002'):
        assert text in page
    assert '876.54' not in page and 'fixture' not in page
    assert len(calls) == 4
    with w.app.app_context():
        assert w.SalesShipment.query.count() == 0
    assert clients('finance').post(SYNC, json=RANGE).status_code == 403
    read = clients('finance').get(VIEW).get_data(as_text=True)
    assert '合成终点' in read and '立即同步' not in read and '关联送货单' not in read


def test_sales_shipment_enterprise(enterprise, monkeypatch):
    clients, data, rows, calls = enterprise
    c = clients('warehouse')
    # 只模拟正式环境的登记权限，_call 已由本地合成数据替换。
    monkeypatch.setenv('WMS_KYE_ENV', 'production')
    rows[:] = rows[:2]
    bill = rows[1]['waybillNumber']
    assert c.post(SYNC, json=RANGE).status_code == 200
    path = soup(c.get(VIEW + '?q=' + bill)).find('a', string='关联送货单')['href']
    page = soup(c.get(path))
    for name, value in [('waybill', bill), ('origin', '合成起点'), ('carrier', '跨越速运')]:
        assert page.select_one(f'[name={name}]')['value'] == value
    assert '合成终点' in str(page)
    data.update(waybill=bill.lower(), carrier='跨越', kye_id=int(page.select_one('#shipmentForm')['data-kye-id']))
    assert c.post(URL + '/save', json={**data,'waybill':'KY11111111'}).status_code == 409
    result = c.post(URL + '/save', json=data)
    assert result.status_code == 200
    assert c.get(path).status_code == 409
    rows[1].update(address='变更起点', operateEndTime=f'{DAY} 12:00:00')
    assert c.post(SYNC, json=RANGE).json['data']['added'] == 0
    assert bill not in c.get(VIEW + '?pending=1').get_data(as_text=True)
    assert bill in c.get(VIEW + '?q=寄件员1').get_data(as_text=True)
    assert bill not in c.get(VIEW + '?q=寄件员0').get_data(as_text=True)
    with w.app.app_context():
        row = w.SalesShipment.query.one()
        assert str(row.freight) == '913.47' and not row.signed and row.origin == '发货路3号'
        assert all(n.returned_on is None for n in row.notes)
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    page = soup(c.get(VIEW))
    assert '913.47' in page.text and not page.select_one('[data-open-bills]')
    with w.app.app_context():
        w.set_system_setting('shipment_freight_enabled', '0')
        w.db.session.commit()
    assert '913.47' not in c.get(VIEW).get_data(as_text=True)


def test_kye_sandbox_preview_and_scope(enterprise, monkeypatch):
    from models import KyeWaybill
    clients, data, rows, _ = enterprise
    c = clients('warehouse')
    assert c.post(SYNC, json=RANGE).status_code == 200
    assert '关联送货单' not in c.get(VIEW).get_data(as_text=True)
    with w.app.app_context():
        data.update(waybill=rows[0]['waybillNumber'], kye_id=KyeWaybill.query.filter_by(
            waybill=rows[0]['waybillNumber']).one().id)
    for env in ('sandbox', 'production'):
        monkeypatch.setenv('WMS_KYE_ENV', env)
        assert c.get(URL + '/new?kye_id=' + str(data['kye_id'])).status_code == 400
        assert c.post(URL + '/save', json=data).status_code == 409
    assert '合成终点' not in c.get(VIEW).get_data(as_text=True)


def test_kye_paging_and_failed_refresh(enterprise, monkeypatch):
    clients, _, rows, calls = enterprise
    c = clients('sales')
    rows.extend(dict(rows[0], waybillNumber=f'KY33333333{i:02}') for i in range(11))
    assert c.post(SYNC, json=RANGE).json['data']['added'] == 32
    assert len(soup(c.get(VIEW)).select('#kyeEnterpriseTable tbody tr')) == 30
    assert len(soup(c.get(VIEW + '?page=2')).select('#kyeEnterpriseTable tbody tr')) == 2
    rows[0]['address'] = '不应保存'
    rows[-1]['waybillNumber'] = ''
    assert c.post(SYNC, json=RANGE).status_code == 502
    page = c.get(VIEW + '?q=KY1100000000').get_data(as_text=True)
    assert '合成起点' in page and '不应保存' not in page
    rows.clear()
    assert c.post(SYNC, json=RANGE).json['data']['total'] == 0
    assert '合成起点' in c.get(VIEW).get_data(as_text=True)


def test_sync_kye_waybills(enterprise, monkeypatch):
    from services import kye_api, runtime_status
    clients, data, rows, calls = enterprise
    c = clients('warehouse')
    rows[-1]['waybillNumber'] = rows[0]['waybillNumber']
    assert c.post(SYNC, json=RANGE).status_code == 502
    assert '合成终点' not in c.get(VIEW).get_data(as_text=True)
    rows.pop()
    assert c.post(SYNC, json=RANGE).status_code == 200

    def denied(*args, **kwargs):
        raise kye_api.KyePermissionError('查询未成功（10108），请核对应用授权和运单所属渠道')

    monkeypatch.setattr(kye_api._Client, '_call', denied)
    assert c.post(SYNC, json=RANGE).status_code == 502
    page = c.get(VIEW).get_data(as_text=True)
    assert '10108' in page and '合成终点' in page
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: True)
    assert c.post(SYNC, json=RANGE).status_code == 503
    monkeypatch.setenv('WMS_KYE_CUSTOMER_CODE', 'other')
    assert '合成终点' not in c.get(VIEW).get_data(as_text=True)


def test_register_kye_sync(enterprise, monkeypatch):
    from services import kye_enterprise as service
    clients, _, _, calls = enterprise
    scheduler = Mock()
    service.register_kye_sync(scheduler, w.app)
    job = scheduler.add_job.call_args
    assert job.kwargs['max_instances'] == 1
    job.args[0]()
    assert len(calls) == 2 and calls[0]['beginTime'][:10] == str(DAY-timedelta(days=6))
    assert '合成终点' in clients('sales').get(VIEW).get_data(as_text=True)
    with service._sync_lock:
        assert clients('warehouse').post(SYNC, json=RANGE).status_code == 409
    monkeypatch.setenv('WMS_KYE_SYNC_ENV', 'production')
    job.args[0]()
    assert len(calls) == 2


def test_scheduled_sync(enterprise, monkeypatch):
    from services import kye_enterprise, runtime_status
    _, _, _, calls = enterprise
    scheduler = Mock()
    kye_enterprise.register_kye_sync(scheduler, w.app)
    job = scheduler.add_job.call_args
    assert job.kwargs['minutes'] == 30 and job.kwargs['id'] == 'kye_enterprise_sync'
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: True)
    job.args[0]()
    assert not calls
    monkeypatch.delenv('WMS_KYE_SYNC_ENV')
    scheduler.reset_mock()
    kye_enterprise.register_kye_sync(scheduler, w.app)
    scheduler.add_job.assert_not_called()


def test_register_kye_history_routes(enterprise):
    clients, _, _, calls = enterprise
    c = clients('warehouse')
    for path in (SYNC, URL+'/kye/history', URL+'/kye/bills'):
        assert c.post(path, json=dict(**RANGE, scope='other')).status_code == 400
    assert not calls


def test_saved_waybills(enterprise, monkeypatch, pytestconfig):
    import json
    from pathlib import Path
    clients, _, rows, calls = enterprise
    c = clients('warehouse')
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    rows[0].update(totalFreightAmount='0', payMode='10')
    rows[1].update(totalFreightAmount='26.1', payMode='20')
    rows[2].pop('totalAmount')
    rows[3].update(totalFreightAmount='112.00', operateEndTime=f'{DAY} 12:00:00')
    from services import kye_api
    query = kye_api._Client._call

    def answer(client, method, payload):
        if method.endswith('.reconciliation'):
            return dict(rowTotal=1, esWaybills=[dict(rows[3], receivableAmount='116.35')])
        return query(client, method, payload)

    monkeypatch.setattr(kye_api._Client, '_call', answer)
    assert c.post(SYNC, json=RANGE).json['data']['added'] == 21
    assert c.post(SYNC+'?account=stale',json=RANGE).status_code==409
    track = URL + '/kye/track'
    before = len(calls)
    response = c.get(track)
    assert response.status_code == 200
    page = soup(response)
    assert page.select_one('[data-panel="savedOrders"].active')
    saved = page.select_one('#savedOrders')
    fragment = c.get(track + '?part=saved')
    assert 'no-store' in fragment.headers['Cache-Control'] and '116.35' in fragment.json['data']['html']
    assert clients('finance').get(track + '?part=saved').status_code == 403
    assert len(saved.select('tbody tr')) == 21 and len(calls) == before
    assert '0.00' in saved.text and '26.10' in saved.text and '876.54' in saved.text
    assert '116.35' in saved.text and '跨越未返回' in saved.text
    assert '寄付' in saved.text and '到付' in saved.text
    assert 'trackBill' not in response.text and 'kyeBills' not in response.text
    assert '26.10' in clients('sales').get(track).text
    assert '26.10' in clients('admin').get(track).text
    assert clients('finance').get(track).status_code == 403
    assert len(soup(c.get(track+'?saved_q=0001')).select('#savedOrders tbody tr')) == 21
    assert soup(c.get(track+'?q=abc')).select_one('[data-panel="localOrders"].active')
    assert soup(c.get(track+'?saved_q='+rows[1]['waybillNumber'])).select_one('#savedOrders tbody tr [data-track]')
    hist = page.select_one('#historyOrders form')['data-url']
    assert c.post(hist,json=RANGE).json['data']['rows'][1]['reference_freight']=='26.10'
    assert 'reference_freight' not in c.post(URL+'/kye/history',json=RANGE).json['data']['rows'][1]
    assert clients('finance').post(hist, json=RANGE).status_code == 403
    log = pytestconfig.getoption('log_file')
    if log and Path(log).parent == Path(__file__).resolve().parents[2] / 'logs':
        monkeypatch.setenv('WMS_KYE_ORDER_ENV', 'sandbox')
        pages = {path: c.get(path + '?embedded=1').text for path in
                 [track, VIEW, URL, URL+'/kye/booking']}
        Path(log).with_name('kye-saved.json').write_text(json.dumps(dict(
            pages=pages, menu=c.get(URL).text, history=c.post(hist,json=RANGE).json,
            second=c.post(hist,json=dict(**RANGE,page=2)).json, fragment=fragment.json),
            ensure_ascii=False), encoding='utf8')
    rows[1]['totalFreightAmount']='29.23'
    assert c.post(SYNC,json=RANGE).json['data']['added']==0
    saved=soup(c.get(track)).select_one('#savedOrders')
    assert '29.23' in saved.text and '26.10' not in saved.text
    assert '29.23' not in c.get(URL).text
    with w.app.app_context():
        assert not w.SalesShipment.query.count()
    monkeypatch.setenv('WMS_KYE_CUSTOMER_CODE','different')
    assert '29.23' not in c.get(track).text


def test_backfill_kye_year(enterprise, monkeypatch):
    from services import kye_enterprise, kye_api
    clients, _, rows, _ = enterprise
    scheduler = Mock()
    kye_enterprise.register_kye_sync(scheduler, w.app)
    jobs = {call.kwargs['id']:call.args[0] for call in scheduler.add_job.call_args_list}
    assert 'kye_history_backfill' in jobs
    dates = []
    day = date(2026, 12, 28)
    class Fixed(date):
        @classmethod
        def today(cls):
            return day
    monkeypatch.setattr(kye_enterprise, 'date', Fixed)
    def read(client, method, payload):
        start, end = (date.fromisoformat(payload[k][:10]) for k in ('beginTime','endTime'))
        assert 0 <= (end-start).days <= 6
        dates.append((start,end))
        if len(dates) == 3:
            raise kye_api.KyeError('incomplete segment')
        items=[dict(rows[0],pickupTime='2026-12-18 11:20:00')] if start <= date(2026,12,18) <= end else []
        return dict(page=1,pageSize=20,pageTotal=1,rowTotal=len(items),esWaybills=items)
    monkeypatch.setattr(kye_api._Client,'_call',read)
    jobs['kye_enterprise_sync']()
    jobs['kye_history_backfill']()
    assert len(dates)==3 and dates[0]==(date(2026,12,22),day)
    c=clients('warehouse')
    assert rows[0]['waybillNumber'] in c.get(VIEW).text
    jobs['kye_history_backfill']()
    assert dates[3]==dates[2]
    assert dates[-1][0]==date(2026,1,1)
    assert all(a[0]-timedelta(days=1)==b[1] for a,b in zip(dates[:2]+dates[3:],dates[1:2]+dates[3:]))
    size=len(dates)
    jobs['kye_history_backfill']()
    assert len(dates)==size
    day=date(2027,1,1)
    jobs['kye_enterprise_sync']()
    jobs['kye_history_backfill']()
    assert len(dates)==size+1 and rows[0]['waybillNumber'] in c.get(VIEW).text


def test_enterprise_sync_long_range():
    """跨年区间逐段提交，遇错停在未完成段，刷新后继续，不重复前一段。"""
    import subprocess
    from pathlib import Path
    subprocess.run(['node', '-e', r"""
const assert=require('node:assert/strict');
const js=require('node:fs').readFileSync('app/static/js/pages/kye-enterprise.js','utf8');
const store=new Map();
global.sessionStorage={getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v)};
let redirect;
global.window={location:{href:'https://example.invalid/sync?embedded=1&page=3',replace:url=>redirect=url}};
const start='2021-01-01',end='2026-12-28';
const calls=[], day=86400000;
global.WMS={api:{post:async(url,payload)=>{
    assert.equal(url,'/sync');
    calls.push(payload);
    if (calls.length===2) throw Error('合成中断');
    return {added:1,total:1};
}}};
function load(){
    const button={}, status={}, stop={};
    const form={elements:{start:{value:start},end:{value:end,max:end}},
        dataset:{url:'/sync',account:'one'},querySelector:()=>button};
    global.document={getElementById:id=>({enterpriseSync:form,syncStatus:status,syncStop:stop})[id]};
    eval(js);
    return {submit:()=>form.onsubmit({preventDefault(){}}),button,status,form};
}
(async()=>{
    let view=load();
    await view.submit();
    assert.equal(calls.length,2);
    assert.match(view.status.textContent,/合成中断/);
    view=load();
    assert.equal(view.button.textContent,'继续同步');
    await view.submit();
    assert.deepEqual(calls[1],calls[2]);
    calls.splice(1,1);
    assert.equal(calls.length,Math.ceil(((Date.parse(end)-Date.parse(start))/day+1)/7));
    assert.equal(calls.at(-1).start,start);
    assert.equal(calls[0].end,end);
    for (let [i,part] of calls.entries()){
        assert.ok(part.start<=part.end && Date.parse(part.end)-Date.parse(part.start)<=6*day);
        if(i) assert.equal(Date.parse(calls[i-1].start)-Date.parse(part.end),day);
    }
    assert.equal(redirect,'https://example.invalid/sync?embedded=1');
    assert.match(load().status.textContent,/2021-01-01 至 2026-12-28 同步完成/);
})().catch(err=>{console.error(err);process.exitCode=1});
"""], cwd=Path(__file__).resolve().parents[1], check=True)


def test_saved_waybill_upgrade_preserves_old_rows():
    from contextlib import closing
    import sqlite3
    from sqlalchemy import MetaData, create_engine
    from schema_upgrade import apply_schema_upgrade, plan_schema_upgrade
    old, new = MetaData(), MetaData()
    for name, columns in [('kye_waybill', ['tracking']), ('kye_sync_status', ['history_from', 'history_through'])]:
        w.db.metadata.tables[name].to_metadata(new)
        table = w.db.metadata.tables[name].to_metadata(old)
        for column in columns:
            table._columns.remove(table.c[column])
    with closing(sqlite3.connect(':memory:')) as conn:
        engine = create_engine('sqlite://', creator=lambda: conn)
        old.create_all(engine)
        conn.execute("""INSERT INTO kye_waybill
            (scope,waybill,pickup,sender,recipient,origin,destination,phone,channel,transport)
            VALUES ('fixture','KY12345678','2021-01-01','甲','乙','起点','终点','','未知','已签收')""")
        conn.commit()
        plan = plan_schema_upgrade(conn, new)
        assert not plan['blocked'] and len(plan['statements']) == 3
        assert apply_schema_upgrade(conn, new) == 3
        assert conn.execute("SELECT waybill,transport,tracking FROM kye_waybill").fetchone() == (
            'KY12345678', '已签收', None)
        assert apply_schema_upgrade(conn, new) == 0
        engine.dispose()
