"""Follow homepage counts through the actual document lists and workbook export."""
from datetime import date, timedelta
from io import BytesIO
from urllib.parse import parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup
from openpyxl import load_workbook
import pytest

import app as w
from tests.test_menu_document_regressions import menu_documents


def page(response):
    assert response.status_code == 200, (response.status_code, response.location)
    return BeautifulSoup(response.data, "html.parser")


def card_for(home, title):
    return next(
        card for card in home.select(".summary-card")
        if (label := card.select_one(".label")) and label.get_text(strip=True) == title
    )


def document_numbers(html, table):
    return [link.get_text(strip=True) for link in
            html.select(f"#{table} tbody td[data-column-key=order_no] > a")]


def test_today_receipt_and_requisition_cards_match_list_in_default_warehouse(menu_documents):
    clients, ids = menu_documents
    today = date.today()
    with w.app.app_context():
        default, other = (w.db.session.get(w.Warehouse, warehouse_id) for warehouse_id in ids["warehouses"])
        w.set_system_setting("prefer_default_warehouse", "1")
        for number, business, date_value, state, warehouse in (
            ("HOME-REQ-NORMAL", "领料单", today, "completed", default.name),
            ("HOME-REQ-HIST", "Android扫码出库", today, "completed", default.code),
            ("HOME-REQ-EMPTY", None, today, "completed", default.name),
            ("HOME-REQ-OTHER-WH", "领料单", today, "completed", other.name),
            ("HOME-REQ-SALE", "销售出库", today, "completed", default.name),
            ("HOME-REQ-RETURN", "采购退货出库", today, "completed", default.name),
            ("HOME-REQ-OTHER-OUT", "其他出库", today, "completed", default.name),
            ("HOME-REQ-DRAFT", "领料单", today, "pending", default.name),
            ("HOME-REQ-YESTERDAY", "领料单", today - timedelta(days=1), "completed", default.name),
        ):
            row = w.OutOrder(order_no=number, business_type=business, status=state,
                             date=date_value, warehouse=warehouse)
            w.db.session.add(row)
            if number == "HOME-REQ-NORMAL":
                w.db.session.flush()
                w.db.session.add_all([w.OutOrderItem(
                    out_order_id=row.id, material_id=ids["material"], quantity=1,
                    price=2, amount=2,
                ) for _ in range(2)])
        w.db.session.add_all([
            w.InOrder(order_no="HOME-IN-DEFAULT", business_type="采购入库", status="completed",
                      date=today, warehouse=default.code),
            w.InOrder(order_no="HOME-IN-OTHER", business_type="其他入库", status="completed",
                      date=today, warehouse=other.name),
        ])
        w.db.session.commit()
        assert w.get_default_warehouse().id == default.id

    client = clients("warehouse")
    home = page(client.get("/"))
    for label, table, expected in (
        ("今日领料", "outOrderTable", {"HOME-REQ-NORMAL", "HOME-REQ-HIST", "HOME-REQ-EMPTY"}),
        ("今日入库", "inOrderTable", {"HOME-IN-DEFAULT"}),
    ):
        card = card_for(home, label)
        displayed = int(card.select_one(".value").get_text(strip=True))
        assert displayed == len(expected), label
        target = page(client.get(card["href"]))
        numbers = document_numbers(target, table)
        assert set(numbers) == expected
        if table == "outOrderTable":
            assert len(numbers) == len(expected) + 1, "card counts documents, list displays item rows"


def test_today_cards_prompt_to_choose_warehouse_when_no_default_applies(menu_documents):
    clients, ids = menu_documents
    with w.app.app_context():
        w.set_system_setting("prefer_default_warehouse", "0")
        warehouse = w.db.session.get(w.Warehouse, ids["warehouses"][0])
        w.db.session.add(w.OutOrder(order_no="HOME-WITHOUT-DEFAULT", business_type="领料单",
                                  date=date.today(), status="completed", warehouse=warehouse.name))
        w.db.session.commit()
        assert w.get_default_warehouse() is None
    client = clients("warehouse")
    home = page(client.get("/"))
    for label, table in (("今日领料", "outOrderTable"), ("今日入库", "inOrderTable")):
        card = card_for(home, label)
        assert "请选择仓库" in card.get_text(strip=True)
        assert not document_numbers(page(client.get(card["href"])), table)


@pytest.mark.parametrize("role", ["warehouse", "purchase"])
def test_purchase_order_overdue_filter(menu_documents, role):
    clients, ids = menu_documents
    today = date.today()
    date_in_scope = today - timedelta(days=5)
    with w.app.app_context():
        supplier_id = w.Supplier.query.filter_by(code="MENU-S").one().id
        for number, status, expected_date, order_date in (
            ("HOME-PO-PENDING", "pending", today - timedelta(days=3), date_in_scope),
            ("HOME-PO-PARTIAL", "partial", today - timedelta(days=1), date_in_scope),
            ("HOME-PO-EARLIER", "pending", today - timedelta(days=4), date_in_scope - timedelta(days=1)),
            ("HOME-PO-DUE-TODAY", "pending", today, date_in_scope),
            ("HOME-PO-DUE-LATER", "partial", today + timedelta(days=1), date_in_scope),
            ("HOME-PO-NO-DUE-DATE", "pending", None, date_in_scope),
            ("HOME-PO-COMPLETED", "completed", today - timedelta(days=2), date_in_scope),
            ("HOME-PO-CLOSED", "closed", today - timedelta(days=2), date_in_scope),
        ):
            order = w.PurchaseOrder(order_no=number, status=status, expected_date=expected_date,
                                    date=order_date, supplier_id=supplier_id)
            w.db.session.add(order)
            w.db.session.flush()
            w.db.session.add(w.PurchaseOrderItem(
                purchase_order_id=order.id, material_id=ids["material"], quantity=5, price=2
            ))
        w.db.session.commit()

    def listed_numbers(html):
        return [link.get_text(strip=True) for link in html.select("#purchaseOrderTable tbody td a")
                if link.get_text(strip=True).startswith("HOME-PO-")]

    def assert_export(html, expected):
        href = html.select_one('a[href^="/purchase_order/export"]')["href"]
        response = client.get(href)
        assert response.status_code == 200
        workbook = load_workbook(BytesIO(response.data), read_only=True, data_only=True)
        try:
            assert sorted(values[0] for values in list(workbook.active.values)[1:]) == sorted(expected)
        finally:
            workbook.close()

    client = clients(role)
    card = card_for(page(client.get("/")), "逾期采购")
    assert card.select_one(".value").get_text(strip=True) == "3"
    by_due = page(client.get(card["href"]))
    expected = ["HOME-PO-EARLIER", "HOME-PO-PENDING", "HOME-PO-PARTIAL"]
    assert listed_numbers(by_due) == expected
    assert_export(by_due, expected)

    link = urlsplit(card["href"])
    query = parse_qs(link.query)
    query.update(date_start=date_in_scope.isoformat(), date_end=date_in_scope.isoformat())
    filtered = page(client.get(link.path + "?" + urlencode(query, doseq=True)))
    assert listed_numbers(filtered) == expected[1:]
    assert_export(filtered, expected[1:])

    # The adjacent open-order card uses a synthetic status too.
    open_card = card_for(page(client.get("/")), "待入库采购单")
    open_list = page(client.get(open_card["href"]))
    open_numbers = listed_numbers(open_list)
    assert set(open_numbers) == set(expected) | {
        "HOME-PO-DUE-TODAY", "HOME-PO-DUE-LATER", "HOME-PO-NO-DUE-DATE",
    }
    assert_export(open_list, open_numbers)
