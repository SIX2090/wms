"""BUG-2026-12-14-016/017 商品来源数量与销售操作回归。"""
from datetime import date
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import load_workbook

import app as w
from tests.document_revision_client import document_post
from tests.test_sales_outbound_source_guard_20261126 import sales_guard_case  # noqa: F401


def _seed(ids, qty):
    with w.app.app_context():
        source = w.db.session.get(w.SalesOrderItem, ids["soi"])
        source.quantity = qty
        source.sales_order.contract_no = "HT-012"
        w.set_system_setting("price_dimension_enabled", "1")
        w.db.session.commit()


def _push(client, ids, qty, key="exact"):
    return client.post("/sales/create_outbound_from_selection", json={
        "items": [{"sales_order_item_id": ids["soi"], "quantity": qty}],
    }, headers={"X-Idempotency-Key": key})


def _check_stock(ids, a, b, shipped):
    with w.app.app_context():
        assert w.db.session.get(w.SalesOrderItem, ids["soi"]).shipped_quantity == pytest.approx(shipped)
        assert w.db.session.get(w.Material, ids["mat"]).stock == pytest.approx(a + b, abs=1e-9)
        for wid, expect in ((ids["wh_a"], a), (ids["wh_b"], b)):
            mat = w.db.session.get(w.Material, ids["mat"])
            warehouse = w.db.session.get(w.Warehouse, wid)
            assert w.api_material_payload(mat, warehouse=warehouse)["stock"] == pytest.approx(expect, abs=1e-9)
            txns = w.StockTransaction.query.filter_by(material_id=ids["mat"], warehouse_id=wid).all()
            assert sum(t.quantity for t in txns) == pytest.approx(expect, abs=1e-9)


@pytest.mark.parametrize("qty", [1.235, 1.2345, 0.0001])
def test_sales_quantity_real_document_and_revert(sales_guard_case, qty):
    client, ids = sales_guard_case
    _seed(ids, qty)
    row = client.get("/api/sales_order/selectable").json["items"][0]
    assert row["quantity"] == row["remaining_quantity"] == qty
    result = _push(client, ids, qty)
    assert result.status_code == 200, result.json
    oid = result.json["id"]
    with w.app.app_context():
        line = w.db.session.get(w.OutOrder, oid).items[0]
        assert line.quantity == qty and line.source_sales_order_item_id == ids["soi"]
        assert line.amount == w.round_money_product(qty, 10)
    _check_stock(ids, 60, 40, 0)
    posted = document_post(client, f"/out_order/{oid}/complete?force=true", json={})
    assert posted.status_code == 200, posted.json
    _check_stock(ids, 60 - qty, 40, qty)
    assert client.get("/api/sales_order/selectable").json["items"] == []
    exported = client.get("/sales/outbound/export", query_string={"warehouse_id": ids["wh_a"]})
    book = load_workbook(BytesIO(exported.data), read_only=True)
    try:
        assert any(qty in row for row in book.active.values)
    finally:
        book.close()
    reverted = document_post(client, f"/out_order/{oid}/revert", json={})
    assert reverted.status_code == 200, reverted.json
    _check_stock(ids, 60, 40, 0)


def test_sales_quantity_over_limit_and_repeated_rows(sales_guard_case):
    client, ids = sales_guard_case
    _seed(ids, 1.235)
    for i, qty in enumerate([1.24, 1.2351, 1.23456]):
        assert _push(client, ids, qty, str(i)).status_code == 400
    single = client.post(f"/sales/{ids['so']}/create_outbound", json={
        "items": [{"sales_order_item_id": ids["soi"], "quantity": .6176}] * 2})
    assert single.status_code == 400, single.json
    with w.app.app_context():
        assert w.OutOrder.query.count() == 0
    _check_stock(ids, 60, 40, 0)
    exact = client.post(f"/sales/{ids['so']}/create_outbound", json={
        "items": [{"sales_order_item_id": ids["soi"], "quantity": .6175}] * 2})
    assert exact.status_code == 200, exact.json
    with w.app.app_context():
        draft = w.OutOrder.query.one()
        assert len(draft.items) == 1 and draft.items[0].quantity == 1.235
    _check_stock(ids, 60, 40, 0)


def test_sales_quantity_fractional_return(sales_guard_case):
    client, ids = sales_guard_case
    _seed(ids, 1.235)
    result = client.post(f"/sales/{ids['so']}/create_outbound", json={})
    assert result.status_code == 200, result.json
    oid = result.json["id"]
    posted = document_post(client, f"/out_order/{oid}/complete?force=true", json={})
    assert posted.status_code == 200, posted.json
    _check_stock(ids, 58.765, 40, 1.235)
    with w.app.app_context():
        line_id = w.db.session.get(w.OutOrder, oid).items[0].id
    payload = {"shipment_id": oid, "warehouse_id": ids["wh_b"], "date": date.today().isoformat(),
               "items": [{"source_id": line_id, "quantity": 1.2345}]}
    returned = client.post("/sales/returns/new", json=payload)
    assert returned.status_code == 200, returned.json
    rid = returned.json["id"]
    posted = document_post(client, f"/in_order/{rid}/complete?force=true", json={})
    assert posted.status_code == 200, posted.json
    _check_stock(ids, 58.765, 41.2345, 1.235)
    report = client.get("/report/api/customer_reconciliation", query_string={
        "warehouse_id": ids["wh_b"], "start_date": date.today().isoformat(),
        "end_date": date.today().isoformat(), "statement_review": "period", "contract_no": "HT-012"})
    assert report.json["summary"]["quantity"] == -1.2345
    reverted = document_post(client, f"/in_order/{rid}/revert", json={})
    assert reverted.status_code == 200, reverted.json
    _check_stock(ids, 58.765, 40, 1.235)


def test_sales_quantity_page_contracts():
    app_dir = Path(__file__).resolve().parents[1] / "app"
    quote = (app_dir / "templates/sales_quote.html").read_text("utf-8")
    assert '<th data-column-key="column_4" data-field-settings-required="true">操作</th>' in quote
    assert "document-material-picker.js" in quote
    selection = (app_dir / "templates/sales_outbound_selection.html").read_text("utf-8")
    assert 'step="0.0001"' in selection
    assert 'id="selectionTable" data-disable-auto-resize="true"' in selection
    dashboard = (app_dir / "templates/sales_dashboard.html").read_text("utf-8")
    assert 'name="search"' in dashboard

def test_sales_quantity():
    from services.sales_report_analytics import sales_quantity
    assert sales_quantity(1.235 - 1.2345) == .0005
    assert sales_quantity(.0001) == .0001


def test_sales_quantity_location_and_partial_limits(sales_guard_case):
    client, ids = sales_guard_case
    _seed(ids, 1.235)
    with w.app.app_context():
        for name, onhand in (("wh_a", 60), ("wh_b", 40)):
            w.db.session.add(w.LocationInventory(material_id=ids["mat"], warehouse_id=ids[name], location="BIN", quantity=onhand))
        w.set_system_setting("location_management_enabled", "1")
        w.db.session.commit()

    def select(qty):
        return client.post("/sales/create_outbound_from_selection", json={
            "location": "BIN", "items": [{"sales_order_item_id": ids["soi"], "quantity": qty}]},
            headers={"X-Idempotency-Key": f"bin-{qty}"})

    for qty, shipped in [(1.2345, 1.2345), (.0005, 1.235)]:
        page = client.get("/sales/availability/selection", query_string={"order_id": ids["so"]})
        assert page.json["items"][str(ids["soi"])]["pushable"] == (1.235 if qty == 1.2345 else .0005)
        if qty == .0005:
            assert select(.0006).status_code == 400
        draft = select(qty)
        assert draft.status_code == 200, draft.json
        oid = draft.json["id"]
        result = document_post(client, f"/out_order/{oid}/complete?force=true", json={})
        assert result.status_code == 200, result.json
        _check_stock(ids, 60-shipped, 40, shipped)
        with w.app.app_context():
            location = w.LocationInventory.query.filter_by(material_id=ids["mat"], warehouse_id=ids["wh_a"]).one()
            assert location.quantity == pytest.approx(60-shipped, abs=1e-9)
    reverted = document_post(client, f"/out_order/{oid}/revert", json={})
    assert reverted.status_code == 200, reverted.json
    _check_stock(ids, 58.7655, 40, 1.2345)


def test_sales_quantity_quotation_and_print(sales_guard_case):
    client, ids = sales_guard_case
    _seed(ids, 1.235)
    quote = {"customer_id": ids["cust"], "date": date.today().isoformat(), "valid_until": date.today().isoformat(),
             "currency": "CNY", "items": [{"code": "SG-M1", "quantity": 1.235, "price": 12, "tax_rate": .13}]}
    saved = client.post("/sales/quotes/save", json=quote, headers={"X-Idempotency-Key": "precision-quote"})
    assert saved.status_code == 200, saved.json
    with w.app.app_context():
        from models import SalesQuotation
        assert SalesQuotation.query.one().items[0]["quantity"] == 1.24
    quote["items"][0]["quantity"] = 1.23456
    rounded = client.post("/sales/quotes/save", json=quote, headers={"X-Idempotency-Key": "rounded-quote"})
    assert rounded.status_code == 200
    with w.app.app_context():
        assert sorted(q.items[0]["quantity"] for q in SalesQuotation.query.all()) == [1.23, 1.24]
    quote["items"][0]["quantity"] = .0001
    assert client.post("/sales/quotes/save", json=quote, headers={"X-Idempotency-Key": "invalid-quote"}).status_code == 400
    oid = _push(client, ids, 1.235).json["id"]
    for price in (True, False):
        with w.app.app_context():
            w.set_system_setting("price_dimension_enabled", "1" if price else "0")
            w.db.session.commit()
        page = client.get(f"/out_order/{oid}/print_excel")
        sheet = load_workbook(BytesIO(page.data)).active
        assert sheet["E4"].value == 1.235 and sheet["E4"].number_format.endswith("####")
        assert "数量合计" in str(list(sheet.values)) and "签收日期" in str(list(sheet.values))
        assert ("金额" in str(list(sheet.values))) == price
        assert (12.35 in [cell.value for cell in sheet[4]]) == price
        html = client.get(f"/out_order/{oid}/print?format=html").get_data(as_text=True)
        assert "1.235" in html and "数量合计" in html and "签收日期" in html and "SO-SG-001" in html
        assert ("12.35" in html) == price

def test_sales_quantity_reports_and_mixed_lines(sales_guard_case):
    client, ids = sales_guard_case
    _seed(ids, 1.235)
    result = _push(client, ids, 1.235)
    oid = result.json["id"]
    with w.app.app_context():
        doc = w.db.session.get(w.OutOrder, oid)
        doc.source_sales_order_id = None
        extra = w.OutOrderItem(out_order_id=oid, material_id=ids["mat"], quantity=1.235, price=10, amount=12.35)
        w.db.session.add(extra)
        w.db.session.commit()
        xid = extra.id
    blocked = document_post(client, f"/out_order/{oid}/complete?force=true", json={})
    assert blocked.status_code == 400 and blocked.json["msg"] == "选单生成的销售出库缺少来源明细，请从原销售订单下推"
    _check_stock(ids, 60, 40, 0)
    with w.app.app_context():
        w.db.session.delete(w.db.session.get(w.OutOrderItem, xid))
        w.db.session.commit()
    posted = document_post(client, f"/out_order/{oid}/complete?force=true", json={})
    assert posted.status_code == 200, posted.json
    _check_stock(ids, 58.765, 40, 1.235)
    today = date.today().isoformat()
    filters = {"warehouse_id": ids["wh_a"], "start_date": today, "end_date": today, "material_code": "SG-M1"}
    for report in ("material_movement", "warehouse_monthly", "ledger", "all_outbound_detail"):
        response = client.get("/report/api/" + report, query_string=filters)
        assert response.status_code == 200, (report, response.json)
        rows = response.json["data"]
        if report == "all_outbound_detail":
            assert rows[0]["quantity"] == 1.235
        else:
            row = next(row for row in rows if row.get("reference_type") == "本期合计") if report == "ledger" else rows[0]
            assert row["out_quantity"] == 1.235, (report, row)
            assert row.get("balance_quantity", row.get("ending_quantity")) == pytest.approx(58.765)
    for route in ("/sales/reconciliation/export", "/sales/outflow_report/export",
                  "/report/api/all_outbound_detail", "/report/api/warehouse_monthly"):
        response = client.get(route, query_string={**filters, "export": "excel"})
        assert response.status_code == 200, (route, response.status_code)
        book = load_workbook(BytesIO(response.data), read_only=True)
        try:
            assert any(1.235 in row for row in book.active.values), (route, list(book.active.values)[:4])
        finally:
            book.close()
    for route in ("/sales/reconciliation", "/sales/outflow_report"):
        page = client.get(route, query_string=filters)
        assert page.status_code == 200 and "1.235" in page.get_data(as_text=True), route


def test_sales_delivery_customer_reference(sales_guard_case):
    client, ids = sales_guard_case
    _seed(ids, 1.235)
    with w.app.app_context():
        customer = w.db.session.get(w.Customer, ids["cust"])
        customer.contact = "测试收件人"
        customer.phone = "00000000000"
        customer.address = "测试收件地址"
        w.db.session.commit()
    oid = _push(client, ids, 1.235).json["id"]
    form = client.get("/out_order/add?type=sale").get_data(as_text=True)
    assert "经办人" in form and ">领料人<" not in form
    detail = client.get(f"/out_order/{oid}").get_data(as_text=True)
    assert "测试收件人" in detail and "00000000000" in detail and "测试收件地址" in detail
    assert "领料人" not in detail and "经办人" in detail
    assert client.get(f"/sales/shipments/new?source_id={oid}").status_code == 400
    posted = document_post(client, f"/out_order/{oid}/complete?force=true", json={})
    assert posted.status_code == 200, posted.json
    repeated = document_post(client, f"/out_order/{oid}/complete?force=true", json={})
    assert repeated.status_code in (400, 409) and "领料单" not in repeated.json["msg"]
    _check_stock(ids, 58.765, 40, 1.235)
    source = client.get("/sales/shipments/sources").json["data"][0]
    assert source["destination"] == "测试收件地址" and "00000000000" in source["contact_hint"]
    form = client.get(f"/sales/shipments/new?source_id={oid}").get_data(as_text=True)
    assert "测试收件人" in form and "00000000000" in form
    printed = client.get(f"/out_order/{oid}/print").get_data(as_text=True)
    assert "00000000000" not in printed


def test_sales_return_warning_keeps_minimum_two_and_actual_four(sales_guard_case):
    _, ids = sales_guard_case
    with w.app.app_context():
        line = w.db.session.get(w.SalesOrderItem, ids["soi"])
        for qty, expected in [(10, "10.00"), (1.235, "1.235"), (1.2345, "1.2345")]:
            line.shipped_quantity = qty
            ok, message = w.validate_sales_return_quantity(line, 11, "SG-M1")
            assert not ok and f"可退数量 {expected}（物料 SG-M1）" in message
        w.db.session.rollback()


def test_deployment_group_keeps_internal_title_and_operator_text(sales_guard_case):
    with w.app.app_context():
        definition = next(g for g in w.SYSTEM_SETTING_GROUPS if g["key"] == "deployment")
        assert definition["title"] == "运维更新"
        group = next(g for g in w.get_grouped_system_settings() if g["key"] == "deployment")
        assert group["title"] == "程序更新"
        update = next(v for v in group["settings"] if v["key"] == "github_auto_update_enabled")
        assert update["default"] == "0" and update["label"] == "启动时自动更新程序"


@pytest.mark.parametrize("shipped,returned,may_edit,may_revert", [
    (1.2345, 1.2345, True, False),
    (1.235, 1.2351, False, False),
    (1.2345, 1.2344, True, True),
    (1.235, 1.235, True, False),
])
def test_sales_historical_return_guard_four_places(sales_guard_case, shipped, returned, may_edit, may_revert):
    from services.document_return_guard import completed_sales_return_check, sales_outbound_revert_check
    _, ids = sales_guard_case
    with w.app.app_context():
        source = w.db.session.get(w.SalesOrderItem, ids["soi"])
        source.shipped_quantity = shipped
        warehouse = w.db.session.get(w.Warehouse, ids["wh_a"]).name
        # Historical lines reference the sales order but carry no outbound push link.
        inbound = w.InOrder(order_no="H-RETURN", status="completed", business_type="销售退货入库",
                            warehouse=warehouse, source_sales_order_id=ids["so"], customer_id=ids["cust"])
        outbound = w.OutOrder(order_no="H-OUT", status="completed", business_type="销售出库",
                              warehouse=warehouse, source_sales_order_id=ids["so"])
        w.db.session.add_all([inbound, outbound])
        w.db.session.flush()
        w.db.session.add_all([
            w.InOrderItem(in_order_id=inbound.id, quantity=returned, material_id=ids["mat"],
                          source_sales_order_item_id=source.id, price=0, amount=0),
            w.OutOrderItem(out_order_id=outbound.id, quantity=0.0001, material_id=ids["mat"],
                           source_sales_order_item_id=source.id, price=0, amount=0),
        ])
        allowed, message = completed_sales_return_check(inbound)
        assert allowed is may_edit, message
        if not allowed:
            assert "1.2351" in message and "已发货数量 1.235" in message
        assert sales_outbound_revert_check(outbound)[0] is may_revert
        w.db.session.rollback()



@pytest.mark.parametrize("quantity,sent,left,amount", [
    (3.125, 3.1245, .0005, "6.25"),
    ("1.2345", 1.23, .0045, "2.47"),
    (.0001, .0001, 0, "0.00"),
])
def test_sales_excel_source_quantity_and_balance(sales_guard_case, quantity, sent, left, amount):
    """BUG-2026-12-20-017: Excel 来源、金额、实发和待发量均按原数量核算。"""
    from decimal import Decimal
    from types import SimpleNamespace
    from tests.test_sales_contract_identity_20261213 import _post_excel

    client, ids = sales_guard_case
    with w.app.app_context():
        w.db.session.add(w.Contract(contract_no="SO-HT", project_name="合成项目", status="active"))
        w.set_system_setting("price_dimension_enabled", "1")
        w.db.session.commit()
    row = ["SO-XLS", "测试客户甲", "销售甲仓", "SG-M1", quantity, 2, "CNY",
           date.today().isoformat(), "SO-HT", "合成项目"]
    reviewed = _post_excel(SimpleNamespace(client=client), [row])
    assert reviewed.status_code == (400 if float(quantity) < .005 else 409)
    with w.app.app_context():
        assert w.SalesOrder.query.filter_by(order_no="SO-XLS").count() == 0
    # New imports may no longer create such records. Reconstruct the pre-upgrade order
    # after exercising the ordinary two-place importer. Keep the full old closeout path.
    row[4] = 1.15
    imported = _post_excel(SimpleNamespace(client=client), [row])
    assert imported.status_code == 200 and imported.json["item_count"] == 1, imported.json
    with w.app.app_context():
        order = w.SalesOrder.query.filter_by(order_no="SO-XLS").one()
        line, = order.items
        assert line.quantity == 1.15 and line.amount == order.total_amount == Decimal("2.30")
        line.quantity = float(quantity)
        line.amount = order.total_amount = (Decimal(str(quantity))*Decimal(2)).quantize(Decimal("0.01"))
        w.db.session.commit()
        w.db.session.expire_all()
        assert line.quantity == float(quantity)
        assert line.amount == order.total_amount == Decimal(amount)
        assert order.status == "draft" and line.shipped_quantity == 0
        origin = dict(ids, so=order.id, soi=line.id)

    def remaining():
        response = client.get("/api/sales_order/selectable")
        assert response.status_code == 200 and not response.json["truncated"]
        return [item["remaining_quantity"] for item in response.json["items"]
                if item["sales_order_item_id"] == origin["soi"]]

    assert client.post(f"/sales/{origin['so']}/confirm", json={}).status_code == 200
    assert remaining() == [float(quantity)]
    draft = _push(client, origin, sent)
    assert draft.status_code == 200, draft.json
    _check_stock(origin, 60, 40, 0)
    route = f"/out_order/{draft.json['id']}"
    assert document_post(client, route + "/complete?force=true", json={}).status_code == 200
    _check_stock(origin, 60 - sent, 40, sent)
    assert remaining() == ([left] if left else [])
    assert document_post(client, route + "/revert", json={}).status_code == 200
    _check_stock(origin, 60, 40, 0)
    assert remaining() == [float(quantity)]


def test_sales_excel_excess_precision_does_not_create_order(sales_guard_case):
    from types import SimpleNamespace
    from tests.test_sales_contract_identity_20261213 import _post_excel

    client, ids = sales_guard_case
    rows = [[number, "测试客户甲", "销售甲仓", "SG-M1", qty, 2]
            for number, qty in (("SO-BAD1", 3.12501), ("SO-BAD2", "1.23456"), ("SO-GOOD", 2))]
    result = _post_excel(SimpleNamespace(client=client), rows)
    assert result.status_code == 409 and result.json["code"] == "DECIMAL_REVIEW"
    assert "3.12501 → 3.13" in result.json["msg"] and "1.23456 → 1.23" in result.json["msg"]
    with w.app.app_context():
        assert w.SalesOrder.query.filter(w.SalesOrder.order_no.in_(["SO-BAD1", "SO-BAD2"])).count() == 0
        assert w.SalesOrder.query.filter_by(order_no="SO-GOOD").count() == 0
    accepted = _post_excel(SimpleNamespace(client=client), rows, decimal_confirmation=result.json["confirmation"])
    assert accepted.status_code == 200 and accepted.json["count"] == accepted.json["item_count"] == 3
    with w.app.app_context():
        for number, qty, total in [("SO-BAD1", 3.13, 6.26), ("SO-BAD2", 1.23, 2.46)]:
            doc = w.SalesOrder.query.filter_by(order_no=number).one()
            assert doc.items[0].quantity == qty and float(doc.total_amount) == total
        order = w.SalesOrder.query.filter_by(order_no="SO-GOOD").one()
        assert len(order.items) == 1 and order.items[0].quantity == 2
    _check_stock(ids, 60, 40, 0)


@pytest.mark.parametrize("qty,expected", [(1.23456, 1.23), (1.235, 1.24), (0.005, 0.01)])
def test_new_sales_dispatch_rounds_before_reservation(sales_guard_case, qty, expected):
    client, ids = sales_guard_case
    _seed(ids, 2)
    pushed = _push(client, ids, qty)
    assert pushed.status_code == 200, pushed.json
    with w.app.app_context():
        draft = w.db.session.get(w.OutOrder, pushed.json["id"])
        assert draft.items[0].quantity == expected
    _check_stock(ids, 60, 40, 0)
    route = f"/out_order/{pushed.json['id']}"
    assert document_post(client, route + "/complete?force=true", json={}).status_code == 200
    _check_stock(ids, 60 - expected, 40, expected)
    assert document_post(client, route + "/revert", json={}).status_code == 200
    _check_stock(ids, 60, 40, 0)
