"""Regression tests for sales warehouse commitment and draft reuse."""
import pytest

import app as wms
from tests.test_sales_audit_003_004_concurrency_and_atomic import (
    _make_client, _make_confirmed_order, _reset_db, _seed_base,
)


@pytest.mark.parametrize("legacy_alias", [False, True])
def test_sales_commitment_ignores_overshipped_rows_and_resolves_legacy_warehouse(legacy_alias):
    with wms.app.app_context():
        _reset_db()
        seed = _seed_base()
        warehouse = seed["wh"]
        order, line = _make_confirmed_order(seed["cust"], seed["mat"], 60, "SO-QTY-1")
        excess, excess_line = _make_confirmed_order(seed["cust"], seed["mat"], 10, "SO-QTY-2")
        other = wms.Warehouse(code="WHB", name="仓库B", status="active")
        db = wms.db
        db.session.add(other)
        db.session.flush()
        line.shipped_quantity = 10
        excess_line.shipped_quantity = 30
        excess.warehouse_id = warehouse.id
        order.warehouse_id = None if legacy_alias else warehouse.id
        order.warehouse = f" {warehouse.code} "
        db.session.commit()

        assert wms.get_committed_quantities(warehouse.id) == {line.material_id: 50}
        assert wms.get_committed_quantities(warehouse.id, [order.id]) == {}
        assert wms.get_committed_quantities(other.id) == {}


@pytest.mark.parametrize("repeat", ["selection", "single", "batch"])
def test_find_pending_sales_outbound_by_source_line(repeat):
    with wms.app.app_context():
        _reset_db()
        seed = _seed_base()
        first, a = _make_confirmed_order(seed["cust"], seed["mat"], 15, "SO-COMBINED-1")
        second, b = _make_confirmed_order(seed["cust"], seed["mat"], 15, "SO-COMBINED-2")
        order_id, source_ids = first.id, {a.id, b.id}
    client = _make_client()
    endpoint = "/sales/create_outbound_from_selection"
    payload = {"items": [{"sales_order_item_id": i, "quantity": 10} for i in sorted(source_ids)]}
    created = client.post(endpoint, json=payload)
    assert created.status_code == 200, created.json
    outbound_id = created.json["id"]
    if repeat == "selection":
        response = client.post(endpoint, json=payload)
        assert response.status_code == 400 and response.json["status"] == "error", response.json
    elif repeat == "single":
        response = client.post(f"/sales/{order_id}/create_outbound", json={})
        assert response.status_code == 200 and response.json["id"] == outbound_id, response.json
    else:
        response = client.post("/sales/batch_create_outbound", json={"ids": [order_id]})
        assert response.status_code == 200 and response.json["created"] == [
            {"sales_order_no": "SO-COMBINED-1", "outbound_id": outbound_id,
             "outbound_no": created.json["order_no"], "existing": True}
        ], response.json
    with wms.app.app_context():
        draft = wms.OutOrder.query.one()
        assert draft.id == outbound_id and draft.status == "pending"
        assert draft.source_sales_order_id is None
        assert {line.source_sales_order_item_id for line in draft.items} == source_ids
        assert all(line.shipped_quantity == 0 for line in wms.SalesOrderItem.query.all())
