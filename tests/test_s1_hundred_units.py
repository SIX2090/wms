"""100 台合成业务链。只走既有单据入口并独立复核分仓流水。"""
from datetime import date, timedelta

import app as w
from tests.test_flow_chain_20261214 import _masters, _balances
from tests.test_project_equipment_http import engineering_case, receipt_case, _post


def test_four_warehouses_hundred_units(engineering_case):
    client, keys = engineering_case
    cid, customer, wh, mid = keys
    vendor, other = _masters(keys)
    with w.app.app_context():
        w.set_system_setting('location_management_enabled', '0')
        unit = w.db.session.get(w.Material, mid).unit_id
        devices = w.Unit(code='S1-DEVICE', name='台')
        raw = [w.Material(code=f'RM-{i}', name=f'合成原件{i}', unit_id=unit, price=1) for i in 'ABC']
        fg = w.Material(code='FG-S1', name='合成总装', unit=devices)
        w.db.session.add_all(raw + [fg] + [
            w.Warehouse(code='S1-'+key, name=key+'仓', status='active') for key in '丙丁'])
        w.db.session.commit()
        ids = [m.id for m in raw]
        product = fg.id
        assert w.Warehouse.query.count() == 4

    def post(path, data, key):
        return _post(client, path, data, 'hundred-' + key)

    def receive(body, key):
        doc = post('/in_order/add', body, key)
        post(f"/in_order/{doc['id']}/complete", {}, key + '-done')

    for wid, quantities in ((wh, (150, 300, 120)), (other, (80, 120, 20))):
        receive(dict(business_type='采购入库', supplier_id=vendor, warehouse_id=wid, items=[
            dict(code='RM-'+key, quantity=q, price=1) for key, q in zip('ABC', quantities)]), f'init-{wid}')
    sid = post('/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=wh,
               items=[dict(code='FG-S1', quantity=100, price=100)]), 'sales')['id']
    post(f'/sales/{sid}/confirm', {}, 'confirm')
    with w.app.app_context():
        line = w.db.session.get(w.SalesOrder, sid).items[0].id
    work, = post(f'/sales/{sid}/create_work_order', dict(issue_warehouse_id=wh,
                 receipt_warehouse_id=wh, items=[dict(sales_order_item_id=line, quantity=100)]), 'order')['work_orders']
    wid = work['id']
    with w.app.app_context():
        job = w.db.session.get(w.WorkOrder, wid)
        assert (job.source_sales_order_item_id, job.planned_quantity) == (line, 100)
    root = f'/contract/{cid}/project-bom'
    sheet = post(root+f'/save?work_order={wid}', dict(mode='replace', items=[
        dict(code='RM-'+code, quantity=100*per) for code, per in zip('ABC', (2, 4, 1))]), 'sheet')
    post(f'/work_order/{wid}/release', {}, 'release')
    query = root + f'/shortage?work_order={wid}&warehouse_id={wh}'
    by_code = {r['code']: (r['total'], r['shortage']) for r in client.get(query).json['rows']}
    assert by_code == {'RM-A': (200, 50), 'RM-B': (400, 100), 'RM-C': (100, 0)}
    body = dict(revision_id=sheet['id'], work_order_id=wid, warehouse_id=wh)

    def rows(values):
        return [dict(material_id=i, quantity=q) for i, q in zip(ids, values) if q]

    pr = post(root + '/purchase-request', dict(body, items=rows((50, 100)),
              expected_date=(date.today()+timedelta(days=3)).isoformat()), 'pr')
    post(f"/purchase_request/{pr['id']}/approve", {}, 'approve')
    po = post(f"/purchase_request/{pr['id']}/create_purchase_order", {'supplier_id': vendor}, 'po')
    with w.app.app_context():
        order = w.db.session.get(w.PurchaseOrder, po['id'])
        assert order.supplier_id == vendor
        assert {i.material_id: i.quantity for i in order.items} == dict(zip(ids[:2], (50, 100)))
        lines = {i.material_id: i.id for i in order.items}
    for n, batch in enumerate(((10, 30), (15, 40), (25, 30))):
        delivery = post(f"/purchase_order/{po['id']}/create_in_order", dict(warehouse_id=wh,
                        items=[dict(item_id=lines[i], quantity=q) for i, q in zip(ids, batch)]), f'po-{n}')
        post(f"/in_order/{delivery['id']}/complete", {}, f'arrival-{n}')
    with w.app.app_context():
        order = w.db.session.get(w.PurchaseOrder, po['id'])
        assert all(i.received_quantity == i.quantity for i in order.items)
    finish = f'/work_order/{wid}/create_finished_in'

    def issue(values, key):
        req = post(root + '/requisition', dict(body, items=rows(values)), key)
        post(f"/requisition/{req['id']}/complete", {}, key+'-post')
        return req['id']

    def complete(qty):
        draft = post(finish, {'quantity': qty}, f'fg-{qty}')
        post(f"/in_order/{draft['id']}/complete", {}, f'fg-in-{qty}')

    issue((120, 240, 60), 'issue1')
    complete(60)
    assert _balances(product) == {wh: 60}
    second = issue((80, 160, 40), 'issue2')
    back = post(f'/requisition/{second}/create_return_draft', {'items': rows((0, 0, 5))}, 'return')
    post(f"/in_order/{back['id']}/complete", {}, 'back')
    assert _balances(ids[2])[wh] == 25
    denied = client.post(finish, json={'quantity': 40}, headers={'X-Idempotency-Key': 's1-last'})
    assert denied.status_code in (400, 409) and '领' in denied.json['msg'], denied.json
    assert _balances(product) == {wh: 60}
    extra = issue((0, 0, 5), 'supplement')
    complete(40)
    assert _balances(product) == {wh: 100}
    assert client.post(f'/requisition/{extra}/revert', json={}).status_code in (400, 409)
    for i, local, remote in zip(ids, (0, 0, 20), (80, 120, 20)):
        assert _balances(i) == {wh: local, other: remote}
    for q in (45, 55):
        shipment = post('/sales/create_outbound_from_selection', dict(items=[
            dict(sales_order_item_id=line, quantity=q)]), f'ship-{q}')
        post(f"/out_order/{shipment['id']}/complete", {}, f'shipped-{q}')
        assert _balances(product) == {wh: 55 if q == 45 else 0}
    with w.app.app_context():
        assert w.db.session.get(w.SalesOrderItem, line).shipped_quantity == 100
        assert w.db.session.get(w.WorkOrder, wid).completed_quantity == 100
