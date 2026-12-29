"""BUG-2026-12-29-404：逐行实账核对，不能把历史流水逐笔加载成业务对象。"""
import pytest
from flask import has_request_context, request
from sqlalchemy import event

from services import warehouse_stock_service as stock
from tests import test_stock_collection_boundary_s4 as samples
from tests.test_operations_readiness_admin import four
from tests.test_project_equipment_http import receipt_case, w


def test_issue_ledger_projection(four, monkeypatch, record_property):
    """观察真请求中每一次核账的 SQL 与实体装载，不替代校验结果。"""
    checks, loaded, calls = [], [], []
    original = stock.verify_material_three_ledgers

    def observe(material):
        if not has_request_context() or request.path != '/out_order/add':
            return original(material)
        result = original(material)
        checks.append((material.id, result, material.stock))
        return result

    def on_load(row, context):
        if has_request_context() and request.path == '/out_order/add':
            loaded.append(row.id)

    def before(conn, cursor, stmt, args, context, many):
        if has_request_context() and request.path == '/out_order/add':
            calls.append(1)

    monkeypatch.setattr(stock, 'verify_material_three_ledgers', observe)
    monkeypatch.setenv('WMS_THREE_LEDGER_ASSERT', 'strict')
    with w.app.app_context():
        engine = w.db.engine
    event.listen(engine, 'before_cursor_execute', before)
    event.listen(w.StockTransaction, 'load', on_load)
    try:
        samples.test_issue_server_sample(four, 100, record_property)
    finally:
        event.remove(w.StockTransaction, 'load', on_load)
        event.remove(engine, 'before_cursor_execute', before)
    record_property('issue_cost', f'sql={len(calls)}, loaded={len(loaded)}, checks={len(checks)}')
    assert len(checks) == len({mid for mid, _, _ in checks}) == 100
    for _, result, actual in checks:
        assert result == (True, dict(one=7, two=None, three=7, location_on=False))
        assert actual == 7
    # 审计仍须读取本单的 100 笔流水。两仓建账的 200 笔不能随逐行核账重新实例化。
    assert len(loaded) <= 100, (len(loaded), len(calls))
    assert len(calls) <= 4 * len(checks) + 60


def test_issue_checks_actual_movement_before_next_line(four, monkeypatch):
    """让真实 ORM 写出一条与总账差 0.01 的流水，必须在这一行截住并能整体回滚。"""
    monkeypatch.setenv('WMS_THREE_LEDGER_ASSERT', 'strict')
    _, _, ids = four
    with w.app.test_request_context('/'):
        warehouses = [w.db.session.get(w.Warehouse, i) for i in ids]
        m = w.Material(code='SYN-404', name='核对料', stock=0)
        w.db.session.add(m)
        w.db.session.flush()
        for wh, qty in zip(warehouses, [3, 5, 7, 9]):
            ok, reason = stock.apply_stock_delta(m, qty, transaction_type='in', warehouse=wh, operator_id=1)
            assert ok, reason
        w.db.session.commit()
        args = dict(warehouse=warehouses[0], transaction_type='out', reference_type='out_order',
                    reference_id=404, operator_id=1)
        assert stock.apply_stock_delta(m, -1, **args)[0]
        assert m.stock == 23

        def skew(mapper, conn, row):
            if row.material_id == m.id and row.reference_id == 404:
                row.quantity += 0.01

        event.listen(w.StockTransaction, 'before_insert', skew)
        try:
            with pytest.raises(AssertionError, match='三账恒等式不成立'):
                stock.apply_stock_delta(m, -1, **args)
        finally:
            event.remove(w.StockTransaction, 'before_insert', skew)
        w.db.session.rollback()
        assert m.stock == 24
        tx = w.StockTransaction.query.filter_by(material_id=m.id).all()
        assert len(tx) == 4 and {t.warehouse_id: t.quantity for t in tx} == dict(zip(ids, [3, 5, 7, 9]))
