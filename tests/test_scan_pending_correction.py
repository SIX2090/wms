"""扫码出库草稿由原经办人更正，不重建单据。"""
import subprocess
from pathlib import Path

import app as w
from tests.test_project_equipment_http import engineering_case, receipt_case
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot
from tests.test_n2_warehouse import _second, _receive


def test_card_quantity_action():
    html = (Path(__file__).resolve().parents[1] / 'app/templates/mobile_scan.html').read_text(encoding='utf8')
    source = html[html.index('    function draftCard('):html.index('    function confirmDraft(')]
    script = """
const assert=require('node:assert/strict');
let canConfirm=true;
const doc={id:47,order_no:'SYN-47',business_type:'领料单',document_revision:'v1'};
assert.match(draftCard('out',doc,'出库'), /data-correct-qty/);
assert.doesNotMatch(draftCard('in',doc,'入库'), /data-correct-qty/);
assert.doesNotMatch(draftCard('out',{...doc,business_type:'销售出库'},'出库'), /data-correct-qty/);
canConfirm=false;
assert.doesNotMatch(draftCard('out',doc,'出库'), /data-correct-qty/);
"""
    subprocess.run(['node', '-'], input=source + script, encoding='utf8', check=True, timeout=15)


def test_correct_same_pending_scan_then_replay(engineering_case):
    admin, keys = engineering_case
    vendor, mats, _, uid, wid = _masters(keys)
    _receive(admin, vendor, wid, 5)
    before = _snapshot()
    client = _second(uid)
    data = dict(mode='out', warehouse='乙仓', request_id='test-correction-30-draft',
                lines=[dict(material_code='S2-A', quantity=q, location='', target='车间') for q in ['4','2']])
    created = client.post('/mobile/api/scan_batch_draft', json=data)
    assert created.json['status'] == 'success', created.json
    oid = created.json['data']['order_id']

    def detail():
        return client.get(f'/api/mobile/out_order/{oid}', query_string={'warehouse':'乙仓'}).json['data']

    def confirm(revision, key):
        return client.post(f'/mobile/api/scan_draft_confirm/{oid}', json={
            'order_type':'out', 'request_id':'test-correction-30-' + key, 'document_revision':revision},
            headers={'X-WMS-Document-Revision':revision})

    original = detail()
    rev = original['document_revision']
    rejected = confirm(rev, 'insufficient')
    assert rejected.json['status'] == 'error' and '不足' in rejected.json['msg'], rejected.json
    assert _snapshot() == before
    item = next(line for line in original['items'] if line['quantity'] == 4)
    edited = client.post('/out_order/item/update', data={'id':item['id'], 'quantity':'3'},
                         headers={'X-WMS-Document-Revision':rev})
    assert edited.json['status'] == 'success', edited.json
    changed = detail()
    assert changed['status'] == 'pending' and changed['warehouse'] == '乙仓'
    assert changed['order_no'] == original['order_no']
    assert [i['id'] for i in changed['items']] == [i['id'] for i in original['items']]
    assert sorted(i['quantity'] for i in changed['items']) == [2,3]
    assert _snapshot() == before
    assert confirm(rev, 'old').status_code == 409
    for _ in range(2):
        result = confirm(changed['document_revision'], 'replay')
        assert result.json['status'] == 'success', result.json
        snap = _snapshot()
        assert snap['warehouses'][wid].get(mats['A'], 0) == snap['ledger'][mats['A']] == 0
        tx = snap['transactions'][len(before['transactions']):]
        assert sorted(t[7] for t in tx) == [-3,-2]
        assert all(t[1:6] == ['out_order',oid,uid,wid,mats['A']] for t in tx)
        with w.app.app_context():
            assert w.OutOrder.query.count() == 1
