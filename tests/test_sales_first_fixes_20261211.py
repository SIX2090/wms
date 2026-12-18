from datetime import date, timedelta
from io import BytesIO

from bs4 import BeautifulSoup
from openpyxl import load_workbook

import app as w
from tests.document_revision_client import document_post
from tests.test_menu_document_regressions import menu_documents  # noqa: F401


def seed_order(ids, order_no, quantity, price, currency, days, customer_id=None):
    warehouse = w.db.session.get(w.Warehouse, ids["warehouses"][0])
    order = w.SalesOrder(
        order_no=order_no, date=date.today(), delivery_date=date.today() + timedelta(days=days),
        customer_id=customer_id or ids["customer"], warehouse=warehouse.name,
        warehouse_id=warehouse.id, status="confirmed", shipment_status="pending",
        currency=currency, total_amount=quantity * price, remaining_amount=quantity * price,
    )
    w.db.session.add(order)
    w.db.session.flush()
    item = w.SalesOrderItem(
        sales_order_id=order.id, material_id=ids["material"], quantity=quantity,
        shipped_quantity=0, price=price, amount=quantity * price,
        tax_included_amount=quantity * price,
    )
    w.db.session.add(item)
    w.db.session.flush()
    return order.id, item.id


def warehouse_stock(ids, quantity):
    warehouse = w.db.session.get(w.Warehouse, ids["warehouses"][0])
    material = w.db.session.get(w.Material, ids["material"])
    material.stock = quantity
    w.db.session.add(w.StockTransaction(
        material_id=material.id, warehouse_id=warehouse.id, location=warehouse.name,
        transaction_type="in", reference_type="opening", quantity=quantity,
    ))
    original = w.db.session.get(w.SalesOrder, ids["sales"])
    original.status = "cancelled"


def select_outbound(client, key, *items):
    return client.post("/sales/create_outbound_from_selection", json={
        "items": [{"sales_order_item_id": item_id, "quantity": quantity} for item_id, quantity in items],
    }, headers={"X-Idempotency-Key": key})


def test_sales_amounts_and_drafts_follow_currency(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        warehouse_stock(ids, 20)
        _, cny = seed_order(ids, "AUD-CNY-100", 1, 100, "CNY", 2)
        _, usd = seed_order(ids, "AUD-USD-100", 1, 100, "USD", 3)
        w.set_system_setting("price_dimension_enabled", "1")
        w.db.session.commit()
        before = w.OutOrder.query.count()
    client = clients("warehouse")
    for path, label, selector in (
        ("/sales/dashboard", "本月含税销售金额", ".fs-3"),
        ("/sales", "本月销售金额", ".fs-5"),
    ):
        page = BeautifulSoup(client.get(path).get_data(as_text=True), "html.parser")
        assert page.find("div", string=label).parent.select_one(selector).get_text(strip=True) == "CNY 100.00 / USD 100.00"
    result = select_outbound(client, "mixed", (cny, 1), (usd, 1))
    assert result.status_code == 400 and "币别" in result.json["msg"]
    with w.app.app_context():
        assert w.OutOrder.query.count() == before
    assert select_outbound(client, "cny", (cny, 1)).status_code == 200
    assert select_outbound(client, "usd", (usd, 1)).status_code == 200
    with w.app.app_context():
        assert w.OutOrder.query.count() == before + 2
        assert w.StockTransaction.query.count() == 1
    exported = client.get("/sales/outbound/export", query_string={"warehouse_id": ids["warehouses"][0]})
    assert exported.status_code == 200
    workbook = load_workbook(BytesIO(exported.data), read_only=True)
    try:
        rows = list(workbook.active.values)
        assert rows[0][-1] == "币别"
        assert {row[-1] for row in rows[1:] if row[6] in {"AUD-CNY-100", "AUD-USD-100"}} == {"CNY", "USD"}
    finally:
        workbook.close()


def test_historical_mixed_currency_draft_cannot_edit_header_or_complete(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        warehouse_stock(ids, 20)
        _, cny = seed_order(ids, "AUD-HISTORY-CNY", 2, 100, "CNY", 2)
        _, usd = seed_order(ids, "AUD-HISTORY-USD", 2, 100, "USD", 3)
        w.db.session.commit()
    client = clients("warehouse")
    draft = select_outbound(client, "before-mixed", (cny, 1))
    assert draft.status_code == 200
    order_id = draft.json["id"]
    with w.app.app_context():
        order = w.db.session.get(w.OutOrder, order_id)
        order.source_sales_order_id = None
        order.purpose = "选单生成销售出库"
        order.remark = "原说明"
        order.items.append(w.OutOrderItem(material_id=ids["material"], quantity=1, price=100, amount=100,
                                          source_sales_order_item_id=usd))
        w.db.session.commit()
    for path, payload in (
        (f"/out_order/{order_id}/update", {"date": date.today().isoformat(), "remark": "新说明"}),
        (f"/out_order/{order_id}/complete", {}),
    ):
        result = document_post(client, path, json=payload)
        assert result.status_code == 400 and "分别办理出库" in result.json["msg"]
    with w.app.app_context():
        order = w.db.session.get(w.OutOrder, order_id)
        assert order.status == "pending" and order.remark == "原说明"
        assert {item.source_sales_order_item_id for item in order.items} == {cny, usd}
        assert w.db.session.get(w.Material, ids["material"]).stock == 20
        assert w.StockTransaction.query.count() == 1


def test_sales_dispatch_snapshot(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        warehouse_stock(ids, 10)
        first, first_row = seed_order(ids, "AUD-EARLY", 8, 10, "CNY", 1)
        second, second_row = seed_order(ids, "AUD-LATER", 8, 10, "CNY", 8)
        w.db.session.commit()
    client = clients("warehouse")
    dashboard = BeautifulSoup(client.get("/sales/dashboard").get_data(as_text=True), "html.parser")
    card = dashboard.find("span", string="库存不足待核对").find_parent(class_="card")
    assert [node.get_text(strip=True) for node in card.select("tbody a")] == ["AUD-LATER"]
    snapshot = client.get("/sales/availability/selection", query_string=[("order_id", first), ("order_id", second)])
    assert snapshot.status_code == 200
    assert snapshot.json["items"][str(first_row)]["pushable"] == 8
    assert snapshot.json["items"][str(second_row)]["pushable"] == 2
    assert select_outbound(client, "later-too-much", (second_row, 3)).status_code == 400
    assert select_outbound(client, "merged-over-priority", (first_row, 1), (second_row, 8)).status_code == 400
    later = select_outbound(client, "later-two", (second_row, 2))
    earlier = select_outbound(client, "earlier-eight", (first_row, 8))
    assert later.status_code == earlier.status_code == 200
    earlier_id = earlier.json["id"]
    assert select_outbound(client, "earlier-eight", (first_row, 8)).json["id"] == earlier_id
    with w.app.app_context():
        assert w.StockTransaction.query.count() == 1
        assert sorted((row.quantity, row.source_sales_order_item_id) for row in
                      w.OutOrderItem.query.filter(w.OutOrderItem.source_sales_order_item_id.in_((first_row, second_row)))) == [
                          (2, second_row), (8, first_row),
                      ]
    assert document_post(client, f"/out_order/{earlier_id}/complete", json={}).status_code == 200
    with w.app.app_context():
        assert w.db.session.get(w.Material, ids["material"]).stock == 2
        assert w.db.session.get(w.SalesOrderItem, first_row).shipped_quantity == 8
    assert document_post(client, f"/out_order/{earlier_id}/revert", json={}).status_code == 200
    assert document_post(client, f"/out_order/{earlier_id}/delete", json={}).status_code == 200
    with w.app.app_context():
        assert w.db.session.get(w.Material, ids["material"]).stock == 10
        assert w.db.session.get(w.SalesOrderItem, first_row).shipped_quantity == 0
        assert w.db.session.get(w.OutOrder, later.json["id"]).status == "pending"


def test_sales_cumulative_shortage_includes_unfilled_earlier_demand(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        warehouse_stock(ids, 10)
        seed_order(ids, "AUD-EARLY", 12, 10, "CNY", 1)
        seed_order(ids, "AUD-LATER", 8, 10, "CNY", 8)
        w.db.session.commit()
    dashboard = BeautifulSoup(clients("warehouse").get("/sales/dashboard").get_data(as_text=True), "html.parser")
    later_row = dashboard.find("a", string="AUD-LATER").find_parent("tr")
    assert "叠加缺货 累计20.0" in later_row.get_text(" ", strip=True)


def test_manual_sales_requires_customer_before_saving_or_posting(menu_documents):
    clients, ids = menu_documents
    warehouse_id = ids["warehouses"][0]
    with w.app.app_context():
        warehouse_stock(ids, 10)
        w.set_system_setting("sales_outbound_requires_order", "0")
        order = w.db.session.get(w.OutOrder, ids["out_order"]["销售出库"][0])
        order.customer = ""
        order.source_sales_order_id = None
        w.db.session.commit()
        draft_id = order.id
    client = clients("warehouse")
    detail = BeautifulSoup(client.get(f"/out_order/{draft_id}").get_data(as_text=True), "html.parser")
    assert detail.select_one('#editOutboundCustomer').has_attr("required")
    payload = {
        "business_type": "销售出库", "date": date.today().isoformat(),
        "warehouse_id": warehouse_id, "customer": " ",
        "items": [{"material_id": ids["material"], "code": "MENU-M", "quantity": 2, "price": 1}],
    }
    result = client.post("/out_order/add", json=payload)
    assert result.status_code == 400 and "客户" in result.json["msg"]
    header_path = f"/out_order/{draft_id}/update"
    invalid_header = document_post(client, header_path, json={
        "date": date.today().isoformat(), "customer": " ", "remark": "无效修改",
    })
    assert invalid_header.status_code == 400 and "客户" in invalid_header.json["msg"]
    paths = (
        (f"/out_order/{draft_id}/complete", {}),
        ("/out_order/batch_complete", {"ids": [draft_id]}),
        (f"/mobile/api/scan_draft_confirm/{draft_id}", {"order_type": "out"}),
    )
    for path, payload_for_path in paths:
        done = document_post(client, path, json=payload_for_path)
        assert done.status_code == 400 and "客户" in done.json["msg"], (path, done.get_json())
    with w.app.app_context():
        order = w.db.session.get(w.OutOrder, draft_id)
        assert order.status == "pending" and order.remark != "无效修改"
        qty = sum(item.quantity for item in order.items)
        assert w.StockTransaction.query.count() == 1
    assert client.post("/out_order/add", json={**payload, "customer": "合成现场客户"}).status_code == 200
    fixed = document_post(client, header_path, json={"date": date.today().isoformat(), "customer": "合成现场客户"})
    assert fixed.status_code == 200
    assert document_post(client, f"/out_order/{draft_id}/complete", json={}).status_code == 200
    with w.app.app_context():
        assert w.db.session.get(w.OutOrder, draft_id).status == "completed"
        assert w.db.session.get(w.Material, ids["material"]).stock == 10 - qty


def test_sale_detail_hides_money_and_copy_keeps_original_price(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        w.set_system_setting("price_dimension_enabled", "0")
        w.set_system_setting("sales_outbound_requires_order", "0")
        order = w.db.session.get(w.OutOrder, ids["out_order"]["销售出库"][0])
        order.source_sales_order_id = None
        order.items[0].price = 347.89
        order.items[0].amount = 695.78
        w.db.session.commit()
        order_id, item_id = order.id, order.items[0].id
    client = clients("warehouse")
    response = client.get(f"/out_order/{order_id}")
    assert response.status_code == 200
    page = BeautifulSoup(response.get_data(as_text=True), "html.parser")
    price = page.select_one('td[data-column-key="price"]')
    assert not price.get_text(strip=True) and not price.has_attr("data-value")
    assert "347.89" not in response.get_data(as_text=True) and "695.78" not in response.get_data(as_text=True)
    assert page.select_one("#addForm #materialTable")["data-quantity-only"] == "1"
    lookup = client.get("/api/material/search", query_string={"kw": "MENU-M", "quantity_only": "1"})
    assert lookup.status_code == 200 and lookup.json["data"]
    assert all("price" not in row for row in lookup.json["data"])
    copied = document_post(client, f"/out_order/{order_id}/item/add", data={
        "material_code": "MENU-M", "quantity": 3, "copy_source_item_id": item_id,
    })
    assert copied.status_code == 200 and copied.json["status"] == "success", copied.get_json()
    with w.app.app_context():
        item = w.db.session.get(w.OutOrderItem, copied.json["item_id"])
        assert item.price == 347.89 and float(item.amount) == 1043.67
    wrong = document_post(client, f"/out_order/{order_id}/item/add", data={
        "material_code": "MENU-M", "quantity": 3, "copy_source_item_id": 999999,
    })
    assert wrong.status_code == 409
