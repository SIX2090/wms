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
