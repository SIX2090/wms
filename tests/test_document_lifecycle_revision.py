"""A completed and reopened document starts a new confirmation cycle (AND-DEF-21)."""
from datetime import date
from uuid import uuid4

import pytest

from tests.document_revision_client import document_post
from tests.test_audit_20261202_list_complete_revision import _setup_two_operators_ctx
from tests.test_document_create_number_conflicts import case
from tests.test_document_edit_conflicts import revision


@pytest.fixture(params=["in", "out"])
def draft(request):
    direction = request.param
    family = direction + "_order"
    with _setup_two_operators_ctx() as (w, first, second, ids):
        payload = {
            "business_type": "采购入库" if direction == "in" else "领料单",
            "date": date.today().isoformat(),
            "warehouse_id": ids["wh_id"],
            "supplier_id": ids["sup_id"],
            "items": [{"code": ids["mat_code"], "quantity": 3, "price": 2}],
        }
        created = first.post(f"/{family}/add", json=payload)
        assert created.status_code == 200, created.json
        yield w, first, second, ids, family, created.json["id"]


def _read_revision(client, family, order_id, warehouse):
    listing = client.get(f"/api/mobile/{family}/list",
                         query_string={"warehouse": warehouse, "status": "pending"})
    detail = client.get(f"/api/mobile/{family}/{order_id}", query_string={"warehouse": warehouse})
    assert listing.status_code == detail.status_code == 200
    row = next(item for item in listing.json["data"]["items"] if item["id"] == order_id)
    assert row["total_quantity"] == detail.json["data"]["total_quantity"] == 3
    assert row["document_revision"] == detail.json["data"]["document_revision"]
    return row["document_revision"]


def test_confirm_after_reopening_requires_fresh_revision(draft):
    w, first, second, ids, family, order_id = draft
    initial = _read_revision(second, family, order_id, ids["wh_name"])
    for action in ["complete", "revert"]:
        response = document_post(first, f"/{family}/{order_id}/{action}")
        assert response.status_code == 200, response.json

    def stock_snapshot():
        w.db.session.expire_all()
        material = w.db.session.get(w.Material, ids["mat_id"])
        movements = w.StockTransaction.query.filter_by(reference_type=family, reference_id=order_id)
        return material.stock, [(m.id, m.quantity, m.operator_id) for m in movements.order_by(w.StockTransaction.id)]

    def confirm(version):
        return second.post(f"/mobile/api/scan_draft_confirm/{order_id}", json={
            "order_type": family.split("_")[0], "document_revision": version, "request_id": str(uuid4()),
        })

    reopened = _read_revision(second, family, order_id, ids["wh_name"])
    assert reopened != initial, "A reopened document must have a new revision"
    before = stock_snapshot()
    delta = 3 if family == "in_order" else -3
    assert [row[1] for row in before[1]] == [delta, -delta]
    rejected = confirm(initial)
    assert rejected.status_code == 409 and rejected.json["code"] == "DOCUMENT_EDIT_CONFLICT"
    assert "刷新" in rejected.json["msg"]
    assert stock_snapshot() == before
    assert _read_revision(second, family, order_id, ids["wh_name"]) == reopened
    accepted = confirm(reopened)
    assert accepted.status_code == 200, accepted.json
    stock, movements = stock_snapshot()
    assert stock == before[0] + delta
    assert movements[:-1] == before[1] and movements[-1][1:] == (delta, ids["user_b"])


def test_saving_then_restoring_quantity_advances_revision(draft):
    w, first, second, ids, family, order_id = draft
    initial = _read_revision(second, family, order_id, ids["wh_name"])
    model = w.InOrder if family == "in_order" else w.OutOrder
    item_id = w.db.session.get(model, order_id).items[0].id
    for quantity in (30, 3):
        saved = document_post(first, f"/{family}/item/update", data={"id": item_id, "quantity": quantity})
        assert saved.status_code == 200, saved.json
        # The response must still authorize the next edit after this request finishes.
        token = saved.headers["X-WMS-Document-Revision"]
        current = first.get(f"/api/mobile/{family}/{order_id}", query_string={"warehouse": ids["wh_name"]})
        assert current.json["data"]["document_revision"] == token
    assert _read_revision(second, family, order_id, ids["wh_name"]) != initial
    assert w.StockTransaction.query.filter_by(reference_type=family, reference_id=order_id).count() == 0


@pytest.mark.parametrize("family,forward,back", [
    ("purchase_request", "approve", "revert"),
    ("purchase_order", "close", "reopen"),
    ("subcontract", "complete", "revert"),
    ("subcontract", "submit", "revert_to_pending"),
])
def test_detail_revision_after_reopening_other_business_documents(case, family, forward, back):
    import app as w

    clients, ids = case
    with w.app.app_context():
        if family == "purchase_request":
            order = w.PurchaseRequest(request_no="PR-REVISION")
        elif family == "purchase_order":
            order = w.PurchaseOrder(order_no="PO-REVISION")
        else:
            order = w.SubcontractOrder(order_no="SC-REVISION")
        w.db.session.add(order)
        w.db.session.flush()
        if family == "subcontract":
            w.db.session.add(w.SubcontractItem(subcontract_order_id=order.id, material_id=ids["mats"][0], quantity=1))
        w.db.session.commit()
        order_id = order.id
    detail = f"/{family}/{order_id}"
    initial = revision(clients[1], detail)
    assert initial
    for action in (forward, back):
        payload = {}
        if family == 'subcontract' and action == 'complete':
            payload = {'json': {f"short_{ids['mats'][0]}": '试制件取消尾数'}}
        result = document_post(clients[0], f"{detail}/{action}", **payload)
        assert result.status_code == 200, result.json
    assert revision(clients[1], detail) != initial
    rejected = clients[1].post(f"{detail}/{forward}", headers={"X-WMS-Document-Revision": initial})
    assert rejected.status_code == 409 and rejected.json["code"] == "DOCUMENT_EDIT_CONFLICT"
