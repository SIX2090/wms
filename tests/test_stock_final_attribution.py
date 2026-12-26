"""D01-18 and D01-19. Exercise real posting and read-only historical ledger paths."""
from datetime import date, datetime

import app as w
from services.subcontract_receipts import subcontract_receipt_balances
from services.warehouse_stock_service import apply_stock_delta
from tests.document_revision_client import document_post
from tests.test_inventory_report_accuracy_20261121 import reports  # noqa: F401
from tests.test_sales_outbound_source_guard_20261126 import sales_guard_case  # noqa: F401


def test_subcontract_uses_distinct_material_product_and_actual_warehouses(sales_guard_case):
    client, ids = sales_guard_case
    a, b = ids["wh_a"], ids["wh_b"]
    with w.app.test_request_context():
        unit_id = w.db.session.get(w.Material, ids["mat"]).unit_id
        wa, wb = [w.db.session.get(w.Warehouse, wid) for wid in (a, b)]
        raw = w.Material(code="SUB-RAW", name="合成原料", unit_id=unit_id, stock=0)
        product = w.Material(code="SUB-FG", name="合成成品", unit_id=unit_id, stock=0)
        vendor = w.Supplier(code="SUB-V", name="合成委外商")
        w.db.session.add_all([raw, product, vendor])
        w.set_system_setting("location_management_enabled", "1")
        w.db.session.flush()
        for material, left, right in ((raw, 20, 3), (product, 8, 11)):
            for warehouse, location, qty in ((wa, "LEFT", left), (wb, "RIGHT", right)):
                ok, error = apply_stock_delta(material, qty, transaction_type="in",
                                              warehouse=warehouse, location=location, operator_id=ids["admin"])
                assert ok, error
        order = w.SubcontractOrder(order_no="SUB-01", supplier_id=vendor.id, warehouse=wb.name, status="pending")
        w.db.session.add(order)
        w.db.session.flush()
        issue = w.SubcontractIssue(issue_no="SUB-I", supplier_id=vendor.id, subcontract_order_id=order.id,
                                   warehouse=wa.name, location="LEFT", status="pending")
        receipt = w.SubcontractReceive(receive_no="SUB-R", supplier_id=vendor.id, subcontract_order_id=order.id,
                                       warehouse=wb.name, location="RIGHT", status="pending")
        w.db.session.add_all([issue, receipt, w.SubcontractItem(
            subcontract_order_id=order.id, material_id=product.id, quantity=7)])
        w.db.session.flush()
        w.db.session.add_all([w.SubcontractIssueItem(issue_id=issue.id, material_id=raw.id,
                                                     quantity=5, unit_id=unit_id),
                              w.SubcontractReceiveItem(receive_id=receipt.id, material_id=product.id,
                                                       quantity=7, scrap_quantity=0, unit_id=unit_id,
                                                       price=2, amount=14)])
        w.db.session.commit()
        oid, iid, rid, rm, fg = order.id, issue.id, receipt.id, raw.id, product.id

    def verify(raw_left, product_right, issued, received, status):
        with w.app.app_context():
            order = w.db.session.get(w.SubcontractOrder, oid)
            assert order.status == status
            assert subcontract_receipt_balances(order) == {fg: (7, product_right - 11)}
            for mid, left, right in ((rm, raw_left, 3), (fg, 8, product_right)):
                material = w.db.session.get(w.Material, mid)
                assert material.stock == left + right
                for wid, loc, expected in ((a, "LEFT", left), (b, "RIGHT", right)):
                    warehouse = w.db.session.get(w.Warehouse, wid)
                    assert w.get_warehouse_stock_quantities(warehouse)[mid] == expected
                    bins = w.LocationInventory.query.filter_by(material_id=mid, warehouse_id=wid)
                    assert [(row.location, row.quantity) for row in bins] == [(loc, expected)]
                    rows = w.StockTransaction.query.filter_by(material_id=mid, warehouse_id=wid)
                    assert sum(row.quantity for row in rows) == expected
            evidence = []
            for model, kind, doc, mid, wid, loc, changes in (
                (w.SubcontractIssue, "subcontract_issue", iid, rm, a, "LEFT", issued),
                (w.SubcontractReceive, "subcontract_receive", rid, fg, b, "RIGHT", received),
            ):
                source = w.db.session.get(model, doc)
                movements = w.StockTransaction.query.filter_by(reference_type=kind, reference_id=doc)
                rows = movements.order_by(w.StockTransaction.id).all()
                if changes is None:
                    assert model is w.SubcontractReceive and source is None
                    assert not rows and not w.SubcontractReceiveItem.query.filter_by(receive_id=doc).count()
                    evidence.append([])
                    continue
                assert source.subcontract_order_id == oid
                assert source.status == ("completed" if len(changes) == 1 else "pending")
                assert [(x.material_id, x.quantity) for x in source.items] == [(mid, 5 if mid == rm else 7)]
                assert [(t.material_id, t.warehouse_id, t.location, t.quantity) for t in rows] == [
                    (mid, wid, loc, qty) for qty in changes]
                evidence.append([t.id for t in rows])
            return evidence

    def post(path):
        response = document_post(client, "/subcontract/" + path, json={})
        assert response.status_code == 200 and response.json["status"] == "success", response.json

    verify(20, 11, [], [], "pending")
    post(f"issue/{iid}/complete")
    first = verify(15, 11, [-5], [], "processing")
    post(f"receive/{rid}/complete")
    second = verify(15, 18, [-5], [7], "completed")
    assert second[0] == first[0]
    post(f"receive/{rid}/revert")
    third = verify(15, 11, [-5], [7, -7], "processing")
    assert third[0] == first[0] and third[1][:-1] == second[1]
    # Pending receipts still prevent reversal. Delete the reversed draft before undoing the issue.
    blocked = document_post(client, f"/subcontract/issue/{iid}/revert", json={})
    assert blocked.status_code == 400 and blocked.json["status"] == "error"
    assert "收货单 SUB-R" in blocked.json["msg"]
    assert verify(15, 11, [-5], [7, -7], "processing") == third
    post(f"receive/{rid}/delete")
    assert verify(15, 11, [-5], None, "processing") == [first[0], []]
    post(f"issue/{iid}/revert")
    last = verify(20, 11, [-5, 5], None, "processing")
    assert last[0][:-1] == first[0] and last[1] == []


def test_ledger_resolves_proven_history_and_identifies_ambiguous_transfer(reports):
    client, ids = reports
    day = date(2026, 9, 2)
    with w.app.app_context():
        a = w.db.session.get(w.Warehouse, ids["warehouse_id"])
        b = w.Warehouse.query.filter_by(code="WB").one()
        unit = w.db.session.get(w.Material, ids["material_id"]).unit_id
        material = w.Material(code="HIST-OWN", name="合成历史件", unit_id=unit, stock=14)
        w.db.session.add(material)
        w.db.session.flush()
        # Missing warehouse/location relies on the source. A stable ID outranks an obsolete label.
        for number, warehouse, wid, text, qty in (
            ("HIST-EMPTY", a.name, None, "", 8),
            ("HIST-OLD", "甲仓旧名", a.id, "甲仓旧名", 2),
            ("HIST-B", b.name, b.id, b.name, 4),
        ):
            doc = w.InOrder(order_no=number, status="completed", warehouse=warehouse,
                            date=day, business_type="其他入库")
            w.db.session.add(doc)
            w.db.session.flush()
            w.db.session.add(w.InOrderItem(in_order_id=doc.id, material_id=material.id,
                                           quantity=qty, price=1, amount=qty))
            w.db.session.add(w.StockTransaction(material_id=material.id, transaction_type="in",
                                               warehouse_id=wid, location=text, reference_type="in_order",
                                               reference_id=doc.id, quantity=qty, created_at=datetime(2026, 9, 3)))
        w.db.session.commit()
        mid, wa, wb = material.id, a.id, b.id

    def read(wid):
        return client.get("/report/api/ledger", query_string=dict(
            warehouse_id=wid, material_id=mid, start_date="2026-09-01", end_date="2026-09-30"))

    def snapshot():
        with w.app.app_context():
            rows = w.StockTransaction.query.filter_by(material_id=mid).order_by(w.StockTransaction.id)
            return [(t.id, t.reference_type, t.reference_id, t.warehouse_id, t.location, t.quantity) for t in rows]

    before = snapshot()
    for wid, expected in ((wa, {"HIST-EMPTY": 8, "HIST-OLD": 2}), (wb, {"HIST-B": 4})):
        response = read(wid)
        assert response.status_code == 200, response.json
        data = response.json
        assert data["summary"] == {"count": len(expected), "quantity": sum(expected.values()),
                                   "amount": sum(expected.values())}
        details = data["data"][1:-1]
        assert {row["reference_no"]: row["in_quantity"] for row in details} == expected
        assert sum(row["in_quantity"] for row in details) == data["data"][-1]["balance_quantity"]
    assert snapshot() == before

    with w.app.app_context():
        uncertain = w.TransferOrder(transfer_no="HIST-AMBIG", date=day, from_warehouse="甲仓",
                                    to_warehouse="乙仓", from_location="", to_location="", status="pending")
        w.db.session.add(uncertain)
        w.db.session.flush()
        w.db.session.add(w.StockTransaction(material_id=mid, transaction_type="transfer_out",
                                           warehouse_id=None, location="", reference_type="transfer",
                                           reference_id=uncertain.id, quantity=-1, created_at=datetime(2026, 9, 3)))
        w.db.session.commit()
    ambiguous = snapshot()
    for wid in (wa, wb):
        response = read(wid)
        assert response.status_code == 400, response.json
        assert "归属待核" in response.json["msg"] and "HIST-AMBIG" in response.json["msg"]
    assert snapshot() == ambiguous
