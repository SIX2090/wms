"""Test the exact, locally embedded order reader without accessing any carrier."""
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("case", [
    """
    const order = parse('货拉拉企业版\\n订单编号：HL-90122\\n起点：东莞 A 工厂\\n终点：广州B库\\n实付金额：￥1,028.50\\n运输中');
    assert.deepEqual(order, {waybill:'HL-90122', origin:'东莞 A 工厂', destination:'广州B库', freight:'1028.50'});
    """,
    """
    const order = parse('运单号\\nKY123456789\\n寄件地址\\n东莞松山湖\\n收件地址：深圳南山\\n签收状态：已签收\\n预估运费：68.00元');
    assert.deepEqual(order, {waybill:'KY123456789', origin:'东莞松山湖', destination:'深圳南山', signed:'1'});
    """,
    """
    for (const text of ['登录验证码：123456', '运单号：KY111111\\n运单号：KY222222', '订单编号：A', '电话：13800000000']) {
        assert.equal(parse(text), null);
    }
    assert.deepEqual(parse('KY1234567'), {waybill:'KY1234567'});
    assert.equal(parse('13800000000'), null);
    """,
    """
    const order = parse('运单号：KY1234567\\n收货地址：广州\\n收货地址：深圳\\n预估运费：10\\n运费：30\\n货物已签收\\n回单已签回');
    assert.deepEqual(order, {waybill:'KY1234567'});
    assert.deepEqual(parse('订单号：202612130011\\n实际运费：100元\\n结算运费：101元'), {waybill:'202612130011'});
    assert.deepEqual(parse('运单号：KY1234567\\n实际运费：0.00元\\n签收状态：未签收'), {waybill:'KY1234567',freight:'0.00'});
    """,
])
def test_shipment_selection(case):
    subprocess.run(['node', '-e', """const assert = require('node:assert/strict');
const parse = require('./tools/shipment_browser/read-order.js');
""" + case], cwd=ROOT, check=True)


def test_kye_uses_dedicated_edge_and_only_reads_one_current_order():
    subprocess.run(['node', '-e', r"""
const assert = require('node:assert/strict');
const { pickOrder, openEdge } = require('./tools/shipment_browser/kye-edge.cjs');
const url = 'https://uc.ky-express.com/#/admin/detail';
const make = (address, visible, waybill) => ({
    url: () => address,
    isClosed: () => false,
    evaluate: async fn => {
        assert.equal(address, url);
        if (typeof fn === 'function') return visible;
        assert.ok(visible);
        assert.match(fn, /getSelection/);
        return {waybill, signed:'1', freight:'58.55', other:'exclude'};
    }
});
(async () => {
    const pages = [make(url,true,'KY1234567'),make(url,false,'KY7654321')];
    const context = { pages: () => pages };
    const invalid = ['https://uc.ky-express.com.example.org', 'http://uc.ky-express.com',
                     'https://other.example.com', 'https://uc.ky-express.com:8443', 'https://www.hllep.com/'];
    for (const address of invalid) assert.equal(await pickOrder({pages:()=>[make(address,true,'KY1234567')]}), null);
    assert.deepEqual(await pickOrder(context), {waybill:'KY1234567', signed:'1', freight:'58.55'});
    pages.push(make(url,true,'KY7654321'));
    assert.equal(await pickOrder(context), null);
    pages.splice(2);
    pages[0].evaluate = async fn => {
        if (typeof fn === 'function') return true;
        pages[0].url = () => 'https://uc.ky-express.com/#/admin/list';
        return {waybill:'KY1234567'};
    };
    assert.equal(await pickOrder(context), null);
    await openEdge({ launchPersistentContext: async (profile, options) => {
        assert.equal(profile, 'isolated-test');
        assert.equal(options.channel, 'msedge');
        assert.equal(options.headless, false);
        assert.equal(options.chromiumSandbox, true);
    }}, 'isolated-test');
})().catch(err=>{console.error(err);process.exitCode=1;});
"""], cwd=ROOT, check=True)

def test_shipment_history_discards_old_page():
    subprocess.run(['node', '-e', """
const assert = require('node:assert/strict');
const js = require('fs').readFileSync('app/static/js/pages/sales-shipment.js','utf8');
const code = js.slice(js.indexOf('const historyPicker ='),js.indexOf('const manualNoteNames'));
const nodes = {};
const byId = id => nodes[id] ||= {
    value:'2026-12-24',rows:[], open:true, dataset:{url:'/sales/shipments/kye/history'},
    addEventListener(name,fn){this['on'+name]=fn;},
    append(item){this.rows.push(item);},replaceChildren(){this.rows=[];}
};
const document = {createElement(){return {};}};
let resolve;
const WMS = {api:{post:()=>new Promise(done=>{resolve=done;})}};
require('node:vm').runInNewContext(code, {byId, document, WMS});
(async()=>{
    const result = {page:1,total:21,total_pages:2,rows:[{waybill:'KY1234567'}]};
    const rows = byId('historyRows');
    const search = byId('historySearch');
    const first = search.onclick();
    resolve(result);
    await first;
    assert.equal(rows.rows.length,1);
    byId('historyStart').value = '2026-12-22';
    byId('historyStart').oninput?.();
    assert.equal(rows.rows.length,0);
    assert.equal(byId('historyNext').disabled,true);
    const second = search.onclick();
    byId('historyEnd').value = '2026-12-23';
    byId('historyEnd').onchange?.();
    resolve(result);
    await second;
    assert.equal(rows.rows.length,0);
    const third = search.onclick();
    byId('historyPicker').onclose();
    resolve(result);
    await third;
    assert.equal(rows.rows.length,0);
})().catch(err=>{console.error(err);process.exitCode=1;});
"""], cwd=ROOT, check=True)
