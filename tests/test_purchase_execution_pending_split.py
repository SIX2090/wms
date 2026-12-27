"""采购执行表必须分开列实收、仍待实收、草稿占用和原单可下推。"""
from datetime import date
from io import BytesIO

from openpyxl import load_workbook
import pytest

from tests.test_purchase_import_integrity_20261213 import import_env, w


@pytest.fixture
def execution(import_env):
    client, ids = import_env
    with w.app.app_context():
        assert w.db.engine.url.database == ":memory:"
        w.set_system_setting("price_dimension_enabled", "1")
        order = w.PurchaseOrder(order_no="PO-E-01", date=date.today(), supplier_id=ids["sup"],
                                status="pending", total_amount=1000, operator_id=ids["user"])
        w.db.session.add(order)
        w.db.session.flush()
        item = w.PurchaseOrderItem(purchase_order_id=order.id, material_id=ids["m_ok"],
                                   quantity=100, received_quantity=0, price=10, amount=1000)
        w.db.session.add(item)
        w.db.session.commit()
        a = w.Warehouse.query.filter_by(code="A").one().id
        b = w.Warehouse.query.filter_by(code="B").one().id
        po, line = order.id, item.id
    c = client()

    def push(name, quantity):
        result = c.post(f"/purchase_order/{po}/create_in_order", json={
            "warehouse": name, "items": [{"item_id": line, "quantity": quantity}],
        })
        assert result.status_code == 200 and result.json["status"] == "success", result.json
        return result.json["id"]

    first = push(ids["wh_name"], 40)
    second = push(ids["wh_name"], 25)
    done = c.post(f"/in_order/{first}/complete", json={"force": True})
    assert done.status_code == 200 and done.json["status"] == "success", done.json
    return c, ids, a, b, push, first, second


def _row(client, warehouse, amounts, *, also_export=False):
    keys = ("order_quantity", "received_quantity", "remaining_quantity", "pending_receive_quantity",
            "remaining_to_push")
    labels = ("采购数量", "已入库数量", "未入库数量", "待办入库数量", "原单可下推")
    url = "/report/api/purchase_order_execution"
    params = {"warehouse_id": warehouse, "page": 1, "page_size": 1}
    for flags in ({}, {"web_print": 1}):
        result = client.get(url, query_string={**params, **flags})
        assert result.status_code == 200, result.get_json(silent=True)
        body = result.get_json()
        assert body["total"] == len(body["data"]) == int(bool(amounts)), body
        if not amounts:
            continue
        row = body["data"][0]
        assert row["order_no"] == "PO-E-01"
        assert tuple(row.get(k) for k in keys) == amounts, row
        assert row["received_amount"] == amounts[1] * 10 and row["remaining_amount"] == amounts[2] * 10
        assert body["summary"]["quantity"] == 100 and body["summary"]["amount"] == 1000
    if also_export:
        res = client.get(url, query_string={**params, "export": "excel"})
        assert res.status_code == 200, res.get_json(silent=True)
        book = load_workbook(BytesIO(res.data), read_only=True, data_only=True)
        try:
            headers, data = list(book.active.values)
            mapped = dict(zip(headers, data))
            assert tuple(float(mapped[k]) for k in labels) == amounts, mapped
        finally:
            book.close()


def test_purchase_draft_is_not_receipt_and_reverting_restores_pending(execution):
    c, ids, a, b, _, first, _ = execution
    for wh in (a, 0):
        _row(c, wh, (100, 40, 60, 25, 35), also_export=True)
    _row(c, b, None)
    with w.app.app_context():
        assert w.db.session.get(w.Material, ids["m_ok"]).stock == 40
        assert w.StockTransaction.query.count() == 1
    undo = c.post(f"/in_order/{first}/revert")
    assert undo.status_code == 200 and undo.json["status"] == "success", undo.json
    _row(c, a, (100, 0, 100, 65, 35), also_export=True)
    with w.app.app_context():
        assert w.db.session.get(w.Material, ids["m_ok"]).stock == 0
        assert sum(tx.quantity for tx in w.StockTransaction.query.all()) == 0


def test_pending_receipts_are_scoped_but_available_to_push_is_per_original_item(execution):
    c, ids, a, b, push, _, _ = execution
    push(ids["wh2"], 15)
    _row(c, b, (100, 0, 100, 15, 20), also_export=True)
    _row(c, a, (100, 40, 60, 25, 20))
    _row(c, 0, (100, 40, 60, 40, 20), also_export=True)


def test_legacy_warehouse_code_and_memory_builder_agree(execution):
    c, _, a, b, _, _, second = execution
    from services.purchase_order_execution_report import _collect_purchase_order_execution_rows

    with w.app.test_request_context("/"):
        draft = w.db.session.get(w.InOrder, second)
        draft.warehouse = "A"
        w.db.session.commit()
        assert _collect_purchase_order_execution_rows({}) == []
        rows = _collect_purchase_order_execution_rows({"all_warehouses": True})
        assert len(rows) == 1
        assert (rows[0].get("pending_receive_quantity"), rows[0].get("remaining_to_push")) == (25, 35)
    _row(c, a, (100, 40, 60, 25, 35))
    _row(c, b, None)


def test_closed_order_cannot_be_pushed_even_with_unreceived_quantity(execution):
    c, _, _, _, _, _, _ = execution
    with w.app.app_context():
        order = w.PurchaseOrder.query.one()
        order.status = "closed"
        w.db.session.commit()
    _row(c, 0, (100, 40, 0, 25, 0))
def test_hidden_prices_remain_hidden_when_draft_fields_are_shown(execution):
    c, _, a, _, _, _, _ = execution
    with w.app.app_context():
        w.set_system_setting("price_dimension_enabled", "0")
        w.db.session.commit()
    url = "/report/api/purchase_order_execution"
    data = c.get(url, query_string={"warehouse_id": a}).get_json()
    row = data["data"][0]
    assert (row["pending_receive_quantity"], row["remaining_to_push"]) == (25, 35)
    assert not {"price", "amount", "received_amount", "remaining_amount"}.intersection(row)
    output = c.get(url, query_string={"warehouse_id": a, "export": "excel"})
    assert output.status_code == 200
    book = load_workbook(BytesIO(output.data), read_only=True, data_only=True)
    try:
        columns = list(book.active.values)[0]
        assert {"待办入库数量", "原单可下推"}.issubset(columns)
        assert not {"单价", "采购金额", "已入库金额", "未入库金额"}.intersection(columns)
    finally:
        book.close()
