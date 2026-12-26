"""Quantity-only sales entry must keep prices on the server."""

import json
import re
from tests.template_config import read_config
from datetime import date

import pytest

import app as w
from tests.document_revision_client import document_post
from tests.test_menu_document_regressions import menu_documents  # noqa: F401


@pytest.fixture
def sale_draft(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        w.set_system_setting("price_dimension_enabled", "0")
        w.set_system_setting("sales_outbound_requires_order", "0")
        material = w.db.session.get(w.Material, ids["material"])
        material.price = 987.65
        order = w.db.session.get(w.OutOrder, ids["out_order"]["销售出库"][0])
        order.source_sales_order_id = None
        first = order.items[0]
        first.price = 347.89
        first.amount = 695.78
        free = w.OutOrderItem(
            out_order_id=order.id, material_id=material.id, quantity=1, price=0, amount=0,
        )
        w.db.session.add(free)
        w.db.session.commit()
        payload = {
            "business_type": "销售出库", "date": date.today().isoformat(),
            "customer": order.customer, "warehouse_id": ids["warehouses"][0],
        }
        return clients("warehouse"), payload, order.id, first.id, free.id


def page_variable(response, name):
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    from tests.frontend_page_source import page_html_source
    assert f'const {name} = outAddConfig.{name};' in page_html_source(html)
    return read_config(html, 'outAddConfigData')[name]


@pytest.mark.parametrize("show_price", [False, True])
def test_serialize_material(sale_draft, show_price):
    client, _, order_id, first_id, _ = sale_draft
    with w.app.app_context():
        w.set_system_setting("price_dimension_enabled", "1" if show_price else "0")
        w.db.session.commit()
    manual = client.get("/out_order/add?type=sale")
    editor = client.get(f"/out_order/add?order_id={order_id}")
    for response in (manual, editor):
        material = next(row for row in page_variable(response, "materials") if row["code"] == "MENU-M")
        assert ("price" in material) == show_price
        assert "stock" in material
        if show_price:
            assert material["price"] == 987.65
        else:
            assert "987.65" not in response.get_data(as_text=True)
    line = page_variable(editor, "editItems")[0]
    if show_price:
        assert line["price"] == 347.89
    else:
        assert "price" not in line and line["out_order_item_id"] == first_id
        assert "347.89" not in editor.get_data(as_text=True)
    for path, collection in (
        ("/api/material/search?kw=MENU-M", "data"),
        ("/material/api/by_codes?code=MENU-M", "data"),
        ("/material/api/all?page=1", "materials"),
    ):
        response = client.get(path + ("" if show_price else "&quantity_only=1"))
        assert response.status_code == 200
        material = next(row for row in response.json[collection] if row["code"] == "MENU-M")
        assert ("price" in material) == show_price


def test_quantity_only_create_uses_reference_price_without_posting(sale_draft):
    client, payload, _, _, _ = sale_draft
    response = client.post("/out_order/add", json={
        **payload, "items": [{"code": "MENU-M", "quantity": 2, "price": 0}],
    })
    assert response.status_code == 200, response.get_json()
    with w.app.app_context():
        order = w.db.session.get(w.OutOrder, response.json["id"])
        assert order.status == "pending"
        assert order.items[0].price == 987.65
        assert float(order.total_amount) == 1975.30
        assert w.StockTransaction.query.count() == 0


def test_quantity_only_edit_preserves_distinct_and_zero_prices_for_same_material(sale_draft):
    client, payload, order_id, first_id, free_id = sale_draft
    response = document_post(client, "/out_order/add", json={
        **payload, "order_id": order_id,
        "items": [
            {"code": "MENU-M", "out_order_item_id": free_id, "quantity": 3},
            {"code": "MENU-M", "out_order_item_id": first_id, "quantity": 4},
            {"code": "MENU-M", "out_order_item_id": None, "quantity": 1},
        ],
    })
    assert response.status_code == 200, response.get_json()
    with w.app.app_context():
        order = w.db.session.get(w.OutOrder, order_id)
        assert sorted((row.quantity, row.price) for row in order.items) == [
            (1, 987.65), (3, 0), (4, 347.89),
        ]
        assert float(order.total_amount) == 2379.21
        assert w.StockTransaction.query.count() == 0


def test_quantity_only_edit_rejects_row_id_outside_current_draft(sale_draft):
    client, payload, order_id, first_id, _ = sale_draft
    response = document_post(client, "/out_order/add", json={
        **payload, "order_id": order_id,
        "items": [{"code": "MENU-M", "out_order_item_id": 999999, "quantity": 7}],
    })
    assert response.status_code == 409, response.get_json()
    with w.app.app_context():
        assert w.db.session.get(w.OutOrderItem, first_id).price == 347.89


def test_draft_does_not_reprice_when_price_display_changes_during_edit(sale_draft):
    client, payload, order_id, first_id, _ = sale_draft
    with w.app.app_context():
        w.set_system_setting("price_dimension_enabled", "1")
        w.db.session.commit()
    response = document_post(client, "/out_order/add", json={
        **payload, "order_id": order_id,
        "items": [{"code": "MENU-M", "out_order_item_id": first_id, "quantity": 7}],
    })
    assert response.status_code == 409 and "价格显示设置" in response.json["msg"]
    with w.app.app_context():
        assert w.db.session.get(w.OutOrderItem, first_id).price == 347.89
