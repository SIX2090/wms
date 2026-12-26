"""BUG-2026-12-26-019 / AI-R17-F02-FIX-20261226-014 真实盘点单采用状态只读核验。"""
import logging

import pytest

import app as w
from tests.test_ai_text_query_regressions import query_case  # noqa: F401


@pytest.mark.parametrize('status', ['pending', 'completed'])
def test_ai_f02_check_draft_adoption(query_case, status, caplog):
    """查询真实盘点状态，不能提交或回滚调用方的写入。"""
    warehouse = query_case[2].name
    check = w.InventoryCheck(check_no='CHECK-014', warehouse=warehouse, status=status)
    w.db.session.add(check)
    w.db.session.flush()
    check_id = check.id
    tx = w.db.session().get_transaction()
    with caplog.at_level(logging.WARNING):
        adopted, reason = w._ai_f02_check_draft_adoption('check', check_id)
    assert adopted, reason
    assert status in reason and f'check#{check_id}' in reason
    assert '草稿采用率反查异常' not in caplog.text
    assert w.db.session().get_transaction() is tx and tx.is_active
    w.db.session.rollback()
    assert w.db.session.get(w.InventoryCheck, check_id) is None


def test_missing_check_does_not_use_inbound_with_same_id(query_case, caplog):
    inbound = w.InOrder(order_no='IN-014', warehouse=query_case[2].name,
                        business_type='其他入库', status='pending')
    w.db.session.add(inbound)
    w.db.session.flush()
    assert w.db.session.get(w.InventoryCheck, inbound.id) is None
    assert w._ai_f02_check_draft_adoption('in_order', inbound.id)[0] is True
    assert w._ai_f02_check_draft_adoption('purchase_receive', inbound.id)[0] is True
    with caplog.at_level(logging.WARNING):
        adopted, reason = w._ai_f02_check_draft_adoption('check', inbound.id)
    assert not adopted and '不存在' in reason
    assert '草稿采用率反查异常' not in caplog.text
    assert w._ai_f02_check_draft_adoption('check', None)[0] is False
