"""母子工单实单分工、分仓现货与轻 MRP 单据流转。"""
import json

import pytest
import app as w
from models import MrpRun, PurchaseRequest, WorkOrder
from tests.test_project_equipment_http import _post
from tests.test_web_document_idempotency import receipt_case


@pytest.fixture
def assembly(receipt_case):
    client, data = receipt_case
    with w.app.app_context():
        unit = w.Unit(code='EA', name='件')
        remote = w.Warehouse(code='OTHER', name='外仓', status='active')
        w.db.session.add_all([unit, remote])
        w.db.session.flush()
        parts = {code: w.Material(code=code, name=code, unit_id=unit.id, stock=0, status='active')
                 for code in ('P', 'S', 'R', 'T')}
        boms = {code: w.BOM(bom_no=f'BOM-{code}', product_code=code, product_name=code, status='active')
                for code in ('P', 'S')}
        w.db.session.add_all([*parts.values(), *boms.values()])
        w.db.session.flush()
        for parent, part, qty in [('P', 'S', 1), ('S', 'R', 2)]:
            w.db.session.add(w.BOMItem(bom_id=boms[parent].id, material_id=parts[part].id,
                                       unit_id=unit.id, quantity=qty))
        w.db.session.commit()
        ids = {code: part.id for code, part in parts.items()}
        ids.update({f'bom_{code}': bom.id for code, bom in boms.items()})
        ids.update(warehouse=data['warehouse_id'], remote=remote.id, unit=unit.id)
    return client, ids


def _open(assembly, product='P', quantity=10, *, key='main', **release):
    client, ids = assembly
    doc = _post(client, '/work_order/add', dict(
        material_id=ids[product], bom_id=ids[f'bom_{product}'], planned_quantity=quantity,
        issue_warehouse_id=ids['warehouse'], receipt_warehouse_id=ids['warehouse']), key)
    _post(client, f"/work_order/{doc['id']}/release", release, f'{key}-release')
    return doc['id']


def _child(assembly, parent, quantity, *, release=True):
    client, ids = assembly
    payload = dict(items=[dict(material_id=ids['S'], quantity=quantity)])
    root = f'/work_order/{parent}/create_child_work_order'
    created = _post(client, root, payload, 'child')
    assert _post(client, root, payload, 'child') == created
    child = created['child_work_orders'][0]['id']
    if release:
        _post(client, f'/work_order/{child}/release', {}, 'child-release')
    return child


def _run(assembly, selected, *, scope='work_order', **options):
    client, ids = assembly
    # 重算是新的业务请求，避免相同幂等键重放上一批或触发冲突。
    with w.app.app_context():
        key = f'calc-{MrpRun.query.count() + 1}'
    result = _post(client, '/mrp/run', dict(scope_type=scope, warehouse_id=ids['warehouse'],
                                            work_order_ids=selected, **options), key)
    with w.app.app_context():
        run = w.db.session.get(MrpRun, result['id'])
        return run.id, {row.material_id: dict(id=row.id, gross=row.gross_requirement,
                                             net=row.net_requirement, suggested=row.suggested_qty,
                                             sources=json.loads(row.source_breakdown_json))
                        for row in run.items}


def _plan(wid):
    with w.app.app_context():
        return {line.material_id: line.planned_qty for line in w.db.session.get(WorkOrder, wid).materials
                if line.planned_qty}


def _stock(assembly, code, qty, *, warehouse='warehouse'):
    client, ids = assembly
    key = f'stock-{code}-{warehouse}'
    saved = _post(client, '/in_order/add', dict(order_id='None', business_type='其他入库',
                  warehouse_id=ids[warehouse], items=[dict(code=code, quantity=qty, price=1)]), key)
    _post(client, f"/in_order/{saved['id']}/complete", {}, key + '-complete')


@pytest.mark.parametrize('scope', ['work_order', 'mixed'])
@pytest.mark.parametrize('share,extra', [(0, 0), (10, 0), (6, 0), (6, 3)])
def test_mrp_counts_only_the_assigned_branch_once(assembly, share, extra, scope):
    client, ids = assembly
    parent = _open(assembly)
    orders = [parent]
    expected = {parent: (10 - share) * 2} if share != 10 else {}
    if share:
        child = _child(assembly, parent, share)
        orders.append(child)
        expected[child] = share * 2
    if extra:
        independent = _open(assembly, 'S', extra, key='independent')
        orders.append(independent)
        expected[independent] = extra * 2
    run, results = _run(assembly, orders, scope=scope)
    raw = results[ids['R']]
    assert raw['gross'] == raw['net'] == raw['suggested'] == 20 + extra * 2
    assert {row['source_id']: row['qty'] for row in raw['sources']} == expected
    if share:
        assert results[ids['S']]['net'] == share
        assert results[ids['S']]['suggested'] == 0
    with w.app.app_context():
        assert w.StockTransaction.query.count() == 0
    path = f'/mrp/{run}/push_purchase_request'
    payload = dict(items=[dict(item_id=raw['id'], quantity=raw['suggested'])])
    saved = _post(client, path, payload, 'pr')
    assert _post(client, path, payload, 'pr') == saved
    assert client.post(path, json=payload).status_code == 400
    with w.app.app_context():
        assert PurchaseRequest.query.one().items[0].quantity == 20 + extra * 2


def test_existing_subassembly_is_used_only_in_issue_warehouse(assembly):
    client, ids = assembly
    _stock(assembly, 'S', 4)
    _stock(assembly, 'S', 18, warehouse='remote')
    query = dict(sets=10, warehouse_id=ids['warehouse'])
    kit = client.get(f"/api/bom/{ids['bom_P']}/kitting", query_string=query)
    assert {i['material_id']: i['required_qty'] for i in kit.json['items']} == {ids['S']: 4, ids['R']: 12}
    parent = _open(assembly, prefer_stock=True)
    assert _plan(parent) == {ids['S']: 4, ids['R']: 12}
    assert _run(assembly, [parent])[1][ids['R']]['gross'] == 12
    over = client.post(f'/work_order/{parent}/create_child_work_order',
                       json=dict(items=[dict(material_id=ids['S'], quantity=7)]))
    assert over.status_code == 400
    child = _child(assembly, parent, 6)
    assert _plan(parent) == {ids['S']: 10}
    assert _plan(child) == {ids['R']: 12}
    _, result = _run(assembly, [parent, child])
    assert result[ids['R']]['gross'] == 12
    assert result[ids['S']]['net'] == 6
    assert result[ids['S']]['suggested'] == 0
    other = _open(assembly, key='second', prefer_stock=True)
    assert _plan(other) == {ids['R']: 20}


def test_assignment_released_on_close_and_restored_on_reopen(assembly):
    client, ids = assembly
    parent = _open(assembly)
    child = _child(assembly, parent, 6)
    assert _plan(parent) == {ids['R']: 8, ids['S']: 6}
    _post(client, f'/work_order/{child}/close', {'reason': '取消本批半成品'}, 'close')
    assert _plan(parent) == {ids['R']: 20}
    _post(client, f'/work_order/{child}/reopen', {}, 'reopen')
    assert _plan(parent) == {ids['R']: 8, ids['S']: 6}
    assert _run(assembly, [parent, child])[1][ids['R']]['gross'] == 20


def test_shared_leaf_and_frozen_branch_survive_live_bom_edits(assembly):
    client, ids = assembly
    with w.app.app_context():
        w.db.session.add(w.BOMItem(bom_id=ids['bom_P'], material_id=ids['R'], unit_id=ids['unit'], quantity=1))
        w.BOMItem.query.filter_by(bom_id=ids['bom_S']).one().scrap_rate = .05
        w.db.session.commit()
    parent = _open(assembly)
    with w.app.app_context():
        w.BOMItem.query.filter_by(bom_id=ids['bom_S']).one().quantity = 7
        w.db.session.commit()
    child = _child(assembly, parent, 6)
    assert _plan(child) == {ids['R']: 12.6}
    assert _plan(parent) == {ids['R']: 18.4, ids['S']: 6}
    _, result = _run(assembly, [parent, child])
    assert result[ids['R']]['gross'] == 31
    assert client.get(f'/work_order/{parent}/print').status_code == 200


def test_child_draft_reservation_deleted_without_stock_movement(assembly):
    client, ids = assembly
    parent = _open(assembly)
    child = _child(assembly, parent, 6, release=False)
    assert _run(assembly, [parent, child])[1][ids['R']]['gross'] == 20
    _post(client, f'/work_order/{child}/delete', {}, 'child-delete')
    assert _plan(parent) == {ids['R']: 20}
    with w.app.app_context():
        assert w.StockTransaction.query.count() == 0


def test_transfer_rejects_pending_parent_issue(assembly):
    client, ids = assembly
    parent = _open(assembly)
    _post(client, f'/work_order/{parent}/create_requisition', {}, 'parent-pending')
    result = client.post(f'/work_order/{parent}/create_child_work_order', json={})
    assert result.status_code == 409 and '领料' in result.json['msg']
    assert _plan(parent) == {ids['R']: 20}
    with w.app.app_context():
        assert WorkOrder.query.count() == 1


def test_parent_child_actual_issue_return_and_partial_finish(assembly):
    from services.stock_primitives import get_warehouse_stock_quantities
    client, ids = assembly
    _stock(assembly, 'R', 20)
    parent = _open(assembly)
    child = _child(assembly, parent, 6)
    for wid, qty in [(parent, 8), (child, 12)]:
        path = f'/work_order/{wid}/create_requisition'
        req = _post(client, path, dict(items=[dict(material_id=ids['R'], quantity=qty)]), f'issue-{wid}')
        _post(client, f"/requisition/{req['id']}/complete", {}, f'issue-post-{wid}')
        ret = _post(client, f'/work_order/{wid}/create_return_in',
                    dict(items=[dict(material_id=ids['R'], quantity=2)]), f'return-{wid}')
        _post(client, f"/in_order/{ret['id']}/complete", {}, f'return-post-{wid}')
    done = _post(client, f'/work_order/{child}/create_finished_in', dict(quantity=3), 'finish')
    _post(client, f"/in_order/{done['id']}/complete?force=1", {}, 'finish-post')
    _, result = _run(assembly, [parent, child])
    assert result[ids['R']]['gross'] == 4 and result[ids['R']]['net'] == 0
    assert result[ids['S']]['net'] == 3 and result[ids['S']]['suggested'] == 0
    with w.app.app_context():
        balances = get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, ids['warehouse']))
        for code, amount in [('R', 4), ('S', 3)]:
            mid = ids[code]
            assert balances[mid] == w.db.session.get(w.Material, mid).stock == amount
            assert sum(t.quantity for t in w.StockTransaction.query.filter_by(material_id=mid)) == amount


def test_legacy_and_independent_links_are_not_inferred(assembly):
    client, ids = assembly
    parent = _open(assembly)
    with w.app.app_context():
        old = w.db.session.get(WorkOrder, parent)
        old.bom_snapshot = None
        w.db.session.commit()
    independent = _post(client, '/work_order/add', dict(
        material_id=ids['S'], bom_id=ids['bom_S'], planned_quantity=4,
        parent_work_order_id=parent, issue_warehouse_id=ids['warehouse'],
        receipt_warehouse_id=ids['warehouse']), 'manual')['id']
    _post(client, f'/work_order/{independent}/release', {}, 'manual-release')
    _, result = _run(assembly, [parent, independent])
    assert result[ids['R']]['gross'] == 28
    assert client.post(f'/work_order/{parent}/create_child_work_order', json={}).status_code == 409
    assert _plan(parent) == {ids['R']: 20}


def test_three_levels_stock_and_child_plan(assembly):
    client, ids = assembly
    with w.app.app_context():
        third = w.BOM(bom_no='BOM-T', product_code='T', product_name='T', status='active')
        w.db.session.add(third)
        w.db.session.flush()
        w.BOMItem.query.filter_by(bom_id=ids['bom_S']).one().material_id = ids['T']
        w.db.session.add(w.BOMItem(bom_id=third.id, material_id=ids['R'], unit_id=ids['unit'], quantity=3))
        w.db.session.commit()
    _stock(assembly, 'S', 4)
    _stock(assembly, 'T', 2)
    parent = _open(assembly, prefer_stock=True)
    assert _plan(parent) == {ids['S']: 4, ids['T']: 2, ids['R']: 30}
    child = _child(assembly, parent, 6)
    saved = _post(client, f'/work_order/{child}/create_child_work_order', {}, 'grandchild')
    grandchild = saved['child_work_orders'][0]['id']
    _post(client, f'/work_order/{grandchild}/release', {}, 'grandchild-release')
    assert _plan(parent) == {ids['S']: 10}
    assert _plan(child) == {ids['T']: 12}
    assert _plan(grandchild) == {ids['R']: 30}
    _, result = _run(assembly, [parent, child, grandchild])
    assert result[ids['R']]['gross'] == 30
    assert result[ids['T']]['suggested'] == result[ids['S']]['suggested'] == 0


def test_purchase_request_already_covers_transferred_branch(assembly):
    client, ids = assembly
    parent = _open(assembly)
    run, before = _run(assembly, [parent])
    raw = before[ids['R']]
    assert raw['suggested'] == 20
    earlier, stale = _run(assembly, [parent])
    assert earlier != run
    requested = dict(items=[dict(item_id=raw['id'], quantity=12)])
    _post(client, f'/mrp/{run}/push_purchase_request', requested, 'reserved')
    child = _child(assembly, parent, 6)
    _, after = _run(assembly, [parent, child])
    assert after[ids['R']]['net'] == 20
    assert after[ids['R']]['suggested'] == 8
    second = client.post(f'/mrp/{earlier}/push_purchase_request',
                         json=dict(items=[dict(item_id=stale[ids['R']]['id'], quantity=20)]))
    assert second.status_code == 409 and '请购' in second.json['msg']
    independent = _open(assembly, 'S', 3, key='stock-order')
    _, separate = _run(assembly, [independent], include_allocations=False)
    assert separate[ids['R']]['suggested'] == 6
    with w.app.app_context():
        assert PurchaseRequest.query.count() == 1


def test_assignment_schema_upgrade_preserves_old_work_order():
    import sqlite3
    from schema_upgrade import apply_schema_upgrade, load_schema_models, plan_schema_upgrade

    db = sqlite3.connect(':memory:')
    try:
        metadata = load_schema_models()
        apply_schema_upgrade(db, metadata)
        fields = {r[1] for r in db.execute('PRAGMA table_info(work_order)')}
        assert 'bom_snapshot' in fields
        db.execute('ALTER TABLE work_order DROP COLUMN bom_snapshot')
        db.execute('INSERT INTO work_order (id,work_order_no,material_id,planned_quantity,'
                   'issue_warehouse_id,receipt_warehouse_id) VALUES (1,?,1,10,1,1)', ('old',))
        db.commit()
        assert apply_schema_upgrade(db, metadata) == 1
        assert db.execute('SELECT work_order_no, planned_quantity, bom_snapshot FROM work_order').fetchone() == (
            'old', 10, None)
        assert plan_schema_upgrade(db, metadata) == {'statements': [], 'blocked': []}
    finally:
        db.close()


@pytest.mark.parametrize("condition", ["循环", "多份启用"])
def test_full_stock_does_not_hide_invalid_bom(assembly, condition):
    client, ids = assembly
    _stock(assembly, 'S', 10)
    with w.app.app_context():
        if condition == '循环':
            w.BOMItem.query.filter_by(bom_id=ids['bom_S']).one().material_id = ids['P']
        else:
            w.db.session.add(w.BOM(bom_no='BOM-S-2', product_code='S', product_name='S', status='active'))
        w.db.session.commit()
    saved = _post(client, '/work_order/add', dict(material_id=ids['P'], bom_id=ids['bom_P'], planned_quantity=10,
                  issue_warehouse_id=ids['warehouse'], receipt_warehouse_id=ids['warehouse']), 'draft')
    result = client.post(f"/work_order/{saved['id']}/release", json=dict(prefer_stock=True))
    assert result.status_code == 400 and condition in result.json['msg']
    assert _plan(saved['id']) == {}


@pytest.mark.parametrize('invalid', ('missing', 'duplicate'))
def test_unproven_branch_does_not_change_execution(assembly, invalid):
    client, ids = assembly
    parent = _open(assembly)
    with w.app.app_context():
        order = w.db.session.get(WorkOrder, parent)
        row = dict(order.bom_snapshot['branches'][0])
        if invalid == 'missing':
            del row['bom_item_id']
            rows = [row]
        else:
            rows = [row, dict(row, material_id=ids['T'])]
        order.bom_snapshot = dict(branches=rows)
        w.db.session.commit()
    response = client.get(f'/work_order/{parent}')
    assert response.status_code == 200 and '冻结来源行' in response.get_data(as_text=True)
    assert client.post(f'/work_order/{parent}/create_child_work_order', json={}).status_code == 409
    assert _plan(parent) == {ids['R']: 20}


def test_existing_purchase_order_only_reduces_net_by_eligible_arrivals(assembly):
    from datetime import date, timedelta
    client, ids = assembly
    parent = _open(assembly)
    with w.app.app_context():
        w.db.session.get(WorkOrder, parent).planned_start_date = date.today() + timedelta(days=2)
        w.db.session.commit()
    run, before = _run(assembly, [parent])
    _post(client, f'/mrp/{run}/push_purchase_request',
          dict(items=[dict(item_id=before[ids['R']]['id'], quantity=12)]), 'reserve')
    child = _child(assembly, parent, 6)
    with w.app.app_context():
        request = PurchaseRequest.query.one()
        request.status = 'approved'
        vendor = w.Supplier(code='VENDOR', name='测试供应商')
        w.db.session.add(vendor)
        w.db.session.flush()
        po = w.PurchaseOrder(order_no='PUR-R', supplier_id=vendor.id, status='pending', purchase_request_id=request.id)
        w.db.session.add(po)
        w.db.session.flush()
        line = w.PurchaseOrderItem(purchase_order_id=po.id, material_id=ids['R'], quantity=8, price=1,
                                   purchase_request_item_id=request.items[0].id)
        w.db.session.add(line)
        w.db.session.commit()
        oid, lid = po.id, line.id

    def check(net):
        raw = _run(assembly, [parent, child])[1][ids['R']]
        assert raw['net'] == net and raw['suggested'] == 8, raw

    check(20)
    with w.app.app_context():
        line = w.db.session.get(w.PurchaseOrderItem, lid)
        line.confirmed_warehouse_id = ids['warehouse']
        line.confirmed_receipt_date = date.today() + timedelta(days=3)
        line.confirmed_receipt_quantity = 6
        line.confirmed_receipt_base_qty = 0
        w.db.session.commit()
    check(20)
    with w.app.app_context():
        w.db.session.get(w.PurchaseOrderItem, lid).confirmed_receipt_date = date.today() + timedelta(days=1)
        w.db.session.commit()
    check(14)
    receipt = _post(client, f'/purchase_order/{oid}/create_in_order',
                    dict(warehouse_id=ids['warehouse'], items=[dict(item_id=lid, quantity=2)]), 'receipt')
    check(14)
    _post(client, f"/in_order/{receipt['id']}/complete?force=1", {}, 'receipt-complete')
    check(14)
    _post(client, f"/in_order/{receipt['id']}/revert", {}, 'receipt-revert')
    check(14)


def test_assigned_child_can_only_undo_unconsumed_quantity(assembly):
    client, ids = assembly
    _stock(assembly, 'R', 20)
    parent = _open(assembly)
    child = _child(assembly, parent, 6)
    issue = _post(client, f'/work_order/{child}/create_requisition', {}, 'issue-child')
    _post(client, f"/requisition/{issue['id']}/complete", {}, 'complete-child')
    receipt = _post(client, f'/work_order/{child}/create_finished_in', dict(quantity=3), 'receive-three')
    _post(client, f"/in_order/{receipt['id']}/complete?force=1", {}, 'receive-done')
    close = f'/work_order/{child}/close'
    response = client.post(close, json=dict(reason='本批仅完成三件'))
    assert response.status_code == 409 and '退料' in response.json['msg']
    assert _plan(parent) == {ids['R']: 8, ids['S']: 6}
    returned = _post(client, f'/work_order/{child}/create_return_in',
                     dict(items=[dict(material_id=ids['R'], quantity=6)]), 'return-six')
    _post(client, f"/in_order/{returned['id']}/complete", {}, 'return-six-done')
    _post(client, close, dict(reason='本批仅完成三件'), 'close-three')
    assert _plan(parent) == {ids['R']: 14, ids['S']: 3}
    _post(client, f'/work_order/{child}/reopen', {}, 'reopen-three')
    assert _plan(parent) == {ids['R']: 8, ids['S']: 6}
    assert _run(assembly, [parent, child])[1][ids['R']]['gross'] == 14


def test_confirmed_child_supply_is_specific_to_its_parent(assembly):
    from datetime import date, timedelta
    from models import WorkOrderMaterial

    _, ids = assembly
    parent = _open(assembly)
    child = _child(assembly, parent, 6)
    with w.app.app_context():
        w.db.session.get(WorkOrder, parent).planned_start_date = date.today() + timedelta(days=3)
        other = WorkOrder(work_order_no='WO-OTHER', status='released', material_id=ids['T'], planned_quantity=5,
                          issue_warehouse_id=ids['warehouse'], receipt_warehouse_id=ids['warehouse'],
                          planned_start_date=date.today() + timedelta(days=2))
        other.materials.append(WorkOrderMaterial(material_id=ids['S'], planned_qty=5, per_unit_qty=1))
        w.db.session.add(other)
        w.db.session.commit()
        selected = [other.id, parent, child]
    unconfirmed = _run(assembly, selected)[1][ids['S']]
    assert unconfirmed['net'] == 11 and unconfirmed['suggested'] == 5
    due = (date.today() + timedelta(days=1)).isoformat()
    confirmed = _run(assembly, selected, supply_dates={f'wo:{child}': due})[1][ids['S']]
    assert confirmed['net'] == confirmed['suggested'] == 5
    assert {s['source_id']: s['net_qty'] for s in confirmed['sources']} == {parent: 0, selected[0]: 5}


def test_second_product_kitting_cannot_reuse_frozen_stock(assembly):
    client, ids = assembly
    _stock(assembly, 'S', 4)
    _stock(assembly, 'R', 32)
    parent = _open(assembly, prefer_stock=True)
    assert _plan(parent) == {ids['S']: 4, ids['R']: 12}
    with w.app.app_context():
        next_bom = w.BOM(bom_no='BOM-T', product_code='T', product_name='T', status='active')
        w.db.session.add(next_bom)
        w.db.session.flush()
        w.db.session.add(w.BOMItem(bom_id=next_bom.id, material_id=ids['S'], unit_id=ids['unit'], quantity=1))
        w.db.session.commit()
        ids['bom_T'] = next_bom.id
    query = dict(sets=10, warehouse_id=ids['warehouse'])
    response = client.get(f"/api/bom/{ids['bom_T']}/kitting", query_string=query)
    assert response.status_code == 200
    rows = response.json['items']
    assert {r['material_id']: r['required_qty'] for r in rows} == {ids['R']: 20}
    assert rows[0]['warehouse_stock'] == 32 and rows[0]['available_stock'] == 20
    assert rows[0]['committed_qty'] == 0 and rows[0]['work_order_qty'] == 12
    other = _open(assembly, 'T', prefer_stock=True, key='other-product')
    assert _plan(other) == {ids['R']: 20}
    assert _run(assembly, [parent, other])[1][ids['R']]['gross'] == 32


@pytest.mark.parametrize('action', ['assign', 'request'])
def test_only_one_operator_can_claim_same_branch(assembly, action, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import create_engine

    _, ids = assembly
    parent = _open(assembly)
    batches = [_run(assembly, [parent]), _run(assembly, [parent])] if action == 'request' else []
    engine = create_engine('sqlite:///' + str(tmp_path / 'mrp.db'), connect_args={'timeout': 15})
    with w.app.app_context():
        staff = [w.User(username=f'branch-{role}', role=role, password_hash='unused', must_change_password=False)
                 for role in ('production', 'warehouse')]
        w.db.session.add_all(staff)
        w.db.session.commit()
        users = [operator.id for operator in staff]
        w.db.session.remove()
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
        with w.db.engine.connect() as source, engine.connect() as target:
            source.connection.driver_connection.backup(target.connection.driver_connection)
        monkeypatch.setitem(w.db.engines, None, engine)
    try:
        guard = Barrier(2)

        def claim(index):
            client = w.app.test_client()
            with client.session_transaction() as session:
                session['_user_id'], session['_fresh'] = str(users[index]), True
            headers = {'X-Idempotency-Key': f'claim-{index}'}
            if action == 'request':
                batch, rows = batches[index]
                path = f'/mrp/{batch}/push_purchase_request'
                payload = dict(items=[dict(item_id=rows[ids['R']]['id'], quantity=20)])
            else:
                path = f'/work_order/{parent}/create_child_work_order'
                payload = dict(items=[dict(material_id=ids['S'], quantity=10)])
            guard.wait(timeout=15)
            return client.post(path, json=payload, headers=headers)

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(claim, (0, 1)))
        assert sorted(r.status_code for r in replies) == [200, 409 if action == 'request' else 400], [
            r.json for r in replies]
        with w.app.app_context():
            if action == 'request':
                assert PurchaseRequest.query.one().items[0].quantity == 20
            else:
                assert WorkOrder.query.filter_by(parent_work_order_id=parent).one().planned_quantity == 10
                assert _plan(parent) == {ids['S']: 10}
            assert w.StockTransaction.query.count() == 0
    finally:
        with w.app.app_context():
            w.db.session.remove()
        engine.dispose()


def test_dated_subcontract_and_child_cover_once(assembly):
    from datetime import date, timedelta
    from models import SubcontractItem, SubcontractOrder

    _, ids = assembly
    parent = _open(assembly)
    child = _child(assembly, parent, 6)
    with w.app.app_context():
        w.db.session.get(WorkOrder, parent).planned_start_date = date.today() + timedelta(days=3)
        wh = w.db.session.get(w.Warehouse, ids['warehouse'])
        order = SubcontractOrder(order_no='SC-R', warehouse=wh.name, status='processing')
        order.items.append(SubcontractItem(material_id=ids['R'], quantity=3))
        w.db.session.add(order)
        w.db.session.commit()
        sc_id = order.id
    due = (date.today() + timedelta(days=1)).isoformat()
    _, unconfirmed = _run(assembly, [parent, child])
    assert unconfirmed[ids['R']]['net'] == 20
    assert unconfirmed[ids['S']]['net'] == 6
    assert unconfirmed[ids['S']]['suggested'] == 0
    _, confirmed = _run(assembly, [parent, child], supply_dates={f'sc:{sc_id}': due, f'wo:{child}': due})
    assert confirmed[ids['R']]['gross'] == 20
    assert confirmed[ids['R']]['net'] == confirmed[ids['R']]['suggested'] == 17
    assert confirmed[ids['S']]['net'] == confirmed[ids['S']]['suggested'] == 0


def test_single_warehouse_mrp_request_is_visible_to_followup(assembly):
    from services.purchase_execution import unplaced_request_quantities
    from services.purchase_followup import work_order_purchase_followup

    client, ids = assembly
    parent = _open(assembly)
    run, before = _run(assembly, [parent])
    _post(client, f'/mrp/{run}/push_purchase_request',
          dict(items=[dict(item_id=before[ids['R']]['id'], quantity=12)]), 'pr-warehouse')
    with w.app.app_context():
        wh = w.db.session.get(w.Warehouse, ids['warehouse'])
        remote = w.db.session.get(w.Warehouse, ids['remote'])
        assert unplaced_request_quantities([ids['R']], wh) == {ids['R']: 12}
        assert unplaced_request_quantities([ids['R']], remote) == {}
        assert unplaced_request_quantities([ids['R']], None) == {ids['R']: 12}
        need, = work_order_purchase_followup(wh)
        assert (need['unplaced_quantity'], need['arrival_quantity'], need['shortage']) == (12, 0, 20)


def test_split_preserves_two_decimal_material_total(assembly):
    client, ids = assembly
    with w.app.app_context():
        line = w.BOMItem.query.filter_by(bom_id=ids['bom_S']).one()
        line.quantity = .05
        line.scrap_rate = .10
        w.db.session.commit()
    parent = _open(assembly)
    assert _plan(parent) == {ids['R']: .55}
    child = _child(assembly, parent, 5)
    assert _plan(child) == {ids['R']: .28}
    assert _plan(parent) == {ids['S']: 5, ids['R']: .27}
    other = _post(client, f'/work_order/{parent}/create_child_work_order', {}, 'second')
    next_id = other['child_work_orders'][0]['id']
    assert _plan(next_id) == {ids['R']: .27}
    assert _plan(parent) == {ids['S']: 10}
    assert _run(assembly, [parent, child, next_id])[1][ids['R']]['gross'] == .55
    _post(client, f'/work_order/{next_id}/delete', {}, 'undo-second')
    assert _plan(parent) == {ids['S']: 5, ids['R']: .27}
    _post(client, f'/work_order/{child}/close', {'reason': '撤销首批'}, 'undo-first')
    assert _plan(parent) == {ids['R']: .55}
