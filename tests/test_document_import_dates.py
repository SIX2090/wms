"""Excel 中业务日期、交期和明细有效期必须独立，非法日期不可回落到今天。"""
from datetime import date, datetime, timedelta

import pytest

from tests.test_purchase_import_integrity_20261213 import _make_xlsx, import_env, w


def _upload(client, url, columns, rows, **options):
    return client().post(
        url, data={"file": (_make_xlsx(columns, rows), "dates.xlsx"), **options},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )


@pytest.mark.parametrize("bad", ["2026-02-30", "未定", "2026-02-01尾巴", 0])
def test_invalid_inbound_date_does_not_create_supplier_or_order(import_env, bad):
    client, ids = import_env
    result = _upload(client, "/import/in_order",
                     ["单据编号", "日期", "仓库", "供应商", "物料编码", "数量"],
                     [["BAD-IN", bad, ids["wh_name"], "禁止创建", "B3-MAT-OK", 2]])
    body = result.get_json()
    assert result.status_code == 200 and body["count"] == 0, body
    assert "第2行" in body["warnings"] and "入库日期格式不正确" in body["warnings"]
    with w.app.app_context():
        assert w.InOrder.query.count() == w.InOrderItem.query.count() == 0
        assert w.Supplier.query.count() == 1
        assert w.StockTransaction.query.count() == 0


@pytest.mark.parametrize("heading,first", [
    ("失效日期", False), ("到期日期", False), ("有效日期", False),
    ("失效日期", True), ("有效期", True), ("批次有效期", False),
])
def test_inbound_expiry_is_never_a_business_date(import_env, heading, first):
    client, ids = import_env
    with w.app.app_context():
        w.set_system_setting("batch_management_enabled", "1")
        w.db.session.commit()
    valid_until = date.today() + timedelta(days=305)
    header = ["单据编号", "入库日期", "仓库", "供应商", "物料编码", "数量", "批次号", heading]
    row = ["IN-A", datetime(2024, 2, 29, 15, 30), ids["wh_name"], ids["sup_name"],
           "B3-MAT-OK", 2, "LOT-7", valid_until]
    if first:
        header.insert(0, header.pop())
        row.insert(0, row.pop())
    reply = _upload(client, "/import/in_order", header, [row]).get_json()
    assert reply["count"] == 1, reply
    with w.app.app_context():
        assert w.InOrder.query.one().date == date(2024, 2, 29)
        line = w.InOrderItem.query.one()
        assert line.batch_no == "LOT-7" and line.expiry_date == valid_until
        assert w.StockTransaction.query.count() == 0


def test_expiry_and_blank_date_do_not_suppress_bad_day_warning(import_env):
    client, ids = import_env
    header = ["单据编号", "日期", "仓库", "供应商", "物料编码", "数量", "失效日期"]
    rows = [[no, value, ids["wh_name"], ids["sup_name"], "B3-MAT-OK", 1, "2025/04/08"]
            for no, value in [("A", "无效"), ("B", None), ("C", "2024/2/29")]]
    body = _upload(client, "/import/in_order", header, rows).get_json()
    assert body["count"] == 2 and "第2行" in body["warnings"], body
    with w.app.app_context():
        assert {x.order_no: x.date for x in w.InOrder.query.all()} == {
            "B": date.today(), "C": date(2024, 2, 29)}
        assert w.StockTransaction.query.count() == 0


@pytest.mark.parametrize("route,model", [("out_order", w.OutOrder), ("in_order", w.InOrder)])
def test_production_date_cannot_overwrite_inventory_date(import_env, route, model):
    client, ids = import_env
    result = _upload(client, "/import/" + route,
                     ["单据编号", "日期", "供应商", "物料编码", "数量", "生产日期", "仓库"],
                     [["WO-1", "2024-03-20", ids["sup_name"], "B3-MAT-OK", 2,
                       "2024-02-28", ids["wh_name"]]])
    assert result.status_code == 200 and result.get_json()["count"] == 1, result.get_json()
    with w.app.app_context():
        assert model.query.one().date == date(2024, 3, 20)
        assert w.StockTransaction.query.count() == 0


@pytest.mark.parametrize("bad", [
    "2025-02-29", "2025-02-28abc", "未知", date.today() + timedelta(days=1),
])
def test_opening_import_preview_and_post_both_reject_bad_date(import_env, bad):
    client, ids = import_env
    for dry in ("true", "false"):
        result = _upload(client, "/opening_stock/import",
                         ["仓库编码", "物料编码", "数量", "单价", "日期"],
                         [["A", "B3-MAT-OK", 3, 8, bad]], dry_run=dry)
        body = result.get_json()
        assert result.status_code == 200 and body["skipped"] == 1 and body["imported"] == 0, body
        assert body["rows"][0]["action"] == "skip" and "日期" in body["rows"][0]["reason"]
        assert "2" in body["errors"][0]
        with w.app.app_context():
            assert w.OpeningStock.query.count() == w.OpeningStockDoc.query.count() == 0
            assert w.StockTransaction.query.count() == 0
            assert w.db.session.get(w.Material, ids["m_ok"]).stock == 0


def test_opening_bad_row_does_not_reserve_warehouse_material_key(import_env):
    client, ids = import_env
    for dry in ("true", "false"):
        result = _upload(client, "/opening_stock/import",
                         ["仓库编码", "物料编码", "数量", "单价", "建账日期", "到期日期"],
                         [["A", "B3-MAT-OK", n, 5, day, "2025-04-15"]
                          for n, day in [(100, "2023-02-29"), (2, "2024.02.29")]], dry_run=dry)
        body = result.get_json()
        assert body["skipped"] == 1 and body["imported"] == 1, body
        assert [line["action"] for line in body["rows"]] == ["skip", "import"]
        assert body["rows"][1]["date"] == "2024-02-29"
        with w.app.app_context():
            if dry == "true":
                assert w.StockTransaction.query.count() == 0
            else:
                assert w.OpeningStock.query.one().date == date(2024, 2, 29)
                assert w.StockTransaction.query.one().quantity == 2
                assert w.db.session.get(w.Material, ids["m_ok"]).stock == 2


@pytest.mark.parametrize("route,model,title", [
    ("purchase_order", w.PurchaseOrder, "日期"),
    ("purchase_request", w.PurchaseRequest, "日期"),
    ("subcontract", w.SubcontractOrder, "日期"),
    ("subcontract_issue", w.SubcontractIssue, "日期"),
    ("subcontract_receive", w.SubcontractReceive, "日期"),
    ("after_sale_out", w.AfterSaleOutOrder, "日期"),
    ("adjustment", w.AdjustmentOrder, "日期"),
    ("check", w.InventoryCheck, "日期"),
    ("requisition", w.ProductionRequisition, "日期"),
    ("transfer", w.TransferOrder, "日期"),
    ("sales", w.SalesOrder, "订单日期"),
    ("sales", w.SalesOrder, "交货日期"),
    ("purchase_order", w.PurchaseOrder, "预计到货"),
    ("purchase_request", w.PurchaseRequest, "期望到货"),
    ("subcontract", w.SubcontractOrder, "交货期限"),
])
def test_import_header_conflict_rejects_invalid_dates_before_any_write(import_env, route, model, title):
    client, ids = import_env
    header = ["单据编号", "物料编码", "数量", "仓库", "调出仓库", "调入仓库",
              "实际库存", "调整类型", "申请人", "客户", "加工厂商", "供应商", title]
    row = ["DATE-1", "B3-MAT-OK", 1, ids["wh_name"], ids["wh_name"], ids["wh2"],
           1, "盘盈", "合成申请人", "客户甲", ids["sup_name"], ids["sup_name"], "2025-04-31"]
    if route == "sales":
        with w.app.app_context():
            w.db.session.add(w.Customer(code="K1", name="客户甲"))
            w.db.session.commit()
    if route == "subcontract_receive":
        setup = _upload(client, "/subcontract/import",
                        ["委外加工单号", "日期", "加工厂商", "物料编码", "数量", "仓库"],
                        [["SC-ORIG", "2025-01-25", ids["sup_name"], "B3-MAT-OK", 2, ids["wh_name"]]])
        assert setup.status_code == 200 and setup.get_json()["count"] == 1, setup.get_json()
        header.append("委外加工单号")
        row.append("SC-ORIG")
    reply = _upload(client, "/" + route + "/import", header, [row])
    body = reply.get_json()
    assert reply.status_code == 400 and "第2行" in body["msg"], (route, body)
    assert title in body["msg"] and "格式" in body["msg"], body
    with w.app.app_context():
        assert model.query.count() == w.StockTransaction.query.count() == 0
        assert w.Customer.query.count() == int(route == "sales") and w.Supplier.query.count() == 1


@pytest.mark.parametrize("first", [True, False])
def test_purchase_date_is_independent_from_expected_date(import_env, first):
    client, ids = import_env
    cols = ["采购单号", "供应商", "物料编码", "数量", "采购日期", "预计到货日期"]
    row = ["ORDER", ids["sup_name"], "B3-MAT-OK", 3, "2024/2/29", "2025-01-20"]
    if first:
        cols.insert(0, cols.pop())
        row.insert(0, row.pop())
    reply = _upload(client, "/purchase_order/import", cols, [row])
    assert reply.status_code == 200, reply.get_json()
    with w.app.app_context():
        order = w.PurchaseOrder.query.one()
        assert (order.date, order.expected_date) == (date(2024, 2, 29), date(2025, 1, 20))


def test_malformed_last_date_rolls_back_first_order_and_new_party(import_env):
    client, ids = import_env
    result = _upload(client, "/purchase_order/import",
                     ["采购单号", "供应商", "物料编码", "数量", "日期"],
                     [["GOOD", "不应残留", "B3-MAT-OK", 1, "2024-01-20"],
                      ["BAD", ids["sup_name"], "B3-MAT-OK", 2, "2023-02-29"]])
    assert result.status_code == 400 and "第3行" in result.get_json()["msg"], result.get_json()
    with w.app.app_context():
        assert w.PurchaseOrder.query.count() == w.PurchaseOrderItem.query.count() == 0
        assert w.Supplier.query.count() == 1



def test_is_document_date_header():
    from services.import_headers import is_document_date_header

    assert all(is_document_date_header(h) for h in ["日期", "入库日期", "建账日期", "采购日期(年-月-日)"])
    assert not any(is_document_date_header(h) for h in [
        "到期日期", "失效日期", "有效日期", "生产日期", "预计到货日期", "期望日期", "交货日期",
    ])


def test_parse_import_date():
    from services.import_headers import parse_import_date
    from services.import_rows import _parse_excel_date

    assert parse_import_date(None) is None and parse_import_date("   ") is None
    assert _parse_excel_date("", date(2024, 2, 28)) == date(2024, 2, 28)
    for valid in [date(2024, 2, 29), datetime(2024, 2, 29, 22, 35), "2024-02-29",
                  "2024/2/29", "2024-02-29 23:59:59", "2024/2/29 00:00:00"]:
        assert parse_import_date(valid) == date(2024, 2, 29)
    for bad in ["2023-02-29", "2024-05-15 24:00:00", "2025/01/01x", False, 0]:
        with pytest.raises(ValueError, match="日期格式"):
            _parse_excel_date(bad, date(2025, 1, 1))


@pytest.mark.parametrize("route,model,label", [
    ("out_order", w.OutOrder, "出库日期"), ("in_order", w.InOrder, "入库日期"),
])
@pytest.mark.parametrize("reason", ["格式不正确", "不能晚于今天"])
def test_bad_header_date_cannot_turn_a_continuation_into_a_new_order(import_env, route, model, label, reason):
    client, ids = import_env
    bad = "2025-04-31" if reason == "格式不正确" else date.today() + timedelta(days=1)
    result = _upload(client, "/import/" + route,
                     ["单据编号", "日期", "供应商", "物料编码", "数量", "仓库"],
                     [["BAD-TOP", bad, "禁止创建", "B3-MAT-OK", 4, ids["wh_name"]],
                      ["BAD-TOP", "", "禁止创建", "B3-MAT-OK", 2, ids["wh_name"]],
                      ["GOOD", "2024-03-20", ids["sup_name"], "B3-MAT-OK", 3, ids["wh_name"]]])
    body = result.get_json()
    assert result.status_code == 200 and body["count"] == 1, body
    assert "第2行" in body["warnings"] and label + reason in body["warnings"]
    assert "第3行" in body["warnings"] and "BAD-TOP" in body["warnings"]
    with w.app.app_context():
        order = model.query.one()
        assert (order.order_no, order.date) == ("GOOD", date(2024, 3, 20))
        assert w.Supplier.query.count() == 1
        assert w.StockTransaction.query.count() == 0


@pytest.mark.parametrize("extra,first", [("失效日期", False), ("失效日期", True), ("生产日期", False), ("生产日期", True)])
def test_inbound_business_date_after_completion_matches_both_warehouses_preview_and_excel(import_env, extra, first):
    from io import BytesIO
    from openpyxl import load_workbook

    client, ids = import_env
    with w.app.app_context():
        w.set_system_setting("batch_management_enabled", "1")
        w.db.session.commit()
        a = w.Warehouse.query.filter_by(code="A").one().id
        b = w.Warehouse.query.filter_by(code="B").one().id
    day = date.today() - timedelta(days=8)
    other = day + timedelta(days=5) if extra == "失效日期" else day - timedelta(days=366)
    expiry = other if extra == "失效日期" else None
    header = ["单据编号", "日期", "供应商", "物料编码", "数量", "单价", "仓库", "批次号", extra]
    entry = ["IN-DATE-17", day, ids["sup_name"], "B3-MAT-OK", 3, 7, ids["wh_name"], "LOT-17", other]
    if first:
        header.insert(0, header.pop())
        entry.insert(0, entry.pop())
    posted = _upload(client, "/import/in_order", header, [entry])
    assert posted.status_code == 200 and posted.json["count"] == 1, posted.json
    with w.app.app_context():
        draft = w.InOrder.query.one()
        assert draft.status == "pending" and w.StockTransaction.query.count() == 0
        document_id = draft.id
    c = client()
    done = c.post(f"/in_order/{document_id}/complete", json={})
    assert done.status_code == 200 and done.json["status"] == "success", done.json
    with w.app.app_context():
        order = w.InOrder.query.one()
        assert order.status == "completed" and order.date == day
        assert order.items[0].expiry_date == expiry and order.items[0].batch_no == "LOT-17"
        txn = w.StockTransaction.query.one()
        assert (txn.warehouse_id, txn.material_id, txn.quantity) == (a, ids["m_ok"], 3)
        assert w.db.session.get(w.Material, ids["m_ok"]).stock == 3
    for wh, query_day, total in [(a, day, 1), (a, other, 0), (b, day, 0)]:
        params = {"warehouse_id": wh, "start_date": query_day.isoformat(), "end_date": query_day.isoformat()}
        for flags in ({}, {"web_print": 1}):
            result = c.get("/report/api/in_detail", query_string={**params, **flags})
            assert result.status_code == 200, result.json
            body = result.get_json()
            assert body["total"] == len(body["data"]) == total, body
            assert body["summary"]["quantity"] == total * 3, body["summary"]
            if total:
                row = body["data"][0]
                assert (row["order_no"], row["date"], row["quantity"]) == ("IN-DATE-17", day.isoformat(), 3)
                assert row["expiry_date"] == (expiry.isoformat() if expiry else "")
        excel = c.get("/report/api/in_detail", query_string={**params, "export": "excel"})
        assert excel.status_code == 200, excel.get_json(silent=True)
        book = load_workbook(BytesIO(excel.data), read_only=True, data_only=True)
        try:
            columns, *lines = book.active.values
            records = [dict(zip(columns, line)) for line in lines]
            assert len(records) == total, records
            if total:
                record = records[0]
                assert record["入库单号"] == "IN-DATE-17" and float(record["数量"]) == 3
                assert str(record["日期"])[:10] == day.isoformat()
                assert str(record["有效期"] or "")[:10] == (expiry.isoformat() if expiry else "")
        finally:
            book.close()


def test_inventory_import_dates():
    from services.import_rows import _inventory_import_dates

    rows = [("A", "2023/02/29"), ("B", "2024/02/29"), ("A", None), ("C", "")]
    dates, errors = _inventory_import_dates(iter(rows), {"order_no": 0, "date": 1}, "入库日期")
    assert dates == {"B": date(2024, 2, 29), "C": None}
    assert list(errors) == [2, 4] and "第2行" in errors[4] and "A" in errors[4]


def test_sales_import_dates():
    from services.import_headers import _sales_import_dates

    headers = {}
    fields = {"订单日期": "2024/1/5", "交期": "2024-03-06", "客户": "甲"}
    expected = (date(2024, 1, 5), date(2024, 3, 6), None)
    assert _sales_import_dates(headers, "A", 2, fields) == expected
    assert _sales_import_dates(headers, "A", 3, dict(fields, 交期="2024/03/06")) == expected
    msg = _sales_import_dates(headers, "A", 4, dict(fields, 交期="2024/03/07"))[2]
    assert "第 2 行与第 4 行" in msg and "交期" in msg and "单头冲突" in msg
    assert _sales_import_dates(headers, "", 5, {"订单日期": "", "交期": ""}) == (date.today(), None, None)


def test_invalid_date_preview_does_not_recommend_creating_master_data(import_env):
    client, ids = import_env
    response = _upload(client, "/import/in_order",
                       ["单据编号", "日期", "仓库", "供应商", "物料编码", "数量"],
                       [["INVALID", "2025/02/29", ids["wh_name"], "禁止创建", "MISSING", 2],
                        ["INVALID", "", ids["wh_name"], "禁止创建", "MISSING2", 1]], preview="1")
    body = response.get_json()
    assert response.status_code == 200, body
    assert len(body["date_errors"]) == 2 and "第2行" in body["date_errors"][0]
    assert "MISSING" not in str(body)
    with w.app.app_context():
        assert w.Supplier.query.count() == w.Material.query.count() == 1
        assert w.InOrder.query.count() == w.StockTransaction.query.count() == 0


def test_line_delivery_import(import_env):
    client, ids = import_env
    with w.app.app_context():
        w.db.session.add(w.Customer(code='D', name='客户甲'))
        w.db.session.commit()
    header = ['订单号', '客户', '物料编码', '订单日期', '数量', '仓库', '行交期', '交期']
    rows = [['S-1', '客户甲', 'B3-MAT-OK', '2026-01-01', qty, ids['wh_name'], day, '2026-01-30']
            for qty, day in [(4, '2026-01-10'), (6, '2026-02-30')]]
    invalid = _upload(client, '/sales/import', header, rows)
    assert invalid.status_code == 400 and '行交期' in invalid.json['msg'], invalid.json
    with w.app.app_context():
        assert w.SalesOrder.query.count() == w.SalesOrderItem.query.count() == 0
    rows[-1][-2] = '2026-01-25'
    saved = _upload(client, '/sales/import', header, rows)
    assert saved.status_code == 200, saved.json
    with w.app.app_context():
        order = w.SalesOrder.query.one()
        assert order.delivery_date == date(2026, 1, 30)
        assert sorted((i.quantity, i.delivery_date) for i in order.items) == [
            (4, date(2026, 1, 10)), (6, date(2026, 1, 25))]


def test_line_delivery_form(import_env):
    from tests.document_revision_client import document_post
    client, ids = import_env
    c = client()
    with w.app.app_context():
        buyer = w.Customer(code='D', name='客户甲')
        w.db.session.add(buyer)
        w.db.session.commit()
        payload = dict(customer_id=buyer.id, warehouse_id=w.Warehouse.query.filter_by(code='A').one().id,
                       warehouse=ids['wh_name'], date='2026-01-01', delivery_date='2026-01-30',
                       items=[dict(code='B3-MAT-OK', quantity=q, price=10, delivery_date=d)
                              for q, d in [(4, '2026-01-10'), (6, '2026-01-25')]])
    saved = c.post('/sales/add', json=payload)
    assert saved.status_code == 200, saved.json
    with w.app.app_context():
        order = w.SalesOrder.query.one()
        path = f'/sales/{order.id}'
        first, second = sorted(order.items, key=lambda i: i.quantity)
        assert (first.delivery_date, second.delivery_date) == (date(2026, 1, 10), date(2026, 1, 25))
        for data, line in zip(payload['items'], (first, second)):
            data['line_id'] = line.id
    for url in (path, path + '/edit'):
        page = c.get(url)
        assert page.status_code == 200 and all(d in page.text for d in ('2026-01-10', '2026-01-25'))
    payload['items'][1]['delivery_date'] = '2025-12-31'
    refused = document_post(c, path + '/edit', json=payload)
    assert refused.status_code == 400 and '交期' in refused.json['msg'], refused.json
    with w.app.app_context():
        assert w.db.session.get(w.SalesOrderItem, payload['items'][1]['line_id']).delivery_date == date(2026, 1, 25)
    payload['items'][1]['delivery_date'] = '2026-01-26'
    payload['items'][0].pop('delivery_date')
    updated = document_post(c, path + '/edit', json=payload)
    assert updated.status_code == 200, updated.json
    for url, body in [('/confirm', {}), ('/amend', dict(reason='改第二行交期', items=[
            dict(id=payload['items'][1]['line_id'], quantity=6, delivery_date='2026-01-27')]))]:
        response = document_post(c, path + url, json=body)
        assert response.status_code == 200, response.json
    with w.app.app_context():
        assert sorted((i.quantity, i.delivery_date) for i in w.SalesOrder.query.one().items) == [
            (4, date(2026, 1, 10)), (6, date(2026, 1, 27))]
    from services.warehouse_stock_service import apply_stock_delta
    with w.app.app_context():
        material = w.db.session.get(w.Material, ids['m_ok'])
        wh = w.Warehouse.query.filter_by(code='A').one()
        ok, msg = apply_stock_delta(material, 10, transaction_type='in', warehouse=wh.name)
        assert ok, msg
        w.db.session.commit()
    for index, amount, expected in [(1, 6, [0, 6]), (0, 4, [4, 6])]:
        source = payload['items'][index]['line_id']
        draft = document_post(c, path + '/create_outbound', json={
            'items': [dict(sales_order_item_id=source, quantity=amount)]})
        assert draft.status_code == 200, draft.json
        done = document_post(c, f"/out_order/{draft.json['id']}/complete", json={})
        assert done.status_code == 200, done.json
        with w.app.app_context():
            lines = w.SalesOrderItem.query.order_by(w.SalesOrderItem.id).all()
            assert [row.shipped_quantity for row in lines] == expected
            assert [row.delivery_date.day for row in lines] == [10, 27]
            assert w.db.session.get(w.Material, ids['m_ok']).stock == 10 - sum(expected)
            assert w.db.session.get(w.OutOrder, draft.json['id']).items[0].source_sales_order_item_id == source
