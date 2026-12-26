"""Real posting routes, independently checked against signed warehouse movements."""
from datetime import date

import pytest

import app as w
from services.purchase_monitor import build_purchase_order_execution
from tests.document_revision_client import document_post
from tests.test_fix56_sales import _check_stock, _push, _seed
from tests.test_project_equipment_http import engineering_case, receipt_case  # noqa: F401
from tests.test_sales_outbound_source_guard_20261126 import sales_guard_case  # noqa: F401


def _post(client, url, **data):
    response = document_post(client, url, json=data)
    assert response.status_code == 200 and response.json["status"] == "success", response.json
    return response.json


def _movements(kind, doc_id):
    with w.app.app_context():
        rows = w.StockTransaction.query.filter_by(reference_type=kind, reference_id=doc_id)
        return [(row.id, row.material_id, row.warehouse_id, row.quantity)
                for row in rows.order_by(w.StockTransaction.id)]


def test_requisition_uses_only_issuing_warehouse(sales_guard_case):
    """D01-02/06. Warehouse B must never issue against A's opening balance."""
    client, ids = sales_guard_case
    mid = ids["mat2"]
    with w.app.app_context():
        w.set_system_setting("allow_negative_stock", "0")
        w.db.session.commit()

    def verify(expected):
        with w.app.app_context():
            assert w.db.session.get(w.Material, mid).stock == expected
            for name, balance in (("wh_a", expected), ("wh_b", 0)):
                warehouse = w.db.session.get(w.Warehouse, ids[name])
                assert w.get_warehouse_stock_quantities(warehouse).get(mid, 0) == balance
                rows = w.StockTransaction.query.filter_by(material_id=mid, warehouse_id=warehouse.id)
                assert sum(row.quantity for row in rows) == balance

    verify(50)
    items = [{"code": "SG-M2", "quantity": 5}]
    path = "/requisition/save_table"
    rejected = client.post(path, json={"header": {"warehouse_id": ids["wh_b"]}, "items": items})
    assert rejected.status_code == 400 and "库存不足" in rejected.json["msg"], rejected.json
    verify(50)
    draft = _post(client, path, header={"warehouse_id": ids["wh_a"]}, items=items)
    verify(50)
    _post(client, f"/requisition/{draft['id']}/complete")
    verify(45)


def test_two_partial_purchase_receipts_preserve_line_progress_on_reversal(sales_guard_case):
    """D01-03/04/15. A draft reserves capacity but does not receive goods."""
    client, ids = sales_guard_case
    with w.app.app_context():
        supplier = w.Supplier(code="PART", name="合成分批供应商")
        order = w.PurchaseOrder(order_no="PO-PART", status="pending", supplier=supplier)
        w.db.session.add(order)
        w.db.session.flush()
        line = w.PurchaseOrderItem(purchase_order_id=order.id, material_id=ids["mat"],
                                   quantity=7, received_quantity=0, price=10, amount=70)
        w.db.session.add(line)
        w.db.session.commit()
        po, source = order.id, line.id

    def verify(actual, reserved, doc, quantity, state):
        _check_stock(ids, 60 + actual, 40, 0)
        with w.app.app_context():
            receipt = w.db.session.get(w.InOrder, doc)
            assert receipt.status == state
            assert [(r.source_purchase_order_item_id, r.quantity) for r in receipt.items] == [(source, quantity)]
            progress = build_purchase_order_execution(w.db.session.get(w.PurchaseOrder, po))[source]
            assert progress["completed_quantity"] == progress["net_quantity"] == actual
            assert progress["pushed_quantity"] == reserved
            assert progress["pending_receive_quantity"] == reserved - actual
            assert progress["remaining_to_push"] == 7 - reserved

    posted = []
    for received, qty in [(0, 3), (3, 4)]:
        result = _post(client, f"/purchase_order/{po}/create_in_order", warehouse_id=ids["wh_a"],
                       items=[{"item_id": source, "quantity": qty}])
        doc = result["id"]
        verify(received, received + qty, doc, qty, "pending")
        assert not _movements("in_order", doc)
        _post(client, f"/in_order/{doc}/complete")
        verify(received + qty, received + qty, doc, qty, "completed")
        rows = _movements("in_order", doc)
        assert [r[1:] for r in rows] == [(ids["mat"], ids["wh_a"], qty)]
        posted.append((doc, rows))

    _post(client, f"/in_order/{doc}/revert")
    verify(3, 7, doc, 4, "pending")
    assert _movements("in_order", posted[0][0]) == posted[0][1]
    reversal = _movements("in_order", doc)
    assert reversal[:-1] == posted[1][1]
    assert reversal[-1][1:] == (ids["mat"], ids["wh_a"], -4)


def test_split_legacy_shipment_revert_and_repost(sales_guard_case):
    """D01-05/16/20. Settle a recorded 4-decimal source without losing the tail."""
    client, ids = sales_guard_case
    _seed(ids, 1.2345)
    movements = []
    for index, (qty, shipped) in enumerate([(1.23, 1.23), (0.0045, 1.2345)]):
        draft = _push(client, ids, qty, key=f"partial-{index}")
        assert draft.status_code == 200, draft.json
        doc = draft.json["id"]
        path = f"/out_order/{doc}"
        assert not _movements("out_order", doc)
        _post(client, path + "/complete?force=true")
        _check_stock(ids, 60 - shipped, 40, shipped)
        with w.app.app_context():
            order = w.db.session.get(w.OutOrder, doc)
            assert order.status == "completed"
            assert [(r.source_sales_order_item_id, r.quantity) for r in order.items] == [(ids["soi"], qty)]
        rows = _movements("out_order", doc)
        assert [r[1:] for r in rows] == [(ids["mat"], ids["wh_a"], -qty)]
        movements.append((doc, rows))
    assert client.get("/api/sales_order/selectable").json["items"] == []
    assert _push(client, ids, 0.0001, key="excess").status_code == 400
    _post(client, path + "/revert")
    _check_stock(ids, 58.77, 40, 1.23)
    reversed_rows = _movements("out_order", doc)
    assert reversed_rows[:-1] == movements[1][1]
    assert reversed_rows[-1][1:] == (ids["mat"], ids["wh_a"], 0.0045)
    _post(client, path + "/complete?force=true")
    _check_stock(ids, 58.7655, 40, 1.2345)
    assert _movements("out_order", movements[0][0]) == movements[0][1]
    reposted = _movements("out_order", doc)
    assert reposted[:-1] == reversed_rows
    assert reposted[-1][1:] == (ids["mat"], ids["wh_a"], -0.0045)
    assert client.get("/api/sales_order/selectable").json["items"] == []


@pytest.mark.parametrize("kind,delta", [("surplus", 4), ("loss", -4)])
def test_manual_adjustment_and_signed_reversal(sales_guard_case, kind, delta):
    """D01-13. The reverse entry must offset exactly one posted adjustment."""
    client, ids = sales_guard_case
    draft = _post(client, "/adjustment/add", date=date.today().isoformat(),
                  adjustment_type=kind, warehouse_id=ids["wh_a"],
                  items=[{"material_id": ids["mat"], "quantity": 4, "reason": "合成核对"}])
    doc = draft["id"]
    _check_stock(ids, 60, 40, 0)
    _post(client, f"/adjustment/{doc}/complete")
    _check_stock(ids, 60 + delta, 40, 0)
    posted = _movements("adjustment", doc)
    assert [r[1:] for r in posted] == [(ids["mat"], ids["wh_a"], delta)]
    _post(client, f"/adjustment/{doc}/revert")
    _check_stock(ids, 60, 40, 0)
    reversal = _movements("adjustment", doc)
    assert reversal[:-1] == posted
    assert reversal[-1][1:] == (ids["mat"], ids["wh_a"], -delta)


def test_issued_work_order_partial_return_by_document(engineering_case):
    """D01-07. Link the partial receipt to both its issue and its actual work order."""
    from services.work_order_sync import work_order_net_materials
    from tests.test_engineering_chain_20261213 import _case, _release, _stock
    from tests.test_project_equipment_http import _post as flow_post

    client, root, payload, works = _case(engineering_case)
    _, _, wh, mid = engineering_case[1]
    _stock(engineering_case[1])
    _release(client, works)
    rid = flow_post(client, root + "/requisition", payload, "issue")["id"]
    assert not _movements("requisition", rid)
    flow_post(client, f"/requisition/{rid}/complete", {}, "issue-done")
    issued = _movements("requisition", rid)
    assert [r[1:] for r in issued] == [(mid, wh, -6)]

    did = flow_post(client, f"/requisition/{rid}/create_return_draft",
                    {"items": [{"material_id": mid, "quantity": 2}]}, "return")["id"]
    assert not _movements("in_order", did)
    with w.app.app_context():
        assert work_order_net_materials(works[0])[mid] == 6
    flow_post(client, f"/in_order/{did}/complete", {}, "return-done")
    assert _movements("requisition", rid) == issued
    assert [r[1:] for r in _movements("in_order", did)] == [(mid, wh, 2)]
    with w.app.app_context():
        req = w.db.session.get(w.ProductionRequisition, rid)
        ret = w.db.session.get(w.InOrder, did)
        assert req.status == ret.status == "completed"
        assert req.work_order_id == ret.source_work_order_id == works[0]
        assert ret.source_project_requisition_id == rid
        assert ret.work_order_in_kind == "production_return"
        assert [(i.material_id, i.quantity) for i in req.items] == [(mid, 6)]
        assert [(i.material_id, i.quantity) for i in ret.items] == [(mid, 2)]
        assert work_order_net_materials(works[0])[mid] == 4
        assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, wh))[mid] == 2
        assert w.db.session.get(w.Material, mid).stock == 2
