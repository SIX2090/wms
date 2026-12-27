"""逐单收集物料档案，仍以真实分仓、整台和原子扣减决定是否能办理。"""
import sqlite3
from collections import Counter

import pytest
from sqlalchemy import event

from services.warehouse_stock_service import apply_stock_delta
from tests.test_project_equipment_http import receipt_case, w


def test_equipment_validation_checks_even_the_last_batch(receipt_case):
    _, state = receipt_case
    with w.app.app_context():
        assert w.db.engine.url.database == ":memory:"
        wh = w.db.session.get(w.Warehouse, state["warehouse_id"])
        unit = w.Unit(code="DEVICE", name="台")
        parts = [w.Material(code=f"Q{i:04}", name=f"原料{i}", stock=0) for i in range(1001)]
        parts[-1].unit = unit
        order = w.OutOrder(order_no="Q-TEST", warehouse=wh.name, business_type="领料单", status="pending")
        w.db.session.add_all([*parts, order])
        w.db.session.flush()
        conn = w.db.session.connection().connection.driver_connection
        prior = conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
        try:
            w.db.session.add_all(
                w.OutOrderItem(out_order=order, material_id=m.id, quantity=1 if m is not parts[-1] else 1.25,
                               price=1, amount=1) for m in parts)
            with pytest.raises(ValueError, match="整台"):
                w.db.session.flush()
        finally:
            conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, prior)
            w.db.session.rollback()
        assert w.OutOrder.query.count() == w.OutOrderItem.query.count() == 0
        assert w.StockTransaction.query.count() == 0


def test_out_order_loads_materials_and_units_in_batches(receipt_case):
    client, state = receipt_case
    n = 24
    with w.app.app_context():
        engine = w.db.engine
        assert engine.url.database == ":memory:"
        a = w.db.session.get(w.Warehouse, state["warehouse_id"])
        b = w.Warehouse(code="SECOND", name="乙仓", status="active")
        codes = [f"M{i:04}" for i in range(n)]
        unit = w.Unit(code="ITEM", name="件")
        materials = [w.Material(code=code, name=f"原料{code}", stock=0, unit=unit) for code in codes]
        w.db.session.add_all([b, *materials])
        w.db.session.flush()
        with w.app.test_request_context("/"):
            for m in materials:
                for target, amount in [(a, 3), (b, 5)]:
                    ok, err = apply_stock_delta(m, amount, warehouse=target,
                                                reference_type="qa_query", transaction_type="in")
                    assert ok, err
        w.db.session.commit()
        ids = [m.id for m in materials]
        bid = b.id

    sql = Counter()

    def trace(conn, cursor, statement, parameters, context, executemany):
        cmd = " ".join(statement.lower().split())
        if cmd.startswith("select"):
            if " from material " in cmd and " where material.code " in cmd:
                sql["codes"] += 1
            if " from material " in cmd and " where material.id in (" in cmd:
                sql["checks"] += 1
            if " from warehouse " in cmd and "warehouse.name =" in cmd:
                sql["aliases"] += 1
            if " from unit " in cmd:
                sql["units"] += 1

    headers = {"X-Idempotency-Key": "issue-collection"}
    data = dict(warehouse_id=state["warehouse_id"], business_type="领料单", save_and_complete=True,
                items=[dict(code=code, price=1, quantity=1) for code in [*codes, codes[0]]])
    event.listen(engine, "before_cursor_execute", trace)
    try:
        r = client.post("/out_order/add", json=data, headers=headers)
    finally:
        event.remove(engine, "before_cursor_execute", trace)
    assert r.status_code == 200 and r.json["completed"], r.json
    retry = client.post("/out_order/add", json=data, headers=headers)
    assert retry.status_code == 200 and retry.json["id"] == r.json["id"]
    with w.app.app_context():
        assert w.OutOrder.query.one().status == "completed"
        assert w.OutOrderItem.query.count() == n + 1
        assert w.StockTransaction.query.count() == n * 3 + 1
        a_qty = w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, state["warehouse_id"]))
        b_qty = w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, bid))
        for i, mid in enumerate(ids):
            assert a_qty[mid] == (1 if i == 0 else 2)
            assert b_qty[mid] == 5
            assert w.db.session.get(w.Material, mid).stock == a_qty[mid] + b_qty[mid]
        assert sum(tx.quantity for tx in w.StockTransaction.query.all()) == 7*n - 1
    # 同批只按编码预取一次，整台校验不应随着每一行提前刷新一次。
    assert sql["codes"] == 1 and sql["checks"] <= 2 and sql["units"] <= 1, sql
    assert sql["aliases"] <= 6, sql


def test_load_quantity_materials(receipt_case):
    from services.device_quantities import load_quantity_materials

    with w.app.app_context():
        assert w.db.engine.url.database == ":memory:"
        materials = [w.Material(id=i, name=str(i), code=f"M{i}", status="inactive" if i == 1001 else "active")
                     for i in (500, 501, 1001)]
        w.db.session.add_all(materials)
        w.db.session.flush()
        conn = w.db.session.connection().connection.driver_connection
        prior = conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
        try:
            assert load_quantity_materials(w.db.session, []) == {}
            ids = [*range(2, 1002), 500, 501]
            assert load_quantity_materials(w.db.session, ids) == {m.id: m for m in materials}
            assert load_quantity_materials(w.db.session, [f"M{i}" for i in ids], by_code=True) == {
                m.code: m for m in materials}
        finally:
            conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, prior)
