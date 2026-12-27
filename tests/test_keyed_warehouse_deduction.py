"""库存已有精确仓库 ID 时，不应逐行重建旧位置归属。"""
from sqlalchemy import event

from tests.test_stock_primitives import db, isolated_stock_env, sp
from models import Material, StockTransaction, Warehouse


def test_deduction_rechecks_warehouse_without_reloading_every_alias(isolated_stock_env):
    a = Warehouse(code="A", name="甲", status="active")
    b = Warehouse(code="B", name="乙", status="active")
    m = Material(name="原料", code="M", stock=8)
    db.session.add_all([a, b, m])
    db.session.flush()
    assert str(db.engine.url) == "sqlite:///:memory:"
    db.session.add_all([
        StockTransaction(warehouse_id=a.id, material_id=m.id, quantity=3, transaction_type="in"),
        StockTransaction(warehouse_id=b.id, material_id=m.id, quantity=5, transaction_type="in"),
    ])
    db.session.flush()
    sql = []

    def record(conn, cursor, statement, parameters, context, executemany):
        sql.append(" ".join(statement.lower().split()))

    engine = db.engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        for qty in (1, 2):
            ok, error, _ = sp.deduct_stock_atomic(m.id, qty, transaction_type="out", warehouse=a, operator_id=1)
            assert ok, error
            db.session.flush()
        ok, error, _ = sp.deduct_stock_atomic(m.id, 1, transaction_type="out", warehouse=a, operator_id=1)
        assert not ok and "不足" in error
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert m.stock == 5
    assert sp.get_warehouse_stock_quantities(a)[m.id] == 0
    assert sp.get_warehouse_stock_quantities(b)[m.id] == 5
    assert [t.quantity for t in StockTransaction.query.order_by(StockTransaction.id)] == [3, 5, -1, -2]
    guarded = [s for s in sql if s.startswith("update material ") and "stock_transaction" in s]
    assert len(guarded) == 2 and all("warehouse_id" in s and "sum(" in s for s in guarded)
    assert not [s for s in sql if "union all" in s and "location_inventory" in s]


def test_keyed_warehouse_deduction(isolated_stock_env):
    """原子约束须在库存变化时失效，旧行不能误走精确仓分支。"""
    from services.stock_primitives import _keyed_warehouse_deduction

    a = Warehouse(code="A", name="甲", status="active")
    b = Warehouse(code="B", name="乙", status="active")
    m = Material(name="原料", code="M", stock=8)
    db.session.add_all([a, m])
    db.session.flush()
    assert str(db.engine.url) == "sqlite:///:memory:"
    mid = m.id
    db.session.add(StockTransaction(warehouse_id=a.id, material_id=mid, quantity=3, transaction_type="in"))
    db.session.flush()
    assert _keyed_warehouse_deduction(mid, a.id, 2, epsilon=sp.STOCK_COMPARE_EPSILON) is None
    db.session.add(b)
    db.session.flush()
    assert _keyed_warehouse_deduction(mid + 1, a.id, 1, epsilon=sp.STOCK_COMPARE_EPSILON) is None
    db.session.add(StockTransaction(warehouse_id=b.id, material_id=mid, quantity=5, transaction_type="in"))
    db.session.flush()
    available, guards = _keyed_warehouse_deduction(mid, a.id, 2, epsilon=sp.STOCK_COMPARE_EPSILON)
    assert available == 3
    assert Material.query.filter(Material.id == mid, *guards).count() == 1
    # 容差与库存总账共用同一个值，不应在仓库模块复制常量。
    for factor, hits in [(0.5, 1), (2, 0)]:
        _, edge = _keyed_warehouse_deduction(
            mid, a.id, available + factor * sp.STOCK_COMPARE_EPSILON, epsilon=sp.STOCK_COMPARE_EPSILON)
        assert Material.query.filter(Material.id == mid, *edge).count() == hits
    # 核对同一组 SQL 条件在另一笔已发生时会重新读取净额。
    db.session.add(StockTransaction(warehouse_id=a.id, material_id=mid, quantity=-2, transaction_type="out"))
    db.session.flush()
    assert Material.query.filter(Material.id == mid, *guards).count() == 0
    _, guards = _keyed_warehouse_deduction(mid, b.id, 1, epsilon=sp.STOCK_COMPARE_EPSILON)
    assert Material.query.filter(Material.id == mid, *guards).count() == 1
    db.session.add(StockTransaction(warehouse_id=None, location="乙", material_id=mid,
                                    quantity=-1, transaction_type="out"))
    db.session.flush()
    assert Material.query.filter(Material.id == mid, *guards).count() == 0
    assert _keyed_warehouse_deduction(mid, a.id, 1, epsilon=sp.STOCK_COMPARE_EPSILON) is None
    assert sp.get_warehouse_stock_quantities(b)[mid] == 4
