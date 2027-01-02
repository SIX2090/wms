"""工程总表发布前的执行影响，合成工单沿用原下达、领料、退料和入库入口。"""
from datetime import date, timedelta

import pytest

import app as w
from models.documents import ProjectBOMRevision, ProjectBOMSheet, WorkOrder
from services.warehouse_stock_service import apply_stock_delta
from tests.test_project_equipment_http import _post, _sales_fixture, engineering_case, receipt_case


def _plan(case, *, issued=0, returned=0, pending=0):
    client, keys = case
    cid, _, wh, mid = keys
    sale, lines = _sales_fixture(keys, [2])
    due = date.today() + timedelta(days=3)
    wid = _post(client, f'/sales/{sale}/create_work_order', dict(
        issue_warehouse_id=wh, receipt_warehouse_id=wh, planned_start_date=str(due),
        items=[dict(sales_order_item_id=lines[0], quantity=2)]), 'impact-wo')['work_orders'][0]['id']
    root = f'/contract/{cid}/project-bom'
    rev = _post(client, root + f'/save?work_order={wid}', dict(
        mode='replace', items=[dict(code='RETRY', quantity=10)]), 'impact-v1')['id']
    _post(client, f'/work_order/{wid}/release', {}, 'impact-release')
    with w.app.app_context():
        work = w.db.session.get(WorkOrder, wid)
        work.planned_start_date = due
        if issued:
            ok, message = apply_stock_delta(
                w.db.session.get(w.Material, mid), issued, transaction_type='in',
                reference_type='opening_stock', warehouse=work.issue_warehouse, operator_id=w.User.query.one().id)
            assert ok, message
        w.db.session.commit()

    def requisition(quantity, key):
        return _post(client, root + '/requisition', dict(
            revision_id=rev, work_order_id=wid, warehouse_id=wh,
            items=[dict(material_id=mid, quantity=quantity)]), key)['id']

    rid = None
    if issued:
        rid = requisition(issued, 'impact-issued')
        _post(client, f'/requisition/{rid}/complete', {}, 'impact-issued-done')
    if returned:
        _return(client, rid, mid, returned)
    if pending:
        requisition(pending, 'impact-pending')
    return client, root, rev, wid, rid


def _return(client, rid, mid, quantity):
    draft = _post(client, f'/requisition/{rid}/create_return_draft',
                  dict(items=[dict(material_id=mid, quantity=quantity)]), 'impact-return')
    _post(client, f"/in_order/{draft['id']}/complete", {}, 'impact-return-done')


def _candidate(rev, qty):
    return dict(mode='patch', revision_id=rev, items=[
        dict(code='RETRY', quantity=qty) if qty else dict(code='RETRY', remove=True)])


def _preview(client, root, rev, qty):
    result = client.post(root + '/preview', json=_candidate(rev, qty))
    assert result.status_code == 200, result.json
    assert 'impact' in result.json, '预览未提供执行影响'
    assert result.json['payload']['impact_token']
    return result.json


@pytest.mark.parametrize('qty,delta,still,surplus', [(12, 2, 2, 0), (8, -2, 0, 2)])
def test_project_bom_impact(engineering_case, qty, delta, still, surplus):
    client, root, rev, wid, rid = _plan(engineering_case, issued=10)
    impact = _preview(client, root, rev, qty)['impact']
    assert impact['work_order_id'] == wid and impact['revision_id'] == rev
    row, = impact['rows']
    assert (row['before'], row['after'], row['change']) == (10, qty, delta)
    assert (row['net'], row['still_needed'], row['surplus']) == (10, still, surplus)
    assert row['documents'][0]['url'].startswith(f'/requisition/{rid}?from_result=')
    assert row['documents'][0]['line_id'] and client.get(row['documents'][0]['url']).status_code == 200
    assert impact['finish']['ready_before'] and impact['finish']['ready_after'] == (qty == 8)
    with w.app.app_context():
        assert ProjectBOMRevision.query.one().items[0].quantity == 10
        assert w.db.session.get(w.Material, engineering_case[1][3]).stock == 0
        assert w.StockTransaction.query.filter_by(reference_type='requisition').count() == 1


def test_project_impact_draft_and_return(engineering_case):
    client, root, rev, _, _ = _plan(engineering_case, issued=8, returned=2, pending=3)
    row, = _preview(client, root, rev, 7)['impact']['rows']
    assert (row['issued'], row['returned'], row['net'], row['pending_issue']) == (8, 2, 6, 3)
    assert (row['still_needed'], row['available_to_issue'], row['draft_excess']) == (1, 0, 2)
    assert {doc['kind'] for doc in row['documents']} == {'领料', '待领草稿', '退料'}


def test_project_impact_changed_after_preview(engineering_case):
    client, root, rev, _, rid = _plan(engineering_case, issued=8)
    result = client.post(root + '/preview', json=_candidate(rev, 9))
    assert result.status_code == 200
    _return(client, rid, engineering_case[1][3], 2)
    conflict = client.post(root + '/save', json=result.json['payload'])
    assert conflict.status_code == 409, '预览后又退料，旧预览仍能发布'
    assert conflict.json['impact']['rows'][0]['still_needed'] == 3
    with w.app.app_context():
        assert ProjectBOMRevision.query.one().id == rev
    fresh = _preview(client, root, rev, 9)['payload']
    assert _post(client, root + '/save', fresh, 'retry-impact')['number'] == 2
    assert _post(client, root + '/save', fresh, 'retry-impact')['number'] == 2
    from bs4 import BeautifulSoup
    page = BeautifulSoup(client.get(root + f'?version={rev}').get_data(as_text=True), 'html.parser')
    assert page.select_one('#bomRestore') and page.select_one('#bomImpact')
    restored = client.post(root + '/preview', json=dict(mode='restore', restore_id=rev))
    assert restored.status_code == 200 and restored.json['impact']['rows'][0]['still_needed'] == 4


def _sheet(rev, left=5, right=5):
    return dict(revision_id=rev, token='', scope='工程', note='分柜核对', rows=[
        dict(id=cab, cab=cab, code='RETRY', qty=str(qty), unit='工程测试件', mode='无需预留', ack=True)
        for cab, qty in [('A', left), ('B', right)]])


def test_preview_project_sheet(engineering_case):
    client, root, rev, _, _ = _plan(engineering_case)
    second = _post(client, root + '/publish', _sheet(rev), 'impact-v2')
    payload = _sheet(second['id'], 3, 7)
    payload['token'] = _post(client, root + '/draft', payload, 'impact-personal')['token']
    response = client.post(root + '/impact', json=payload)
    assert response.status_code == 200, '工作台缺少发布前影响预览'
    impact = response.json['impact']
    assert impact['rows'][0]['change'] == 0
    assert [(line['id'], line['before']['qty'], line['after']['qty'])
            for line in impact['sources']] == [('A', '5', '3'), ('B', '5', '7')]
    with w.app.app_context():
        assert ProjectBOMSheet.query.filter_by(token=payload['token']).one().content['rows'][0]['qty'] == '3'
        assert ProjectBOMRevision.query.count() == 2
    payload['impact_token'] = response.json['impact_token']
    other = dict(_sheet(second['id'], 4, 6), token=payload['token'], impact_token=payload['impact_token'])
    assert client.post(root + '/publish', json=other).status_code == 409
    assert _post(client, root + '/publish', payload, 'impact-v3')['number'] == 3


def _procure(case, rev, amount, promised, *, days=2):
    _, _, wh, mid = case[1]
    with w.app.app_context():
        supplier = w.Supplier(code='IMP', name='合成供应商')
        req = w.PurchaseRequest(request_no='IMP-REQUEST', status='approved')
        req.items.append(w.PurchaseRequestItem(project_bom_revision_id=rev, project_warehouse_id=wh,
                                               material_id=mid, quantity=amount, material_code='RETRY'))
        w.db.session.add_all([supplier, req])
        w.db.session.flush()
        order = w.PurchaseOrder(order_no='IMP-PRIVATE-ORDER', status='pending', supplier_id=supplier.id,
                                purchase_request_id=req.id, expected_date=date.today()+timedelta(days=2))
        order.items.append(w.PurchaseOrderItem(
            material_id=mid, quantity=amount, purchase_request_item_id=req.items[0].id, price=9988,
            confirmed_warehouse_id=wh, confirmed_receipt_date=date.today()+timedelta(days=days),
            confirmed_receipt_base_qty=0, confirmed_receipt_quantity=promised))
        w.db.session.add(order)
        w.db.session.commit()
        return order.id


def test_project_impact_link_permissions_match_shortage(engineering_case):
    client, root, rev, _, _ = _plan(engineering_case)
    _procure(engineering_case, rev, 4, 3, days=5)
    url = root + f'/shortage?warehouse_id={engineering_case[1][2]}'
    assert 'IMP-PRIVATE-ORDER' in str(client.get(url).json)
    with w.app.app_context():
        w.User.query.one().role = 'production'
        w.db.session.commit()
    response = client.get(url)
    assert response.status_code == 200 and response.json['rows'][0]['ordered'] == 4
    assert 'IMP-PRIVATE-ORDER' not in str(response.json) and '/purchase_order/' not in str(response.json)
    assert response.json['rows'][0]['review_key'] and '核对' in response.json['rows'][0]['warning']


def test_impact_removed_material_and_procurement(engineering_case):
    client, root, rev, _, _ = _plan(engineering_case, issued=8, returned=2, pending=3)
    oid = _procure(engineering_case, rev, 4, 3, days=5)
    impact = _preview(client, root, rev, 0)['impact']
    assert not impact['finish']['ready_after']
    row, = impact['rows']
    assert (row['after'], row['surplus'], row['draft_excess']) == (0, 6, 3)
    assert (row['outstanding'], row['late'], row['inbound'], row['unordered']) == (4, 3, 0, 0)
    assert any(doc['number'] == 'IMP-PRIVATE-ORDER' and doc['line_id'] for doc in row['documents'])
    assert all(word in ' '.join(row['advice']) for word in ('采购', '退料', '草稿'))
    with w.app.app_context():
        assert w.db.session.get(w.PurchaseOrder, oid).items[0].quantity == 4
        assert w.ProductionRequisition.query.filter_by(status='pending').one().items[0].quantity == 3
        assert w.db.session.get(w.Material, engineering_case[1][3]).stock == 2
        w.User.query.one().role = 'production'
        w.db.session.commit()
    limited = _preview(client, root, rev, 0)['impact']
    assert limited['rows'][0]['outstanding'] == 4
    assert all(text not in str(limited) for text in ('IMP-PRIVATE-ORDER', '9988', '/purchase_order/'))


def test_project_impact_allocation_and_recheck(engineering_case):
    client, root, rev, _, _ = _plan(engineering_case, issued=10)
    old = _preview(client, root, rev, 12)
    assert old['impact']['rows'][0]['shortage'] == 2
    _procure(engineering_case, rev, 2, 2)
    conflict = client.post(root + '/save', json=old['payload'])
    assert conflict.status_code == 409
    row, = conflict.json['impact']['rows']
    assert (row['still_needed'], row['stock_used'], row['inbound'], row['shortage']) == (2, 0, 2, 0)
    with w.app.app_context():
        assert w.db.session.get(w.Material, engineering_case[1][3]).stock == 0
        assert ProjectBOMRevision.query.one().id == rev


def test_project_impact_finish_receipts(engineering_case):
    client, root, rev, wid, _ = _plan(engineering_case, issued=10)
    before = _preview(client, root, rev, 12)
    for number in (1, 2):
        doc = _post(client, f'/work_order/{wid}/create_finished_in', dict(quantity=1), f'finish-{number}')
        pending = _preview(client, root, rev, 12)['impact']['finish']
        assert (pending['completed'], pending['pending'], pending['remaining']) == (number-1, 1, 2-number)
        _post(client, f"/in_order/{doc['id']}/complete?force=1", {}, f'finish-post-{number}')
    conflict = client.post(root + '/save', json=before['payload'])
    assert conflict.status_code == 409
    finish = conflict.json['impact']['finish']
    assert finish['completed'] == 2 and not finish['ready_after'] and '已完工' in finish['message']
    with w.app.app_context():
        assert w.db.session.get(WorkOrder, wid).completed_quantity == 2
        assert ProjectBOMRevision.query.one().id == rev


def test_impact_excel_zero_issue_and_stale_unit(engineering_case):
    from io import BytesIO
    from openpyxl import Workbook

    client, root, rev, _, _ = _plan(engineering_case)
    with w.app.app_context():
        w.db.session.get(w.Material, engineering_case[1][3]).unit = w.Unit(code='IMP-UNIT', name='箱')
        w.SalesOrderItem.query.one().quantity = 3
        w.db.session.commit()
    doc = Workbook()
    doc.active.append(['物料编码', '单位', '工程用量'])
    doc.active.append(['RETRY', '箱', 12])
    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    response = client.post(root + '/preview', data={'file': (buf, '版本.xlsx'), 'revision_id': str(rev)})
    assert response.status_code == 200 and 'impact' in response.json
    impact = response.json['impact']
    assert impact['sales'][0]['before'] == 2 and impact['sales'][0]['after'] == 3
    assert impact['rows'][0]['change'] is None and impact['rows'][0]['unit_pending']
    assert not impact['finish']['ready_after']
    assert '净领' in impact['finish']['message']


@pytest.mark.parametrize('role', ['warehouse', 'purchase', 'sales', 'finance', 'viewer'])
def test_impact_preview_role_gate(engineering_case, role):
    client, root, rev, _, _ = _plan(engineering_case)
    with w.app.app_context():
        w.User.query.one().role = role
        w.db.session.commit()
    for endpoint, body in [('preview', _candidate(rev, 12)), ('impact', _sheet(rev))]:
        result = client.post(root + '/' + endpoint, json=body)
        assert result.status_code in (302, 403)
        assert b'RETRY' not in result.data


def test_project_impact_concurrent_publish(engineering_case, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import create_engine

    _, root, rev, _, _ = _plan(engineering_case, issued=8)
    target = create_engine('sqlite:///' + str(tmp_path / 'impact.db'), connect_args={'timeout': 15})
    with w.app.app_context():
        users = [w.User(username=f'impact-{i}', role='production', password_hash='unused',
                        must_change_password=False) for i in (1, 2)]
        w.db.session.add_all(users)
        w.db.session.commit()
        ids = [user.id for user in users]
        w.db.session.remove()
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        with w.db.engine.connect() as original, target.connect() as isolated:
            original.connection.driver_connection.backup(isolated.connection.driver_connection)
        monkeypatch.setitem(w.db.engines, None, target)
    try:
        gate = Barrier(2)

        def submit(index):
            client = w.app.test_client()
            with client.session_transaction() as session:
                session['_user_id'], session['_fresh'] = str(ids[index]), True
            body = _preview(client, root, rev, 11 + index)['payload']
            headers = {'X-Idempotency-Key': f'impact-race-{index}'}
            gate.wait(timeout=15)
            result = client.post(root + '/save', json=body, headers=headers)
            if result.status_code == 200:
                assert client.post(root + '/save', json=body, headers=headers).json == result.json
            return result

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(submit, [0, 1]))
        assert sorted(row.status_code for row in replies) == [200, 409], [row.json for row in replies]
        stale = next(row.json for row in replies if row.status_code == 409)
        assert stale['impact']['version'] == 2
        with w.app.app_context():
            assert ProjectBOMRevision.query.count() == 2 and w.ProductionRequisition.query.count() == 1
    finally:
        with w.app.app_context():
            w.db.session.remove()
        target.dispose()


def test_project_impact_sibling_has_no_right_to_issued_or_finished_quantity(engineering_case):
    from tests.test_engineering_chain_20261213 import _case, _release, _stock

    client, root, body, ids = _case(engineering_case, 2)
    _stock(engineering_case[1])
    _release(client, ids)
    first, second = ids
    other = _post(client, root + f'/save?work_order={second}', dict(
        mode='replace', items=[dict(code='RETRY', quantity=2)]), 'sibling')
    rid = _post(client, root + '/requisition', body, 'sibling-issue')['id']
    _post(client, f'/requisition/{rid}/complete', {}, 'sibling-post')
    done = _post(client, f'/work_order/{first}/create_finished_in', dict(quantity=2), 'sibling-finish')
    _post(client, f"/in_order/{done['id']}/complete?force=1", {}, 'sibling-receive')
    candidate = _candidate(other['id'], 3)
    response = client.post(root + f'/preview?work_order={second}', json=candidate)
    assert response.status_code == 200 and 'impact' in response.json
    impact = response.json['impact']
    assert impact['work_order_id'] == second and impact['version'] == 2
    assert impact['rows'][0]['net'] == impact['finish']['completed'] == 0
    assert not impact['rows'][0]['documents'] and '净领' in impact['finish']['message']
    result = _post(client, root + f'/save?work_order={second}', response.json['payload'], 'sibling-edit')
    assert result['number'] == 3
    with w.app.app_context():
        assert ProjectBOMRevision.query.filter_by(work_order_id=first).one().id == body['revision_id']
        assert w.db.session.get(WorkOrder, first).completed_quantity == 2
        assert w.db.session.get(w.ProductionRequisition, rid).status == 'completed'


def test_impact_many_rows_and_material_switch(engineering_case, record_property):
    from time import perf_counter
    from sqlalchemy import event

    client, root, rev, _, _ = _plan(engineering_case)
    with w.app.app_context():
        unit = w.db.session.get(w.Material, engineering_case[1][3]).unit_id
        codes = [f'IMPACT-{n:03}' for n in range(130)]
        w.db.session.add_all([w.Material(code=code, name=code, unit_id=unit) for code in codes])
        w.db.session.commit()
        engine = w.db.engine
    second = _post(client, root + '/publish', _sheet(rev), 'impact-switch')
    payload = _sheet(second['id'])
    payload['rows'][0]['code'] = codes[0]
    row = payload['rows'][0]
    payload['rows'].extend(dict(row, id=code, code=code) for code in codes[1:])
    calls = []

    def count(_conn, _cursor, query, *_args):
        calls.append(query.split()[0].upper())

    event.listen(engine, 'before_cursor_execute', count)
    start = perf_counter()
    try:
        response = client.post(root + '/impact', json=payload)
    finally:
        event.remove(engine, 'before_cursor_execute', count)
    elapsed = perf_counter() - start
    assert response.status_code == 200
    impact = response.json['impact']
    assert len(impact['rows']) == 131 and sum(row['after'] for row in impact['rows']) == 655
    switch = next(item for item in impact['sources'] if item['id'] == 'A')
    assert switch['kind'] == '换料' and switch['before']['code'] == 'RETRY' and switch['after']['code'] == codes[0]
    assert not {'UPDATE', 'DELETE', 'INSERT'}.intersection(calls)
    assert len(calls) < 120
    record_property('impact_131_elapsed_ms', round(elapsed * 1000, 2))
    record_property('impact_131_queries', len(calls))
