"""委外批量状态更新与单张门禁使用隔离数据库验证。"""

import json

import pytest

import app as w
from tests.test_bug_2026_08_16_001_subcontract_location_inventory import client  # noqa: F401


def _new_order(number, status='pending'):
    supplier = w.Supplier.query.one()
    order = w.SubcontractOrder(order_no=number, warehouse='主仓',
                               supplier_id=supplier.id, status=status)
    w.db.session.add(order)
    w.db.session.flush()
    return order


def _states(ids):
    return [w.db.session.get(w.SubcontractOrder, oid).status for oid in ids]


def _inventory():
    return ([(r.id, r.stock) for r in w.Material.query.order_by(w.Material.id)],
            [(r.id, r.quantity) for r in w.StockTransaction.query.order_by(w.StockTransaction.id)])


@pytest.mark.parametrize('reverse_order', [False, True])
def test_subcontract_batch_rejects_mixed_cancel_without_partial_write(client, reverse_order):
    with w.app.app_context():
        eligible = _new_order('SC-ELIGIBLE')
        blocked = w.SubcontractOrder.query.filter_by(order_no='SC001').one()
        w.db.session.add(w.SubcontractReceive(receive_no='SR-BLOCK', subcontract_order_id=blocked.id,
                                             warehouse='主仓', status='pending'))
        w.db.session.add(w.SubcontractProgress(subcontract_order_id=eligible.id, process_type='auto_receipt_close'))
        w.db.session.commit()
        ids = [eligible.id, blocked.id]
        inventory = _inventory()

    selection = list(reversed(ids)) if reverse_order else ids
    response = client.post('/subcontract/batch_update_status', data={'ids': selection, 'action': 'cancelled'})
    assert response.status_code == 400
    assert 'SC001' in response.json['msg']
    with w.app.app_context():
        assert _states(ids) == ['pending', 'processing']
        assert _inventory() == inventory
        assert w.SubcontractProgress.query.filter_by(subcontract_order_id=ids[0]).count() == 1
        assert w.OperationAudit.query.filter_by(operation='batch_update_subcontract_status').count() == 0


def test_subcontract_single_and_batch_completion_reject_cancelled_order(client):
    with w.app.app_context():
        ready = _new_order('SC-READY')
        cancelled = _new_order('SC-CANCELLED', 'cancelled')
        ids = [ready.id, cancelled.id]
        inventory = _inventory()
        w.db.session.commit()

    single = client.post(f'/subcontract/{ids[1]}/complete')
    assert single.status_code == 400
    batch = client.post('/subcontract/batch_update_status', json={'ids': ids, 'status': 'completed'})
    assert batch.status_code == 400
    assert 'SC-CANCELLED' in batch.json['msg']
    with w.app.app_context():
        assert _states(ids) == ['pending', 'cancelled']
        assert _inventory() == inventory


def test_subcontract_batch_changes_eligible_orders_once_and_persists_audit(client):
    with w.app.app_context():
        first = _new_order('SC-FIRST')
        second = _new_order('SC-SECOND')
        already_cancelled = _new_order('SC-UNCHANGED', 'cancelled')
        ids = [first.id, second.id, already_cancelled.id]
        w.db.session.commit()

    response = client.post('/subcontract/batch_update_status',
                           json={'ids': [ids[0], ids[2], ids[1], ids[0]], 'status': 'cancelled'})
    assert response.status_code == 200
    assert response.json['count'] == 2
    with w.app.app_context():
        assert _states(ids) == ['cancelled', 'cancelled', 'cancelled']
        audits = w.OperationAudit.query.filter_by(operation='batch_update_subcontract_status').all()
        assert sorted(audit.target_id for audit in audits) == sorted(ids[:2])
        assert all(json.loads(row.old_data) == {'status': 'pending'} for row in audits)
        assert all(json.loads(row.new_data) == {'status': 'cancelled'} for row in audits)


def test_subcontract_missing_selection_does_not_commit_remaining_orders(client):
    with w.app.app_context():
        order = _new_order('SC-STILL-THERE')
        oid = order.id
        w.db.session.commit()
    response = client.post('/subcontract/batch_update_status',
                           json={'ids': [oid, oid + 100], 'status': 'cancelled'})
    assert response.status_code == 409
    with w.app.app_context():
        assert _states([oid]) == ['pending']
