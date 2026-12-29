"""BUG-2026-12-29-401 四仓领料须在写入时核账，避免逐行空写锁和重复读。"""
from collections import Counter

import pytest
from flask import has_request_context, request
from sqlalchemy import event

from tests import test_stock_collection_boundary_s4 as samples
from tests.test_operations_readiness_admin import four
from tests.test_project_equipment_http import receipt_case, w


def test_out_order_deduction_statement(four, record_property):
    n = 50
    statements = Counter()

    def capture(conn, cursor, statement, parameters, context, executemany):
        if has_request_context() and request.path == '/out_order/add':
            statements[' '.join(statement.lower().split())] += 1

    with w.app.app_context():
        engine = w.db.engine
    event.listen(engine, 'before_cursor_execute', capture)
    try:
        # 完整请求、重复请求、修订归属、完成状态、逐料四仓及流水均沿用原断言。
        samples.test_issue_server_sample(four, n, record_property)
    finally:
        event.remove(engine, 'before_cursor_execute', capture)
    writes = {s: count for s, count in statements.items() if s.startswith('update material ')}
    record_property('repeated_sql', repr([(s[:85], c) for s, c in statements.items() if c >= n]))
    guarded = sum(c for s, c in writes.items()
                  if 'stock_transaction' in s and 'sum(' in s and 'warehouse_id' in s)
    assert guarded == n
    assert sum(writes.values()) == n, '每个物料只需一次带本仓余额条件的原子扣减'
    assert not any(c >= n and s.startswith('select ') and 'sum(stock_transaction.quantity)' in s
                   for s, c in statements.items())


def test_deduction_statement(four):
    """上一行刚扣的余额立即可见。乙仓有货也不能抵甲仓，再回滚核原值。"""
    from services.warehouse_stock_service import apply_stock_delta

    _, _, ids = four
    with w.app.test_request_context('/'):
        wh = [w.db.session.get(w.Warehouse, key) for key in ids]
        m = w.Material(code='QA401', name='演练料', stock=0)
        w.db.session.add(m)
        w.db.session.flush()
        for h, qty in zip(wh, (3, 5, 7, 9)):
            ok, error = apply_stock_delta(m, qty, warehouse=h, transaction_type='in', operator_id=1)
            assert ok, error
        w.db.session.commit()
        args = dict(warehouse=wh[0], transaction_type='out', reference_type='out_order',
                    reference_id=401, operator_id=1)
        ok, error = apply_stock_delta(m, -2.99, **args)
        assert ok, error
        ok, error = apply_stock_delta(m, -0.02, **args)
        assert not ok and '不足' in error
        assert m.stock == pytest.approx(21.01)
        w.db.session.rollback()
        assert m.stock == 24
        assert w.StockTransaction.query.filter_by(material_id=m.id).count() == 4
        for h, qty in zip(wh, (3, 5, 7, 9)):
            assert samples.get_warehouse_stock_quantities_for_materials(h, [m.id])[m.id] == qty
