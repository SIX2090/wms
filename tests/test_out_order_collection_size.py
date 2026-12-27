"""在隔离连接中模拟 999 变量上限，穿过真实出库详情入口。"""
import sqlite3

from bs4 import BeautifulSoup

from tests.test_project_equipment_http import receipt_case, w


def test_out_order_detail_handles_more_materials_than_sql_parameter_limit(receipt_case):
    client, data = receipt_case
    with w.app.app_context():
        assert w.db.engine.url.database == ":memory:"
        warehouse = w.db.session.get(w.Warehouse, data["warehouse_id"])
        w.db.session.add(w.Warehouse(code="B", name="乙仓", status="active"))
        catalog = [w.Material(name=f"原料{i}", code=f"OUT-M{i:04d}", stock=0) for i in range(1001)]
        w.db.session.add_all(catalog)
        w.db.session.flush()
        order_ids = []
        for n in (1, 1001):
            order = w.OutOrder(order_no=f"OUT-TEST-{n}", warehouse=warehouse.name,
                               business_type="其他出库", status="pending")
            w.db.session.add(order)
            w.db.session.flush()
            order_ids.append(order.id)
            w.db.session.add_all(
                w.OutOrderItem(out_order=order, material_id=m.id, quantity=2, price=1, amount=2)
                for m in catalog[:n])
        w.db.session.commit()
        conn = w.db.session.connection().connection.driver_connection
        prior = conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
        try:
            for key, count in [(0, 1), (1, 1001), (0, 1)]:
                screen = client.get(f"/out_order/{order_ids[key]}", query_string={"embedded": 1})
                assert screen.status_code == 200
                dom = BeautifulSoup(screen.data, "html.parser")
                rows = dom.select("tr[data-material-id]")
                assert len(rows) == count
                assert sorted(tr.select_one('[data-column-key="material_code"]').get_text(strip=True)
                              for tr in rows) == [f"OUT-M{i:04d}" for i in range(count)]
                assert float(dom.select_one('[data-total="quantity"]').get_text(strip=True).replace(",", "")) == 2*count
            assert w.StockTransaction.query.count() == 0
        finally:
            conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, prior)
