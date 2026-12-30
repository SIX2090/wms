"""入出库 Excel 单头备注与明细备注各自保留，覆盖同物料不同行。"""
from datetime import date
from io import BytesIO

import pytest
from openpyxl import load_workbook

from tests.test_document_import_dates import _upload, import_env, w


@pytest.mark.parametrize("kind", ["采购入库", "产品入库", "其他入库", "领料单", "其他出库"])
@pytest.mark.parametrize("first", ["左件", None])
def test_import_single_note_column_keeps_each_line(import_env, kind, first):
    client, ids = import_env
    inbound = kind.endswith("入库")
    route = "in_order" if inbound else "out_order"
    model = w.InOrder if inbound else w.OutOrder
    header = ["单据编号", "日期", "仓库", "供应商", "物料编码", "数量", "备注"]
    rows = [["F9-01", date.today(), ids["wh_name"], ids["sup_name"], "B3-MAT-OK", q, note]
            for q, note in [(1, first), (2, "右件")]]
    res = _upload(client, f"/import/{route}?business_type={kind}", header, rows)
    assert res.status_code == 200 and res.json["count"] == 1, res.json
    with w.app.app_context():
        order = model.query.one()
        assert order.business_type == kind and order.status == "pending"
        assert (order.remark or None) == first
        assert sorted((i.quantity, i.remark) for i in order.items) == [(1, first), (2, "右件")]
        assert w.StockTransaction.query.count() == 0


def test_import_thousand_inbound_notes_and_read_back(import_env):
    client, ids = import_env
    header = ["单据编号", "日期", "仓库", "供应商", "物料编码", "数量", "备注"]
    expected = [(q, None if q in (1, 1000) else "成对" if q in (2, 3) else f"行号{q}") for q in range(1, 1001)]
    rows = [["F9-1000", date.today(), ids["wh_name"], ids["sup_name"], "B3-MAT-OK", q, note]
            for q, note in expected]
    res = _upload(client, "/import/in_order?business_type=采购入库", header, rows)
    assert res.status_code == 200 and res.json["count"] == 1, res.json
    with w.app.app_context():
        order = w.InOrder.query.one()
        assert not order.remark and order.status == "pending"
        assert sorted((i.quantity, i.remark) for i in order.items) == expected
        assert w.StockTransaction.query.count() == 0


@pytest.mark.parametrize("route", ["in_order", "out_order"])
@pytest.mark.parametrize("reverse", [False, True])
def test_import_head_and_line_notes_are_independent(import_env, route, reverse):
    client, ids = import_env
    model = w.InOrder if route == "in_order" else w.OutOrder
    step = -1 if reverse else 1
    header = ["单据编号", "日期", "仓库", "供应商", "物料编码", "数量"] + ["备注", "明细备注"][::step]
    rows = [["F9-02", date.today(), ids["wh_name"], ids["sup_name"], "B3-MAT-OK", q]
            + ["整单说明", note][::step] for q, note in [(1, "单行说明"), (2, None)]]
    res = _upload(client, "/import/" + route, header, rows)
    assert res.status_code == 200 and res.json["count"] == 1, res.json
    with w.app.app_context():
        order = model.query.one()
        assert order.remark == "整单说明"
        assert sorted((i.quantity, i.remark) for i in order.items) == [(1, "单行说明"), (2, None)]
        assert w.StockTransaction.query.count() == 0


@pytest.mark.parametrize("prices", [True, False])
@pytest.mark.parametrize("entry", ["in_order", "out_order", "in_list", "out_list", "in_batch"])
def test_export_line_notes_do_not_replace_header(import_env, entry, prices):
    client, ids = import_env
    inbound = entry.startswith("in_")
    doc, line = (w.InOrder, w.InOrderItem) if inbound else (w.OutOrder, w.OutOrderItem)
    with w.app.app_context():
        w.set_system_setting("price_dimension_enabled", "1" if prices else "0")
        wh = w.Warehouse.query.filter_by(code="A").one().id
        order = doc(order_no="F9-03", date=date.today(), warehouse=ids["wh_name"], status="pending",
                    business_type="采购入库" if inbound else "领料单", remark="整单说明")
        order.items = [line(material_id=ids["m_ok"], quantity=q, price=7, amount=q * 7, remark=note)
                       for q, note in [(1, "左件"), (2, "右件"), (3, None)]]
        w.db.session.add(order)
        w.db.session.commit()
        oid = order.id
    c = client()
    if entry == "in_batch":
        res = c.post("/in_order/batch_export", json={"ids": [oid]})
    elif entry.endswith("_list"):
        res = c.get("/in_order/export" if inbound else "/out_order/export", query_string={"warehouse_id": wh})
    else:
        res = c.get(f"/{entry}/{oid}/export")
    assert res.status_code == 200, res.json
    header, *rows = load_workbook(BytesIO(res.data)).active.values
    assert len(rows) == 3
    assert all(("单价" in header, "金额" in header)) if prices else not {"单价", "金额"}.intersection(header)
    assert header.count("备注") == header.count("明细备注") == 1
    values = [dict(zip(header, row)) for row in rows]
    assert all(r["备注"] == "整单说明" for r in values)
    assert sorted((r["数量"], r["明细备注"]) for r in values) == [(1, "左件"), (2, "右件"), (3, None)]
    if not inbound and entry.endswith("_list"):
        assert header[-2:] == ("确认方式", "确认详情")
