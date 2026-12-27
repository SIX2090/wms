"""整单提交时，错误行用本次请求中的行序定位，不能靠料号猜测行。"""
import json

import pytest

from tests.test_web_document_idempotency import receipt_case, w
from services.warehouse_stock_service import apply_stock_delta


@pytest.fixture
def issue_case(receipt_case):
    client, state = receipt_case
    with w.app.app_context():
        assert w.db.engine.url.database == ":memory:"
        wh = w.db.session.get(w.Warehouse, state["warehouse_id"])
        other = w.Warehouse(code="WH2", name="乙仓", status="active")
        unit = w.Unit(code="SET", name="台")
        absent = w.Material(code="OLD", name="旧料", stock=0, status="inactive")
        device = w.Material(code="SET", name="整机", unit=unit, stock=0)
        m = w.Material.query.filter_by(code="RETRY").one()
        w.db.session.add_all([other, unit, absent, device])
        w.db.session.flush()
        w.set_system_setting("price_dimension_enabled", "1")
        with w.app.test_request_context("/"):
            for target, qty in [(wh, 30), (other, 7)]:
                ok, err = apply_stock_delta(m, qty, warehouse=target, reference_type="qa_query", transaction_type="in")
                assert ok, err
        w.db.session.commit()
        yield_data = dict(mid=m.id, first=wh.id, second=other.id)
    return client, yield_data


def _state(ids, qty, orders, items, tx):
    with w.app.app_context():
        assert w.OutOrder.query.count() == orders
        assert w.OutOrderItem.query.count() == items
        assert w.StockTransaction.query.count() == tx
        m = ids["mid"]
        assert w.db.session.get(w.Material, m).stock == qty + 7
        assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, ids["first"]))[m] == qty
        assert w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, ids["second"]))[m] == 7
        assert sum(row.quantity for row in w.StockTransaction.query.all()) == qty + 7


@pytest.mark.parametrize("business", ["领料单", "其他出库"])
@pytest.mark.parametrize("bad,quantity,price,field,reason", [
    ("OLD", 1, 1, "code", "停用"),
    ("MISSING", 1, 1, "code", "不存在"),
    ("SET", 1.25, 1, "quantity", "整数"),
    ("RETRY", 0, 1, "quantity", "数量"),
    ("RETRY", 1, -1, "price", "单价"),
])
def test_out_order_error_targets_second_submitted_line_and_rolls_back_all(
        issue_case, business, bad, quantity, price, field, reason):
    client, ids = issue_case
    body = dict(warehouse_id=ids["first"], business_type=business, customer="合成领用人",
                picker="领料人", save_and_complete=True, prices_visible=True, items=[
                    dict(code="RETRY", quantity=1, price=1),
                    dict(code=bad, quantity=quantity, price=price),
                    dict(code="RETRY", quantity=3, price=1),
                ])
    denied = client.post("/out_order/add", json=body, headers={"X-Idempotency-Key": "rejected-line"})
    assert denied.status_code == 400, denied.json
    _state(ids, 30, 0, 0, 2)
    error = denied.json
    assert error["status"] == "error" and reason in error["msg"]
    assert error.get("line_number") == 2 and error.get("field") == field, error
    assert "第 2 行" in error["msg"]
    if field == "code":
        assert bad in error["msg"] and "选择" in error["msg"]
    body["items"][1] = dict(code="RETRY", quantity=2, price=1)
    numbers = []
    for _ in range(2):
        result = client.post("/out_order/add", json=body, headers={"X-Idempotency-Key": "corrected-line"})
        assert result.status_code == 200 and result.json["completed"], result.json
        numbers.append(result.json["order_no"])
        _state(ids, 24, 1, 3, 5)
        with w.app.app_context():
            assert [row.quantity for row in w.OutOrder.query.one().items] == [1, 2, 3]
    assert numbers[0] == numbers[1]


def test_line_error(issue_case):
    """前 101 行料号相同，最后一行的错误不得按编码错误定位到第一行。"""
    client, ids = issue_case
    data = dict(warehouse_id=ids["first"], business_type="领料单", prices_visible=True,
                save_and_complete=True, items=[dict(code="RETRY", quantity=0.1, price=1) for _ in range(102)])
    data["items"][-1]["price"] = "bad"
    # JSON 在写入路由之前做类型校验，不回显非法值。旧表单仍走业务校验。
    typed = client.post("/out_order/add", json=data, headers={"X-Idempotency-Key": "last-typed-price"})
    assert typed.status_code == 400 and typed.json["code"] == "INVALID_DOCUMENT_INPUT", typed.json
    assert typed.json["msg"] == "字段 第102行单价 格式或长度不正确，请检查后重试"
    _state(ids, 30, 0, 0, 2)
    error = client.post("/out_order/add", data={
        "items": json.dumps(data["items"]), "warehouse_id": ids["first"], "business_type": "领料单",
    }, headers={"X-Idempotency-Key": "last-price"})
    assert error.status_code == 400 and "单价格式" in error.json["msg"], error.json
    _state(ids, 30, 0, 0, 2)
    assert error.json["line_number"] == 102 and error.json["field"] == "price"
    assert "第 102 行" in error.json["msg"] and "RETRY" in error.json["msg"]
    assert typed.json["line_number"] == 102 and typed.json["field"] == "price"
    data["items"][-1]["price"] = 1
    for _ in range(2):
        result = client.post("/out_order/add", json=data, headers={"X-Idempotency-Key": "corrected-last-price"})
        assert result.status_code == 200 and result.json["completed"], result.json
        with w.app.app_context():
            assert w.OutOrder.query.one().status == "completed"
            assert len(w.OutOrder.query.one().items) == 102
            assert w.StockTransaction.query.count() == 104
            assert sum(r.quantity for r in w.StockTransaction.query.all()) == pytest.approx(26.8)
            assert w.db.session.get(w.Material, ids["mid"]).stock == pytest.approx(26.8)
            for key, qty in [("first", 19.8), ("second", 7)]:
                stock = w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, ids[key]))
                assert stock[ids["mid"]] == pytest.approx(qty)
