# -*- coding: utf-8 -*-
"""AUD-001a & AUD-011a 回归测试：移动端报表跨月口径对齐电脑月报 + 每日明细兼容历史仓库编码。

覆盖场景：
1. Part A（纯静态契约，本机与 Linux CI 均执行）：
   - daily_detail 使用 _warehouse_document_match_clause；
   - stock_daily 与 in_out_detail 均走 _ledger_document_date_map；
   - in_out_detail 走 stock_report_flow。
2. Part B（隔离 Linux CI 端到端回归）：
   - 样本①（10月11日收10，11月3日原单改8写 adjust_in_item=-2）：
     stock_daily(10-31)=8；in_out_detail(10月)入8出0；in_out_detail(11月)入0出0；
   - 样本②（10月11日收10，11月4日退货单出2）：
     stock_daily(10-31)=10、stock_daily(11-30)=8；in_out_detail(10月)入10出0、(11月)入0出2；
   - daily_detail 兼容历史仓库编码（WHA）与仓库名称（仓库甲）并严格隔离乙仓。
"""
from __future__ import annotations

import ast
import os
import sys
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NATIVE_API_PY = ROOT / "app" / "routes" / "native_api.py"
_IS_LINUX_ISOLATED = sys.platform.startswith("linux") or os.environ.get("WMS_RUN_FULL_INTEGRATION") == "1"


def _get_func_body(path: Path, name: str) -> str:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            lines = src.splitlines()
            return "\n".join(lines[node.lineno - 1 : node.end_lineno])
    raise AssertionError(f"未在 {path} 找到函数 {name}")


def test_aud001a_and_aud011a_mobile_report_contracts_ast():
    """静态契约：移动端三项报表接口对齐业务日期、stock_report_flow 与仓库编码匹配。"""
    daily_body = _get_func_body(NATIVE_API_PY, "mobile_api_report_daily_detail")
    assert "_warehouse_document_match_clause(OrderModel.warehouse, warehouse)" in daily_body

    stock_body = _get_func_body(NATIVE_API_PY, "mobile_api_report_stock_daily")
    assert "_ledger_document_date_map(" in stock_body
    assert "txn_date > query_date" in stock_body

    inout_body = _get_func_body(NATIVE_API_PY, "mobile_api_report_in_out_detail")
    assert "_ledger_document_date_map(" in inout_body
    assert "stock_report_flow(" in inout_body


@contextmanager
def _setup_ctx():
    app_dir = str(ROOT / "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    import app as w
    from flask import g

    with w.app.app_context():
        w.app.config["TESTING"] = True
        w.app.config["WTF_CSRF_ENABLED"] = False
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()

        user = w.User(username="mob_rpt", role="warehouse", password_hash="unused", must_change_password=False)
        wa = w.Warehouse(code="WHA", name="仓库甲", status="active", is_default=True)
        wb = w.Warehouse(code="WHB", name="仓库乙", status="active")
        unit = w.Unit(code="SET", name="套")
        sup = w.Supplier(code="SUP-M", name="报表供应商")
        w.db.session.add_all([user, wa, wb, unit, sup])
        w.db.session.flush()

        mat = w.Material(code="RPT-M1", name="跨月对账轴承", unit_id=unit.id, stock=0, price=10, status="active")
        w.db.session.add(mat)
        w.db.session.commit()

        g.pop("_login_user", None)
        orig_hooks = list(w.app.before_request_funcs.get(None, []))
        def _clear_login():
            g.pop("_login_user", None)
        w.app.before_request_funcs[None] = [_clear_login, *orig_hooks]

        client = w.app.test_client()
        with client.session_transaction() as sess:
            sess["_user_id"] = str(user.id)
            sess["_fresh"] = True

        try:
            yield w, client, {
                "user_id": user.id,
                "wa_id": wa.id,
                "wa_name": wa.name,
                "wa_code": wa.code,
                "wb_id": wb.id,
                "wb_name": wb.name,
                "sup_id": sup.id,
                "mat_id": mat.id,
            }
        finally:
            w.app.before_request_funcs[None] = orig_hooks


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离 Linux CI 运行")
def test_aud001a_mobile_stock_daily_and_in_out_detail_match_original_period():
    """AUD-001a：跨月原单更正与跨月退货下，stock_daily 与 in_out_detail 与电脑月报完全一致。"""
    # 样本①：10月11日收10，11月3日原单改8（adjust_in_item=-2）
    with _setup_ctx() as (w, client, ids):
        doc = w.InOrder(
            order_no="IN-ORIG-1", date=date(2025, 10, 11), supplier_id=ids["sup_id"],
            business_type="采购入库", warehouse=ids["wa_name"], status="completed", operator_id=ids["user_id"],
        )
        w.db.session.add(doc)
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(in_order_id=doc.id, material_id=ids["mat_id"], quantity=8.0, price=10.0, amount=80.0))
        w.db.session.add_all([
            w.StockTransaction(
                material_id=ids["mat_id"], transaction_type="in", quantity=10.0,
                warehouse_id=ids["wa_id"], created_at=datetime(2025, 10, 11, 10, 0),
                reference_type="in_order", reference_id=doc.id,
            ),
            w.StockTransaction(
                material_id=ids["mat_id"], transaction_type="adjust_in_item", quantity=-2.0,
                warehouse_id=ids["wa_id"], created_at=datetime(2025, 11, 3, 9, 0),
                reference_type="in_order", reference_id=doc.id,
            ),
            # 乙仓干扰流水，不得串入甲仓
            w.StockTransaction(
                material_id=ids["mat_id"], transaction_type="in", quantity=50.0,
                warehouse_id=ids["wb_id"], created_at=datetime(2025, 10, 11, 10, 0),
            ),
        ])
        w.db.session.get(w.Material, ids["mat_id"]).stock = 58.0
        w.db.session.commit()

        r_daily_oct = client.get(f"/api/mobile/report/stock_daily?warehouse_id={ids['wa_id']}&date=2025-10-31")
        assert r_daily_oct.status_code == 200, r_daily_oct.get_json()
        items_oct = r_daily_oct.get_json()["data"]["items"]
        assert len(items_oct) == 1 and float(items_oct[0]["stock"]) == 8.0, items_oct

        r_io_oct = client.get(
            f"/api/mobile/report/in_out_detail?warehouse_id={ids['wa_id']}&start_date=2025-10-01&end_date=2025-10-31"
        )
        assert r_io_oct.status_code == 200
        s_oct = r_io_oct.get_json()["data"]["summary"]
        assert (float(s_oct["total_in_quantity"]), float(s_oct["total_out_quantity"])) == (8.0, 0.0), s_oct

        r_io_nov = client.get(
            f"/api/mobile/report/in_out_detail?warehouse_id={ids['wa_id']}&start_date=2025-11-01&end_date=2025-11-30"
        )
        assert r_io_nov.status_code == 200
        d_nov = r_io_nov.get_json()["data"]
        assert d_nov["summary"]["total_count"] == 0
        assert (float(d_nov["summary"]["total_in_quantity"]), float(d_nov["summary"]["total_out_quantity"])) == (0.0, 0.0)

    # 样本②：10月11日收10，11月4日退货单出2
    with _setup_ctx() as (w, client, ids):
        doc_in = w.InOrder(
            order_no="IN-ORIG-2", date=date(2025, 10, 11), supplier_id=ids["sup_id"],
            business_type="采购入库", warehouse=ids["wa_name"], status="completed", operator_id=ids["user_id"],
        )
        doc_ret = w.OutOrder(
            order_no="PR-RET-2", date=date(2025, 11, 4), business_type="采购退货出库",
            warehouse=ids["wa_name"], status="completed", operator_id=ids["user_id"],
        )
        w.db.session.add_all([doc_in, doc_ret])
        w.db.session.flush()
        w.db.session.add_all([
            w.StockTransaction(
                material_id=ids["mat_id"], transaction_type="in", quantity=10.0,
                warehouse_id=ids["wa_id"], created_at=datetime(2025, 10, 11, 10, 0),
                reference_type="in_order", reference_id=doc_in.id,
            ),
            w.StockTransaction(
                material_id=ids["mat_id"], transaction_type="out", quantity=-2.0,
                warehouse_id=ids["wa_id"], created_at=datetime(2025, 11, 4, 14, 0),
                reference_type="out_order", reference_id=doc_ret.id,
            ),
        ])
        w.db.session.get(w.Material, ids["mat_id"]).stock = 8.0
        w.db.session.commit()

        d_oct = client.get(f"/api/mobile/report/stock_daily?warehouse_id={ids['wa_id']}&date=2025-10-31").get_json()["data"]
        d_nov = client.get(f"/api/mobile/report/stock_daily?warehouse_id={ids['wa_id']}&date=2025-11-30").get_json()["data"]
        assert float(d_oct["items"][0]["stock"]) == 10.0
        assert float(d_nov["items"][0]["stock"]) == 8.0

        s_oct = client.get(
            f"/api/mobile/report/in_out_detail?warehouse_id={ids['wa_id']}&start_date=2025-10-01&end_date=2025-10-31"
        ).get_json()["data"]["summary"]
        s_nov = client.get(
            f"/api/mobile/report/in_out_detail?warehouse_id={ids['wa_id']}&start_date=2025-11-01&end_date=2025-11-30"
        ).get_json()["data"]["summary"]
        assert (float(s_oct["total_in_quantity"]), float(s_oct["total_out_quantity"])) == (10.0, 0.0)
        assert (float(s_nov["total_in_quantity"]), float(s_nov["total_out_quantity"])) == (0.0, 2.0)


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离 Linux CI 运行")
def test_aud011a_daily_detail_matches_legacy_warehouse_code_and_isolates_other_warehouse():
    """AUD-011a：每日明细同时命中历史仓库编码单与名称单，并隔离乙仓。"""
    with _setup_ctx() as (w, client, ids):
        today = date.today()
        o_code = w.InOrder(
            order_no="IN-CODE-1", date=today, supplier_id=ids["sup_id"],
            business_type="采购入库", warehouse=ids["wa_code"], status="completed", operator_id=ids["user_id"],
        )
        o_name = w.InOrder(
            order_no="IN-NAME-2", date=today, supplier_id=ids["sup_id"],
            business_type="采购入库", warehouse=ids["wa_name"], status="completed", operator_id=ids["user_id"],
        )
        o_other = w.InOrder(
            order_no="IN-WHB-3", date=today, supplier_id=ids["sup_id"],
            business_type="采购入库", warehouse=ids["wb_name"], status="completed", operator_id=ids["user_id"],
        )
        w.db.session.add_all([o_code, o_name, o_other])
        w.db.session.flush()
        w.db.session.add_all([
            w.InOrderItem(in_order_id=o_code.id, material_id=ids["mat_id"], quantity=3.0, price=10.0, amount=30.0),
            w.InOrderItem(in_order_id=o_name.id, material_id=ids["mat_id"], quantity=7.0, price=10.0, amount=70.0),
            w.InOrderItem(in_order_id=o_other.id, material_id=ids["mat_id"], quantity=99.0, price=10.0, amount=990.0),
        ])
        w.db.session.commit()

        resp = client.get(f"/api/mobile/report/daily_detail?type=purchase_in&warehouse_id={ids['wa_id']}&date={today.isoformat()}")
        assert resp.status_code == 200, resp.get_json()
        data = resp.get_json()["data"]
        order_nos = {row["order_no"] for row in data["items"]}
        assert order_nos == {"IN-CODE-1", "IN-NAME-2"}
        assert float(data["summary"]["quantity"]) == 10.0
        assert data["summary"]["order_count"] == 2
