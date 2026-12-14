"""同号单据不得混单，采购单与其下游必须保留同一供应商。"""
from datetime import date

import pytest
import app as w
from io import BytesIO
from openpyxl import Workbook


def _make_xlsx(headers, rows):
    workbook = Workbook()
    workbook.active.append(headers)
    for row in rows:
        workbook.active.append(row)
    data = BytesIO()
    workbook.save(data)
    data.seek(0)
    return data


@pytest.fixture
def import_env(monkeypatch):
    monkeypatch.setitem(w.app.config, "TESTING", True)
    monkeypatch.setitem(w.app.config, "WTF_CSRF_ENABLED", False)
    with w.app.app_context():
        assert w.db.engine.url.database in (None, ":memory:")
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()
        user = w.User(username="po-check", role="admin", password_hash="synthetic", must_change_password=False)
        supplier = w.Supplier(code="SUP1", name="一号供应商")
        first = w.Warehouse(code="A", name="合成原料仓", is_default=True, status="active")
        second = w.Warehouse(code="B", name="合成成品仓", status="active")
        material = w.Material(code="B3-MAT-OK", name="元件", stock=0, price=10, status="active")
        w.db.session.add_all([user, supplier, material, first, second])
        w.db.session.commit()
        ids = dict(sup=supplier.id, sup_name=supplier.name, wh_name=first.name, wh2=second.name,
                   m_ok=material.id, user=user.id)
    def client():
        c = w.app.test_client()
        with c.session_transaction() as session:
            session["_user_id"] = str(ids["user"])
            session["_fresh"] = True
        return c
    yield client, ids
    with w.app.app_context():
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()



@pytest.mark.parametrize("route,model,title", [
    ("purchase_order", w.PurchaseOrder, "供应商"),
    ("purchase_request", w.PurchaseRequest, "申请人"),
    ("subcontract", w.SubcontractOrder, "加工厂商"),
    ("subcontract_issue", w.SubcontractIssue, "加工厂商"),
    ("subcontract_receive", w.SubcontractReceive, "加工厂商"),
    ("after_sale_out", w.AfterSaleOutOrder, "客户"),
])
def test_import_header_conflict(import_env, route, model, title):
    client, ids = import_env
    sheet = _make_xlsx(["单据编号", "日期", title, "物料编码", "数量", "仓库"], [
        [number, date.today(), "新往来方" + name, "B3-MAT-OK", 2, ids["wh_name"]]
        for number, name in [("FIRST", "甲"), ("DUP", "甲"), ("DUP", "乙")]
    ])
    result = client().post("/" + route + "/import", data={"file": (sheet, "test.xlsx")})
    assert result.status_code == 400, result.get_json()
    msg = result.get_json()["msg"]
    assert all(part in msg for part in ["DUP", title, "第3行", "第4行"])
    with w.app.app_context():
        assert model.query.count() == 0
        assert w.Supplier.query.count() == 1
        assert w.Customer.query.count() == 0


@pytest.mark.parametrize("supplier", [{}, {"supplier_id": 99999}, {"supplier_id": 1, "supplier_name": "错配"}])
def test_no_invalid_supplier_po(import_env, supplier):
    client, ids = import_env
    response = client().post("/purchase_order/save", json={
        "items": [{"material_id": ids["m_ok"], "quantity": 3, "price": 1}], **supplier,
    })
    assert response.status_code == 400
    assert "供应商" in response.get_json()["msg"]
    with w.app.app_context():
        assert w.PurchaseOrder.query.count() == 0


def test_purchase_import_requires_supplier_and_consistent_due(import_env):
    client, ids = import_env
    for supplier, error in [("", "供应商"), (ids["sup_name"], "预计到货")]:
        sheet = _make_xlsx(["采购单号", "供应商", "物料编码", "数量", "预计到货"], [
            ["PO-TEST", supplier, "B3-MAT-OK", 2, day] for day in ("2026-12-14", "2026-12-15")
        ])
        result = client().post("/purchase_order/import", data={"file": (sheet, "test.xlsx")})
        assert result.status_code == 400
        assert error in result.get_json()["msg"]
    with w.app.app_context():
        assert w.PurchaseOrder.query.count() == 0


def test_purchase_request_supplier_fallback(import_env):
    client, ids = import_env
    with w.app.app_context():
        request = w.PurchaseRequest(request_no="PR-TEST", status="approved")
        w.db.session.add(request)
        w.db.session.flush()
        w.db.session.add(w.PurchaseRequestItem(purchase_request_id=request.id,
                         material_id=ids["m_ok"], quantity=2, estimated_price=1, estimated_amount=2))
        w.db.session.commit()
        url = f"/purchase_request/{request.id}/create_purchase_order"
    c = client()
    for data in [{}, {"supplier_id": 99999}]:
        result = c.post(url, json=data)
        assert result.status_code == 400 and "供应商" in result.get_json()["msg"]
    result = c.post(url, json={"supplier_id": ids["sup"]})
    assert result.status_code == 200, result.get_json()
    with w.app.app_context():
        assert w.PurchaseOrder.query.one().supplier_id == ids["sup"]


def test_empty_supplier_legacy_po_cannot_push(import_env):
    client, ids = import_env
    with w.app.app_context():
        order = w.PurchaseOrder(order_no="PO-OLD", status="pending")
        w.db.session.add(order)
        w.db.session.flush()
        line = w.PurchaseOrderItem(purchase_order_id=order.id, material_id=ids["m_ok"],
                                   quantity=2, received_quantity=0, price=1, amount=2)
        w.db.session.add(line)
        w.db.session.commit()
        pk, item_id = order.id, line.id
    c = client()
    assert c.get(f"/purchase_order/{pk}").status_code == 200
    for path in [f"/purchase_order/{pk}/create_in_order", "/purchase_order/create_in_order_from_selection"]:
        result = c.post(path, json={"warehouse": ids["wh_name"], "items": [{"item_id": item_id, "quantity": 1}]})
        assert result.status_code == 400 and "供应商" in result.get_json()["msg"], result.get_json()
    with w.app.app_context():
        assert w.db.session.get(w.PurchaseOrderItem, item_id).received_quantity == 0
        assert w.InOrder.query.count() == 0


@pytest.mark.parametrize("route,model", [
    ("adjustment", w.AdjustmentOrder), ("check", w.InventoryCheck),
    ("requisition", w.ProductionRequisition), ("transfer", w.TransferOrder),
])
def test_stock_import_headers(import_env, route, model):
    client, ids = import_env
    sheet = _make_xlsx(
        ["单据编号", "日期", "物料编码", "数量", "仓库", "工单", "调出仓库", "调入仓库", "调整类型", "实际库存"],
        [["ST-01", "2026-12-13" if route == "requisition" else day, "B3-MAT-OK", 1,
          ids["wh_name"], "WO-" + day, ids["wh_name"], ids["wh2"], "盘盈", 1]
         for day in ("2026-12-13", "2026-12-14")],
    )
    result = client().post("/" + route + "/import", data={"file": (sheet, "test.xlsx")})
    assert result.status_code == 400, result.get_json()
    assert "第2行" in result.get_json()["msg"] and "第3行" in result.get_json()["msg"]
    with w.app.app_context():
        assert model.query.count() == 0 and w.StockTransaction.query.count() == 0


def test_import_purchase_order_multiple_contracts(import_env):
    client, ids = import_env
    with w.app.app_context():
        w.db.session.add_all([w.Contract(contract_no=x, project_name="工程" + x) for x in ("A", "B")])
        w.db.session.commit()
    c = client()
    for code, status in [("未知合同", 400), ("B", 200)]:
        sheet = _make_xlsx(["单据编号", "日期", "供应商", "物料编码", "数量", "合同编号"], [
            ["PO-AB", "2026-12-13", ids["sup_name"], "B3-MAT-OK", 1, "A"],
            ["PO-AB", "2026/12/13", ids["sup_name"], "B3-MAT-OK", 2, code],
        ])
        response = c.post("/purchase_order/import", data={"file": (sheet, "test.xlsx")})
        assert response.status_code == status, response.get_json()
    with w.app.app_context():
        order = w.PurchaseOrder.query.one()
        assert {(row.contract_no, row.project_name, row.quantity) for row in order.items} == {
            ("A", "工程A", 1), ("B", "工程B", 2)}
        assert all(w.db.session.get(w.Contract, line.contract_id).contract_no == line.contract_no for line in order.items)


def test_draft_must_match_po_supplier(import_env):
    client, ids = import_env
    with w.app.app_context():
        other = w.Supplier(code="S2", name="另一供应商")
        po = w.PurchaseOrder(order_no="PO-X", supplier_id=ids["sup"], status="pending")
        w.db.session.add_all([other, po])
        w.db.session.flush()
        line = w.PurchaseOrderItem(purchase_order_id=po.id, material_id=ids["m_ok"], quantity=3,
                                   received_quantity=0, price=10, amount=30)
        w.db.session.add(line)
        w.db.session.commit()
        key, wrong = line.id, other.id
    response = client().post("/in_order/add", json={
        "warehouse": ids["wh_name"], "business_type": "采购入库", "supplier_id": wrong,
        "items": [{"code": "B3-MAT-OK", "quantity": 1, "source_purchase_order_item_id": key}],
    })
    assert response.status_code == 400 and "供应商" in response.get_json()["msg"]
    with w.app.app_context():
        assert w.InOrder.query.count() == 0
        assert w.db.session.get(w.PurchaseOrderItem, key).received_quantity == 0


@pytest.mark.parametrize("route,kind,column", [
    ("in_order", "采购入库", "供应商"), ("in_order", "其他入库", "客户"),
    ("out_order", "其他出库", "客户"), ("out_order", "领料单", "领料人"),
    ("in_order", "采购入库", "仓库"),
])
def test_batch_stock_import_conflict(import_env, route, kind, column):
    client, ids = import_env
    title = "供应商" if column == "仓库" else column
    sheet = _make_xlsx(["单据编号", "业务类型", title, "物料编码", "数量", "仓库"], [
        ["IO-1", kind, "甲", "B3-MAT-OK", 2, ids["wh_name"]],
        ["IO-1", kind, "甲" if column == "仓库" else "乙", "B3-MAT-OK", 3,
         ids["wh2"] if column == "仓库" else ids["wh_name"]],
    ])
    result = client().post("/import/" + route, query_string={"business_type": kind},
                           headers={"X-Requested-With": "XMLHttpRequest"}, data={"file": (sheet, "batch.xlsx")})
    assert result.status_code == 400, result.get_json()
    assert column in result.get_json()["msg"] and "第3行" in result.get_json()["msg"]
    with w.app.app_context():
        assert w.InOrder.query.count() == 0 and w.OutOrder.query.count() == 0
        assert w.Supplier.query.count() == 1 and w.Customer.query.count() == 0


def test_batch_stock_import_line_contracts(import_env):
    client, ids = import_env
    sheet = _make_xlsx(["入库单号", "供应商", "物料编码", "数量", "合同编号", "工程名称", "仓库"], [
        ["IO-1", ids["sup_name"], "B3-MAT-OK", 2, "A", "甲工程", "A"],
        ["IO-1", ids["sup_name"], "B3-MAT-OK", 3, "B", "乙工程", ids["wh_name"]],
    ])
    result = client().post("/import/in_order", headers={"X-Requested-With": "XMLHttpRequest"},
                           data={"file": (sheet, "batch.xlsx")})
    assert result.status_code == 200, result.get_json()
    with w.app.app_context():
        assert {(line.contract_no, line.project_name, line.quantity) for line in w.InOrder.query.one().items} == {
            ("A", "甲工程", 2), ("B", "乙工程", 3)}


@pytest.mark.parametrize("number", ["", "SC-NOT-FOUND"])
def test_receipt_import_requires_existing_order_and_rolls_back(import_env, number):
    client, ids = import_env
    with w.app.app_context():
        order = w.SubcontractOrder(order_no="SC-EXIST", supplier_id=ids["sup"],
                                   warehouse=ids["wh_name"], status="processing")
        order.items.append(w.SubcontractItem(material_id=ids["m_ok"], quantity=5))
        w.db.session.add(order)
        w.db.session.commit()
    sheet = _make_xlsx(["单据编号", "委外单号", "物料编码", "数量", "仓库"], [
        ["FIRST", "SC-EXIST", "B3-MAT-OK", 1, ids["wh_name"]],
        ["SECOND", number, "B3-MAT-OK", 1, ids["wh_name"]]])
    result = client().post("/subcontract_receive/import", data={"file": (sheet, "test.xlsx")})
    assert result.status_code == 400 and "第3行" in result.json["msg"] and "委外单号" in result.json["msg"]
    with w.app.app_context():
        assert w.SubcontractReceive.query.count() == w.SubcontractReceiveItem.query.count() == 0
        assert w.StockTransaction.query.count() == 0
