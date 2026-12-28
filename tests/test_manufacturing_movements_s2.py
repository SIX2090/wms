"""合成单据的委外反向收货、四仓盘点调拨和大单明细边界。"""
from datetime import date
import json
from time import monotonic

import pytest
import app as w
from tests.document_revision_client import document_post
from tests.test_project_equipment_http import engineering_case, receipt_case, _post
from tests.test_manufacturing_vouchers_s2 import _related_reports
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot


def test_subcontract_two_receipts_and_reversal(engineering_case, record_property):
    from services.subcontract_receipts import subcontract_receipt_balances

    client, keys = engineering_case
    supplier, mid, _, _, _ = _masters(keys)
    wh = keys[2]
    _post(client, '/opening_stock/save', dict(warehouse_id=wh, date=str(date.today()), items=[
        dict(material_id=mid['A'], warehouse_id=wh, quantity=100, price=1)]), 'sub-open')

    def form(path, key, **body):
        response = document_post(client, path, data=body, headers={'X-Idempotency-Key': key})
        record_property('sub', json.dumps([path, body, response.json, _snapshot()], ensure_ascii=False))
        assert response.status_code == 200 and response.json['status'] == 'success', response.json
        return response.json

    oid = form('/subcontract/add', 'sub', supplier_id=supplier, warehouse_id=wh)['id']
    root = f'/subcontract/{oid}'
    form(root + '/item/add', 'product', material_code='S2-FG', quantity=100)
    form(root + '/issue', 'sub-issue', material_code='S2-A', quantity=100)
    assert _snapshot()['ledger'][mid['A']] == 0

    def verify(qty, fee):
        with w.app.app_context():
            order = w.db.session.get(w.SubcontractOrder, oid)
            receipts = [r for r in order.receive_orders if r.status == 'completed']
            assert subcontract_receipt_balances(order)[mid['FG']] == (100, qty)
            assert sum(i.amount for r in receipts for i in r.items) == fee
            record_property('sub_fee', json.dumps([order.order_no, order.status,
                            [r.receive_no for r in receipts], qty, fee]))
        assert _snapshot()['ledger'][mid['FG']] == qty

    for n, total in ((40, 40), (60, 100)):
        receipt = form(root + '/receive', f'sub-receive-{n}', material_code='S2-FG', quantity=n, price=3)
        verify(total, total * 3)
    for action, amount in [('revert', 40), ('complete', 100)]:
        response = document_post(client, f"/subcontract/receive/{receipt['receive_id']}/{action}", json={})
        record_property('sub', json.dumps([action, response.json, _snapshot()], ensure_ascii=False))
        assert response.status_code == 200 and response.json['status'] == 'success', response.json
        verify(amount, amount * 3)
    _related_reports(client, wh, ('subcontract', 'subcontract_fee_reconciliation'), record_property)


@pytest.mark.parametrize('bins', [False, True])
def test_warehouses_and_bins(engineering_case, record_property, bins):
    client, keys = engineering_case
    vendor, mid, _, _, _ = _masters(keys)
    with w.app.app_context():
        w.set_system_setting('location_management_enabled', str(int(bins)))
        w.db.session.commit()
        warehouses = [(s.id, s.name, f'BIN-{s.id}' if bins else '')
                      for s in w.Warehouse.query.order_by(w.Warehouse.id)]

    def verify(expected):
        result = _snapshot()
        record_property('warehouse', json.dumps(result, ensure_ascii=False))
        assert [result['warehouses'][wid][mid['A']] for wid, _, _ in warehouses] == expected
        if bins:
            for (wid, _, location), n in zip(warehouses, expected):
                assert sum(q for wh, m, loc, q in result['locations']
                           if (wh, m, loc) == (wid, mid['A'], location)) == n

    def post(path, data, key):
        response = document_post(client, path, json=data, headers={'X-Idempotency-Key': key})
        record_property('movement', json.dumps([path, data, response.json], ensure_ascii=False))
        assert response.status_code == 200 and response.json['status'] == 'success', response.json
        return response.json

    for index, (wid, name, location) in enumerate(warehouses, 1):
        for kind, qty in [('采购入库', index * 10 + 3), ('领料单', 1), ('其他出库', 2)]:
            data = dict(warehouse_id=wid, location=location, business_type=kind, save_and_complete=True,
                        items=[dict(code='S2-A', quantity=qty, price=1, location=location)])
            if kind == '采购入库':
                data['supplier_id'] = vendor
            else:
                data['purpose'] = '合成车间'
            post('/in_order/add' if kind == '采购入库' else '/out_order/add', data, f'move-{index}-{qty}')
    verify([10, 20, 30, 40])
    (_, a, left), (_, b, right), (_, c, third), _ = warehouses
    transfer = post('/transfer/save_table', dict(header=dict(from_warehouse=a, to_warehouse=b,
                    from_location=left, to_location=right), items=[dict(code='S2-A', quantity=4, price=1)],
                    save_and_complete=True), 'transfer')
    verify([6, 24, 30, 40])
    post(f"/transfer/{transfer['id']}/revert", {}, 'transfer-back')
    verify([10, 20, 30, 40])
    check = post('/check/save_table', dict(header=dict(warehouse=c), items=[
        dict(material_id=mid['A'], code='S2-A', area=third, actual_stock=29, system_stock=30)]), 'count')
    posted = post(f"/check/{check['id']}/complete", {'post_differences': True}, 'count-post')
    assert posted['differences_posted']
    verify([10, 20, 29, 40])
    if not bins:
        _related_reports(client, warehouses[2][0], ('check',), record_property)
    blocked = document_post(client, f"/check/{check['id']}/revert", json={})
    assert blocked.json['status'] == 'error' and '调整单' in blocked.json['msg']
    post(f"/adjustment/{posted['adjustment_ids'][0]}/revert", {}, 'adjustment-back')
    post(f"/check/{check['id']}/revert", {}, 'count-back')
    verify([10, 20, 30, 40])


@pytest.mark.parametrize('count', [1, 10, 50, 100, 101, 500, 1000])
def test_document_line_counts(engineering_case, count, record_property):
    client, keys = engineering_case
    cid, customer, wh, raw = keys
    supplier, mid, bom, _, _ = _masters(keys)
    with w.app.app_context():
        unit = w.db.session.get(w.Material, raw).unit_id
        materials = [w.Material(code=f'S2-R{i:04}', name=f'合成件{i}', unit_id=unit) for i in range(count)]
        w.db.session.add_all(materials)
        w.db.session.commit()
        rows = [(m.id, m.code) for m in materials]

    def post(path, data, key):
        start = monotonic()
        result = _post(client, path, data, 's2-bulk-' + key)
        record_property('batch', json.dumps([count, path, result, monotonic()-start], ensure_ascii=False))
        return result

    def check_doc(model, doc_id, qty):
        with w.app.app_context():
            doc = w.db.session.get(model, doc_id)
            assert len(doc.items) == count
            assert {i.material_id: i.quantity for i in doc.items} == {m: qty for m, _ in rows}
            assert doc.status == 'completed'
            record_property('batch_lines', json.dumps([model.__name__, doc_id, doc.status,
                            [(i.id, i.material_id, i.quantity) for i in doc.items]]))

    for kind, n in [('采购入库', 3), ('领料单', 1)]:
        data = dict(warehouse_id=wh, business_type=kind, save_and_complete=True,
                    items=[dict(code=code, quantity=n, price=1) for _, code in rows])
        if n == 3:
            data['supplier_id'] = supplier
            doc = post('/in_order/add', data, 'in')
            check_doc(w.InOrder, doc['id'], 3)
        else:
            doc = post('/out_order/add', dict(data, purpose='合成领用'), 'issue')
            check_doc(w.OutOrder, doc['id'], 1)
    sale = post('/sales/add', dict(customer_id=customer, warehouse_id=wh, contract_id=cid,
                items=[dict(code='S2-FG', quantity=1, price=1)]), 'fg')['id']
    post(f'/sales/{sale}/confirm', {}, 'fg-confirm')
    with w.app.app_context():
        line = w.db.session.get(w.SalesOrder, sale).items[0].id
    wo = post(f'/sales/{sale}/create_work_order', dict(issue_warehouse_id=wh, receipt_warehouse_id=wh,
              items=[dict(sales_order_item_id=line, quantity=1)]), 'wo')['work_orders'][0]['id']
    root = f'/contract/{cid}/project-bom'
    rev = post(root + f'/save?work_order={wo}', dict(mode='replace', items=[
        dict(code=code, quantity=1) for _, code in rows]), 'plan')['id']
    post(f'/work_order/{wo}/release', {}, 'release')
    issue = post(root + '/requisition', dict(work_order_id=wo, revision_id=rev, warehouse_id=wh,
                 items=[dict(material_id=m, quantity=1) for m, _ in rows]), 'wo-issue')['id']
    post(f'/requisition/{issue}/complete', {}, 'wo-post')
    check_doc(w.ProductionRequisition, issue, 1)
    sid = post('/sales/add', dict(customer_id=customer, warehouse_id=wh, contract_id=cid, items=[
        dict(code=code, quantity=1, price=3) for _, code in rows]), 'sales')['id']
    post(f'/sales/{sid}/confirm', {}, 'sales-confirm')
    with w.app.app_context():
        sources = {i.material_id: i.id for i in w.db.session.get(w.SalesOrder, sid).items}
    shipment = post('/sales/create_outbound_from_selection', dict(items=[
        dict(sales_order_item_id=sources[m], quantity=1) for m, _ in rows]), 'shipment')['id']
    post(f'/out_order/{shipment}/complete', {}, 'ship')
    check_doc(w.OutOrder, shipment, 1)
    with w.app.app_context():
        assert {i.material_id: i.source_sales_order_item_id for i in w.db.session.get(w.OutOrder, shipment).items} == sources
    snapshot = _snapshot()
    assert all(snapshot['ledger'][m] == 0 for m, _ in rows)
    assert len(snapshot['transactions']) == 4 * count
