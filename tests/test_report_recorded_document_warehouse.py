"""仓库改名不应使有效过账单据从分仓日报消失。所有记录均在隔离内存库内。"""
from datetime import date, datetime
from io import BytesIO

import pytest
from bs4 import BeautifulSoup
from openpyxl import load_workbook

import app as w
from tests.test_inventory_report_accuracy_20261121 import reports  # noqa: F401


DAY = date(2026, 9, 6)


def _stock_row(doc, material, direction, wid, amount, kind=None):
    row = w.StockTransaction(material_id=material.id, transaction_type=kind or direction, warehouse_id=wid,
                             location="乙仓旧称" if wid else "", reference_type=direction + "_order",
                             reference_id=doc.id, quantity=amount, created_at=datetime(2026, 9, 7))
    w.db.session.add(row)
    w.db.session.flush()


def _document(material, number, warehouse, direction, quantity, kind=None, status="completed"):
    inbound = direction == "in"
    doc = (w.InOrder if inbound else w.OutOrder)(
        order_no=number, warehouse=warehouse, date=DAY, status=status,
        business_type=kind or ("采购入库" if inbound else "领料单"))
    w.db.session.add(doc)
    w.db.session.flush()
    item = w.InOrderItem(in_order_id=doc.id) if inbound else w.OutOrderItem(out_order_id=doc.id)
    item.material_id, item.quantity, item.price, item.amount = material.id, quantity, 2, quantity * 2
    w.db.session.add(item)
    w.db.session.flush()
    return doc


def _scope(mid, wid):
    return dict(warehouse_id=wid, material_id=mid, start_date="2026-09-01", end_date="2026-09-30")


def _query(client, report, **scope):
    response = client.get("/report/api/" + report, query_string=scope)
    assert response.status_code == 200, response.get_json(silent=True)
    return response.get_json()


@pytest.mark.parametrize("direction,detail", [("in", "in_detail"), ("out", "out_detail")])
def test_completed_document_uses_its_current_posting_cycle(reports, direction, detail):
    client, ids = reports
    sign = 1 if direction == "in" else -1
    number = "LAST-CYCLE-" + direction
    with w.app.app_context():
        assert w.db.engine.url.database == ":memory:"
        a = ids["warehouse_id"]
        b = w.Warehouse.query.filter_by(code="WB").one().id
        unit = w.db.session.get(w.Material, ids["material_id"]).unit_id
        part = w.Material(code="RC-01", name="归属样本", unit_id=unit, stock=20 * sign)
        w.db.session.add(part)
        w.db.session.flush()
        doc = _document(part, number, "乙仓旧称", direction, 20)
        _stock_row(doc, part, direction, a, sign * 8)
        _stock_row(doc, part, direction, a, -sign * 8, "revert_" + direction)
        _stock_row(doc, part, direction, b, sign * 20)
        w.db.session.commit()
        mid = part.id
        before = w.StockTransaction.query.count()

    scope = _scope(mid, b)
    daily = _query(client, "summary", **scope)
    assert daily["total"] == 1 and len(daily["data"]) == 1, daily
    assert daily["data"][0][direction + "_quantity"] == 20
    assert daily["summary"]["net_quantity_total"] == 20 * sign
    assert _query(client, "summary", **_scope(mid, a))["total"] == 0
    record = _query(client, detail, **scope)
    assert record["total"] == 1 and record["data"][0]["order_no"] == number
    assert record["data"][0]["warehouse"] == "乙仓旧称"
    assert _query(client, detail, **_scope(mid, a))["total"] == 0
    xlsx = client.get("/report/api/summary", query_string={**scope, "export": "excel"})
    assert xlsx.status_code == 200
    headers, signed = list(load_workbook(BytesIO(xlsx.data)).active.values)
    assert signed[headers.index("净变动数量")] == 20 * sign
    preview = client.get("/report/" + detail + "/print_preview", query_string=scope)
    assert preview.status_code == 200
    assert BeautifulSoup(preview.data, "html.parser").get_text().count(number) == 1
    with w.app.app_context():
        assert w.StockTransaction.query.count() == before
        assert w.db.session.get(w.Material, mid).stock == 20 * sign
        model = w.InOrder if direction == "in" else w.OutOrder
        assert model.query.filter_by(order_no=number).one().warehouse == "乙仓旧称"


def test_report_requires_consistent_warehouse_evidence(reports):
    client, ids = reports
    with w.app.app_context():
        a = ids["warehouse_id"]
        b = w.Warehouse.query.filter_by(code="WB").one().id
        part = w.db.session.get(w.Material, ids["material_id"])
        for number, target, state, ids_and_quantities in [
                ("SPLIT", "乙仓旧称", "completed", [(a, 3), (b, 7)]),
                ("MISSING", "", "completed", [(None, 10)]),
                ("REVOKED", "乙仓旧称", "pending", [(b, 10)]),
                ("NO-LINK", "乙仓旧称", "completed", []),
                ("VALID-NAME", "WA", "completed", [(None, 10)]),
                ("NO-NAME", "", "completed", [(b, 10)])]:
            doc = _document(part, number, target, "in", 10, status=state)
            for wid, quantity in ids_and_quantities:
                _stock_row(doc, part, "in", wid, quantity)
        w.db.session.commit()
    for wid, expected in [(a, ["VALID-NAME"]), (b, ["NO-NAME"])]:
        scope = dict(_scope(ids["material_id"], wid), status="all", start_date=DAY.isoformat())
        rows = _query(client, "in_detail", **scope)
        assert sorted(r["order_no"] for r in rows["data"]) == expected
        assert rows["summary"]["quantity"] == 10


@pytest.mark.parametrize("deduct", [False, True])
def test_purchase_allocates_before_filtering_renamed_warehouses(reports, deduct):
    from services.purchase_execution import _purchase_completed_receipts_subquery

    _, ids = reports
    with w.app.app_context():
        a = w.db.session.get(w.Warehouse, ids["warehouse_id"])
        b = w.Warehouse.query.filter_by(code="WB").one()
        part = w.db.session.get(w.Material, ids["material_id"])
        supplier = w.Supplier(code="RC-S", name="合成供货商")
        w.db.session.add(supplier)
        w.db.session.flush()
        po = w.PurchaseOrder(order_no="RC-PO", date=DAY, supplier_id=supplier.id, status="partial")
        w.db.session.add(po)
        w.db.session.flush()
        lines = [w.PurchaseOrderItem(purchase_order_id=po.id, material_id=part.id, quantity=10,
                                     received_quantity=0, price=2, amount=20) for _ in range(2)]
        w.db.session.add_all(lines)
        w.db.session.flush()
        first, last = (line.id for line in lines)
        # 同一个历史文字不保证同一仓。A 直接关联 4，B 无行号的 8 按 6 + 2 分，
        # 后续 A 的 3 都应该进入第二行，不能在筛仓后从第一行重新分配。
        for index, (wh, units) in enumerate(((a, 4), (b, 8), (a, 3))):
            doc = _document(part, "RC-PO-" + str(index), "早年仓名", "in", units)
            doc.source_purchase_order_id = po.id
            if index == 0:
                line = w.InOrderItem.query.filter_by(in_order_id=doc.id).one()
                line.source_purchase_order_item_id = first
            _stock_row(doc, part, "in", wh.id, units)
        w.db.session.commit()

        def actual(**filters):
            sub = _purchase_completed_receipts_subquery(filters, order_ids=[po.id], deduct_returns=deduct)
            return dict(w.db.session.query(sub.c.item_id, sub.c.received_quantity).all())

        assert actual(all_warehouses=True) == {first: 10, last: 5}
        assert actual(warehouse_id=a.id, warehouse=a.name) == {first: 4, last: 3}
        assert actual(warehouse_id=b.id, warehouse=b.name) == {first: 6, last: 2}
        assert [item.received_quantity for item in lines] == [0, 0]


def test_warehouse_scope_for_legacy_text_and_conflicts(reports):
    from services.report_filters import _document_warehouse_scope

    _, ids = reports
    with w.app.app_context():
        a = w.db.session.get(w.Warehouse, ids["warehouse_id"])
        b = w.Warehouse.query.filter_by(code="WB").one()
        part = w.db.session.get(w.Material, ids["material_id"])
        for suffix, name, wid, quantity in [
            ("OLD", "旧称", b.id, 3), ("CONFLICT", a.name, b.id, 6), ("CODE", a.code, None, 2),
            ("PENDING", "旧称", b.id, 5), ("UNKNOWN", "待核仓", None, 7),
        ]:
            doc = _document(part, "TEXT-" + suffix, name, "in", quantity,
                            status="pending" if suffix == "PENDING" else "completed")
            _stock_row(doc, part, "in", wid, quantity)
            if suffix == "OLD":
                _stock_row(doc, part, "out", a.id, -3)
        w.db.session.commit()
        for wh, wanted in ((a, "TEXT-CODE"), (b, "TEXT-OLD")):
            # AI 只读查询仍有传名称与编码的入口。
            for filters in (dict(warehouse=wh.name, warehouse_code=wh.code), dict(warehouse_id=wh.id)):
                scope = _document_warehouse_scope(w.InOrder, filters)
                found = w.InOrder.query.filter(w.InOrder.order_no.like("TEXT-%"), scope).all()
                assert [doc.order_no for doc in found] == [wanted]
        assert w.InOrder.query.filter_by(order_no="TEXT-CONFLICT").one().warehouse == a.name


@pytest.mark.parametrize("correction", ["add_in_item", "adjust_in_item", "delete_in_item"])
def test_scope_considers_all_recorded_inbound_adjustments(reports, correction):
    from services.report_filters import _document_warehouse_scope

    _, ids = reports
    with w.app.app_context():
        a = w.db.session.get(w.Warehouse, ids["warehouse_id"])
        b = w.Warehouse.query.filter_by(code="WB").one()
        part = w.db.session.get(w.Material, ids["material_id"])
        change = -1 if correction == "delete_in_item" else 1
        # 模拟旧单在反提交及重办后继续增减明细，原仓和无关调整不能作为当前仓。
        for code, last in [("SAME", a.id), ("MIXED", b.id)]:
            doc = _document(part, "ADJ-" + code, "过账后已改名", "in", 10 + change)
            _stock_row(doc, part, "in", b.id, 1)
            _stock_row(doc, part, "in", b.id, -1, "revert_in")
            _stock_row(doc, part, "in", a.id, 10)
            _stock_row(doc, part, "in", last, change, correction)
        w.db.session.commit()
        before = w.StockTransaction.query.count()
        for wh, expected in [(a, ["ADJ-SAME"]), (b, [])]:
            clause = _document_warehouse_scope(w.InOrder, {"warehouse_id": wh.id})
            rows = w.InOrder.query.filter(w.InOrder.order_no.like("ADJ-%"), clause).all()
            assert [r.order_no for r in rows] == expected
        assert w.StockTransaction.query.count() == before


@pytest.mark.parametrize("direction,kind", [("in", "purchase_in"), ("out", "requisition")])
@pytest.mark.parametrize("channel", ["mobile", "xlsx", "list"])
def test_recorded_warehouse_follows_the_same_document_on_each_channel(reports, direction, kind, channel):
    client, ids = reports
    number = "RENAME-" + direction
    with w.app.app_context():
        a = ids["warehouse_id"]
        b = w.Warehouse.query.filter_by(code="WB").one().id
        part = w.db.session.get(w.Material, ids["material_id"])
        doc = _document(part, number, "乙仓旧称", direction, 20)
        _stock_row(doc, part, direction, b, 20 if direction == "in" else -20)
        w.db.session.commit()
        oid = doc.id
        before = w.StockTransaction.query.count()
    for wid, wanted in [(a, []), (b, [number])]:
        if channel == "mobile":
            reply = client.get("/api/mobile/report/daily_detail", query_string={
                "warehouse_id": wid, "type": kind, "date": DAY.isoformat()})
            assert reply.status_code == 200, reply.get_json(silent=True)
            data = reply.get_json()["data"]
            assert [line["order_no"] for line in data["items"]] == wanted
            assert data["summary"]["quantity"] == 20 * len(wanted)
            assert data["total"] == data["summary"]["order_count"] == len(wanted)
        elif channel == "xlsx":
            reply = client.get("/report/inout/print", query_string={
                "warehouse_id": wid, "start_date": DAY.isoformat(), "end_date": DAY.isoformat()})
            assert reply.status_code == 200, reply.get_json(silent=True)
            sheet = load_workbook(BytesIO(reply.data))["入库统计" if direction == "in" else "领料统计"]
            rows = list(sheet.values)[1:]
            assert [(row[0], row[7]) for row in rows] == [(num, 20) for num in wanted]
        else:
            api = "/api/mobile/" + direction + "_order/"
            reply = client.get(api + "list", query_string={"warehouse_id": wid, "keyword": number})
            assert reply.status_code == 200, reply.get_json(silent=True)
            assert [row["order_no"] for row in reply.get_json()["data"]["items"]] == wanted
            reader = client.get(api + str(oid), query_string={"warehouse_id": wid})
            assert reader.status_code == (200 if wanted else 404)
            if wanted:
                assert reader.get_json()["data"]["order_no"] == number
    with w.app.app_context():
        assert w.StockTransaction.query.count() == before


def test_posted_order_warehouse_clause_keeps_bulk_writes_within_the_original_scope(reports):
    from routes.in_order import _build_batch_in_order_select_all_query
    from services.warehouse_scope import _warehouse_document_match_clause

    _, ids = reports
    with w.app.app_context():
        a = w.db.session.get(w.Warehouse, ids["warehouse_id"])
        b = w.Warehouse.query.filter_by(code="WB").one()
        part = w.db.session.get(w.Material, ids["material_id"])
        for suffix, label in [("OLD", "乙仓旧称"), ("CURRENT", "WB"), ("CONFLICT", a.name)]:
            doc = _document(part, "BATCH-" + suffix, label, "in", 20)
            _stock_row(doc, part, "in", b.id, 20)
        w.db.session.commit()
        for warehouse, codes in [(a, []), (b, ["CURRENT"])]:
            query, error = _build_batch_in_order_select_all_query(
                {"warehouse_id": warehouse.id}, forced_status="completed")
            assert not error
            filtered = query.filter(w.InOrder.order_no.like("BATCH-%"))
            assert [d.order_no for d in filtered] == ["BATCH-" + code for code in codes]
        visible = _warehouse_document_match_clause(w.InOrder.warehouse, b)
        assert sorted(d.order_no for d in w.InOrder.query.filter(
            visible, w.InOrder.order_no.like("BATCH-%"))) == ["BATCH-CURRENT", "BATCH-OLD"]
