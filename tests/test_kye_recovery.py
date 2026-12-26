"""丢失前端回执时只查询本次提交，不重发预约。"""
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
from bs4 import BeautifulSoup

from tests.test_kye_booking import (  # noqa: F401
    DIRECT, SEND, TRACK, URL, booking, direct_request, menu_documents, shipped, w,
)


RESULT = URL + '/kye/order-result'


def test_sales_logistics_result(booking):
    anonymous = w.app.test_client()
    for path in ('', '/new', '/1', '/sources', '/kye/booking', '/1/kye/booking', '/kye/track',
                 '/kye/enterprise', '/1/receipts', '/1/receipts/1'):
        assert anonymous.get(URL + path).status_code in (302, 401, 403), path
    for path in ('/kye/order-result', '/kye/history', '/kye', '/kye/addresses', '/kye/bills',
                 '/kye/order', '/1/kye/order', '/kye/dispatch/1/bind', '/kye/verify/dispatch/1',
                 '/kye/enterprise/sync', '/save', '/1/receipts'):
        assert anonymous.post(URL + path, json={}).status_code in (302, 401, 403), path
    assert not booking[-1]


def test_delivery_address_preserved(shipped):
    clients, ids, data = shipped
    c = clients('warehouse')
    note = data['notes'][0]
    with w.app.app_context():
        customer = w.db.session.get(w.Customer, ids['customer'])
        customer.contact, customer.phone = '档案联系人', '13800008888'
        w.db.session.commit()
    form = BeautifulSoup(c.get(URL + '/new?source_id=' + str(note['source_id'])).data, 'html.parser')
    line = form.select_one('#noteRows tr')
    assert line.select_one('[name=number]')['value'] == note['number']
    assert line.select_one('[name=customer]')['value'] == note['customer']
    assert line.select_one('[name=destination]')['value'] == '客户路8号'
    assert '13800008888' in line.select_one('[data-contact-hint]').text
    assert not line.select_one('[name=phone]')['value']
    note.update(destination='客户路8号', phone='13800000009')
    saved = c.post(URL + '/save', json=dict(data, notes=[note])).json['data']['id']
    detail = BeautifulSoup(c.get(URL + '/' + str(saved)).data, 'html.parser')
    assert detail.select_one('#noteRows [name=phone]')['value'] == '13800000009'
    assert detail.select_one('#noteRows [name=destination]')['value'] == note['destination']


@pytest.mark.parametrize('mode', ['direct', 'sources', 'existing'])
def test_booking_result(booking, monkeypatch, mode):
    c, clients, existing, form, original, _, calls = booking
    key = uuid4().hex
    path, body = DIRECT, dict(direct_request(booking), key=key)
    if mode == 'existing':
        path, body = existing, dict(form, key=key)
    if mode == 'sources':
        n = original['notes'][0]
        body.update(sources=[dict(source_id=n['source_id'], number=n['number'])],
                    customer=n['customer'], split=True)
    assert c.post(path, json=body).status_code == 200
    # 忽略原响应，用同一请求键恢复，不能再问跨越或重新预约。
    for _ in range(2):
        res = c.post(RESULT, json=dict(key=key))
        assert res.status_code == 200
        order = res.get_json()['data']
        assert order['order_no'] == calls[0]['orderInfos'][0]['orderId']
        assert order['state'] == '已下单' and order['waybill'] == 'KY1234567890'
        assert order['url'].startswith(TRACK + '?') and order['order_no'] in order['url']
        assert 'no-store' in res.headers['Cache-Control']
        assert key not in res.text and body['sender_phone'] not in res.text
    assert c.post(RESULT, json=dict(key=uuid4().hex)).status_code == 404
    assert c.post(RESULT, json=dict(key=key, operator_id=1)).status_code == 400
    assert clients('sales').post(RESULT, json=dict(key=key)).status_code == 404
    assert clients('finance').post(RESULT, json=dict(key=key)).status_code in (302, 403)
    assert w.app.test_client().post(RESULT, json=dict(key=key)).status_code in (302, 401, 403)
    for setting in ('APP_KEY', 'CUSTOMER_CODE', 'PLATFORM_FLAG', 'ENV'):
        with monkeypatch.context() as m:
            m.setenv('WMS_KYE_' + setting, 'production' if setting == 'ENV' else 'other')
            assert c.post(RESULT, json=dict(key=key)).status_code == 404
    assert len(calls) == 1 and key not in str(calls)


@pytest.mark.parametrize('mode', ['timeout', 'candidate'])
def test_booking_result_uncertain(booking, monkeypatch, mode):
    from services import kye_api
    c, clients, _, _, _, _, calls = booking
    retry = clients('warehouse')
    body = direct_request(booking)

    def delayed(self, method, payload):
        calls.append(payload)
        progress = retry.post(RESULT, json=dict(key=body['key']))
        assert progress.status_code == 200
        assert progress.json['data']['state'] == '发送中'
        if mode == 'timeout':
            raise kye_api.KyeTimeout('test')
        item = payload['orderInfos'][0]
        return dict(unconfirm=[dict(orderId=item['orderId'], waybillNumber='KY999888777')])

    monkeypatch.setattr(kye_api._Client, '_call', delayed)
    assert c.post(DIRECT, json=body).status_code == 200
    result = c.post(RESULT, json=dict(key=body['key'])).get_json()['data']
    assert result['state'] == ('结果待核' if mode == 'timeout' else '待确认')
    assert not result['waybill'] and 'KY999888777' not in str(result)
    assert c.post(DIRECT, json=body).status_code == 409
    assert len(calls) == 1


def test_booking_result_form(booking):
    c, _, path, _, _, _, calls = booking
    for url in (SEND, path.replace('/order', '/booking')):
        page = BeautifulSoup(c.get(url).data, 'html.parser')
        assert page.select_one('#reviewBooking [data-result]')['data-result'] == RESULT
    assert calls == []


@pytest.mark.parametrize('first', ['existing', 'direct'])
def test_booking_result_key_cannot_be_reused(booking, first):
    c, _, existing, form, _, _, calls = booking
    body = direct_request(booking)
    attempts = [(existing, dict(form, key=body['key'])), (DIRECT, body)]
    if first == 'direct':
        attempts.reverse()
    assert c.post(attempts[0][0], json=attempts[0][1]).status_code == 200
    assert c.post(attempts[1][0], json=attempts[1][1]).status_code == 400
    result = c.post(RESULT, json=dict(key=body['key'])).get_json()['data']
    assert result['order_no'] == calls[0]['orderInfos'][0]['orderId']
    assert len(calls) == 1


@pytest.mark.parametrize('conflict', [
    '', '记录已更新或已经发起下单，请刷新核对，勿重复预约',
    '记录发生变化或结果未能保存，请先核对跨越订单，勿重复预约',
])
def test_booking_result_browser_retry(conflict):
    """提交断线或冲突后只允许查回执。未找到回执不能掩盖原始冲突原因。"""
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const src = require('node:fs').readFileSync('app/static/js/pages/kye-booking.js','utf8');
const submit = {};
const form = {dataset:{key:'a'.repeat(32),url:'/submit'},querySelector:()=>submit};
const controls = {'[data-result]':{dataset:{result:'/result'},hidden:true}};
const review = {querySelector:s=>controls[s],close(){}}, notice = {}, send = {}, back = {};
const confirm = {checked:true};
const pending = {key:form.dataset.key};
let busy = false, dirty = true, opened;
const window = {WmsWorkspace:{open(url){opened=url;return true;}}};
const calls = [], limits = [];
const conflict = process.argv[1];
const absent = '未取得本次预约回执，请先在查件核对，勿重复预约';
global.AbortSignal = {timeout(ms){ limits.push(ms);return {}; }};
const WMS = {api:{async post(url, data){
    calls.push(url);
    if (conflict && calls.length === 1) throw {status:409,message:conflict};
    if (conflict && calls.length === 2) throw {status:404,message:absent};
    if (calls.length < 3) throw new Error('timeout');
    assert.deepEqual(data,{key:form.dataset.key});
    return {state:'已下单',order_no:'b'.repeat(32),waybill:'KY1234567890',url:'/track'};
}}};
const start = src.indexOf('review.oncancel');
assert.ok(start > 0);
eval(src.slice(start,src.lastIndexOf('})();')));
(async ()=>{
    await send.onclick();
    assert.deepEqual(calls,['/submit','/result']);
    const result = controls['[data-result]'];
    assert.equal(result.hidden,false);
    assert.ok(send.disabled && confirm.disabled && !result.disabled);
    assert.equal(back.disabled,false);
    assert.equal(back.textContent,'关闭');
    assert.equal(submit.textContent,'查看本次预约结果');
    if (conflict) {
        assert.ok(notice.textContent.includes(conflict),notice.textContent);
        assert.ok(notice.textContent.includes('未取得本次预约回执'));
        assert.doesNotMatch(notice.textContent,/恢复连接/);
        confirm.checked = true;
    }
    await send.onclick();
    await result.onclick();
    assert.equal(opened,'/track');
    assert.deepEqual(calls,['/submit','/result','/result']);
    assert.deepEqual(limits,[35000,10000,10000]);
})().catch(e=>{ console.error(e); process.exitCode = 1; });
""", conflict], cwd=Path(__file__).resolve().parents[1], check=True)
