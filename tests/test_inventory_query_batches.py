"""库存、旧单归仓和销售履约在 SQLite 999 个绑定变量限制下仍须返回全集。"""
from datetime import date
import sqlite3

import pytest

from tests.test_stock_primitives import db, isolated_stock_env, sp, _set_flag
from models import (Customer, InOrder, LocationInventory, Material, OutOrder, OutOrderItem,
                    SalesOrder, SalesOrderItem, StockTransaction, TransferOrder, Warehouse)
from services.sales_fulfillment import sales_dispatch_snapshot


@pytest.fixture
def warehouses(isolated_stock_env):
    a = Warehouse(code="A", name="甲仓", status="active", is_default=True)
    b = Warehouse(code="B", name="乙仓", status="active")
    db.session.add_all([a, b])
    db.session.flush()
    assert str(db.engine.url) == "sqlite:///:memory:"
    conn = db.session.connection().connection.driver_connection
    prior = conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
    try:
        yield a, b
    finally:
        conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, prior)


@pytest.mark.parametrize("mode", ["ledger", "bins", "single"])
def test_scoped_quantities_preserve_all_keys_at_sql_limit(warehouses, mode):
    a, b = warehouses
    ids = [1, 500, 501, 999, 1000, 1001, 1002]
    db.session.add_all(Material(id=i, name=str(i), code=f"M{i}", stock=i) for i in ids)
    if mode == "bins":
        _set_flag("location_management_enabled", "1")
        for mid in ids:
            db.session.add_all([
                LocationInventory(material_id=mid, warehouse_id=a.id, location="A1", quantity=mid-0.25),
                LocationInventory(material_id=mid, warehouse_id=a.id, location="A2", quantity=0.25),
                LocationInventory(material_id=mid, warehouse_id=b.id, location="B1", quantity=9),
            ])
    elif mode == "single":
        db.session.delete(b)
    else:
        for mid in ids:
            db.session.add_all([
                StockTransaction(material_id=mid, transaction_type="in", warehouse_id=a.id, quantity=mid + 1),
                StockTransaction(material_id=mid, transaction_type="out", location=a.name, quantity=-1),
                StockTransaction(material_id=mid, transaction_type="in", warehouse_id=b.id, quantity=9),
            ])
    db.session.flush()
    read = sp.get_warehouse_stock_quantities_for_materials
    assert read(a, []) == {}
    for count in (1, 499, 500, 501, 994, 999, 1000, 1001):
        keys = [*range(count, 0, -1), None, 1, "1", count]
        expected = {i: i for i in ids if i <= count}
        assert read(a, iter(keys)) == expected
        if mode != "single":
            assert read(b, keys) == {i: 9 for i in expected}
            assert sp.get_all_warehouses_stock_quantities(keys) == {i: i+9 for i in expected}
    assert read(a, [501]) == {501: 501}


def test_all_warehouses_scans_each_id_even_if_input_is_one_shot(warehouses):
    a, b = warehouses
    db.session.add(Material(id=1, code="M", name="物料", stock=8))
    db.session.add_all([StockTransaction(material_id=1, transaction_type="in", warehouse_id=a.id, quantity=3),
                        StockTransaction(material_id=1, transaction_type="in", warehouse_id=b.id, quantity=5)])
    db.session.flush()
    assert sp.get_all_warehouses_stock_quantities(iter([1, 1, None])) == {1: 8}


@pytest.mark.parametrize("source", ["transfer", "in_order"])
def test_legacy_documents_with_empty_locations_are_scoped_once(warehouses, source):
    a, b = warehouses
    db.session.add(Material(id=1, name="历史行", code="M"))
    count = 1001
    for i in range(1, count + 1):
        if source == "transfer":
            db.session.add(TransferOrder(id=i, transfer_no=f"T{i}", status="completed", from_warehouse=a.name,
                                         to_warehouse=b.name, from_location=a.name, to_location=b.name))
            db.session.add(StockTransaction(material_id=1, transaction_type="transfer_out", quantity=-1,
                                            location="", reference_type=source, reference_id=i))
        else:
            db.session.add(InOrder(id=i, order_no=f"I{i}", warehouse=b.name, status="completed"))
        db.session.add(StockTransaction(material_id=1, transaction_type="transfer_in" if source == "transfer" else "in",
                                        quantity=1, location="", reference_type=source, reference_id=i))
    db.session.flush()
    assert sp.get_warehouse_stock_quantities_for_materials(b, [1]) == {1: count}
    assert sp.get_warehouse_stock_quantities(a) == ({1: -count} if source == "transfer" else {})


@pytest.mark.parametrize("supply", ["ledger", "provided"])
def test_sales_dispatch_snapshot_keeps_due_order_reservations_and_repeated_materials(warehouses, supply):
    a, b = warehouses
    mids = [1, 500, 501, 999, 1001, 1002]
    db.session.add(Customer(id=1, name="客户", code="C"))
    db.session.add_all(Material(id=mid, name=str(mid), code=f"M{mid}", stock=30) for mid in mids)
    for mid in mids:
        db.session.add(StockTransaction(material_id=mid, warehouse_id=a.id, transaction_type="in", quantity=10))
        db.session.add(StockTransaction(material_id=mid, warehouse_id=b.id, transaction_type="in", quantity=20))
    draft = OutOrder(order_no="D", warehouse=a.name, business_type="销售出库", status="pending")
    for key, due, wh in [(1, 20, a), (2, 10, a), (3, 1, b)]:
        order = SalesOrder(id=key, order_no=f"S{key}", warehouse_id=wh.id, warehouse=wh.name, customer_id=1,
                           status="confirmed", shipment_status="partial", delivery_date=date(2026, 12, due))
        for mid in mids:
            row_id = 10000*key + mid
            db.session.add(SalesOrderItem(id=row_id, sales_order=order, material_id=mid,
                                         quantity=8, shipped_quantity=1, price=1))
            if key == 1:
                db.session.add(OutOrderItem(out_order=draft, source_sales_order_item_id=row_id,
                                            material_id=mid, quantity=4, price=1, amount=4))
            if key == 2:
                db.session.add(SalesOrderItem(id=row_id + 5000, sales_order=order, material_id=mid,
                                             quantity=1, shipped_quantity=0, price=1))
    db.session.flush()
    scoped = mids[:-1]
    stock = {mid: 10 for mid in scoped}
    preloaded = stock.copy() if supply == "provided" else None
    actual, avail, ahead = sales_dispatch_snapshot(
        a, stock=preloaded, material_ids=[*range(1, 1002), None, 500, 501])
    assert actual == stock
    assert avail == {(key, mid): qty for key, qty in ((2, 6), (1, 4)) for mid in scoped}
    assert ahead == {(key, mid): qty for key, qty in ((2, 4), (1, 8)) for mid in scoped}
    assert sales_dispatch_snapshot(a, material_ids=[]) == ({}, {}, {})


def test_iter_id_batches():
    from services.query_batches import iter_id_batches

    assert list(iter_id_batches([])) == []
    batches = list(iter_id_batches(iter([*range(1001), 500, 501, 999])))
    assert [len(batch) for batch in batches] == [500, 500, 1]
    assert [mid for batch in batches for mid in batch] == list(range(1001))


def test_material_rows(warehouses):
    """无筛选、空集合和跨批次待办分别走需求及占用的真实查询。"""
    a, _ = warehouses
    db.session.add(Customer(id=1, name="客户", code="C"))
    order = SalesOrder(id=1, order_no="SO1", warehouse_id=a.id, warehouse=a.name, customer_id=1,
                       status="confirmed", shipment_status="pending")
    draft = OutOrder(order_no="D1", warehouse=a.name, business_type="销售出库", status="pending")
    stock = {1: 6, 1000: 7, 1001: 8}
    for mid in stock:
        db.session.add(Material(id=mid, code=f"M{mid}", name=str(mid), stock=stock[mid]))
        db.session.add(SalesOrderItem(id=mid, sales_order=order, material_id=mid,
                                     quantity=10, shipped_quantity=0, price=1))
        db.session.add(OutOrderItem(out_order=draft, source_sales_order_item_id=mid,
                                    material_id=mid, quantity=2, price=1, amount=2))
    db.session.flush()
    for ids, expected in [(None, [1, 1000, 1001]), ([], []), (range(1, 1001), [1, 1000])]:
        actual, available, ahead = sales_dispatch_snapshot(a, stock=stock, material_ids=ids)
        assert actual == stock
        assert available == {(1, mid): stock[mid] for mid in expected}
        assert ahead == {(1, mid): 0 for mid in expected}


def test_sales_dispatch_splits_by_line_due_date(warehouses):
    a, _ = warehouses
    db.session.add_all([Customer(id=1, name="客户", code="C"), Material(id=1, code="M", name="物料")])
    for key, due in [(1, 30), (2, 15)]:
        order = SalesOrder(id=key, order_no=f"S{key}", warehouse_id=a.id, warehouse=a.name, customer_id=1,
                           status="confirmed", shipment_status="pending", delivery_date=date(2026, 12, due))
        for day, qty in ([(25, 6), (10, 4)] if key == 1 else [(None, 3)]):
            line = SalesOrderItem(sales_order=order, material_id=1, quantity=qty, price=1)
            line.delivery_date = date(2026, 12, day) if day else None
            db.session.add(line)
    db.session.commit()
    db.session.expire_all()
    # 可用七件，10日先分四件，15日单头分三件，25日不再有余量。
    _, available, ahead = sales_dispatch_snapshot(a, stock={1: 7})
    assert available == {(1, 1): 4, (2, 1): 3}
    assert ahead[(2, 1)] == 4
