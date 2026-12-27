"""采购单详情建待办与入库选单带入属于不同动作。"""
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from tests.test_purchase_execution_pending_split import execution, import_env, w


def test_push_explains_draft_status_before_confirmation_and_preserves_stock(execution):
    client, ids, warehouse, other, push, *_ = execution
    with w.app.app_context():
        order_id = w.PurchaseOrder.query.filter_by(order_no="PO-E-01").one().id
        initial_ids = [tx.id for tx in w.StockTransaction.query.all()]
        assert len(initial_ids) == 1
    r = client.get(f"/purchase_order/{order_id}?embedded=1")
    assert r.status_code == 200
    doc = BeautifulSoup(r.data, "html.parser")
    button, = doc.select('button[onclick^="createInOrder("]')
    note = doc.find(id=button.get("aria-describedby", ""))
    assert "草稿" in button.get_text(strip=True)
    assert note and not note.has_attr("hidden")
    assert "不增加库存" in note.get_text() and "核对" in note.get_text()
    assert "生成采购入库草稿" in r.get_data(as_text=True)
    new_id = push(ids["wh_name"], 24)
    with w.app.app_context():
        draft = w.db.session.get(w.InOrder, new_id)
        assert draft.status == "pending" and draft.warehouse == ids['wh_name']
        assert draft.source_purchase_order_id == order_id
        assert [tx.id for tx in w.StockTransaction.query.all()] == initial_ids
        assert w.db.session.get(w.Material, ids["m_ok"]).stock == 40
        assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, warehouse))[ids["m_ok"]] == 40
        assert not w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, other)).get(ids["m_ok"], 0)
    result = client.post(f"/in_order/{new_id}/complete", json={"force": True})
    assert result.status_code == 200 and result.json["status"] == "success", result.json
    with w.app.app_context():
        assert w.db.session.get(w.InOrder, new_id).status == "completed"
        assert w.db.session.get(w.Material, ids["m_ok"]).stock == 64
        assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, warehouse))[ids["m_ok"]] == 64
        assert not w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, other)).get(ids["m_ok"], 0)
        assert w.StockTransaction.query.count() == 2


def test_selecting_a_purchase_order_only_populates_the_open_inbound_form():
    page = (Path(__file__).resolve().parents[1] / "app/static/js/pages/in-order-add.js").read_text("utf-8")
    assert "case 'purchase-apply': return applyPurchaseOrderSelectionToForm();" in page
    modal = page.split("function showPurchaseOrderSelectModal()", 1)[1].split(
        "function loadPurchaseOrderSelectable()", 1)[0]
    assert "带入当前单据" in modal
    assert "只带入明细" in modal and "保存后" in modal
    assert "选采购单生成入库单" not in modal


@pytest.mark.parametrize("mode", ["order", "selection"])
def test_receipt_draft_response_is_clear_and_retries_keep_the_same_order(execution, mode):
    client, ids, warehouse, _, _, _, _ = execution
    with w.app.app_context():
        order = w.PurchaseOrder.query.filter_by(order_no="PO-E-01").one()
        order_id, line_id = order.id, order.items[0].id
        count = w.InOrder.query.count()
    url = (f"/purchase_order/{order_id}/create_in_order" if mode == "order" else
           "/purchase_order/create_in_order_from_selection")
    params = {"warehouse": ids["wh_name"], "items": [{"item_id": line_id, "quantity": 5}]}
    numbers, messages = set(), []
    for _ in range(2):
        result = client.post(url, json=params, headers={"X-Idempotency-Key": f"po-draft-{mode}-20261227"})
        assert result.status_code == 200 and result.json["status"] == "success", result.json
        numbers.add((result.json["id"], result.json["order_no"]))
        messages.append(result.json["msg"])
        with w.app.app_context():
            assert w.InOrder.query.count() == count + 1
            draft = w.db.session.get(w.InOrder, result.json["id"])
            assert draft.status == "pending" and draft.warehouse == ids["wh_name"]
            assert [(row.source_purchase_order_item_id, row.quantity) for row in draft.items] == [(line_id, 5)]
            assert w.StockTransaction.query.count() == 1
            assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, warehouse))[ids["m_ok"]] == 40
    assert len(numbers) == 1
    assert all("草稿" in message and "未入库" in message for message in messages)
