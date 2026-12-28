"""日期业务汇总不能让经办人把领用净额理解成全部库存净变动。"""
from datetime import date
from io import BytesIO

import pytest
from bs4 import BeautifulSoup
from openpyxl import load_workbook

import app as w
from services.report_catalog import REPORT_DEFINITIONS
from tests.test_inventory_report_accuracy_20261121 import reports  # noqa: F401


def test_daily_summary_explains_which_movements_count_before_search(reports):
    client, _ = reports
    r = client.get("/report/view/summary?summary_view=daily")
    assert r.status_code == 200
    page = BeautifulSoup(r.data, "html.parser")
    scope = page.select_one("details.report-explanation")
    assert scope
    detail = scope.get_text(" ", strip=True)
    scope.decompose()
    short = page.select_one(".page-header").get_text(" ", strip=True)
    for note in (short, detail, REPORT_DEFINITIONS["summary"]["description"]):
        assert "领料" in note and "入库" in note
        assert "普通入库单与普通出库单" not in note
    for word in ("销售出库", "其他出库", "采购退货出库", "物料收发存", "独立工单领料", "供应商"):
        assert word in detail
    assert page.select_one("select#business_type") is None


def test_daily_summary_keeps_issue_detail_scope_for_mixed_documents(reports):
    client, ids = reports
    with w.app.app_context():
        assert w.db.engine.url.database == ":memory:"
        for i, (kind, count, amount) in enumerate([
                ("采购入库", 82, 164), ("领料单", 2, 4), ("领料单", 3, 6),
                ("销售出库", 16, 76), ("其他出库", 3, 6)]):
            model = w.OutOrder if i else w.InOrder
            doc = model(order_no=f"DAILY-{i}", date=date(2026, 10, 9), status="completed",
                        warehouse="甲仓", business_type=kind)
            w.db.session.add(doc)
            w.db.session.flush()
            line = w.OutOrderItem(out_order_id=doc.id) if i else w.InOrderItem(in_order_id=doc.id)
            line.material_id, line.quantity = ids["material_id"], count
            line.price, line.amount = amount / count, amount
            w.db.session.add(line)
        w.set_system_setting("price_dimension_enabled", "1")
        w.db.session.commit()
    params = dict(start_date="2026-10-01", end_date="2026-10-31", warehouse_id=ids["warehouse_id"],
                  include_prices=1)
    for extra in ({}, {"business_type": "all"}):
        body = client.get("/report/api/summary", query_string={**params, **extra}).get_json()
        assert body["total"] == 1
        row, = body["data"]
        for key, val in {"in_quantity": 82, "out_quantity": 5, "net_quantity": 77,
                         "in_amount": 164, "out_amount": 10, "net_amount": 154}.items():
            assert row[key] == body["summary"][key + "_total"] == val
    other = client.get("/report/api/out_detail", query_string={**params, "business_type": "all"}).get_json()
    assert sum(row["quantity"] for row in other["data"]) == 24
    assert sum(row["amount"] for row in other["data"]) == 92
    xlsx = client.get("/report/api/summary", query_string={**params, "export": "excel"})
    assert xlsx.status_code == 200
    labels, values = list(load_workbook(BytesIO(xlsx.data)).active.values)
    assert values[labels.index("领料数量")] == 5
    assert values[labels.index("净变动数量")] == 77
    assert values[labels.index("领料金额")] == 10


@pytest.mark.parametrize("kind,words", [
    ("inventory_turnover", ("已过账", "自然月", "调拨")),
    ("inventory_analysis", ("最后一次", "出库", "建档", "今天")),
    ("inventory_aging", ("截止日", "今天", "流水", "业务日期")),
    ("return_quality_analysis", ("已完成", "退货单", "同期")),
    ("purchase_in_detail", ("入库单日期", "已完成", "退货", "截止日")),
    ("supplier_reconciliation", ("采购入库单日期", "退货出库单日期", "已完成")),
    ("customer_reconciliation", ("销售出库单日期", "退货入库单日期", "已完成")),
    ("all_outbound_detail", ("各自", "单据日期", "已完成")),
    ("actual_purchase_in_by_supplier", ("入库单日期", "退货出库单日期", "已完成")),
    ("actual_purchase_in_by_material", ("入库单日期", "退货出库单日期", "已完成")),
    ("check", ("盘点单日期", "扫码盘点", "作废")),
    ("ledger", ("业务日期", "流水日期", "冲回", "草稿")),
    ("purchase_order_execution", ("订单日期", "草稿", "占用", "实收")),
    ("subcontract", ("委外订单", "发料单日期", "收货单日期", "已完成")),
    ("subcontract_fee_reconciliation", ("收货单日期", "已完成", "已取消", "委外订单")),
    ("requisition", ("领料单日期", "退料", "入库单日期", "已完成", "仅统计已完成工单领料单", "不要求工单完工")),
    ("requisition_variance", ("领料单日期", "退料", "入库单日期", "已完成", "本期")),
])
def test_report_states_its_date_and_document_scope_before_query(reports, kind, words):
    client, _ = reports
    response = client.get("/report/view/" + kind)
    assert response.status_code == 200
    page = BeautifulSoup(response.data, "html.parser")
    scope = page.select_one(".page-header details.report-explanation")
    assert scope
    detail = scope.get_text(" ", strip=True)
    assert all(word in detail for word in words), (kind, words, detail)
