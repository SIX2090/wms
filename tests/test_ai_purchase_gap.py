"""AI-C01-FIX-TRANSIT-20261227-001: explicit purchasing gaps are not on-hand shortages."""
from datetime import date, timedelta

import pytest

import app as w
from services.warehouse_stock_service import apply_stock_delta
from tests.test_ai_text_query_regressions import ask, query_case


@pytest.fixture
def gap(query_case):
    _, _, warehouse, _, reference, _, supplier, _ = query_case
    due = date.today() + timedelta(days=4)
    material = w.Material(code='SYN88', name='合成轴', unit_id=reference.unit_id)
    req = w.PurchaseRequest(request_no='REQ-GAP', date=date.today(), status='approved')
    w.db.session.add_all([req, material])
    w.db.session.flush()
    requested = w.PurchaseRequestItem(purchase_request_id=req.id, material_id=material.id,
                                      quantity=12, project_warehouse_id=warehouse.id)
    po = w.PurchaseOrder(order_no='PO26129988', date=date.today(), status='partial',
                         supplier_id=supplier.id, purchase_request_id=req.id)
    w.db.session.add_all([requested, po])
    w.db.session.flush()
    line = w.PurchaseOrderItem(purchase_order_id=po.id, purchase_request_item_id=requested.id,
                               material_id=material.id, quantity=10, received_quantity=6, price=1, amount=10,
                               confirmed_warehouse_id=warehouse.id, confirmed_receipt_date=due,
                               confirmed_receipt_quantity=10, confirmed_receipt_base_qty=0)
    w.db.session.add(line)
    w.db.session.flush()
    for status, qty in [('completed', 4), ('pending', 2)]:
        doc = w.InOrder(order_no='GAP-' + status, date=date.today(), status=status,
                        warehouse=warehouse.name, supplier_id=supplier.id, source_purchase_order_id=po.id)
        w.db.session.add(doc)
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(in_order_id=doc.id, material_id=material.id, quantity=qty,
                                       price=1, amount=qty, source_purchase_order_item_id=line.id))
        if status == 'completed':
            with w.app.test_request_context('/'):
                ok, error = apply_stock_delta(material, qty, transaction_type='in', reference_type='in_order',
                                              reference_id=doc.id, warehouse=warehouse)
                assert ok, error
    w.db.session.commit()
    return line, due


def _question(due):
    return f'原料仓A的SYN88在{due}需要12套，扣除有效在途，还缺多少要采购？'


@pytest.mark.parametrize('stream', [False, True])
def test_stock_demand_reply(query_case, gap, stream):
    """Only count confirmed, dated supply and the unconverted request balance."""
    line, due = gap
    before = (w.StockTransaction.query.count(), w.PurchaseOrder.query.count(), w.PurchaseRequest.query.count())
    reply = ask(query_case, _question(due), stream)['reply']
    assert '库存 4套' in reply and '按期在途 6套' in reply, reply
    assert '净缺口 2套' in reply and '未转订单的请购 2套' in reply and '需新增请购 0套' in reply, reply
    assert '已实收' in reply and '已计入库存' in reply and '净缺口 8套' not in reply, reply
    assert str(due) in reply and '原料仓A' in reply
    assert (w.StockTransaction.query.count(), w.PurchaseOrder.query.count(), w.PurchaseRequest.query.count()) == before
    assert line.received_quantity == 6


def test_gap_rechecks_changed_dates_confirmation_warehouse_and_quantity(query_case, gap):
    line, due = gap
    for offset, wh, confirmed, eligible in [
        (1, 2, 10, 0), (-1, 2, 10, 6), (-1, 3, 10, 0), (-1, 2, 0, 0), (-1, 2, 7, 3), (-6, 2, 10, 0),
    ]:
        line.confirmed_receipt_date = due + timedelta(days=offset)
        line.confirmed_warehouse_id = query_case[wh].id
        line.confirmed_receipt_quantity = confirmed
        w.db.session.commit()
        reply = ask(query_case, _question(due))['reply']
        assert f'按期在途 {eligible}套' in reply and f'净缺口 {8-eligible}套' in reply, reply
        assert f'需新增请购 {6-eligible}套' in reply, reply


@pytest.mark.parametrize('when', ['', '2026-02-30', '2027-11-05或2027-11-06'])
def test_gap_does_not_guess_ambiguous_or_missing_due_date(query_case, gap, when):
    reply = ask(query_case, _question(when))['reply']
    assert '需料日期' in reply and '缺口 8套' not in reply and '净缺口' not in reply, reply


def test_gap_does_not_expose_purchases_or_change_immediate_issue_logic(query_case, gap):
    _, due = gap
    user = query_case[1]
    user.role = 'warehouse'
    w.db.session.commit()
    # In the default admin-only mode both capabilities are denied. Also exercise
    # role-based reads to isolate purchase permission from warehouse permission.
    previous = w._ai_rollout_mode()
    try:
        w.set_system_setting('ai_feature_rollout_mode', 'role')
        w.db.session.commit()
        assert w._ai_rollout_mode() == 'role'
        reply = ask(query_case, _question(due))['reply']
        assert '权限' in reply and '按期在途 6套' not in reply and '请购 2套' not in reply, reply
        for message in ('原料仓A要领12套SYN88够不够？', f'原料仓A在{due}需要12套SYN88，不扣在途还差多少？'):
            now = ask(query_case, message)['reply']
            assert '库存 4套' in now and '缺口 8套' in now and '在途 6套' not in now, now
    finally:
        w.set_system_setting('ai_feature_rollout_mode', previous)
        w.db.session.commit()
