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


def test_other_in_and_out_edit_and_post_same_record_once(engineering_case):
    from tests.test_document_edit_conflicts import revision

    client, (_, _, wh, mid) = engineering_case
    original = _balances(mid).get(wh, 0)
    for flow, kind, expected in [('in', '其他入库', original + 6),
                                 ('out', '其他出库', original + 3)]:
        root = f'/{flow}_order'
        model = w.InOrder if flow == 'in' else w.OutOrder
        initial = dict(business_type=kind, warehouse_id=wh, remark='合成原草稿',
                       items=[dict(code='RETRY', material_id=mid, quantity=2, price=1)])
        draft = _post(client, root + '/add', initial, f'other-{flow}-draft')
        order_id = draft['id']
        with w.app.app_context():
            count = model.query.count()
        before = _balances(mid).get(wh, 0)
        assert before == (original if flow == 'in' else original + 6)
        payload = dict(initial, order_id=order_id, remark='合成原单已改', save_and_complete=True)
        payload['items'] = [dict(initial['items'][0], quantity=6 if flow == 'in' else 3)]
        headers = {'X-WMS-Document-Revision': revision(client, f'{root}/{order_id}?mode=edit'),
                   'X-Idempotency-Key': f'other-{flow}-same-edit'}
        first = client.post(root + '/add', json=payload, headers=headers)
        replay = client.post(root + '/add', json=payload, headers=headers)
        assert first.status_code == 200 and first.json['id'] == order_id
        # Existing on-page edits use the original document revision. Repeating
        # the completed edit with that now-stale revision cannot post again.
        assert replay.status_code == 409
        assert replay.json['code'] == 'DOCUMENT_EDIT_CONFLICT'
        with w.app.app_context():
            assert model.query.count() == count
            posted = w.db.session.get(model, order_id)
            assert posted.status == 'completed' and posted.business_type == kind
            assert posted.remark == '合成原单已改'
            assert posted.items[0].quantity == payload['items'][0]['quantity']
        assert _balances(mid).get(wh, 0) == expected


def test_two_sheet_manufacturing_chain(engineering_case, monkeypatch):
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
    from bs4 import BeautifulSoup

    def return_form(path, *, sheet=False):
        token = 'b71cd4129320'
        headers = {'X-WMS-Sheet': token, 'Accept': 'text/html'} if sheet else {}
        result = client.get(path, headers=headers)
        assert result.status_code == 200, (path, result.status_code)
        page = BeautifulSoup(result.data, 'html.parser')
        if sheet:
            assert page.select_one('#wmsDocumentPage')['data-sheet-token'] == token
        form = page.select_one('#wmsDocumentBody #addForm[data-sheet-form]')
        assert form is not None, path
        return form

    initial = return_form(f"/sales/returns/new?shipment_id={shipment['id']}")
    assert initial.select_one(f'[data-source-id="{source}"]') is not None
    assert len(initial.select('#columnSettingsBtn[data-field-settings-table=materialTable]')) == 1
    assert initial.select_one('a[data-wms-leave][href="/sales/returns/new"]')
    assert not initial.select_one('[data-sheet-fields] #materialTable')
    assert client.get(f"/sales/returns/new?shipment_id={shipment['id']}&order_id=invalid").status_code == 404
    expected_columns = [x['data-column-key'] for x in initial.select('#materialTable thead th')]
    assert 'colSourceSales' in expected_columns
    stock = client.get(f"/sales/returns/new?shipment_id={shipment['id']}&stock=1&stock_warehouse_id={wh}")
    assert stock.status_code == 200 and stock.json['stock'][str(source)] == 0
    invalid_stock = client.get(f"/sales/returns/new?shipment_id={shipment['id']}&stock=1&stock_warehouse_id=0")
    assert invalid_stock.status_code == 400
    # A historical draft with no source remains editable under its own identity
    # while the operator explicitly repairs the missing link.
    with w.app.app_context():
        legacy = w.InOrder(order_no='RETURN-UNLINKED', status='pending', date=date.today(),
                           business_type='销售退货入库', warehouse=w.db.session.get(w.Warehouse, wh).name)
        w.db.session.add(legacy)
        w.db.session.commit()
        legacy_id = legacy.id
    choose = client.get(f'/sales/returns/new?order_id={legacy_id}')
    assert choose.status_code == 200
    candidates = BeautifulSoup(choose.data, 'html.parser')
    assert candidates.select_one('input[name=order_id]')['value'] == str(legacy_id)
    entry = candidates.select_one(f'a[href*="shipment_id={shipment["id"]}"][href*="order_id={legacy_id}"]')
    assert entry is not None
    repair = return_form(entry['href'])
    assert repair.select_one('[name=order_id]')['value'] == str(legacy_id)
    assert repair.select_one(f'a[data-wms-leave][href*="order_id={legacy_id}"]')
    fragment = return_form(f"/sales/returns/new?shipment_id={shipment['id']}", sheet=True)
    selected = fragment.select_one(f'[data-source-id="{source}"]')
    assert selected is not None
    row = selected.find_parent('tr')
    assert row.select_one('[data-column-key=material_code]').get_text(strip=True)
    assert row.select_one('[data-column-key=colSourceSales] a').get_text(strip=True)
    assert [x['data-column-key'] for x in fragment.select('#materialTable thead th')] == expected_columns

    ret = _post(client, '/sales/returns/new', dict(shipment_id=shipment['id'], warehouse_id=wh,
                date=date.today().isoformat(), items=[dict(source_id=source, quantity=1)]), 'return')
    edit = return_form(f"/in_order/{ret['id']}?mode=edit")
    assert edit.select_one(f'[data-source-id="{source}"]')
    assert edit.select_one('[name=order_id]')['value'] == str(ret['id'])
    assert edit.select_one('[name=shipment_id]')['value'] == str(shipment['id'])
    assert len(edit.select('#columnSettingsBtn[data-field-settings-table=materialTable]')) == 1
    assert not edit.select_one('a[data-wms-leave][href*="/sales/returns/new"]')
    assert '不能更换来源' in edit.get_text()
    assert not edit.select_one('[data-sheet-fields] #materialTable')
    original = return_form(f"/in_order/{ret['id']}")
    assert [x['data-column-key'] for x in original.select('#materialTable thead th')][:len(expected_columns)] == expected_columns
    _post(client, f"/in_order/{ret['id']}/complete", {}, 'returned')
    assert _balances(fg[1][0])[wh] == 1
    with w.app.app_context():
        src = w.db.session.get(w.InOrder, ret['id']).items[0].id
    with monkeypatch.context() as location:
        location.setattr('routes.in_order.location_management_enabled', lambda: True)
        invalid = client.post(f"/in_order/{ret['id']}/push", json=dict(
            target_type='after_sale_out', warehouse_id=wh, reason='更换', location=' ',
            request_id='missing-location', items=[dict(source_item_id=src, quantity=1)]))
        assert invalid.status_code == 400 and '库位' in invalid.json['msg'], invalid.json
        with w.app.app_context():
            assert w.AfterSaleOutOrder.query.count() == 0
    assert _balances(fg[1][0])[wh] == 1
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


@pytest.mark.parametrize('operation', ['reserve', 'revert', 'release', 'inactive'])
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
        # 仅历史来源允许四位。模拟存量，在下方恢复原测试的整十件退货链。
        w.db.session.get(w.SalesOrderItem, line).quantity = 10.0001
        w.db.session.commit()
    too_precise = client.post('/sales/create_outbound_from_selection', json=dict(items=[
        dict(sales_order_item_id=line, quantity=1.23501)]))
    assert too_precise.status_code == 400 and '四位' in too_precise.json['msg'], too_precise.json
    with w.app.app_context():
        assert w.OutOrder.query.count() == 0
        w.db.session.get(w.SalesOrderItem, line).quantity = 10
        w.db.session.commit()
    shipment = _post(client, '/sales/create_outbound_from_selection', dict(items=[
                     dict(sales_order_item_id=line, quantity=10)]), 'ship')
    path = f"/out_order/{shipment['id']}"
    _post(client, path+'/complete', {}, 'shipped')
    with w.app.app_context():
        source = w.db.session.get(w.OutOrder, shipment['id']).items[0].id
    def payload(qty):
        return dict(shipment_id=shipment['id'], warehouse_id=wh, date=date.today().isoformat(),
                    items=[dict(source_id=source, quantity=qty)])
    if operation == 'inactive':
        with w.app.app_context():
            w.db.session.get(w.Material, mid).status = 'inactive'
            w.db.session.commit()
        invalid = client.post('/sales/returns/new', json=payload(11),
                              headers={'X-Idempotency-Key':'over-inactive'})
        assert invalid.status_code in (400, 409)
        assert _balances(mid)[wh] == 0
    one = _post(client, '/sales/returns/new', payload(6), 'returns')
    if operation == 'inactive':
        _post(client, f"/in_order/{one['id']}/complete", {}, 'restock')
        assert _balances(mid)[wh] == 6
        with w.app.app_context():
            assert w.db.session.get(w.Material, mid).status == 'inactive'
        return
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


@pytest.mark.parametrize('action', ['cancel', 'close', 'reduce', 'scan', 'pending', 'version'])
def test_sales_production_dependencies(engineering_case, action):
    client, (cid, customer, wh, mid) = engineering_case
    if action == 'scan':
        result = _post(client, '/mobile/api/requisition/resolve_scan', {'code':'RETRY'}, 'lookup')
        assert result['data']['exact']['warehouse_stock'] is None
        return
    sale = _post(client, '/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=wh,
                 items=[dict(code='RETRY', quantity=10, price=100)]), 'order')
    sid = sale['id']
    _post(client, f'/sales/{sid}/confirm', {}, 'confirm')
    with w.app.app_context():
        line = w.SalesOrderItem.query.one().id
        if action == 'version':
            for version in ['A','B']:
                w.db.session.add(w.BOM(product_code='RETRY', product_name='成品', version=version,
                                       bom_no='BOM-'+version, status='active'))
            w.db.session.commit()
            choice = w.BOM.query.filter_by(version='B').one().id
    data = dict(issue_warehouse_id=wh, receipt_warehouse_id=wh,
                items=[dict(sales_order_item_id=line, quantity=8)])
    path = f'/sales/{sid}/create_work_order'
    if action == 'version':
        denied = client.post(path, json=data, headers={'X-Idempotency-Key':'ambiguous'})
        assert denied.status_code == 400 and '多份' in denied.json['msg'], denied.json
        data['items'][0]['bom_id'] = choice
    job = _post(client, path, data, 'produce')['work_orders'][0]
    wid = job['id']
    if action == 'version':
        with w.app.app_context():
            assert w.WorkOrder.query.one().bom_id == choice
        return
    if action == 'reduce':
        with w.app.app_context():
            order = w.db.session.get(w.SalesOrder, sid)
            from services.sales_fulfillment import amend_confirmed_sale
            with pytest.raises(ValueError, match='工单'):
                amend_confirmed_sale(order, order.delivery_date, {line:(7, None)}, True)
            from services.sales_fulfillment import sales_production_dependencies
            jobs, held = sales_production_dependencies(order)
            assert len(jobs) == 1 and held[line] == 8
            assert w.SalesOrderItem.query.one().quantity == 10
            amend_confirmed_sale(order, order.delivery_date, {line:(8, None)}, True)
        return
    if action in ('cancel', 'close'):
        denied = client.post(f'/sales/{sid}/{action}', json={'reason':'测试客户变更'})
        assert denied.status_code == 409 and '工单' in denied.json['msg'], denied.json
        with w.app.app_context():
            assert w.db.session.get(w.SalesOrder, sid).status == 'confirmed'
        return
    root = f'/contract/{cid}/project-bom'
    with w.app.app_context():
        raw = w.Material(code='RM-1', name='隔离原料', unit_id=w.db.session.get(w.Material, mid).unit_id)
        w.db.session.add(raw)
        w.db.session.commit()
        rid = raw.id
    sheet = _post(client, root + f'/save?work_order={wid}', dict(mode='replace',
                  items=[dict(code='RM-1', quantity=100)]), 'plan')
    _post(client, f'/work_order/{wid}/release', {}, 'release')
    body = dict(work_order_id=wid, revision_id=sheet['id'], warehouse_id=wh,
                items=[dict(material_id=rid, quantity=15)])
    _post(client, root + '/requisition', body, 'draft')
    with w.app.app_context():
        no = w.db.session.get(w.WorkOrder, wid).work_order_no
    scan = _post(client, '/mobile/api/requisition/resolve_scan', dict(code=no), 'wo-lookup')
    assert scan['data']['lines'][0]['remaining_to_issue'] == 85, scan
    denied = client.post(f'/work_order/{wid}/close', json={'reason':'测试结案'})
    assert denied.status_code == 409 and '领料' in denied.json['msg'], denied.json


def test_multi_sale_return_and_replacement(engineering_case):
    from bs4 import BeautifulSoup
    client, (cid, customer, wh, mid) = engineering_case
    doc = _post(client, '/in_order/add', dict(business_type='其他入库', warehouse_id=wh,
                items=[dict(code='RETRY', quantity=10, price=1)]), 'initial')
    _post(client, f"/in_order/{doc['id']}/complete", {}, 'initial-done')
    sales, selected = [], []
    for i in range(2):
        sale = _post(client, '/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=wh,
                     items=[dict(code='RETRY', quantity=5, price=1)]), f'sales-{i}')
        _post(client, f"/sales/{sale['id']}/confirm", {}, f'confirmed-{i}')
        sales.append(sale['id'])
        with w.app.app_context():
            line = w.db.session.get(w.SalesOrder, sale['id']).items[0].id
            selected.append(dict(sales_order_item_id=line, quantity=5))
    shipment = _post(client, '/sales/create_outbound_from_selection', dict(items=selected), 'ship')
    _post(client, f"/out_order/{shipment['id']}/complete", {}, 'shipped')
    with w.app.app_context():
        source = {r.source_sales_order_item_id:r.id for r in w.db.session.get(w.OutOrder, shipment['id']).items}
        items = [dict(source_id=source[s['sales_order_item_id']], quantity=i+1) for i,s in enumerate(selected)]
    ret = _post(client, '/sales/returns/new', dict(shipment_id=shipment['id'], warehouse_id=wh,
                date=date.today().isoformat(), items=items), 'return')
    _post(client, f"/in_order/{ret['id']}/complete", {}, 'returned')
    with w.app.app_context():
        returned = w.db.session.get(w.InOrder, ret['id'])
        ret_no = returned.order_no
        rows = returned.items
        src = next(r.id for r in rows if r.source_sales_order_item_id == selected[1]['sales_order_item_id'])
    repl = _post(client, f"/in_order/{ret['id']}/push", dict(target_type='after_sale_out',
                 warehouse_id=wh, reason='更换', request_id='repl', items=[dict(source_item_id=src,quantity=2)]), 'repl')
    _post(client, f"/after_sale_out/{repl['id']}/complete", {}, 'replaced')
    with w.app.app_context():
        number = w.db.session.get(w.AfterSaleOutOrder, repl['id']).order_no
        assert w.db.session.get(w.Material, mid).stock == 1
    actual = []
    for sid in sales:
        response = client.get(f'/sales/{sid}')
        assert response.status_code == 200
        page = BeautifulSoup(response.get_data(as_text=True), 'html.parser')
        summary = next(row for row in page.select('span') if '净实发' in row.get_text())
        ret_row = page.find('a', string=ret_no).find_parent('tr')
        assert float(ret_row.select('td')[4].get_text(strip=True)) == len(actual)+1
        actual.append(([float(x.get_text(strip=True)) for x in summary.select('strong')], number in page.get_text()))
    assert actual == [([5,1,4],False),([5,2,3],True)]
