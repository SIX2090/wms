"""Effective outflows for inventory analysis and its read-only consumers."""
from datetime import datetime, timedelta

import pytest

import app as w
from ai.tools.inventory import all_warehouse_activity
from tests.test_flow_return_dependencies import make_sale
from tests.test_flow_source_limits import flow_case


def _summary(client, warehouse):
    response = client.get('/report/api/inventory_analysis', query_string={'warehouse_id': warehouse})
    payload = response.get_json()
    assert response.status_code == 200 and payload['status'] == 'success'
    assert payload['total'] == len(payload['data']) == 1
    row, = payload['data']
    assert row['code'] == 'M1'
    return row


def test_undo_and_repost_sale_restores_idle_date_and_counts_only_the_new_issue(flow_case):
    client, ids = flow_case
    with w.app.app_context():
        w.db.session.get(w.Material, ids['mat']).created_at = datetime.now() - timedelta(days=100)
        _, line_id, (order_id,) = make_sale(ids, [3])

    def check(action, balance, shipped, movements):
        result = client.post(f'/out_order/{order_id}/{action}').get_json()
        assert result['status'] == 'success', result
        with w.app.app_context():
            assert w.db.session.get(w.Material, ids['mat']).stock == balance
            assert w.db.session.get(w.SalesOrderItem, line_id).shipped_quantity == shipped
            ledger = w.StockTransaction.query.filter_by(material_id=ids['mat']).order_by(w.StockTransaction.id).all()
            assert [r.quantity for r in ledger] == movements
            assert sum(movements) == balance
            assert all(r.warehouse_id == ids['wh'] for r in ledger)
        summary = _summary(client, ids['wh'])
        assert summary['stock'] == balance
        return summary

    assert check('complete', 97, 3, [100, -3])['idle_flag'] == ''
    row = check('revert', 100, 0, [100, -3, 3])
    assert row['last_out_date'] == '' and row['idle_days'] == 100 and row['idle_flag'] == '呆滞'
    with w.app.test_request_context('/'):
        assert [(m.code, qty, count, idle) for m, qty, count, idle in all_warehouse_activity(90)] == [
            ('M1', 100, 0, True)]
        assert '没有出库流水' in w._ai_analysis_inventory_turnover(warehouse='审计仓A')
    assert check('complete', 97, 3, [100, -3, 3, -3])['idle_flag'] == ''
    with w.app.test_request_context('/'):
        assert [(qty, count, idle) for _, qty, count, idle in all_warehouse_activity(90)] == [(97, 1, False)]
        assert '出库 3个' in w._ai_analysis_inventory_turnover(warehouse='审计仓A')


@pytest.mark.parametrize('kind,source', [
    ('out', 'out_order'), ('requisition', 'requisition'), ('subcontract_issue', 'subcontract_issue'),
    ('after_sale_out', 'after_sale_out_order'), ('transfer_out', 'transfer'), ('adjustment_out', 'adjustment'),
])
def test_reversal_excludes_only_its_own_issue_cycle(flow_case, kind, source):
    _, ids = flow_case
    with w.app.app_context():
        now = datetime.now()
        wh = w.db.session.get(w.Warehouse, ids['wh'])
        other = w.db.session.get(w.Warehouse, ids['other'])

        def post(warehouse, doc, quantity, days, *, legacy=False):
            row = w.StockTransaction(
                material_id=ids['mat'], reference_type=source, reference_id=doc,
                transaction_type=kind if quantity < 0 else 'revert_' + kind,
                quantity=quantity, warehouse_id=None if legacy else warehouse.id,
                location=warehouse.code, created_at=now - timedelta(days=days))
            w.db.session.add(row)
            w.db.session.flush()
            return row.id

        earlier = post(wh, 1, -2, 100)
        other_issue = post(other, 2, -1, 40)
        post(wh, 2, -2, 4)
        post(wh, 2, -3, 4)
        post(wh, 2, 2, 3)
        post(wh, 2, 3, 3)
        post(wh, 3, -1, 2, legacy=True)
        post(wh, 3, 1, 1, legacy=True)
        w.db.session.commit()
        assert w._last_outbound_dates([ids['mat']], wh) == {ids['mat']: (now - timedelta(days=100)).date()}
        assert w._last_outbound_dates([ids['mat']]) == {ids['mat']: (now - timedelta(days=40)).date()}
        assert w._last_outbound_dates([ids['mat']], other) == {ids['mat']: (now - timedelta(days=40)).date()}
        reissued = post(wh, 2, -2, 0)
        legacy = post(wh, None, -1, 0, legacy=True)
        post(wh, None, 1, 0, legacy=True)
        w.db.session.commit()
        active = w.StockTransaction.query.filter(w._outbound_txn_condition()).all()
        assert {r.id for r in active} == {earlier, other_issue, reissued, legacy}
        assert w._last_outbound_dates([ids['mat']], wh) == {ids['mat']: now.date()}


def test_only_proven_full_reversals_cancel_a_document(flow_case):
    _, ids = flow_case
    with w.app.app_context():
        def row(source, quantity, *, reference_type='out_order', warehouse=True, location=None):
            txn = w.StockTransaction(
                material_id=ids['mat'], reference_type=reference_type, reference_id=source,
                transaction_type='out' if quantity < 0 else 'revert_out', quantity=quantity,
                warehouse_id=ids['wh'] if warehouse else None, location=location)
            w.db.session.add(txn)
            w.db.session.flush()
            return txn.id

        partial = row(10, -3)
        row(10, 2)
        missing_type = row(11, -4, reference_type='')
        row(11, 4, reference_type='')
        missing_warehouse = row(12, -1, warehouse=False)
        row(12, 1, warehouse=False)
        row(13, -1.2345)
        row(13, -2.3456)
        row(13, 3.5801)
        # A new issue may reuse the same document and quantity after the first undo.
        current = row(13, -1.2345)
        w.db.session.commit()
        active = w.StockTransaction.query.filter(w._outbound_txn_condition()).all()
        assert {r.id for r in active} == {partial, missing_type, missing_warehouse, current}


def test_same_source(flow_case):
    """The same numeric key on a different kind of source must not cancel this issue."""
    _, ids = flow_case
    with w.app.app_context():
        def add(source, quantity):
            txn = w.StockTransaction(
                material_id=ids['mat'], warehouse_id=ids['wh'], reference_id=73,
                reference_type=source, transaction_type='out' if quantity < 0 else 'revert_out',
                quantity=quantity)
            w.db.session.add(txn)
            w.db.session.flush()
            return txn.id

        first = add('out_order', -3)
        add('legacy_out', -3)
        add('legacy_out', 3)
        active = w.StockTransaction.query.filter(w._outbound_txn_condition()).all()
        assert {r.id for r in active} == {first}
        add('out_order', 3)
        assert w.StockTransaction.query.filter(w._outbound_txn_condition()).count() == 0
