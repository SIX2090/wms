"""批量扫码的原确认可重放，别人修改过的单据仍要拦截。只用独立内存库。"""
import pytest
from sqlalchemy import func

from tests.test_web_document_idempotency import receipt_case, w  # noqa: F401
from tests.test_document_edit_conflicts import revision
from services.warehouse_stock_service import apply_stock_delta


@pytest.mark.parametrize("mode", ["in", "out"])
@pytest.mark.parametrize("price,edited", [(None, False), (0, False), (2.5, False), (None, True), (2.5, True)])
def test_mobile_batch_confirmation_uses_the_persisted_lines(receipt_case, mode, price, edited):
    client, payload = receipt_case
    model = w.InOrder if mode == "in" else w.OutOrder
    with w.app.app_context():
        assert w.app.testing and str(w.db.engine.url) == "sqlite:///:memory:"
        operator = w.User.query.one()
        operator.role = "warehouse"
        other = w.User(username="batch-editor", role="admin", password_hash="unused", must_change_password=False)
        a = w.db.session.get(w.Warehouse, payload["warehouse_id"])
        b = w.Warehouse(code="SCAN-B", name="周转仓", status="active")
        x = w.Material.query.filter_by(code="RETRY").one()
        y = w.Material(code="SCAN-Y", name="端子", stock=0)
        w.db.session.add_all([other, b, y])
        w.db.session.flush()
        with w.app.test_request_context("/"):
            for wh, mat, qty in [(a, x, 20), (b, x, 11), (a, y, 8)]:
                ok, reason = apply_stock_delta(mat, qty, warehouse=wh, reference_type="opening_stock",
                                               transaction_type="in", operator_id=operator.id)
                assert ok, reason
        aid, bid, xid, yid, uid, second = a.id, b.id, x.id, y.id, operator.id, other.id
        w.db.session.commit()

    def check(status, first_qty=4):
        with w.app.app_context():
            assert model.query.count() == w.InOrder.query.count() + w.OutOrder.query.count() == 1
            order = model.query.one()
            assert order.status == status and order.warehouse == "重试仓"
            lines = sorted(order.items, key=lambda r: r.id)
            assert [(r.material_id, r.quantity) for r in lines] == [(xid, first_qty), (yid, 2), (xid, 3)]
            if mode == "out" and first_qty == 4:
                assert [r.remark for r in lines] == ["机修", "组装", "装配"]
            if first_qty == 4:
                assert order.total_amount == (price or 0) * 9
            txn = w.StockTransaction
            delta = (1 if mode == "in" else -1) if status == "completed" else 0
            assert txn.query.count() == (6 if delta else 3)
            ledger = w.db.session.query(txn.material_id, txn.warehouse_id, func.sum(txn.quantity))
            assert {(m, wh): q for m, wh, q in ledger.group_by(txn.material_id, txn.warehouse_id)} == {
                (xid, aid): 20 + 7 * delta, (xid, bid): 11, (yid, aid): 8 + 2 * delta,
            }
            assert w.db.session.get(w.Material, xid).stock == 31 + 7 * delta
            assert w.db.session.get(w.Material, yid).stock == 8 + 2 * delta
            actual = txn.query.filter_by(reference_type=mode + "_order", reference_id=order.id).all()
            assert len(actual) == (3 if delta else 0)
            assert all(row.operator_id == uid and row.warehouse_id == aid for row in actual)
            return order.id, lines[0].id

    rows = [{"material_code": code, "quantity": qty, "target": use} for code, qty, use in (
        ("RETRY", 4, "机修"), ("SCAN-Y", 2, "组装"), ("RETRY", 3, "装配"))]
    if price is not None:
        for row in rows:
            row["price"] = price
    batch = dict(mode=mode, request_id="batch-1", warehouse="重试仓", lines=rows)
    draft = client.post("/mobile/api/scan_batch_draft", json=batch)
    assert draft.status_code == 200 and draft.json["status"] == "success", draft.json
    data = draft.json["data"]
    oid, line_id = check("pending")
    assert data["order_id"] == oid and data["item_count"] == 3 and data["document_revision"]
    replay = client.post("/mobile/api/scan_batch_draft", json=batch)
    assert replay.status_code == 200 and replay.json == draft.json
    assert check("pending") == (oid, line_id)

    if edited:
        colleague = w.app.test_client()
        with colleague.session_transaction() as session:
            session["_user_id"] = str(second)
            session["_fresh"] = True
        prefix = "/" + mode + "_order/"
        current = revision(colleague, prefix + str(oid))
        assert current
        update = colleague.post(prefix + "item/update", data={"id": line_id, "quantity": 5, "price": price or 0},
                                headers={"X-WMS-Document-Revision": current})
        assert update.status_code == 200 and update.json["status"] == "success", update.json
        assert check("pending", 5) == (oid, line_id)

    path = "/mobile/api/scan_draft_confirm/" + str(oid)
    confirm = dict(order_type=mode, request_id="confirm-1", document_revision=data["document_revision"])
    headers = {"X-WMS-Document-Revision": data["document_revision"]}
    sent = client.post(path, json=confirm, headers=headers)
    if edited:
        assert sent.status_code == 409 and sent.json["code"] == "DOCUMENT_EDIT_CONFLICT"
        assert check("pending", 5) == (oid, line_id)
        return
    assert sent.status_code == 200 and sent.json["status"] == "success", sent.json
    assert check("completed") == (oid, line_id)
    retry = client.post(path, json=confirm, headers=headers)
    assert retry.status_code == 200 and retry.json == sent.json
    assert check("completed") == (oid, line_id)
