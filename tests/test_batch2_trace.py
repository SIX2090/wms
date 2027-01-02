"""库存过账与逐行证据必须同成同败。用真实单据走过账和撤回。"""
import json
import sqlite3

import pytest
import sqlalchemy as sa

import app as w
from db import db
from services.warehouse_stock_service import apply_stock_delta
from tests.document_revision_client import document_post
from tests.test_bug_2026_09_13_002_warehouse_deductions import scene  # noqa: F401
from tests.test_sales_outbound_source_guard_20261126 import sales_guard_case  # noqa: F401
from tests.test_stocktake_adjustment_controls import _count


def _receipt(ids, quantities=(3, 3), *, number='TR-IN', mid=None):
    wh = db.session.get(w.Warehouse, ids['wh_a'])
    if not mid:
        unit_id = db.session.get(w.Material, ids['mat']).unit_id
        material = w.Material(code='TR-M', name='同料分工程', stock=0, price=1, unit_id=unit_id)
        db.session.add(material)
        db.session.flush()
        mid = material.id
    supplier = w.Supplier(code=number + '-S', name=number + '供应商')
    db.session.add(supplier)
    db.session.flush()
    order = w.InOrder(order_no=number, status='pending', business_type='采购入库',
                      warehouse=wh.name, supplier_id=supplier.id, operator_id=ids['admin'])
    db.session.add(order)
    db.session.flush()
    items = [w.InOrderItem(in_order_id=order.id, material_id=mid, quantity=q, price=1, amount=q,
                           contract_no='HT-' + suffix, project_name='工程' + suffix)
             for q, suffix in zip(quantities, '甲乙'[:len(quantities)], strict=True)]
    db.session.add_all(items)
    db.session.commit()
    return order.id, mid, [item.id for item in items]


def _post(client, path, **data):
    response = document_post(client, path, json=data)
    assert response.status_code == 200 and response.json['status'] == 'success', response.json
    return response.json


def _balance(mid, ids, left, right=0):
    assert db.session.get(w.Material, mid).stock == left + right
    for key, amount in (('wh_a', left), ('wh_b', right)):
        wh = db.session.get(w.Warehouse, ids[key])
        assert w.get_warehouse_stock_quantities(wh).get(mid, 0) == amount
        assert sum(m.quantity for m in w.StockTransaction.query.filter_by(material_id=mid, warehouse_id=wh.id)) == amount


def _traces(mid):
    assert 'stock_transaction_trace' in db.metadata.tables, '库存流水缺少过账行、原流水和带符号分摊量'
    from models.inventory import StockTransactionTrace as Trace
    movements = w.StockTransaction.query.filter_by(material_id=mid).order_by(w.StockTransaction.id).all()
    rows = Trace.query.filter(Trace.transaction_id.in_(m.id for m in movements)).order_by(Trace.id).all()
    for movement in movements:
        parts = [t for t in rows if t.transaction_id == movement.id]
        assert parts and all(t.document_type == movement.reference_type for t in parts)
        assert sum(t.quantity for t in parts) == pytest.approx(movement.quantity, rel=0, abs=1e-12)
    return rows


def test_equal_lines_return_only_first_engineering_project(sales_guard_case):
    client, ids = sales_guard_case
    with w.app.app_context():
        oid, mid, (a, b) = _receipt(ids)
    _post(client, f'/in_order/{oid}/complete?force=1')
    with w.app.app_context():
        _balance(mid, ids, 6)
        source = db.session.get(w.InOrder, oid)
        out = w.OutOrder(order_no='TR-RETURN', status='pending', business_type='采购退货出库',
                         warehouse=source.warehouse, supplier_id=source.supplier_id, customer=source.supplier.name,
                         source_in_order_id=oid, source_in_order_no=source.order_no,
                         purchase_return_disposition='terminate', operator_id=ids['admin'])
        db.session.add(out)
        db.session.flush()
        line = w.OutOrderItem(out_order_id=out.id, material_id=mid, quantity=3, price=1, amount=3,
                              source_in_order_item_id=a)
        db.session.add(line)
        db.session.commit()
        out_id, returned = out.id, line.id
    _post(client, f'/out_order/{out_id}/complete?force=1')
    with w.app.app_context():
        _balance(mid, ids, 3)
        traces = _traces(mid)
        assert {(t.line_id, t.contract_no, t.project_name, t.quantity) for t in traces[:2]} == {
            (a, 'HT-甲', '工程甲', 3), (b, 'HT-乙', '工程乙', 3)}
        t = traces[2]
        assert (t.line_id, t.source_type, t.source_id, t.source_no, t.source_line_id, t.quantity) == (
            returned, 'in_order', oid, 'TR-IN', a, -3)
        assert t.sources[0]['quantity'] == -3 and t.sources[0]['created_at'] == t.source_created_at.isoformat()
        assert {p: sum(t.quantity for t in traces if t.project_name == p) for p in ('工程甲', '工程乙')} == {
            '工程甲': 0, '工程乙': 3}


def test_reversal_repost_and_replay_keep_original_identity(sales_guard_case):
    client, ids = sales_guard_case
    with w.app.app_context():
        oid, mid, lines = _receipt(ids)
    for action, expected in (('complete?force=1', 6), ('revert', 0), ('complete?force=1', 6)):
        path = f'/in_order/{oid}/{action}'
        _post(client, path)
        repeated = document_post(client, path, json={})
        assert repeated.status_code in (400, 409) or repeated.json['status'] == 'error'
        with w.app.app_context():
            _balance(mid, ids, expected)
    with w.app.app_context():
        rows = _traces(mid)
        assert len(rows) == 6
        for line in lines:
            first, back, again = [t for t in rows if t.line_id == line]
            assert [(t.event, t.quantity) for t in (first, back, again)] == [
                ('post', 3), ('reversal', -3), ('repost', 3)]
            assert back.original_transaction_id == first.transaction_id != again.transaction_id
            assert again.original_transaction_id is None


def test_completed_corrections_snapshot_and_rollback(sales_guard_case):
    client, ids = sales_guard_case
    with w.app.app_context():
        oid, mid, (a, b) = _receipt(ids)
    _post(client, f'/in_order/{oid}/complete?force=1')
    update = f'/in_order/{oid}/update_completed'
    invalid = document_post(client, update, json={'items': [{'id': a, 'quantity': 10, 'price': 1}]})
    assert invalid.json['status'] == 'error' and '原因' in invalid.json['msg']
    with w.app.app_context():
        _balance(mid, ids, 6)
        db.session.get(w.InOrderItem, a).project_name = '变更后的名称'
        db.session.commit()
    _post(client, update, reason='按原凭证复核', deleted_items=[a], items=[])
    with w.app.app_context():
        _balance(mid, ids, 3)
        rows = _traces(mid)
        assert len(rows) == 3
        first, back = [t for t in rows if t.line_id == a]
        assert first.project_name == back.project_name == '工程甲'
        assert back.event == 'correction' and back.original_transaction_id == first.transaction_id
        assert sum(t.quantity for t in rows if t.line_id == b) == 3


def test_archive_on_draft_delete_keeps_historical_evidence(sales_guard_case):
    client, ids = sales_guard_case
    with w.app.app_context():
        oid, mid, lines = _receipt(ids)
    for action in ('complete?force=1', 'revert', 'delete'):
        _post(client, f'/in_order/{oid}/{action}')
    with w.app.app_context():
        assert db.session.get(w.InOrder, oid) is None
        assert not w.StockTransaction.query.filter_by(material_id=mid).count()
        snapshot = json.loads(w.OperationAudit.query.filter_by(target_id=oid, operation='delete_in_order').one().old_data)
        assert len(snapshot['movements']) == 4
        assert len(snapshot.get('traces', [])) == 4, '删除凭证应一并留存原行/冲回明细'
        assert {row['line_id'] for row in snapshot['traces']} == set(lines)
        replacement, _, _ = _receipt(ids, number='TR-NEW', mid=mid)
    _post(client, f'/in_order/{replacement}/complete?force=1')
    with w.app.app_context():
        assert [(t.document_no, t.event) for t in _traces(mid)] == [('TR-NEW', 'post'), ('TR-NEW', 'post')]


def test_transfer_both_legs_reverse_matching_warehouse(sales_guard_case):
    client, ids = sales_guard_case
    with w.app.app_context():
        oid, mid, _ = _receipt(ids, (10,))
        a, b = (db.session.get(w.Warehouse, ids[key]) for key in ('wh_a', 'wh_b'))
        transfer = w.TransferOrder(transfer_no='TR-T', from_warehouse=a.name, to_warehouse=b.name,
                                   from_location='', to_location='', status='pending', operator_id=ids['admin'])
        db.session.add(transfer)
        db.session.flush()
        item = w.TransferOrderItem(transfer_order_id=transfer.id, material_id=mid, quantity=4,
                                   unit_id=db.session.get(w.Material, mid).unit_id)
        db.session.add(item)
        db.session.commit()
        tid, line = transfer.id, item.id
    _post(client, f'/in_order/{oid}/complete?force=1')
    _post(client, f'/transfer/{tid}/complete')
    with w.app.app_context():
        _balance(mid, ids, 6, 4)
    _post(client, f'/transfer/{tid}/revert')
    with w.app.app_context():
        _balance(mid, ids, 10)
        rows = [t for t in _traces(mid) if t.document_type == 'transfer']
        assert len(rows) == 4 and {t.line_id for t in rows} == {line}
        assert sum(t.quantity for t in rows) == 0
        for reversal in rows[2:]:
            original = db.session.get(w.StockTransaction, reversal.original_transaction_id)
            reverse = db.session.get(w.StockTransaction, reversal.transaction_id)
            assert reversal.event == 'reversal' and original.id in {t.transaction_id for t in rows[:2]}
            assert original.warehouse_id == reverse.warehouse_id and original.quantity == -reverse.quantity


def test_count_to_adjustment_keeps_all_cards_and_one_difference(scene):
    client, _, wh, material = scene
    cid = _count(client, wh, material, [{'actual_stock': 40}, {'actual_stock': 50}])
    _post(client, f'/check/{cid}/complete', post_differences=True)
    adj = w.AdjustmentOrder.query.one()
    assert material.stock == 90
    _post(client, f'/adjustment/{adj.id}/revert')
    assert material.stock == 100
    assert 'stock_transaction_trace' in db.metadata.tables, '盘点经调整入账后丢失逐行凭证'
    from models.inventory import StockTransactionTrace as Trace
    first, back = Trace.query.filter_by(document_type='adjustment', document_id=adj.id).order_by(Trace.id)
    assert first.line_id == back.line_id == adj.items[0].id
    assert first.quantity == -10 and back.quantity == 10 and back.original_transaction_id == first.transaction_id
    actual = {(s['type'], s['id'], s['line_id']) for s in first.sources}
    assert actual == {('check', cid, row.id) for row in db.session.get(w.InventoryCheck, cid).items}
    assert back.sources == first.sources


def test_signed_split_and_merged_allocations_with_location_stock(sales_guard_case):
    _, ids = sales_guard_case
    with w.app.test_request_context():
        w.set_system_setting('location_management_enabled', '1')
        oid, mid, (line,) = _receipt(ids, (6,))
        other, _, pair = _receipt(ids, number='TR-MERGE', mid=mid)
        mat = db.session.get(w.Material, mid)
        wh = db.session.get(w.Warehouse, ids['wh_a'])
        assert 'stock_transaction_trace' in db.metadata.tables, '基础写入缺少拆行与汇总的有符号数量映射'
        sole = db.session.get(w.InOrderItem, line)
        grouped = {db.session.get(w.InOrderItem, key): 3 for key in pair}
        for ref, rows, qty, position in ((oid, sole, 2, 'L1'), (oid, sole, 4, 'L2'), (other, grouped, 6, 'L1')):
            ok, reason = apply_stock_delta(mat, qty, transaction_type='in', reference_type='in_order',
                                           reference_id=ref, warehouse=wh, location=position, line=rows)
            assert ok, reason
        db.session.commit()
        _balance(mid, ids, 12)
        assert {r.location: r.quantity for r in w.LocationInventory.query.filter_by(material_id=mid)} == {
            'L1': 8, 'L2': 4}
        first, second, third, fourth = _traces(mid)
        assert first.line_id == second.line_id == line and (first.quantity, second.quantity) == (2, 4)
        assert first.transaction_id != second.transaction_id and third.transaction_id == fourth.transaction_id
        assert {third.line_id, fourth.line_id} == set(pair) and third.quantity + fourth.quantity == 6
        with pytest.raises(ValueError, match='数量'):
            apply_stock_delta(mat, 5, transaction_type='in', reference_type='in_order',
                              reference_id=other, warehouse=wh, location='L2', line=grouped)
        db.session.rollback()
        _balance(mid, ids, 12)
        assert len(_traces(mid)) == 4
        reverse_group = {row: -amount for row, amount in grouped.items()}
        for ref, rows, qty, position in ((oid, sole, -4, 'L2'), (oid, sole, -2, 'L1'),
                                         (other, reverse_group, -6, 'L1')):
            ok, reason = apply_stock_delta(mat, qty, transaction_type='revert_in', reference_type='in_order',
                                           reference_id=ref, warehouse=wh, location=position, line=rows)
            assert ok, reason
        db.session.commit()
        _balance(mid, ids, 0)
        assert all(not row.quantity for row in w.LocationInventory.query.filter_by(material_id=mid))
        reversals = _traces(mid)[4:]
        assert [part.original_transaction_id for part in reversals] == [
            second.transaction_id, first.transaction_id, third.transaction_id, fourth.transaction_id]
        assert {part.original_trace_id for part in reversals} == {first.id, second.id, third.id, fourth.id}
        assert [part.quantity for part in reversals] == [-4, -2, -3, -3]


def test_upgrade_signed_trace_indexes_idempotent_and_old_reader_unchanged():
    from schema_upgrade import apply_schema_upgrade, plan_schema_upgrade
    assert 'stock_transaction_trace' in db.metadata.tables, '旧库升级需要新增独立追溯表'
    previous = sa.MetaData()
    for table in db.metadata.tables.values():
        if table.name != 'stock_transaction_trace':
            table.to_metadata(previous)
    with sqlite3.connect(':memory:') as conn:
        apply_schema_upgrade(conn, previous)
        conn.execute("INSERT INTO stock_transaction(id,material_id,transaction_type,quantity) VALUES(1,1,'in',1.2345)")
        conn.commit()
        original = conn.execute('SELECT * FROM stock_transaction').fetchall()
        plan = plan_schema_upgrade(conn, db.metadata)
        assert not plan['blocked'] and all('stock_transaction_trace' in sql for sql in plan['statements'])
        assert apply_schema_upgrade(conn, db.metadata) > 1
        assert apply_schema_upgrade(conn, db.metadata) == 0
        assert not plan_schema_upgrade(conn, previous)['statements']
        assert conn.execute('SELECT * FROM stock_transaction').fetchall() == original
        assert conn.execute('SELECT count(*) FROM stock_transaction_trace').fetchone() == (0,)
        indexes = db.metadata.tables['stock_transaction_trace'].indexes
        assert {'transaction_id', 'document_type', 'source_type', 'original_transaction_id'} <= {
            list(index.columns)[0].name for index in indexes}


def test_subcontract_two_issues_one_actual_return(sales_guard_case):
    client, ids = sales_guard_case
    with w.app.app_context():
        oid, mid, _ = _receipt(ids, (6,))
        src = db.session.get(w.InOrder, oid)
        contract = w.SubcontractOrder(order_no='TR-SC', supplier_id=src.supplier_id, warehouse=src.warehouse,
                                      status='processing')
        db.session.add(contract)
        db.session.flush()
        issued = {}
        for i in (1, 2):
            issue = w.SubcontractIssue(issue_no=f'TR-ISSUE-{i}', subcontract_order_id=contract.id,
                                        supplier_id=src.supplier_id, warehouse=src.warehouse, status='pending')
            db.session.add(issue)
            db.session.flush()
            line = w.SubcontractIssueItem(issue_id=issue.id, material_id=mid, quantity=3,
                                          unit_id=db.session.get(w.Material, mid).unit_id)
            db.session.add(line)
            db.session.flush()
            issued[issue.id] = line.id
        db.session.commit()
        sid = contract.id
    _post(client, f'/in_order/{oid}/complete?force=1')
    for issue_id in issued:
        _post(client, f'/subcontract/issue/{issue_id}/complete')
    draft = _post(client, f'/subcontract/{sid}/create_return_draft', items=[{'material_id': mid, 'quantity': 6}])['id']
    _post(client, f'/in_order/{draft}/complete?force=1')
    with w.app.app_context():
        _balance(mid, ids, 6)
        actual = w.InOrderItem.query.filter_by(in_order_id=draft).one()
        movements = w.StockTransaction.query.filter_by(reference_type='in_order', reference_id=draft)
        assert movements.one().quantity == 6
        rows = [t for t in _traces(mid) if t.transaction_id == movements.one().id]
        assert len(rows) == 2 and {t.line_id for t in rows} == {actual.id}
        assert {(t.source_type, t.source_id, t.source_line_id, t.quantity) for t in rows} == {
            ('subcontract_issue', key, value, 3) for key, value in issued.items()}
        assert all(t.sources[0]['quantity'] == 3 for t in rows)
    _post(client, f'/in_order/{draft}/revert')
    with w.app.app_context():
        _balance(mid, ids, 0)
        back = [t for t in _traces(mid) if t.event == 'reversal']
        assert {t.source_line_id for t in back} == set(issued.values())
        assert all(t.sources[0]['quantity'] == -3 for t in back)
        assert len({t.original_transaction_id for t in back}) == 1 and sum(t.quantity for t in back) == -6


def test_correction_then_reversal_respects_each_posting_balance(sales_guard_case):
    client, ids = sales_guard_case
    with w.app.app_context():
        oid, mid, (line,) = _receipt(ids, (3,))
    _post(client, f'/in_order/{oid}/complete?force=1')
    for qty in (5, 4):
        _post(client, f'/in_order/{oid}/update_completed', reason='实收复核',
              items=[{'id': line, 'quantity': qty, 'price': 1}])
    _post(client, f'/in_order/{oid}/revert')
    with w.app.app_context():
        _balance(mid, ids, 0)
        rows = _traces(mid)
        assert {t.line_id for t in rows} == {line}
        assert sum(t.quantity for t in rows if t.event == 'reversal') == -4
        assert sum(t.quantity for t in rows if t.event == 'correction') == 1
        credits = {t.transaction_id: t.quantity for t in rows if t.quantity > 0}
        for row in rows:
            if row.quantity < 0:
                credits[row.original_transaction_id] += row.quantity
                assert credits[row.original_transaction_id] >= 0
        assert set(credits.values()) == {0}


def test_opening_uses_actual_line_and_keeps_deletion_semantics(sales_guard_case):
    client, ids = sales_guard_case
    with w.app.app_context():
        unit_id = db.session.get(w.Material, ids['mat']).unit_id
        mat = w.Material(code='TR-OPEN', name='期初行', unit_id=unit_id, stock=0)
        db.session.add(mat)
        db.session.commit()
        mid = mat.id
    form = {'material_id': mid, 'warehouse_id': ids['wh_a'], 'quantity': 10, 'price': 1}
    response = _post(client, '/opening_stock/save', warehouse_id=ids['wh_a'], items=[form])
    with w.app.app_context():
        opening = w.OpeningStock.query.filter_by(material_id=mid).one()
        key, doc_id, number = opening.id, opening.doc_id, opening.doc.doc_no
    assert doc_id == response['doc_id']
    _post(client, '/opening_stock/save', doc_id=doc_id, warehouse_id=ids['wh_a'],
          items=[dict(form, line_id=key, quantity=4)])
    with w.app.app_context():
        _balance(mid, ids, 4)
        first, change = _traces(mid)
        assert first.document_no == number and first.document_id == doc_id and first.line_id == key
        assert change.event == 'correction' and change.original_transaction_id == first.transaction_id
        assert change.quantity == -6 and change.line_id == key
    ledger = client.get('/report/api/ledger', query_string={
        'warehouse_id': ids['wh_a'], 'material_code': 'TR-OPEN',
    }).json['data']
    total, = [row for row in ledger if row['reference_type'] == '本期合计']
    assert total['balance_quantity'] == total['opening_quantity'] == 4
    records = [row for row in ledger if row['reference_type'] != '本期合计']
    assert len(records) == 2
    assert sorted(row['quantity'] for row in records) == [-6, 10]
    urls = [record['reference_url'] for record in records]
    for url in urls:
        assert 'from_result=' in url and client.get(url).status_code == 200
    _post(client, f'/opening_stock/{doc_id}/delete')
    for url in urls:
        assert client.get(url).status_code == 409
    with w.app.app_context():
        from models.inventory import StockTransactionTrace as Trace
        _balance(mid, ids, 0)
        assert not Trace.query.filter_by(document_type='opening_stock', document_id=doc_id).count()
        assert not w.StockTransaction.query.filter_by(material_id=mid).count()


def test_explicit_clear_is_distinct_from_inherited_inbound_terms(sales_guard_case):
    client, ids = sales_guard_case
    with w.app.app_context():
        oid, mid, (a, b) = _receipt(ids)
        doc = db.session.get(w.InOrder, oid)
        doc.contract_no, doc.project_name = 'TR-PARENT', '继承工程'
        for key, value in ((a, None), (b, '')):
            row = db.session.get(w.InOrderItem, key)
            row.contract_no = row.project_name = value
        db.session.commit()
    _post(client, f'/in_order/{oid}/complete?force=1')
    with w.app.app_context():
        assert {t.line_id: (t.contract_no, t.project_name) for t in _traces(mid)} == {
            a: ('TR-PARENT', '继承工程'), b: ('', '')}


def test_trace_write_failure_rolls_back_stock_and_voucher(sales_guard_case):
    _, ids = sales_guard_case
    with w.app.test_request_context():
        oid, mid, (key,) = _receipt(ids, (3,))
        material = db.session.get(w.Material, mid)
        warehouse = db.session.get(w.Warehouse, ids['wh_a'])
        line = db.session.get(w.InOrderItem, key)

        def reject_trace(conn, cursor, statement, parameters, context, executemany):
            if statement.lower().startswith('insert into stock_transaction_trace'):
                raise RuntimeError('拒绝写入追溯行')

        sa.event.listen(db.engine, 'before_cursor_execute', reject_trace)
        try:
            with pytest.raises(RuntimeError, match='拒绝写入追溯行'):
                ok, reason = apply_stock_delta(material, 3, transaction_type='in', reference_type='in_order',
                                               reference_id=oid, warehouse=warehouse, line=line)
                assert ok, reason
                db.session.flush()
        finally:
            sa.event.remove(db.engine, 'before_cursor_execute', reject_trace)
            db.session.rollback()
        _balance(mid, ids, 0)
        assert not w.StockTransaction.query.filter_by(material_id=mid).count()
        assert not _traces(mid)


@pytest.mark.parametrize('closed_legacy_cycle', [False, True])
def test_line_balance_cannot_be_borrowed_from_another_line(sales_guard_case, closed_legacy_cycle):
    client, ids = sales_guard_case
    with w.app.test_request_context():
        oid, mid, (key, _) = _receipt(ids)
        if closed_legacy_cycle:
            # 已冲平的旧周期只保留原有流水。新一轮重办必须按新行的实际数量核销。
            for stage, qty in (('in', 3), ('in', 3), ('revert_in', -3), ('revert_in', -3)):
                ok, reason = apply_stock_delta(db.session.get(w.Material, mid), qty, transaction_type=stage,
                                               reference_type='in_order', reference_id=oid,
                                               warehouse=db.session.get(w.Warehouse, ids['wh_a']))
                assert ok, reason
            db.session.commit()
            _balance(mid, ids, 0)
    _post(client, f'/in_order/{oid}/complete?force=1')
    with w.app.test_request_context():
        from models.inventory import StockTransactionTrace as Trace
        posted = Trace.query.filter_by(document_type='in_order', document_id=oid)
        assert posted.count() == 2
        assert all(p.event == ('repost' if closed_legacy_cycle else 'post') for p in posted)
        with pytest.raises(ValueError, match='可冲量'):
            apply_stock_delta(db.session.get(w.Material, mid), -4, transaction_type='revert_in',
                              reference_type='in_order', reference_id=oid, warehouse=db.session.get(w.Warehouse, ids['wh_a']),
                              line=db.session.get(w.InOrderItem, key))
        db.session.rollback()
        _balance(mid, ids, 6)
        assert posted.count() == 2
        assert w.StockTransaction.query.filter_by(material_id=mid).count() == (6 if closed_legacy_cycle else 2)
        if not closed_legacy_cycle:
            assert len(_traces(mid)) == 2


@pytest.mark.parametrize('with_mapping', [False, True])
def test_opening_orphan_maintenance_preserves_live_records(tmp_path, with_mapping):
    from sqlalchemy.dialects.sqlite import dialect
    from sqlite_opening_schema import cleanup_dangling_opening_stock_transactions

    path = tmp_path / 'opening.sqlite'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE opening_stock(id INTEGER PRIMARY KEY)')
        conn.execute('INSERT INTO opening_stock(id) VALUES (1)')
        conn.execute('CREATE TABLE stock_transaction(id INTEGER PRIMARY KEY, reference_type TEXT, '
                     'reference_id INTEGER, remark TEXT)')
        conn.executemany('INSERT INTO stock_transaction VALUES (?, ?, ?, ?)', [
            (1, 'opening_stock', 1, '在用'), (2, 'opening_stock', 2, '悬挂'),
            (3, 'opening_stock', 2, '新增物料初始库存'), (4, 'in_order', 2, '入库')])
        if with_mapping:
            table = db.metadata.tables['stock_transaction_trace']
            conn.execute(str(sa.schema.CreateTable(table).compile(dialect=dialect())))
            conn.execute("INSERT INTO stock_transaction_trace (transaction_id, event, quantity, document_type, sources) "
                         "SELECT id, 'post', 1, reference_type, '[]' FROM stock_transaction")
    for _ in range(2):
        cleanup_dangling_opening_stock_transactions(str(path))
        with sqlite3.connect(path) as conn:
            expected = [(1,), (3,), (4,)]
            assert conn.execute('SELECT id FROM stock_transaction ORDER BY id').fetchall() == expected
            if with_mapping:
                assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
                assert conn.execute('SELECT transaction_id FROM stock_transaction_trace '
                                    'ORDER BY transaction_id').fetchall() == expected
