"""Synthetic contracts only. All document states reached via the WMS routes."""
from datetime import date, timedelta
import pytest
import app as w
from tests.test_project_equipment_http import engineering_case, receipt_case, _post


def _masters(keys):
    with w.app.app_context():
        vendor = w.Supplier(code='FLOW-V', name='隔离供应商')
        store = w.Warehouse(code='FLOW-B', name='乙仓', status='active')
        w.db.session.add_all([vendor, store])
        w.db.session.commit()
        return vendor.id, store.id


def _balances(mid):
    with w.app.app_context():
        sums = dict(w.db.session.query(w.StockTransaction.warehouse_id, w.db.func.sum(w.StockTransaction.quantity))
                    .filter_by(material_id=mid).group_by(w.StockTransaction.warehouse_id).all())
        assert sum(sums.values()) == w.db.session.get(w.Material, mid).stock
        for wh in w.Warehouse.query.all():
            assert w.get_warehouse_stock_quantities(wh).get(mid, 0) == sums.get(wh.id, 0)
        return sums


def test_daily_warehouse_receipt_issue_and_reversal(engineering_case):
    client, keys = engineering_case
    vendor, b = _masters(keys)
    a, mid = keys[2:]
    for idx, (wh, qty) in enumerate([(a, 100), (b, 50), (a, 30)]):
        body = dict(business_type='采购入库', supplier_id=vendor, warehouse_id=wh,
                    items=[dict(code='RETRY', quantity=qty, price=1)])
        doc = _post(client, '/in_order/add', body, f'daily-{idx}')
        assert doc == _post(client, '/in_order/add', body, f'daily-{idx}')
        _post(client, f"/in_order/{doc['id']}/complete", {}, f'complete-{idx}')
    assert _balances(mid) == {a: 130, b: 50}
    issue = _post(client, '/out_order/add', dict(business_type='领料单', warehouse_id=a,
                  items=[dict(code='RETRY', quantity=20, price=1)]), 'daily-issue')
    path = f"/out_order/{issue['id']}"
    _post(client, path + '/complete', {}, 'daily-post')
    assert _balances(mid) == {a: 110, b: 50}
    for store, expected in [(a, 110), (b, 50), (a, 110)]:
        lookup = client.get('/api/material/search', query_string={'kw': 'RETRY', 'warehouse_id': store})
        assert lookup.status_code == 200 and lookup.json['data'][0]['stock'] == expected, lookup.json
    _post(client, path + '/revert', {}, 'reverse-issue')
    assert _balances(mid) == {a: 130, b: 50}
    _post(client, f"/in_order/{doc['id']}/revert", {}, 'reverse-in')
    assert _balances(mid) == {a: 100, b: 50}


def test_two_sheet_manufacturing_chain(engineering_case):
    client, keys = engineering_case
    cid, customer, wh, mid = keys
    vendor, other = _masters(keys)
    with w.app.app_context():
        unit = w.db.session.get(w.Material, mid).unit_id
        materials = [w.Material(code=f'RM-{i:03}', name=f'材料{i}', unit_id=unit, price=1)
                     for i in range(100)]
        cabinets = [w.Material(code=f'FG-{i}', name=name, unit_id=unit)
                    for i, name in enumerate(['高压柜', '低压柜'])]
        w.db.session.add_all(materials + cabinets)
        w.db.session.commit()
        raw = [(m.id, m.code) for m in materials]
        fg = [(m.id, m.code) for m in cabinets]
    qty = [4, 6]
    sale = _post(client, '/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=wh,
                 items=[dict(code=code, quantity=q, price=100) for (_, code), q in zip(fg, qty)]), 'sales')
    sid = sale['id']
    _post(client, f'/sales/{sid}/confirm', {}, 'confirm')
    with w.app.app_context():
        lines = [x.id for x in w.db.session.get(w.SalesOrder, sid).items]
    works = _post(client, f'/sales/{sid}/create_work_order', dict(issue_warehouse_id=wh,
                  receipt_warehouse_id=wh, items=[dict(sales_order_item_id=i, quantity=q)
                  for i, q in zip(lines, qty)]), 'orders')['work_orders']
    assert len(works) == 2
    root = f'/contract/{cid}/project-bom'
    for index, item in enumerate(works):
        wid = item['id']
        def post(path, data, key):
            return _post(client, path, data, f'flow-{index}-{key}')
        sheet = post(root + f'/save?work_order={wid}', dict(mode='replace',
                     items=[dict(code=code, quantity=2) for _, code in raw]), 'sheet')
        post(f'/work_order/{wid}/release', {}, 'release')
        query = root + f'/shortage?work_order={wid}&warehouse_id={wh}'
        initial = client.get(query).json
        assert len(initial['rows']) == 100 and all(r['net'] == 0 for r in initial['rows'])
        body = dict(revision_id=sheet['id'], work_order_id=wid, warehouse_id=wh)
        rows = [dict(material_id=i, quantity=2) for i, _ in raw]
        pr = post(root + '/purchase-request', dict(body, items=rows,
                  expected_date=(date.today()+timedelta(days=3)).isoformat()), 'pr')
        post(f"/purchase_request/{pr['id']}/approve", {}, 'approve')
        po = post(f"/purchase_request/{pr['id']}/create_purchase_order", {'supplier_id':vendor}, 'po')
        with w.app.app_context():
            pids = [i.id for i in w.db.session.get(w.PurchaseOrder, po['id']).items]
        assert len(pids) == 100
        for n, batch in enumerate((pids[:60], pids[60:])):
            receipt = post(f"/purchase_order/{po['id']}/create_in_order", dict(warehouse_id=wh,
                           items=[dict(item_id=i, quantity=2) for i in batch]), f'arrival-{n}')
            post(f"/in_order/{receipt['id']}/complete", {}, f'received-{n}')
        path = f'/work_order/{wid}/create_finished_in'
        assert client.post(path, json={'quantity':1}, headers={'X-Idempotency-Key':f'zero-{wid}'}).status_code in (400,409)
        for n, batch in enumerate((rows[:90], rows[90:])):
            req = post(root + '/requisition', dict(body, items=batch), f'issue-{n}')
            post(f"/requisition/{req['id']}/complete", {}, f'issued-{n}')
            current = client.get(query).json['rows']
            assert sum(r['net'] < r['total'] for r in current) == (10 if n == 0 else 0)
            if n == 0:
                part = post(path, {'quantity':qty[index]-1}, 'part')
                post(f"/in_order/{part['id']}/complete", {}, 'part-received')
                denied = client.post(path, json={'quantity':1}, headers={'X-Idempotency-Key':f'last-{wid}'})
                assert denied.status_code in (400,409) and '领' in denied.json['msg'], denied.json
        last = post(path, {'quantity':1}, 'last')
        post(f"/in_order/{last['id']}/complete", {}, 'finished')
        assert _balances(fg[index][0])[wh] == qty[index]
        shipment = post('/sales/create_outbound_from_selection', dict(items=[
            dict(sales_order_item_id=lines[index], quantity=qty[index])]), 'ship')
        post(f"/out_order/{shipment['id']}/complete", {}, 'shipped')
        assert _balances(fg[index][0])[wh] == 0
    with w.app.app_context():
        assert [i.shipped_quantity for i in w.db.session.get(w.SalesOrder, sid).items] == qty
        assert all(w.db.session.get(w.Material, i).stock == 0 for i, _ in raw)
        source = w.db.session.get(w.OutOrder, shipment['id']).items[0].id
    ret = _post(client, '/sales/returns/new', dict(shipment_id=shipment['id'], warehouse_id=wh,
                date=date.today().isoformat(), items=[dict(source_id=source, quantity=1)]), 'return')
    _post(client, f"/in_order/{ret['id']}/complete", {}, 'returned')
    assert _balances(fg[1][0])[wh] == 1
    with w.app.app_context():
        src = w.db.session.get(w.InOrder, ret['id']).items[0].id
    replacement = _post(client, f"/in_order/{ret['id']}/push", dict(target_type='after_sale_out',
                        warehouse_id=wh, reason='更换检测不合格设备', request_id='replacement', items=[dict(source_item_id=src, quantity=1)]), 'after')
    _post(client, f"/after_sale_out/{replacement['id']}/complete", {}, 'replaced')
    assert _balances(fg[1][0])[wh] == 0
    with w.app.app_context():
        # 不以系统报表反证自身，按每种材料和设备的实物收发独立核对。
        from collections import defaultdict
        import logging
        signed = defaultdict(list)
        for movement in w.StockTransaction.query.order_by(w.StockTransaction.id):
            assert movement.warehouse_id == wh
            signed[movement.material_id].append(movement.quantity)
        for mid, _ in raw:
            assert signed[mid] == [2, -2, 2, -2]
        assert signed[fg[0][0]] == [3, 1, -4]
        assert signed[fg[1][0]] == [5, 1, -6, 1, -1]
        assert len(signed) == 102
        assert all(m.stock == 0 for m in w.Material.query.filter(w.Material.id.in_(signed.keys())))
        for model, number in [(w.SalesOrder,'order_no'), (w.WorkOrder,'work_order_no'),
                              (w.PurchaseOrder,'order_no'), (w.InOrder,'order_no'),
                              (w.ProductionRequisition,'req_no'), (w.OutOrder,'order_no')]:
            for doc in model.query.order_by(model.id):
                logging.warning('FLOW-TRACE %s %s %s %s', model.__name__, doc.id, getattr(doc,number), doc.status)


@pytest.mark.parametrize('operation', ['reserve', 'revert', 'release'])
def test_pending_return_protects_shipment(engineering_case, operation):
    client, (cid, customer, wh, mid) = engineering_case
    doc = _post(client, '/in_order/add', dict(business_type='其他入库', warehouse_id=wh,
                items=[dict(code='RETRY', quantity=10, price=1)]), 'initial')
    _post(client, f"/in_order/{doc['id']}/complete", {}, 'initial-done')
    sale = _post(client, '/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=wh,
                 items=[dict(code='RETRY', quantity=10, price=1)]), 'sales')
    _post(client, f"/sales/{sale['id']}/confirm", {}, 'confirmed')
    with w.app.app_context():
        line = w.SalesOrderItem.query.one().id
    shipment = _post(client, '/sales/create_outbound_from_selection', dict(items=[
                     dict(sales_order_item_id=line, quantity=10)]), 'ship')
    path = f"/out_order/{shipment['id']}"
    _post(client, path+'/complete', {}, 'shipped')
    with w.app.app_context():
        source = w.db.session.get(w.OutOrder, shipment['id']).items[0].id
    def payload(qty):
        return dict(shipment_id=shipment['id'], warehouse_id=wh, date=date.today().isoformat(),
                    items=[dict(source_id=source, quantity=qty)])
    one = _post(client, '/sales/returns/new', payload(6), 'returns')
    if operation == 'reserve':
        result = client.post('/sales/returns/new', json=payload(5), headers={'X-Idempotency-Key':'another'})
        assert result.status_code in (400,409) and '退' in result.json['msg'], result.json
        _post(client, '/sales/returns/new', payload(4), 'exact')
    elif operation == 'release':
        _post(client, f"/in_order/{one['id']}/delete", {}, 'release')
        _post(client, '/sales/returns/new', payload(10), 'reused')
    else:
        result = client.post(path+'/revert', json={})
        assert result.status_code in (400,409) and '退货' in result.json['msg'], result.json
    assert _balances(mid)[wh] == 0
