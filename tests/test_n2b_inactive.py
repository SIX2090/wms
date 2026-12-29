"""BUG-2026-12-29-203：入库整单保留原拒绝原因和一基行号。"""
import pytest

import app as w
from tests.document_revision_client import document_post
from tests.test_project_equipment_http import _post, engineering_case, receipt_case
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot
from tests.test_n2_warehouse import _receive


def _disable(client, mid):
    material = client.get(f'/material/{mid}').json['material']
    result = client.post(f'/material/edit/{mid}', data=dict(code=material['code'], name=material['name'],
                         unit_id=material['unit_id'], edit_revision=material['edit_revision'], status='inactive'))
    assert result.json['status'] == 'success', result.json
    with w.app.app_context():
        assert w.db.session.get(w.Material, mid).status == 'inactive'


@pytest.mark.parametrize('kind,position', [('采购入库', 2), ('其他入库', 3), ('已办更正', 2)])
def test_inactive_line_rejects_entire_receipt(engineering_case, kind, position, record_property):
    client, keys = engineering_case
    vendor, mid, _, _, wh = _masters(keys)
    oid = _receive(client, vendor, wh, 15)
    _disable(client, mid['B'])
    before = _snapshot()
    lines = [dict(code=code, quantity=2, price=1) for code in ['S2-A', 'S2-C'][:position-1]+['S2-B']]
    if kind == '已办更正':
        response = document_post(client, f'/in_order/{oid}/update_completed',
                                 json=dict(items=[dict(row, is_new=True) for row in lines], reason='补录遗漏行'))
    else:
        body = dict(warehouse_id=wh, business_type=kind, items=lines, save_and_complete=True)
        if kind == '采购入库':
            body['supplier_id'] = vendor
        response = client.post('/in_order/add', json=body, headers={'X-Idempotency-Key': 'new-lines'})
    record_property('rejection', str((kind, position, response.status_code, response.json)))
    assert response.status_code == 400 and response.json['status'] == 'error', response.json
    assert _snapshot() == before
    with w.app.app_context():
        original = w.InOrder.query.one()
        assert original.id == oid and len(original.items) == 1 and original.items[0].quantity == 15
    assert response.json['msg'] == f'第 {position} 行物料 S2-B 已停用，不能新增明细'


def test_existing_inactive_line_is_not_new(engineering_case):
    client, keys = engineering_case
    vendor, mid, _, _, wh = _masters(keys)
    body = dict(warehouse_id=wh, supplier_id=vendor, business_type='采购入库', save_and_complete=False,
                items=[dict(code='S2-A', quantity=1, price=1), dict(code='S2-B', quantity=2, price=1)])
    oid = _post(client, '/in_order/add', body, 'normal')['id']
    _disable(client, mid['B'])
    with w.app.app_context():
        doc = w.db.session.get(w.InOrder, oid)
        assert doc.status == 'pending'
        ids = {row.material_id: row.id for row in doc.items}
    body['order_id'] = oid
    for line in body['items']:
        line['line_id'] = ids[mid[line['code'][-1]]]
    before = _snapshot()
    saved = document_post(client, '/in_order/add', json=body, headers={'X-Idempotency-Key': 'keep'})
    assert saved.status_code == 200 and saved.json['status'] == 'success', saved.json
    body['items'].append(dict(code='S2-B', quantity=3, price=1))
    result = document_post(client, '/in_order/add', json=body, headers={'X-Idempotency-Key': 'again'})
    assert result.status_code == 400 and result.json['msg'] == '第 3 行物料 S2-B 已停用，不能新增明细', result.json
    with w.app.app_context():
        assert sorted(row.quantity for row in w.db.session.get(w.InOrder, oid).items) == [1, 2]
    assert before == _snapshot()
