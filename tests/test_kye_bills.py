"""跨越企业账单查询，隔离模拟，严禁发出真实请求。"""
from datetime import date, timedelta
from pathlib import Path
import subprocess

import pytest
from tests.test_sales_shipments import URL, menu_documents, shipped, soup, w  # noqa: F401

BILLS = URL + '/kye/bills'
TODAY = date.today()
ARGS = dict(start=str(TODAY-timedelta(days=6)), end=str(TODAY))


@pytest.fixture
def ledger(shipped, monkeypatch):
    from services import kye_api, runtime_status
    clients, _, _ = shipped
    for name in ('APP_KEY', 'APP_SECRET', 'CUSTOMER_CODE', 'PLATFORM_FLAG'):
        monkeypatch.setenv('WMS_KYE_' + name, 'simulation')
    monkeypatch.setenv('WMS_KYE_ENV', 'sandbox')
    monkeypatch.setattr(runtime_status, 'external_operations_paused', lambda: False)
    rows = [dict(waybillNumber=f'KY9000000{i:04}', sendMobile='13800000001', collectMobile='13900000002',
                 sendPerson='测试寄件人', collectPerson='收件人', customerPayMode=10, address='寄件路',
                 collectAddress='收件路', pickupTime='2025-01-01 10:00:00', operateEndTime='2025-01-03 10:00:00',
                 receivableAmount='18.60', discountBeforeFreight='991.99', receiptFlag='10')
            for i in range(101)]
    rows[-1].update(sendMobile='13800000002', customerPayMode='20', receivableAmount='0')
    calls = []

    def read(client, method, payload):
        assert method == 'open.api.standard.reconciliation' and client.customer == 'simulation'
        calls.append(payload)
        size, page = payload['pageSize'], payload['page']
        assert size == 100 and payload['platformFlag'] == 'simulation'
        return dict(rowTotal=len(rows), pageTotal=(len(rows)+size-1)//size, page=page, pageSize=size,
                    esWaybills=rows[(page-1)*size:page*size])

    monkeypatch.setattr(kye_api._Client, '_call', read)
    return clients, rows, calls


def test_query_kye_bill(ledger):
    clients, rows, calls = ledger
    c = clients('warehouse')
    del rows[1:]
    body = dict(waybill=rows[0]['waybillNumber'], action='bill')
    res = c.post(URL+'/kye', json=body)
    assert res.status_code == 200 and res.json['data']['amount'] == '18.60'
    assert res.json['data']['recipient'] == '收件人' and res.json['data']['pay'] == '寄付'
    assert calls == [dict(platformFlag='simulation', waybillNumber=body['waybill'], page=1, pageSize=100)]
    rows[0]['operateEndTime'] = ''
    assert c.post(URL+'/kye', json=body).json['data']['amount'] == ''
    rows[0]['waybillNumber'] = 'KY9888888888'
    assert c.post(URL+'/kye', json=body).status_code == 502
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    assert c.post(URL+'/kye', json=body).status_code == 403
    assert 'trackBill' not in c.get(URL+'/kye/track').text
    assert len(calls) == 3


def test_bill_amount(ledger, monkeypatch):
    from services import kye_api
    clients, rows, _ = ledger
    c = clients('warehouse')
    row = rows[0]
    seen = []

    def read(client, method, payload):
        seen.append(method.split('.')[-1])
        if method.endswith('reconciliation'):
            return dict(rowTotal=1, pageTotal=1, esWaybills=[row])
        if method.endswith('queryWaybillInfo'):
            return dict(rowTotal=1, pageTotal=1, esWaybills=[dict(
                waybillNumber=row['waybillNumber'], operateEndTime='2025-01-03 10:00:00')])
        assert method.endswith('queryPublicRoute')
        return dict(esWaybill=[dict(waybillNumber=row['waybillNumber'], exteriorRouteList=[])])

    monkeypatch.setattr(kye_api._Client, '_call', read)
    body = dict(waybill=row['waybillNumber'], action='checked_bill')
    assert 'recentSenderBills' in c.get(URL+'/kye/track').text
    assert c.post(URL+'/kye', json=body).json['data']['amount'] == '18.60'
    assert seen.count('reconciliation') == 1
    row['operateEndTime'] = '2025-01-03 10:00:01'
    conflict = c.post(URL+'/kye', json=body).json['data']
    assert not conflict['amount'] and '签收时间不一致' in conflict['fee_notice']
    assert '18.60' not in str(conflict)
    row['operateEndTime'] = ''
    assert c.post(URL+'/kye', json=body).json['data']['amount'] == '18.60'
    seen.clear()
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    assert 'recentSenderBills' not in c.get(URL+'/kye/track').text
    assert c.post(URL+'/kye', json=body).status_code == 403
    assert not seen


def test_sales_shipment_bills(ledger):
    clients, rows, calls = ledger
    c = clients('sales')
    for path in [URL, URL+'/new', URL+'/kye/enterprise']:
        page = soup(c.get(path))
        assert page.select_one('#kyeBills[data-url]')['data-url'] == BILLS
        assert '仅含已出账' in page.text and '报单时间' in page.text
        assert page.select_one('#kyeBills option[selected]')['value'] == '30'
    response = c.post(BILLS, json=dict(**ARGS, mobile='13800000002'))
    assert response.status_code == 200 and 'no-store' in response.headers['Cache-Control']
    data = response.json['data']
    assert data['sandbox'] and data['total'] == 1 and len(data['rows']) == 1
    assert [v['page'] for v in calls] == [1, 2]
    assert calls[0]['beginTime'] == ARGS['start']+' 00:00:00' and calls[0]['endTime'] == ARGS['end']+' 23:59:59'
    assert '13800000001' not in response.text and '991.99' not in response.text
    row = data['rows'][0]
    assert row['waybill'] == rows[-1]['waybillNumber'] and row['pay'] == '到付'
    assert row['pickup'] == rows[-1]['pickupTime'] and row['amount'] == '0.00'
    assert not {'freight', 'signed', 'returned_on'} & row.keys()
    assert c.post(BILLS, json=dict(**ARGS, mobile='13900000002')).json['data']['total'] == 0
    assert c.post(BILLS, json=dict(**ARGS, mobile='0001')).json['data']['total'] == 100
    with w.app.app_context():
        from models import KyeWaybill, KyeSyncStatus
        assert not w.SalesShipment.query.count() and not KyeWaybill.query.count() and not KyeSyncStatus.query.count()


def test_receivable():
    from services.kye_api import _receivable
    assert _receivable({'receivableAmount': 0}) == '0.00'
    assert _receivable({'receivableAmount': '1.235'}) == ''
    assert _receivable({'totalFreightAmount': 180}) == ''


def test_query_kye_bills(ledger):
    clients, rows, calls = ledger
    c = clients('warehouse')
    rows[:] = rows[:2]
    rows[0].update(operateEndTime='', sendMobile='138****0001')
    rows[1].update(receivableAmount='113.005', customerPayMode=None)
    result = c.post(BILLS, json=ARGS).json['data']
    assert result['unknown_mobile'] == 1 and result['total'] == 2
    assert all(not row['amount'] for row in result['rows'])
    assert {row['pay'] for row in result['rows']} == {'寄付', '待核实'}
    assert c.post(BILLS, json=dict(**ARGS, mobile='0001')).json['data']['total'] == 1
    rows.clear()
    assert c.post(BILLS, json=ARGS).json['data']['rows'] == []


def test_bill_denials(ledger, monkeypatch):
    clients, rows, calls = ledger
    from services import runtime_status
    c = clients('warehouse')
    assert clients('finance').post(BILLS, json=ARGS).status_code == 403
    for invalid in [dict(mobile='123'), dict(mobile='abcdef12345'), dict(customerCode='override'),
                    dict(start=str(TODAY-timedelta(days=7))), dict(end=str(TODAY+timedelta(days=1))),
                    dict(end=str(TODAY-timedelta(days=9)))]:
        assert c.post(BILLS, json={**ARGS, **invalid}).status_code == 400
    with monkeypatch.context() as m:
        m.setattr(runtime_status, 'external_operations_paused', lambda: True)
        assert c.post(BILLS, json=ARGS).status_code == 503
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    assert c.post(BILLS, json=ARGS).status_code == 403
    for path in (URL, URL+'/new', URL+'/kye/enterprise'):
        assert not soup(c.get(path)).select_one('#kyeBills')
    assert not calls


def test_bill_single_page_example_and_incomplete_pages(ledger, monkeypatch):
    clients, rows, _ = ledger
    from services import kye_api
    c = clients('warehouse')
    data = dict(rowTotal=1, esWaybills=rows[:1])
    monkeypatch.setattr(kye_api._Client, '_call', lambda *args: data)
    assert c.post(BILLS, json=ARGS).json['data']['total'] == 1
    data.update(rowTotal=0, esWaybills=[])
    assert c.post(BILLS, json=ARGS).json['data']['total'] == 0
    for total, status in [(0, 200), (1, 200), (2, 502)]:
        data.update(pageTotal=total)
        assert c.post(BILLS, json=ARGS).status_code == status
    del data['pageTotal']
    data.update(rowTotal=101, esWaybills=rows[:100])
    assert c.post(BILLS, json=ARGS).status_code == 502
    data.update(rowTotal=1, esWaybills=rows[:1], page=2, pageTotal=1, pageSize=100)
    assert c.post(BILLS, json=ARGS).status_code == 502
    data.update(page=1, rowTotal=2)
    assert c.post(BILLS, json=ARGS).status_code == 502


def test_track_latest_amount_only():
    """同一运单交叉查账、查轨迹时，旧账单或慢响应不应与新警告并列。"""
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const src = require('node:fs').readFileSync('app/static/js/pages/kye-track.js','utf8');
const start = src.indexOf('async function query(');
assert.ok(start > 0);
const requests = new Map(), form={dataset:{}}, status={}, records={}, bill={}, paper={};
const els={kyeNotice:{},kyeTimeline:{},kyeDetails:{}};
const byId=id=>els[id], details={show:order=>{els.kyeNotice.textContent=order.warnings.join(' ');}};
const WMS={api:{}}, waybill='KY123456789';
const query=eval('('+src.slice(start,src.indexOf('function lookup(',start)).trim()+')');
(async()=>{
    for (const [first,next] of [['bill','lookup'],['lookup','bill']]) {
        const late={waybill,freight:'85.00',amount:'85.00',tracking:[],warnings:['预览 85.00']};
        WMS.api.post=async()=>late;
        await query(waybill,first);
        const original=first==='bill'?bill:status;
        assert.match(original.textContent,/85.00/);
        WMS.api.post=async()=>{throw Error('超时');};
        await query(waybill,next);
        assert.doesNotMatch(original.textContent,/85.00/);
        assert.ok(els.kyeNotice.hidden || !els.kyeNotice.textContent.includes('85.00'));
        let finish;
        WMS.api.post=()=>new Promise(resolve=>{finish=resolve;});
        const pending=query(waybill,first);
        WMS.api.post=async()=>({waybill,tracking:[],warnings:['退回'],fee_notice:'退回'});
        await query(waybill,next);
        finish(late);
        await pending;
        assert.equal(original.textContent,'');
        assert.match((next==='bill'?bill:els.kyeNotice).textContent,/退回/);
    }
})().catch(e=>{console.error(e);process.exitCode=1;});
"""], cwd=Path(__file__).resolve().parents[1], check=True)


def test_bill_incomplete_and_permission(ledger, monkeypatch):
    clients, rows, calls = ledger
    from services import kye_api
    c = clients('sales')
    rows[-1] = rows[0]
    assert c.post(BILLS, json=ARGS).status_code == 502

    def failed(*args):
        raise kye_api.KyePermissionError('10108 private upstream text')
    monkeypatch.setattr(kye_api._Client, '_call', failed)
    r = c.post(BILLS, json=ARGS)
    assert r.status_code == 502 and '10108' in r.json['msg'] and 'private' not in r.text
    assert 'rows' not in r.json


def test_bill_range_and_cancel():
    subprocess.run(['node', '-e', """
const assert = require('node:assert/strict');
const nodes = {};
const node = id => nodes[id] ||= {replaceChildren(){}, addEventListener(){}};
const dialog = {dataset:{today:'2024-02-29',url:'/bills'}, querySelector:node, addEventListener(){}};
global.document = {getElementById:id=>id==='kyeBills'?dialog:null, querySelector:node};
const calls = [];
const empty = {rows:[],total:0,sandbox:false,unknown_mobile:0};
global.WMS = {api:{post:async(url,args)=>{calls.push(args);return empty;}}};
require('./app/static/js/pages/kye-bills.js');
(async()=>{
    const query = () => node('form').onsubmit({preventDefault(){}});
    node('#billMobile').value='0002';
    for (const [period,start] of [['7','2024-02-23'],['30','2024-01-31'],['60','2024-01-01'],
            ['180','2023-09-03'],['year','2023-02-28'],['ytd','2024-01-01']]) {
        calls.length=0;
        node('#billPeriod').value=period;
        await query();
        assert.equal(calls[0].end,'2024-02-29');
        assert.equal(calls.at(-1).start,start);
        for (const [i,arg] of calls.entries()) {
            assert.equal(arg.mobile,'0002');
            assert.ok(arg.start<=arg.end && Date.parse(arg.end)-Date.parse(arg.start)<=6*86400000);
            if (i) assert.equal(Date.parse(calls[i-1].start)-Date.parse(arg.end),86400000);
        }
    }
    node('#billPeriod').value='custom';
    node('[data-start]').value='2024-01-22';
    node('[data-end]').value='2024-02-01';
    calls.length=0;
    await query();
    assert.deepEqual(calls.map(c=>[c.start,c.end]),[['2024-01-26','2024-02-01'],['2024-01-22','2024-01-25']]);
    for (const last of ['','2024-01-21','2024-03-01']) {
        node('[data-end]').value=last;
        await query();
        assert.equal(calls.length,2);
    }
    node('#billPeriod').value='30';
    let resolve;
    WMS.api.post=()=>new Promise(done=>{resolve=done;});
    const pending=query();
    node('#billMobile').oninput();
    resolve(empty);
    await pending;
    assert.equal(node('#billStatus').textContent,'');
    assert.equal(node('.table-responsive').hidden,true);
    WMS.api.post=async()=>({...empty,total:1,rows:[{waybill:'KY1234567'}]});
    await query();
    assert.match(node('#billStatus').textContent,/重复运单/);
    assert.equal(node('.table-responsive').hidden,true);
})().catch(err=>{console.error(err);process.exitCode=1;});
"""], cwd=Path(__file__).resolve().parents[1], check=True)
