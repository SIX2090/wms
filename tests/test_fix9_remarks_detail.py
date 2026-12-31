"""双备注工作簿追加进出库明细时只取明细列，单头冲突不得静默覆盖。"""
from datetime import date

import pytest

from tests.document_revision_client import document_post
from tests.test_document_import_dates import _upload, import_env, w
from tests.test_purchase_import_integrity_20261213 import _make_xlsx


@pytest.mark.parametrize("route", ["in_order", "out_order"])
def test_upload_uses_line_note_not_workbook_header_note(import_env, route):
    client, ids = import_env
    inbound = route == "in_order"
    model = w.InOrder if inbound else w.OutOrder
    with w.app.app_context():
        order = model(order_no="F9-04", date=date.today(), warehouse=ids["wh_name"], status="pending",
                      business_type="其他入库" if inbound else "领料单", remark="原单说明")
        w.db.session.add(order)
        w.db.session.commit()
        oid = order.id
    sheet = _make_xlsx(["物料编码", "数量", "单价", "备注", "明细备注"],
                        [["B3-MAT-OK", 2, 5, "来源单头", "该行说明"]])
    reply = document_post(client(), f"/{route}/{oid}/batch_add_items", data={"file": (sheet, "lines.xlsx")})
    assert reply.status_code == 200 and reply.json["status"] == "success", reply.json
    with w.app.app_context():
        order = w.db.session.get(model, oid)
        assert order.remark == "原单说明"
        assert [(line.quantity, line.remark) for line in order.items] == [(2, "该行说明")]
        assert w.StockTransaction.query.count() == 0


@pytest.mark.parametrize("route", ["in_order", "out_order"])
def test_two_note_columns_reject_conflicting_document_notes(import_env, route):
    client, ids = import_env
    header = ["单据编号", "日期", "仓库", "供应商", "物料编码", "数量", "备注", "明细备注"]
    rows = [["F9-05", date.today(), ids["wh_name"], ids["sup_name"], "B3-MAT-OK", q, note, "配料说明"]
            for q, note in [(1, "单头一"), (2, "单头二")]]
    res = _upload(client, "/import/" + route, header, rows)
    assert res.status_code == 400 and "备注" in res.json["msg"], res.json
    with w.app.app_context():
        assert w.InOrder.query.count() == w.OutOrder.query.count() == 0
        assert w.InOrderItem.query.count() == w.OutOrderItem.query.count() == 0
        assert w.StockTransaction.query.count() == 0
