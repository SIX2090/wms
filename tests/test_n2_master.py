"""真实档案入口与合成凭证。新增物料建账无单据头，按物料主键核对。"""
import json
from bs4 import BeautifulSoup

import app as w
from tests.test_project_equipment_http import engineering_case, receipt_case
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot
from tests.test_n2_warehouse import _receive


def test_master_change_keeps_posted_receipt(engineering_case, record_property):
    client, keys = engineering_case
    vendor, mid, _, _, wid = _masters(keys)
    with w.app.app_context():
        group = w.MaterialCategory(code='N2-P', name='合成分类')
        unit = w.Unit(code='N2-U', name='合成个')
        w.db.session.add_all([group, unit])
        w.db.session.commit()
        gid, uid = group.id, unit.id
    added = client.post('/material/add', data=dict(code='N2-NEW', name='合成建账', category_id=gid,
                        stock='3', spec='N2-SPEC', price='2', warehouse_id=wid, unit_id=uid))
    assert added.json['status'] == 'success', added.json
    with w.app.app_context():
        initial = w.Material.query.filter_by(code='N2-NEW').one().id
    for params in [dict(category_id=gid), dict(search='N2-SPEC'), dict(search='N2-NEW')]:
        page = client.get('/material', query_string=params)
        table = BeautifulSoup(page.data, 'html.parser').select_one('#materialTable tbody')
        assert table and 'N2-NEW' in table.get_text() and 'S2-A' not in table.get_text()
    ledger = client.get('/report/api/ledger', query_string=dict(warehouse_id=wid, material_id=initial)).json
    entry, = [r for r in ledger['data'] if r['reference_type'] not in ('期初结存', '本期合计')]
    assert (entry['reference_no'], entry['quantity'], entry['material_id']) == ('物料初始库存 N2-NEW', 3, initial)
    assert not entry['reference_url']
    assert client.get(f'/material/{initial}').json['material']['code'] == 'N2-NEW'
    oid = _receive(client, vendor, wid, 19)
    with w.app.app_context():
        receipt = w.db.session.get(w.InOrder, oid)
        number, line = receipt.order_no, receipt.items[0].id
    before = _snapshot()
    mat = mid['A']
    m = client.get(f'/material/{mat}').json['material']
    result = client.post(f'/material/edit/{mat}', data=dict(
        code=m['code'], name=m['name'], unit_id=uid, edit_revision=m['edit_revision']))
    assert result.json['status'] == 'success', result.json
    assert client.get(f'/material/{mat}').json['material']['unit_id'] == uid
    rev = client.get(f'/warehouse/{wid}').json['warehouse']['edit_revision']
    result = client.post(f'/warehouse/{wid}/edit', data=dict(name='合成改名仓', code='N2-W', edit_revision=rev))
    assert result.json['status'] == 'success', result.json
    with w.app.app_context():
        receipt = w.db.session.get(w.InOrder, oid)
        assert (receipt.order_no, receipt.warehouse, receipt.items[0].id,
                receipt.items[0].quantity) == (number, '合成改名仓', line, 19)
    result = client.get('/api/document_navigation/in_order', query_string=dict(current_id=oid, warehouse_id=wid))
    assert result.json['total'] == 1 and result.json['first_id'] == oid
    result = client.get('/report/api/in_detail', query_string=dict(warehouse_id=wid, material_id=mat))
    row, = result.json['data']
    assert row['quantity'] == 19 and number in row.values()
    assert _snapshot() == before
    record_property('master', json.dumps([gid, uid, entry, number, line, row], ensure_ascii=False))
