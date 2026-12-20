"""BUG-2026-12-20-019 销售来源按原数量反提时，流水必须跟随已核准的原库位。"""
from datetime import date

import pytest

import app as w
from tests.document_revision_client import document_post
from tests.test_fix56_sales import _check_stock, _seed
from tests.test_sales_outbound_source_guard_20261126 import sales_guard_case  # noqa: F401


@pytest.mark.parametrize("reverse_return", [False, True])
def test_sales_original_quantity_reversal_keeps_movement_location(sales_guard_case, reverse_return):
    client, ids = sales_guard_case
    _seed(ids, 1.235)
    with w.app.app_context():
        for warehouse, balance in (("wh_a", 60), ("wh_b", 40)):
            w.db.session.add(w.LocationInventory(material_id=ids["mat"], warehouse_id=ids[warehouse],
                                                 location="BIN", quantity=balance))
        w.set_system_setting("location_management_enabled", "1")
        w.db.session.commit()

    def verify(a, b, shipped):
        _check_stock(ids, a, b, shipped)
        with w.app.app_context():
            for warehouse, balance in (("wh_a", a), ("wh_b", b)):
                row = w.LocationInventory.query.filter_by(material_id=ids["mat"],
                                                           warehouse_id=ids[warehouse]).one()
                assert row.location == "BIN" and row.quantity == pytest.approx(balance, abs=1e-9)

    draft = client.post("/sales/create_outbound_from_selection", json={
        "location": "BIN", "items": [{"sales_order_item_id": ids["soi"], "quantity": 1.235}]},
        headers={"X-Idempotency-Key": "sales-bin"})
    assert draft.status_code == 200, draft.json
    kind, document_id, wid, delta = "out_order", draft.json["id"], ids["wh_a"], -1.235
    path = f"/{kind}/{document_id}"
    assert document_post(client, path + "/complete?force=true", json={}).status_code == 200
    verify(58.765, 40, 1.235)
    expected = (60, 40, 0)
    if reverse_return:
        with w.app.app_context():
            source = w.db.session.get(w.OutOrder, document_id).items[0].id
        returned = client.post("/sales/returns/new", json={
            "shipment_id": document_id, "warehouse_id": ids["wh_b"], "location": "BIN",
            "date": date.today().isoformat(), "items": [{"source_id": source, "quantity": 1.2345}]})
        assert returned.status_code == 200, returned.json
        kind, document_id, wid, delta = "in_order", returned.json["id"], ids["wh_b"], 1.2345
        path = f"/{kind}/{document_id}"
        assert document_post(client, path + "/complete", json={}).status_code == 200
        verify(58.765, 41.2345, 1.235)
        expected = (58.765, 40, 1.235)

    def movements():
        with w.app.app_context():
            rows = w.StockTransaction.query.filter_by(reference_type=kind, reference_id=document_id)
            return [(r.material_id, r.warehouse_id, r.location, r.quantity)
                    for r in rows.order_by(w.StockTransaction.id)]

    posted = [(ids["mat"], wid, "BIN", delta)]
    assert movements() == posted
    result = document_post(client, path + "/revert", json={})
    assert result.status_code == 200 and result.json["status"] == "success", result.json
    verify(*expected)
    assert movements() == posted + [(ids["mat"], wid, "BIN", -delta)]
    deleted = document_post(client, path + "/delete", json={})
    assert deleted.status_code == 200 and deleted.json["status"] == "success", deleted.json
    assert movements() == []
    verify(*expected)
