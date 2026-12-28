"""分仓历史流水核对。仅读取合成内存账，不自动修账。"""
from datetime import datetime

from bs4 import BeautifulSoup

import app as w
from tests.test_inventory_report_accuracy_20261121 import reports  # noqa: F401


def _seed(ids):
    db = w.db
    assert db.engine.url.database == ":memory:"
    a = db.session.get(w.Warehouse, ids["warehouse_id"])
    b = w.Warehouse.query.filter_by(code="WB").one()
    mat = w.Material(code="WH-60", name="只读分仓样本", stock=60,
                     unit_id=db.session.get(w.Material, ids["material_id"]).unit_id)
    receipt = w.InOrder(order_no="RC-A10", warehouse=a.name, business_type="采购入库", status="completed")
    old = w.InOrder(order_no="RC-B20", warehouse="乙仓旧称", business_type="采购入库", status="completed")
    db.session.add_all([mat, receipt, old])
    db.session.flush()
    for doc, qty, wid, loc in ((receipt, 10, None, ""), (old, 20, b.id, "乙仓旧称"), (None, 30, None, "")):
        if doc:
            db.session.add(w.InOrderItem(in_order_id=doc.id, material_id=mat.id, quantity=qty, price=0, amount=0))
        db.session.add(w.StockTransaction(material_id=mat.id, transaction_type="in", quantity=qty,
                                          warehouse_id=wid, location=loc, reference_type="in_order" if doc else None,
                                          reference_id=doc.id if doc else None, created_at=datetime(2026, 9, 11)))
    db.session.commit()
    return mat.id, a.id, b.id


def _snapshot(mid):
    material = w.db.session.get(w.Material, mid)
    return (material.stock, [(r.id, r.quantity, r.warehouse_id, r.location, r.reference_type, r.reference_id)
                             for r in w.StockTransaction.query.filter_by(material_id=mid)
                             .order_by(w.StockTransaction.id)])


def _review(client, **values):
    response = client.get("/stock_query", query_string=dict(warehouse_id=0, review="warehouse", **values))
    assert response.status_code == 200
    assert "no-store" in response.headers.get("Cache-Control", "")
    page = BeautifulSoup(response.data, "html.parser")
    assert page.select_one("#warehouseReview")
    return page


def test_missing_id_does_not_mean_missing_owner(reports):
    from services.stock_primitives import get_warehouse_stock_quantities

    client, ids = reports
    with w.app.app_context():
        mid, a, b = _seed(ids)
        before = _snapshot(mid)
        assert sum(r[1] for r in before[1] if r[2] is None) == 40
        assert [get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, wid))[mid] for wid in (a, b)] == [10, 20]
    for path in (f"/stock_query?warehouse_id={a}", "/stock_query?warehouse_id=0",
                 *("/report/view/" + name for name in ("inventory", "warehouse_monthly", "ledger", "material_movement"))):
        r = client.get(path)
        assert r.status_code == 200, path
        notice = BeautifulSoup(r.data, "html.parser").select_one("#nullWarehouseTxnNotice")
        assert notice and "按仓统计不包含这部分" not in notice.get_text(), path
        link = notice.find("a", href=True)
        assert link and "逐笔核对" in link.get_text()
        assert "warehouse_id=0" in link["href"] and "review=warehouse" in link["href"]
    page = _review(client)
    found = page.select('tr[data-material-id="%d"]' % mid)
    assert len(found) == 3
    by_qty = {float(row["data-quantity"]): row for row in found}
    assert {q: row["data-warehouse-id"] for q, row in by_qty.items()} == {10: str(a), 20: str(b), 30: ""}
    assert "来源单据" in by_qty[10].get_text() and "甲仓" in by_qty[10].get_text()
    assert "乙仓旧称" in by_qty[20].get_text() and "乙仓" in by_qty[20].get_text()
    assert "待核" in by_qty[30].get_text() and "无" in by_qty[30].get_text()
    assert sum(by_qty) == 60
    assert sum(q for q, row in by_qty.items() if row["data-warehouse-id"]) == 30
    unknown = _review(client, pending=1).select("tr[data-material-id]")
    assert len(unknown) == 1 and float(unknown[0]["data-quantity"]) == 30
    with w.app.app_context():
        assert _snapshot(mid) == before


def test_warehouse_review_requires_explicit_scope_and_role(reports):
    client, ids = reports
    with w.app.app_context():
        _seed(ids)
    for params in ({}, {"warehouse_id": ids["warehouse_id"]}, {"warehouse_id": "bad"},
                   {"warehouse_id": [0, ids["warehouse_id"]]}, {"warehouse_id": 0, "pending": "all"},
                   {"warehouse_id": 0, "before": "0"}, {"warehouse_id": 0, "before": "bad"},
                   {"warehouse_id": 0, "before": str(2**63)}, {"warehouse_id": 0, "before": "1" * 250}):
        response = client.get("/stock_query", query_string={"review": "warehouse", **params})
        assert response.status_code == 400
        assert "只读分仓样本" not in response.get_data(as_text=True)
    with w.app.app_context():
        w.User.query.filter_by(username="report-reader").one().role = "warehouse"
        w.db.session.commit()
    assert len(_review(client).select("#warehouseReview tr[data-transaction-id]")) == 3
    with w.app.app_context():
        w.User.query.filter_by(username="report-reader").one().role = "sales"
        w.db.session.commit()
    denied = client.get("/stock_query?warehouse_id=0&review=warehouse")
    assert denied.status_code == 403
    assert "只读分仓样本" not in denied.get_data(as_text=True)
    assert "逐笔核对" not in client.get("/stock_query?warehouse_id=0").get_data(as_text=True)


def test_warehouse_review_keeps_conflicts_and_paginates_after_classification(reports):
    client, ids = reports
    with w.app.app_context():
        mid, a, b = _seed(ids)
        doc = w.InOrder.query.filter_by(order_no="RC-A10").one()
        for index in range(122):
            t = w.StockTransaction(material_id=mid, transaction_type="in", warehouse_id=None, quantity=1,
                                   location="WB" if index == 0 else ("WA" if index % 2 else ""),
                                   created_at=datetime(2026, 9, 12))
            if index == 0:
                t.reference_type, t.reference_id = "in_order", doc.id
            w.db.session.add(t)
        w.db.session.commit()
        before = _snapshot(mid)
    complete, pending = [], []
    for only, result in ((0, complete), (1, pending)):
        page = _review(client, pending=only)
        while True:
            records = page.select("tr[data-transaction-id]")
            assert 1 <= len(records) <= 50
            result.extend((int(row["data-transaction-id"]), row["data-warehouse-id"], row.get_text())
                          for row in records)
            link = page.select_one('#warehouseReview a[rel="next"]')
            if not link:
                break
            assert len(result) < 126 and "warehouse_id=0" in link["href"]
            page = BeautifulSoup(client.get(link["href"]).data, "html.parser")
    assert len(complete) == len({r[0] for r in complete}) == 125
    assert len(pending) == len({r[0] for r in pending}) == 62
    assert sum(r[1] == str(a) for r in complete) == 62
    assert sum(r[1] == str(b) for r in complete) == 1
    assert all(not row[1] for row in pending)
    assert sum("冲突" in row[2] for row in pending) == 1
    assert {r[0] for r in pending} == {r[0] for r in complete if not r[1]}
    with w.app.app_context():
        assert _snapshot(mid) == before
