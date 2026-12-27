"""Verify contract, purchase, report and approval entry points against the role policy."""
from datetime import date
from io import BytesIO
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from openpyxl import Workbook
import pytest

import app as w
from tests.test_menu_document_regressions import menu_documents


ROLES = ("admin", "warehouse", "purchase", "sales", "finance", "viewer", "production", "manager", "user")
CONTRACT_WRITE = {"admin", "warehouse"}
PURCHASE_READ = {"admin", "warehouse", "purchase", "finance"}
PURCHASE_WRITE = {"admin", "purchase"}
REPORT_READ = {"admin", "warehouse", "purchase", "sales", "finance", "production"}
APPROVAL_READ = {"admin", "purchase"}
JSON_HEADERS = {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def role_documents(menu_documents):
    make_client, ids = menu_documents
    with w.app.app_context():
        assert str(w.db.engine.url) == "sqlite:///:memory:"
        for role in ROLES:
            if role in ids["users"]:
                continue
            user = w.User(username=f"menu-audit-{role}", role=role,
                          password_hash="fixture-only", must_change_password=False)
            w.db.session.add(user)
            w.db.session.flush()
            ids["users"][role] = user.id
        supplier = w.Supplier.query.filter_by(code="MENU-S").one()
        contract = w.Contract(contract_no="MENU-CONTRACT", project_name="菜单合同工程", status="active")
        order = w.PurchaseOrder(order_no="MENU-PO-FORM", date=date.today(),
                                status="pending", supplier_id=supplier.id)
        w.db.session.add_all([contract, order])
        w.db.session.flush()
        w.db.session.add(w.PurchaseOrderItem(
            purchase_order_id=order.id, material_id=ids["material"], quantity=5, price=2
        ))
        ids.update(contract=contract.id, purchase_order=order.id, supplier=supplier.id)
        w.db.session.commit()
    return make_client, ids


def page(response):
    assert response.status_code == 200, (response.status_code, response.location)
    return BeautifulSoup(response.get_data(as_text=True), "html.parser")


def links(menu):
    return {urlsplit(link["href"]).path for link in menu.select("a[href]")}


@pytest.mark.parametrize("role", ROLES)
def test_main_and_legacy_menus_follow_contract_purchase_report_and_approval_roles(role_documents, role):
    make_client, _ = role_documents
    client = make_client(role)
    desktop = page(client.get("/"))
    for selector in (".module-nav", ".legacy-menu"):
        menu = links(desktop.select_one(selector))
        # Archive and engineering entries share the read-only contract listing.
        # Authorize them separately and reject any unaccounted link to that path.
        contract_links = [a.get_text(strip=True) for a in desktop.select(selector + ' a[href]')
                          if urlsplit(a['href']).path == '/contract']
        engineering = selector == '.module-nav' and role in {'admin', 'warehouse', 'production'}
        assert contract_links.count('合同/工程档案') == int(role in CONTRACT_WRITE)
        assert contract_links.count('工程 BOM / 缺料管理') == int(engineering)
        assert len(contract_links) == int(role in CONTRACT_WRITE) + int(engineering)
        assert ('/contract' in menu) == (role in CONTRACT_WRITE or engineering)
        assert ("/purchase_order/add" in menu) == (role in PURCHASE_WRITE)
        assert ("/approval" in menu) == (role in APPROVAL_READ)
        if role == "warehouse":
            assert ("/purchase_order" in menu) == (selector == ".module-nav")
        if role not in REPORT_READ:
            assert not any(path == "/report" or path.startswith("/report/") for path in menu)
        for path in ("/contract", "/purchase_order/add", "/purchase_order", "/approval", "/report"):
            if path in menu:
                assert client.get(path).status_code == 200, (role, selector, path)

    mobile = page(client.get("/mobile"))
    card_links = links(mobile.select_one(".h5-home"))
    for path in ("/report", "/report/view/ledger"):
        assert (path in card_links) == (role in REPORT_READ)
        if path in card_links:
            assert client.get(path + "?mobile=1").status_code == 200
    if role == "finance":
        assert "/opening_stock" in card_links


@pytest.mark.parametrize("role", ROLES)
def test_contract_page_controls_match_single_and_batch_authorization(role_documents, role):
    make_client, ids = role_documents
    client = make_client(role)
    html = page(client.get("/contract?embedded=1"))
    assert "菜单合同工程" in html.get_text()
    for selector in (
        'button[onclick="showAddModal()"]',
        'button[onclick^="editContract("]',
        'button[onclick^="deleteContract("]',
        'button[onclick="deleteSelectedContracts()"]',
    ):
        assert bool(html.select_one(selector)) == (role in CONTRACT_WRITE), (selector, role)
    assert bool(html.select_one('button[onclick="showImportModal()"]')) == (role == "admin")
    export = html.select_one('a[href^="/contract/export"]')
    if role in ("viewer", "user"):
        assert export is None
        direct = client.get("/contract/export")
        assert direct.status_code == 302 and direct.location == "/"
        denied = client.get("/contract/export", headers=JSON_HEADERS)
        assert denied.status_code == 403 and "Content-Disposition" not in denied.headers
        assert not denied.data.startswith(b"PK")
    else:
        assert export is not None
        workbook_response = client.get(export["href"])
        assert workbook_response.status_code == 200 and workbook_response.data.startswith(b"PK")
        assert "attachment" in workbook_response.headers.get("Content-Disposition", "")

    add = client.post("/contract/add", data={"contract_no": "MENU-NEW", "project_name": "新增工程"},
                      headers=JSON_HEADERS)
    assert add.status_code == (200 if role in CONTRACT_WRITE else 403)
    workbook = Workbook()
    workbook.active.append(["合同编号", "工程名称"])
    workbook.active.append(["MENU-IMPORT", "导入工程"])
    stream = BytesIO()
    workbook.save(stream)
    stream.seek(0)
    importer = client.post("/contract/import", data={"file": (stream, "contracts.xlsx")},
                           headers=JSON_HEADERS)
    assert importer.status_code == (200 if role == "admin" else 403)
    delete = client.post("/contract/delete", json={"ids": [ids["contract"]]}, headers=JSON_HEADERS)
    assert delete.status_code == (200 if role in CONTRACT_WRITE else 403)
    if role in CONTRACT_WRITE:
        assert add.json["status"] == delete.json["status"] == "success"
    if role == "admin":
        assert importer.json["status"] == "success"
    with w.app.app_context():
        assert (w.db.session.get(w.Contract, ids["contract"]) is None) == (role in CONTRACT_WRITE)
        assert bool(w.Contract.query.filter_by(contract_no="MENU-NEW").first()) == (role in CONTRACT_WRITE)
        assert bool(w.Contract.query.filter_by(contract_no="MENU-IMPORT").first()) == (role == "admin")


@pytest.mark.parametrize("role", ROLES)
def test_purchase_order_forms_only_offer_actions_the_role_can_perform(role_documents, role):
    make_client, ids = role_documents
    client = make_client(role)
    order_id = ids["purchase_order"]
    can_write = role in PURCHASE_WRITE
    for path in ("/purchase_order", "/purchase_order/add", f"/purchase_order/{order_id}/edit"):
        response = client.get(path + "?embedded=1", headers=JSON_HEADERS)
        if role not in PURCHASE_READ:
            assert response.status_code == 403
            continue
        html = page(response)
        role_marker = "wms-read-only-actionbar" if path == "/purchase_order" else "wms-no-global-actionbar"
        assert (role_marker in html.body.get("class", [])) == (not can_write)
        body = html.select_one(".embedded-content")
        if path == "/purchase_order":
            for selector in (
                'a[href="/purchase_order/add"]',
                f'a[href="/purchase_order/{order_id}/edit"]',
                'button[onclick="batchDeletePurchaseOrders()"]',
                'button[onclick^="deletePurchaseOrder("]',
                'button[onclick^="copyPurchaseOrder("]',
                '#importFileButton',
            ):
                assert bool(body.select_one(selector)) == can_write, (role, selector)
            assert body.select_one(f'a[href="/purchase_order/{order_id}"]')
            assert body.select_one('a[href^="/purchase_order/export"]')
            for link in body.select('a[href*="source_purchase_order_id="]'):
                assert client.get(link["href"]).status_code == 200
        else:
            assert bool(body.select_one("button[data-wms-save]")) == can_write
            assert bool(body.select_one('button[onclick="submitForm(true)"]')) == can_write
            assert body.select_one('a[data-wms-back][href="/purchase_order"]')
            assert bool(body.select_one("fieldset[disabled]")) == (not can_write)

    response = client.post("/purchase_order/save", json={
        "date": date.today().isoformat(), "supplier_id": ids["supplier"],
        "items": [{"material_id": ids["material"], "quantity": 2, "price": 5}],
    }, headers=JSON_HEADERS)
    assert response.status_code == (200 if can_write else 403)
    if can_write:
        assert response.json["status"] == "success", response.json
    with w.app.app_context():
        assert w.PurchaseOrder.query.count() == (2 if can_write else 1)
        assert w.StockTransaction.query.count() == 0
