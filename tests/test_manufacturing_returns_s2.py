"""真实路由下的来源行占用、退补和两人同时办理。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
from threading import Barrier

import pytest
import app as w
from tests.test_manufacturing_vouchers_s2 import _related_reports
from tests.test_manufacturing_vouchers_s2 import _masters, _snapshot, _trace
from tests.test_native_request_concurrent import file_case
from tests.test_project_equipment_http import engineering_case, receipt_case, _post


def test_standard_and_separate_supplement(engineering_case, record_property):
    client, keys = engineering_case
    _, customer, wh, _ = keys
    _, mid, bom, _, _ = _masters(keys)
    post = _trace(client, record_property)
    post('/opening_stock/save', dict(date=str(date.today()), warehouse_id=wh,
         items=[dict(material_id=mid[p], warehouse_id=wh, quantity=5, price=1) for p in 'ABC']), 'open')
    sale = post('/sales/add', dict(customer_id=customer, warehouse_id=wh,
                items=[dict(code='S2-FG', quantity=1, price=10)]), 'sale')['id']
    post(f'/sales/{sale}/confirm', {}, 'confirm')
    with w.app.app_context():
        line = w.SalesOrderItem.query.one().id
    wo = post(f'/sales/{sale}/create_work_order', dict(issue_warehouse_id=wh, receipt_warehouse_id=wh,
              items=[dict(sales_order_item_id=line, quantity=1, bom_id=bom['FG'])]), 'wo')['work_orders'][0]['id']
    post(f'/work_order/{wo}/release', {}, 'release')
    path = f'/work_order/{wo}/create_requisition'
    standard = post(path, dict(requisition_kind='standard', items=[
        dict(material_id=mid[p], quantity=q) for p, q in zip('ABC', (2, 4, 1))]), 'standard')['id']
    post(f'/requisition/{standard}/complete', {}, 'posted')
    body = dict(requisition_kind='supplement', items=[dict(material_id=mid['C'], quantity=2)])
    post(path, body, 'no-reason', '原因')
    supplement = post(path, dict(body, over_issue_reason='装配损坏补领'), 'supplement')['id']
    post(f'/requisition/{supplement}/complete', {}, 'supplement-posted')
    with w.app.app_context():
        row = w.db.session.get(w.ProductionRequisition, supplement)
        assert (row.work_order_id, row.requisition_kind, row.over_issue_reason) == (wo, 'supplement', '装配损坏补领')
    assert _snapshot()['ledger'][mid['C']] == 2


def test_purchase_and_sales_returns_origin(engineering_case, record_property):
    client, keys = engineering_case
    cid, customer, wh, _ = keys
    vendor, mid, _, _, other = _masters(keys)
    post = _trace(client, record_property)
    po = post('/purchase_order/save', dict(supplier_id=vendor, date=str(date.today()),
              items=[dict(code='S2-A', material_id=mid['A'], quantity=10, price=1)]), 'order')['id']
    with w.app.app_context():
        po_line = w.db.session.get(w.PurchaseOrder, po).items[0].id
    receive = f'/purchase_order/{po}/create_in_order'
    purchase = post(receive, dict(warehouse_id=wh, items=[
        dict(item_id=po_line, quantity=10)]), 'in')['id']
    post(f'/in_order/{purchase}/complete', {}, 'receipt')
    with w.app.app_context():
        origin = w.db.session.get(w.InOrder, purchase).items[0].id
    body = dict(warehouse_id=wh, business_type='采购退货出库', supplier_id=vendor, source_in_order_id=purchase,
                purchase_return_disposition='replace', save_and_complete=True,
                items=[dict(code='S2-A', quantity=3, price=1, source_in_order_item_id=origin)])
    back = post('/out_order/add', body, 'send-back')
    assert post('/out_order/add', body, 'send-back') == back
    assert _snapshot()['ledger'][mid['A']] == 7
    post('/out_order/add', dict(body, items=[dict(body['items'][0], quantity=8)]), 'too-many', '退')
    post(f"/out_order/{back['id']}/revert", {}, 'undo-back')
    assert _snapshot()['ledger'][mid['A']] == 10
    post(f"/out_order/{back['id']}/complete", {}, 'redo-back')
    resend = post(receive, dict(warehouse_id=wh, items=[
        dict(item_id=po_line, quantity=3)]), 'po-replacement')['id']
    post(f'/in_order/{resend}/complete', {}, 'replacement-received')
    with w.app.app_context():
        progress = w.build_purchase_order_execution(w.db.session.get(w.PurchaseOrder, po))[po_line]
        assert (progress['completed_quantity'], progress['net_quantity'], progress['remaining_to_push']) == (13, 10, 0)
    assert _snapshot()['ledger'][mid['A']] == 10
    sale = post('/sales/add', dict(customer_id=customer, contract_id=cid, warehouse_id=wh,
                items=[dict(code='S2-A', quantity=10, price=2)]), 'sale')['id']
    post(f'/sales/{sale}/confirm', {}, 'confirm')
    with w.app.app_context():
        line = w.SalesOrderItem.query.one().id
    out = post('/sales/create_outbound_from_selection', dict(items=[
        dict(sales_order_item_id=line, quantity=8)]), 'dispatch')['id']
    post(f'/out_order/{out}/complete', {}, 'ship')
    with w.app.app_context():
        source = w.db.session.get(w.OutOrder, out).items[0].id
    data = dict(shipment_id=out, warehouse_id=other, date=str(date.today()), items=[
        dict(source_id=source, quantity=3)])
    ret = post('/sales/returns/new', data, 'return')
    assert post('/sales/returns/new', data, 'return') == ret
    post('/sales/returns/new', dict(data, items=[dict(source_id=source, quantity=6)]), 'over', '退')
    root = f"/in_order/{ret['id']}"
    post(root + '/complete', {}, 'restock')
    assert _snapshot()['warehouses'][other][mid['A']] == 3
    post(root + '/revert', {}, 'return-revert')
    assert _snapshot()['warehouses'][other][mid['A']] == 0
    post(root + '/complete', {}, 'return-again')
    with w.app.app_context():
        row = w.db.session.get(w.InOrder, ret['id']).items[0]
        assert row.source_sales_order_item_id == line
        src = row.id
    replacement = post(root + '/push', dict(target_type='after_sale_out', warehouse_id=other, reason='更换',
                       request_id='replace-s2', items=[dict(source_item_id=src, quantity=2)]), 'replace')
    post(f"/after_sale_out/{replacement['id']}/complete", {}, 'replaced')
    assert [_snapshot()['warehouses'][i][mid['A']] for i in (wh, other)] == [2, 1]
    _related_reports(client, 0, ('return_quality_analysis',), record_property)


@pytest.mark.parametrize('contest', ['stock', 'sale', 'last', 'drafts'])
def test_two_operators(file_case, record_property, contest):
    _, _, uid, raw, _, code = file_case
    with w.app.app_context():
        wh = w.Warehouse.query.one().id
        customer = w.Customer(code='S2-CUST', name='合成客户')
        unit = w.Unit(code='S2-P', name='合成件')
        w.db.session.add_all([customer, unit])
        w.db.session.get(w.Material, raw).unit = unit
        w.db.session.commit()
        customer_id = customer.id
    _, mid, bom, second, _ = _masters((raw,))
    clients = [w.app.test_client(), w.app.test_client()]
    for c, user in zip(clients, (uid, second)):
        with c.session_transaction() as session:
            session['_user_id'], session['_fresh'] = str(user), True
    client = clients[0]
    _post(client, '/opening_stock/save', dict(warehouse_id=wh, date=str(date.today()), items=[
        dict(material_id=mid[p], warehouse_id=wh, quantity=q, price=1)
        for p, q in zip('ABC', (2, 4, 1))]), 'race-opening')
    if contest in ('stock', 'drafts'):
        path = '/out_order/add'
        payload = dict(warehouse_id=wh, business_type='其他出库', purpose='合成领用',
                       save_and_complete=contest == 'stock', items=[dict(code='S2-A', quantity=2, price=1)])
    else:
        product = 'A' if contest == 'sale' else 'FG'
        sale = _post(client, '/sales/add', dict(customer_id=customer_id, warehouse_id=wh,
                     items=[dict(code='S2-' + product, quantity=1, price=1)]), 'sell')['id']
        _post(client, f'/sales/{sale}/confirm', {}, 'confirm')
        with w.app.app_context():
            line = w.SalesOrderItem.query.one().id
        path = '/sales/create_outbound_from_selection'
        payload = dict(items=[dict(sales_order_item_id=line, quantity=1)])
        if contest == 'last':
            wo = _post(client, f'/sales/{sale}/create_work_order', dict(issue_warehouse_id=wh,
                       receipt_warehouse_id=wh, items=[dict(sales_order_item_id=line, quantity=1,
                       bom_id=bom['FG'])]), 'make')['work_orders'][0]['id']
            _post(client, f'/work_order/{wo}/release', {}, 'release')
            req = _post(client, f'/work_order/{wo}/create_requisition', dict(items=[
                dict(material_id=mid[p], quantity=q) for p, q in zip('ABC', (2, 4, 1))]), 'issue')['id']
            _post(client, f'/requisition/{req}/complete', {}, 'issued')
            path = f'/work_order/{wo}/create_finished_in'
            payload = dict(quantity=1)

    barrier = Barrier(2)

    def submit(i):
        barrier.wait(timeout=10)
        response = clients[i].post(path, json=payload, headers={'X-Idempotency-Key': 's2-shared-key'})
        return [i, response.status_code, response.json]

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(submit, [0, 1]))
    record_property('race', json.dumps([contest, results, _snapshot()], ensure_ascii=False))
    assert sorted(r[1] for r in results) in ([[200, 200]] if contest == 'drafts' else [[200, 400], [200, 409]]), results
    with w.app.app_context():
        if contest == 'drafts':
            assert {x.operator_id for x in w.OutOrder.query.all()} == {uid, second}
            assert w.OutOrder.query.count() == 2 and w.db.session.get(w.Material, mid['A']).stock == 2
        elif contest == 'last':
            assert w.InOrder.query.filter_by(status='pending').count() == 1
            assert w.db.session.get(w.WorkOrder, wo).completed_quantity == 0
        else:
            assert w.OutOrder.query.count() == 1
            assert w.db.session.get(w.Material, mid['A']).stock == (0 if contest == 'stock' else 2)


@pytest.mark.parametrize('shared_contract', [False, True])
def test_parallel_work_orders_return_to_own_balance(file_case, record_property, shared_contract):
    from services.work_order_sync import work_order_net_materials

    _, _, uid, raw, _, _ = file_case
    with w.app.app_context():
        wh = w.Warehouse.query.one().id
        w.db.session.get(w.Material, raw).unit = w.Unit(code='U', name='合成件')
        buyer = w.Customer(code='C', name='合成客户')
        projects = [w.Contract(contract_no='S2-' + k, project_name='合成工程' + k) for k in 'XY']
        w.db.session.add_all([buyer, *projects])
        w.db.session.commit()
        contracts = [projects[0].id, projects[0 if shared_contract else 1].id]
        customer = buyer.id
    _, mid, bom, second, _ = _masters((raw,))
    clients = [w.app.test_client(), w.app.test_client()]
    for client, user in zip(clients, (uid, second)):
        with client.session_transaction() as session:
            session['_user_id'], session['_fresh'] = str(user), True
    post = _trace(clients[0], record_property)
    amounts = dict(A=2, B=4, C=1)
    post('/opening_stock/save', dict(warehouse_id=wh, date=str(date.today()), items=[
        dict(material_id=mid[k], warehouse_id=wh, quantity=2*q, price=1)
        for k, q in amounts.items()]), 'start')
    orders, drafts = [], []
    for index, contract in enumerate(contracts):
        sale = post('/sales/add', dict(customer_id=customer, contract_id=contract, warehouse_id=wh,
                    items=[dict(code='S2-FG', quantity=1, price=10)]), f'sale{index}')['id']
        post(f'/sales/{sale}/confirm', {}, f'sold{index}')
        with w.app.app_context():
            line = w.SalesOrderItem.query.filter_by(sales_order_id=sale).one().id
        wo = post(f'/sales/{sale}/create_work_order', dict(issue_warehouse_id=wh, receipt_warehouse_id=wh,
                  items=[dict(sales_order_item_id=line, quantity=1, bom_id=bom['FG'])]),
                  f'wo{index}')['work_orders'][0]['id']
        orders.append(wo)
        root = f'/contract/{contract}/project-bom'
        rev = post(root + f'/save?work_order={wo}', dict(mode='replace', items=[
            dict(code='S2-' + k, quantity=q) for k, q in amounts.items()]), f'bom{index}')['id']
        post(f'/work_order/{wo}/release', {}, f'release{index}')
        drafts.append(post(root + '/requisition', dict(revision_id=rev, work_order_id=wo, warehouse_id=wh,
                      items=[dict(material_id=mid[k], quantity=q) for k, q in amounts.items()]), f'hold{index}')['id'])

    barrier = Barrier(2)

    def issue(i):
        barrier.wait(timeout=10)
        res = clients[i].post(f'/requisition/{drafts[i]}/complete', json={},
                              headers={'X-Idempotency-Key': f'pair-{i}'})
        return [drafts[i], (uid, second)[i], res.status_code, res.json]

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(issue, (0, 1)))
    record_property('pair', json.dumps([contracts, orders, results, _snapshot()], ensure_ascii=False))
    assert all(r[2] == 200 and r[3]['status'] == 'success' for r in results), results
    returned = post(f'/requisition/{drafts[0]}/create_return_draft', dict(
                    items=[dict(material_id=mid['C'], quantity=1)]), 'return')['id']
    post(f'/in_order/{returned}/complete', {}, 'returned')
    with w.app.app_context():
        assert [work_order_net_materials(i).get(mid['C'], 0) for i in orders] == [0, 1]
    post(f'/work_order/{orders[0]}/create_finished_in', dict(quantity=1), 'no-borrow', 'S2-C')
    receipt = post(f'/work_order/{orders[1]}/create_finished_in', dict(quantity=1), 'own')['id']
    post(f'/in_order/{receipt}/complete', {}, 'finish')
    with w.app.app_context():
        assert [w.db.session.get(w.WorkOrder, i).completed_quantity for i in orders] == [0, 1]
    final = _snapshot()
    assert [final['ledger'][mid[k]] for k in ('A', 'B', 'C', 'FG')] == [0, 0, 1, 1]


def test_receipt_rollback_and_lost_reply(file_case, record_property):
    from contextlib import closing
    import sqlite3
    from threading import Event
    from sqlalchemy import event

    engine, db_path, uid, raw, _, _ = file_case
    with w.app.app_context():
        wh = w.Warehouse.query.one().id
        w.db.session.get(w.Material, raw).unit = w.Unit(code='S2-R', name='合成件')
        w.db.session.commit()
    supplier, mid, _, _, _ = _masters((raw,))
    client = w.app.test_client()
    with client.session_transaction() as session:
        session['_user_id'], session['_fresh'] = str(uid), True
    data = dict(warehouse_id=wh, business_type='采购入库', supplier_id=supplier, save_and_complete=True,
                items=[dict(code='S2-A', quantity=7, price=1)])
    key = {'X-Idempotency-Key': 's2-retry'}
    failures = []

    def fail_after_insert(mapper, connection, target):
        failures.append([target.reference_id, target.quantity])
        raise RuntimeError('S2合成事务中断')

    before = _snapshot()
    event.listen(w.StockTransaction, 'after_insert', fail_after_insert)
    try:
        response = client.post('/in_order/add', json=data, headers=key)
        assert response.status_code >= 400 or response.json['status'] == 'error'
        failure = [response.status_code, response.get_json(silent=True)]
    except RuntimeError as exc:
        assert str(exc) == 'S2合成事务中断'
        failure = str(exc)
    finally:
        event.remove(w.StockTransaction, 'after_insert', fail_after_insert)
    record_property('fault', json.dumps([failures, failure, before, _snapshot()], ensure_ascii=False))
    assert failures and _snapshot() == before
    with w.app.app_context():
        assert w.InOrder.query.count() == 0
    waiting = Event()

    def writer(conn, cursor, statement, params, context, many):
        if statement.lstrip().upper().startswith(('BEGIN IMMEDIATE', 'UPDATE ', 'INSERT ')):
            waiting.set()

    event.listen(engine, 'before_cursor_execute', writer)
    try:
        with closing(sqlite3.connect(db_path, timeout=1)) as blocker, ThreadPoolExecutor(1) as pool:
            blocker.execute('BEGIN IMMEDIATE')
            pending = pool.submit(client.post, '/in_order/add', json=data, headers=key)
            try:
                assert waiting.wait(timeout=8)
                assert not pending.done()
            finally:
                blocker.rollback()
            first = pending.result(timeout=30)
    finally:
        event.remove(engine, 'before_cursor_execute', writer)
    # 模拟调用方未取得首次响应，按同一键和相同输入重试。
    second = client.post('/in_order/add', json=data, headers=key)
    record_property('retry', json.dumps([data, first.status_code, first.json, second.status_code,
                    second.json, _snapshot()], ensure_ascii=False))
    assert first.status_code == second.status_code == 200 and first.json == second.json
    assert first.json['status'] == 'success'
    with w.app.app_context():
        assert w.InOrder.query.one().status == 'completed'
        assert w.StockTransaction.query.one().quantity == 7
    assert _snapshot()['ledger'][mid['A']] == 7
