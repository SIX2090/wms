"""Original sales line identity across shipment edits."""
from datetime import date

import pytest
import app as w
from tests.test_sales_outbound_source_guard_20261126 import sales_guard_case
from tests.document_revision_client import document_post


@pytest.mark.parametrize('mode', ['keep', 'wrong', 'inactive', 'batch_inactive', 'bins'])
def test_shipment_line_contract(sales_guard_case, mode):
    client, ids = sales_guard_case
    with w.app.app_context():
        line = w.db.session.get(w.SalesOrderItem, ids['soi'])
        contract = w.Contract(contract_no='HT-B', project_name='工程乙')
        w.db.session.add(contract)
        w.db.session.flush()
        cid = contract.id
        line.contract_id, line.contract_no, line.project_name = cid, contract.contract_no, contract.project_name
        if mode in ('inactive', 'batch_inactive'):
            line.sales_order.status = 'draft'
            line.material.status = 'inactive'
        if mode == 'bins':
            w.set_system_setting('location_management_enabled', '1')
        w.db.session.commit()
    if mode == 'batch_inactive':
        result = client.post('/sales/batch_confirm',json={'ids':[ids['so']]})
        assert result.status_code == 200 and result.json['confirmed'] == 0 and result.json['skipped']
        with w.app.app_context():
            assert w.db.session.get(w.SalesOrder,ids['so']).status == 'draft'
        return
    if mode == 'inactive':
        result = client.post(f"/sales/{ids['so']}/confirm", json={})
        assert result.status_code == 400 and '停用' in result.json['msg'], result.json
        return
    if mode == 'bins':
        receipt = client.post('/in_order/add', json=dict(business_type='其他入库', warehouse_id=ids['wh_a'],
            location='BIN', items=[dict(code='SG-M1',quantity=12,price=1)]))
        assert receipt.status_code == 200, receipt.json
        received = document_post(client, f"/in_order/{receipt.json['id']}/complete", json={})
        assert received.status_code == 200, received.json
    pushed = client.post(f"/sales/{ids['so']}/create_outbound", json={})
    if mode == 'bins':
        assert pushed.status_code == 400 and '库位' in pushed.json['msg'], pushed.json
        good = client.post(f"/sales/{ids['so']}/create_outbound", json={'location':'BIN'})
        assert good.status_code == 200, good.json
        with w.app.app_context():
            assert w.db.session.get(w.OutOrder, good.json['id']).location == 'BIN'
        return
    assert pushed.status_code == 200, pushed.json
    did = pushed.json['id']
    with w.app.app_context():
        order = w.db.session.get(w.OutOrder, did)
        row = order.items[0]
        assert row.contract_id == cid
        data = dict(order_id=did, order_no=order.order_no, business_type='销售出库',
                    warehouse_id=ids['wh_a'], customer=order.customer, date=date.today().isoformat(),
                    items=[dict(code='SG-M1', quantity=row.quantity, price=row.price, out_order_item_id=row.id,
                                source_sales_order_item_id=ids['soi'], contract_no='HT-A' if mode=='wrong' else 'HT-B')])
    result = document_post(client, '/out_order/add', json=data)
    if mode == 'wrong':
        assert result.status_code in (400,409) and '合同' in result.json['msg'], result.json
    else:
        assert result.status_code == 200, result.json
    with w.app.app_context():
        row = w.db.session.get(w.OutOrder,did).items[0]
        assert (row.contract_id, row.contract_no, row.project_name) == (cid,'HT-B','工程乙')
