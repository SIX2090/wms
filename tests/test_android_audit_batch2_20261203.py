# -*- coding: utf-8 -*-
"""Android 审计第二批（AND-DEF-07 / AND-DEF-04 / AND-DEF-06 / AND-DEF-10 / AND-DEF-11）综合隔离回归测试。"""
from __future__ import annotations

import json
import os
import sys
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

_IS_ISOLATED = (
    sys.platform.startswith("linux")
    or os.environ.get("WMS_RUN_FULL_INTEGRATION") == "1"
    or os.environ.get("WMS_SYNTHETIC_LPAC") == "1"
)


@contextmanager
def _ctx():
    import app as w
    from flask import g
    from werkzeug.security import generate_password_hash

    with w.app.app_context():
        w.app.config["TESTING"] = True
        w.app.config["WTF_CSRF_ENABLED"] = False
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()

        wh_user = w.User(
            username="b2_wh",
            role="warehouse",
            password_hash=generate_password_hash("TestPass123!"),
            must_change_password=False,
        )
        pur_user = w.User(
            username="b2_pur",
            role="purchase",
            password_hash=generate_password_hash("TestPass123!"),
            must_change_password=False,
        )
        admin_user = w.User(
            username="b2_admin",
            role="admin",
            password_hash=generate_password_hash("TestPass123!"),
            must_change_password=False,
        )
        wa = w.Warehouse(code="WHA", name="A仓", status="active", is_default=True)
        wb = w.Warehouse(code="WHB", name="B仓", status="active", is_default=False)
        unit = w.Unit(code="PCS", name="件")
        w.db.session.add_all([wh_user, pur_user, admin_user, wa, wb, unit])
        w.db.session.commit()

        g.pop("_login_user", None)
        orig_hooks = list(w.app.before_request_funcs.get(None, []))

        def _clear_login():
            g.pop("_login_user", None)

        w.app.before_request_funcs[None] = [_clear_login, *orig_hooks]

        client = w.app.test_client()

        def login_token(username: str) -> dict[str, str]:
            r = client.post("/api/login", json={"username": username, "password": "TestPass123!"})
            assert r.status_code == 200, r.get_data(as_text=True)
            tok = r.get_json()["data"]["token"]
            return {"Authorization": f"Bearer {tok}"}

        def login_web(user_id: int) -> None:
            with client.session_transaction() as sess:
                sess["_user_id"] = str(user_id)
                sess["_fresh"] = True

        try:
            yield w, client, {
                "wh_user_id": wh_user.id,
                "pur_user_id": pur_user.id,
                "admin_user_id": admin_user.id,
                "wa_id": wa.id,
                "wa_code": wa.code,
                "wa_name": wa.name,
                "wb_id": wb.id,
                "wb_code": wb.code,
                "wb_name": wb.name,
                "unit_id": unit.id,
                "login_token": login_token,
                "login_web": login_web,
            }
        finally:
            w.app.before_request_funcs[None] = orig_hooks


def _seed_stock(w, mat, qty: float, warehouse):
    from services.warehouse_stock_service import apply_stock_delta

    with w.app.test_request_context("/"):
        ok, err = apply_stock_delta(
            mat,
            qty,
            transaction_type="opening",
            reference_type="opening_stock",
            warehouse=warehouse,
        )
        assert ok, err


@pytest.mark.skipif(not _IS_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离环境运行")
def test_and_def_07_stocktake_four_step_pipeline_and_inactive_guard():
    """AND-DEF-07：扫码账面由服务端冻结数决定，停用料区分新录入与历史盘点行，完整跑通四步链路。"""
    with _ctx() as (w, client, ids):
        wa = w.db.session.get(w.Warehouse, ids["wa_id"])
        m_ok = w.Material(code="M-ST-OK", name="正常轴承", unit_id=ids["unit_id"], price=10.0, stock=0.0, status="active")
        m_dead_new = w.Material(code="M-ST-DEAD-NEW", name="停用新料", unit_id=ids["unit_id"], price=10.0, stock=0.0, status="inactive")
        m_dead_hist = w.Material(code="M-ST-DEAD-HIST", name="停用历史料", unit_id=ids["unit_id"], price=10.0, stock=0.0, status="active")
        w.db.session.add_all([m_ok, m_dead_new, m_dead_hist])
        w.db.session.flush()
        _seed_stock(w, m_ok, 10.0, wa)
        _seed_stock(w, m_dead_hist, 4.0, wa)
        w.db.session.commit()

        # 电脑端创建 A 仓盘点单（含正常料 10 件与历史料 4 件，随后该历史料停用）
        batch = w.InventoryCheck(
            check_no="CK-B2-001",
            date=date.today(),
            warehouse=wa.name,
            status="pending",
            operator_id=ids["wh_user_id"],
            frozen_at=datetime.now(),
        )
        w.db.session.add(batch)
        w.db.session.flush()
        w.db.session.add_all([
            w.InventoryCheckItem(
                inventory_check_id=batch.id,
                material_id=m_ok.id,
                area="",
                system_stock=10.0,
                actual_stock=10.0,
                difference=0.0,
            ),
            w.InventoryCheckItem(
                inventory_check_id=batch.id,
                material_id=m_dead_hist.id,
                area="",
                system_stock=4.0,
                actual_stock=4.0,
                difference=0.0,
            ),
        ])
        m_dead_hist.status = "inactive"
        w.db.session.commit()

        headers = ids["login_token"]("b2_wh")

        # 1a. Android /api/stocktake 提交不在盘点单中的停用新料 -> 400 拒绝
        r_dead_new = client.post(
            "/api/stocktake",
            headers={**headers, "X-Idempotency-Key": f"st-dead-new-{uuid.uuid4()}"},
            json={
                "warehouse_code": "WHA",
                "check_id": batch.id,
                "lines": [{"material_code": "M-ST-DEAD-NEW", "actual_stock": 1.0}],
            },
        )
        assert r_dead_new.status_code == 400, r_dead_new.get_json()
        assert "已停用" in r_dead_new.get_json()["msg"]
        assert w.InventoryCheckScan.query.count() == 0

        # 1b. 同类排查：手机网页 /mobile/api/scan_submit (mode='check') 提交停用新料 -> 400 拒绝
        ids["login_web"](ids["wh_user_id"])
        r_h5_dead = client.post(
            "/mobile/api/scan_submit",
            json={
                "mode": "check",
                "code": "M-ST-DEAD-NEW",
                "actual_stock": 1.0,
                "warehouse_code": "WHA",
                "check_id": batch.id,
            },
        )
        assert r_h5_dead.status_code == 400, r_h5_dead.get_json()
        assert "已停用" in r_h5_dead.get_json()["msg"]
        assert w.InventoryCheckScan.query.count() == 0

        # 2. Android /api/stocktake 对正常料和既有历史停用行提交，故意传入伪造 system_stock=999 / 888
        r_scan = client.post(
            "/api/stocktake",
            headers={**headers, "X-Idempotency-Key": f"st-valid-{uuid.uuid4()}"},
            json={
                "warehouse_code": "WHA",
                "check_id": batch.id,
                "lines": [
                    {"material_code": "M-ST-OK", "actual_stock": 7.0, "system_stock": 999.0},
                    {"material_code": "M-ST-DEAD-HIST", "actual_stock": 0.0, "system_stock": 888.0},
                ],
            },
        )
        assert r_scan.status_code == 200, r_scan.get_json()
        scan_no = r_scan.get_json()["data"]["check_no"]

        w.db.session.expire_all()
        # 步骤①：扫码记录（InventoryCheckScanItem）账面数必须为服务端冻结数 10 / 4，绝不被 999 / 888 污染
        scan_doc = w.InventoryCheckScan.query.filter_by(check_no=scan_no).first()
        assert scan_doc is not None
        scan_by_mid = {it.material_id: it for it in scan_doc.items}
        assert float(scan_by_mid[m_ok.id].system_stock) == 10.0
        assert float(scan_by_mid[m_ok.id].actual_stock) == 7.0
        assert float(scan_by_mid[m_ok.id].difference) == -3.0
        assert float(scan_by_mid[m_dead_hist.id].system_stock) == 4.0
        assert float(scan_by_mid[m_dead_hist.id].actual_stock) == 0.0
        assert float(scan_by_mid[m_dead_hist.id].difference) == -4.0

        # 步骤②：盘点明细（InventoryCheckItem）同步更新，此时库存与流水均不变
        batch_items = {it.material_id: it for it in w.InventoryCheckItem.query.filter_by(inventory_check_id=batch.id).all()}
        assert float(batch_items[m_ok.id].system_stock) == 10.0
        assert float(batch_items[m_ok.id].actual_stock) == 7.0
        assert float(batch_items[m_ok.id].difference) == -3.0
        assert float(batch_items[m_dead_hist.id].system_stock) == 4.0
        assert float(batch_items[m_dead_hist.id].actual_stock) == 0.0
        assert float(batch_items[m_dead_hist.id].difference) == -4.0
        stock_step2 = w.get_warehouse_stock_quantities(wa)
        assert float(stock_step2.get(m_ok.id, 0)) == 10.0
        assert float(stock_step2.get(m_dead_hist.id, 0)) == 4.0

        # 步骤③：电脑完成盘点 -> 生成 pending 调整草稿，库存仍未变动
        ids["login_web"](ids["wh_user_id"])
        r_complete_ck = client.post(f"/check/{batch.id}/complete", json={})
        assert r_complete_ck.status_code == 200 and r_complete_ck.get_json()["status"] == "success", r_complete_ck.get_json()
        w.db.session.expire_all()
        assert w.db.session.get(w.InventoryCheck, batch.id).status == "completed"
        adj = w.AdjustmentOrder.query.filter_by(source_type="check", source_id=batch.id).first()
        assert adj is not None and adj.status == "pending"
        adj_by_mid = {it.material_id: it for it in adj.items}
        assert float(adj_by_mid[m_ok.id].quantity) == -3.0
        assert float(adj_by_mid[m_dead_hist.id].quantity) == -4.0
        stock_step3 = w.get_warehouse_stock_quantities(wa)
        assert float(stock_step3.get(m_ok.id, 0)) == 10.0
        assert float(stock_step3.get(m_dead_hist.id, 0)) == 4.0

        # 步骤④：实际过账（完成调整单）-> 库存余额与流水精确落为 7.0 与 0.0
        r_complete_adj = client.post(f"/adjustment/{adj.id}/complete", json={})
        assert r_complete_adj.status_code == 200 and r_complete_adj.get_json()["status"] == "success", r_complete_adj.get_json()
        w.db.session.expire_all()
        assert w.db.session.get(w.AdjustmentOrder, adj.id).status == "completed"
        stock_step4 = w.get_warehouse_stock_quantities(wa)
        assert float(stock_step4.get(m_ok.id, 0)) == 7.0
        assert float(stock_step4.get(m_dead_hist.id, 0)) == 0.0
        assert float(w.db.session.get(w.Material, m_ok.id).stock) == 7.0
        assert float(w.db.session.get(w.Material, m_dead_hist.id).stock) == 0.0
        adj_txns = w.StockTransaction.query.filter_by(reference_type="adjustment", reference_id=adj.id).all()
        txn_qty_by_mid = {t.material_id: float(t.quantity) for t in adj_txns}
        assert txn_qty_by_mid == {m_ok.id: -3.0, m_dead_hist.id: -4.0}


@pytest.mark.skipif(not _IS_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离环境运行")
def test_and_def_04_three_reports_business_date_correction_and_warehouse_required():
    """AND-DEF-04 + 业务决定第 3 条：三张库存报表统一 11/12 月业务日期与入库更正口径，且漏传仓库返 400。"""
    with _ctx() as (w, client, ids):
        wa = w.db.session.get(w.Warehouse, ids["wa_id"])
        sup = w.Supplier(code="SUP-RPT", name="报表测试供应商")
        m_corr = w.Material(code="M-RPT-CORR", name="跨月更正料", unit_id=ids["unit_id"], price=10.0, stock=8.0, status="active")
        m_ret = w.Material(code="M-RPT-RET", name="跨月退货料", unit_id=ids["unit_id"], price=10.0, stock=8.0, status="active")
        w.db.session.add_all([sup, m_corr, m_ret])
        w.db.session.flush()

        # 组①：11月入库原记10，12月更正为8（adjust_in_item=-2）
        in_corr = w.InOrder(
            order_no="IN-NOV-CORR",
            date=date(2025, 11, 15),
            supplier_id=sup.id,
            business_type="采购入库",
            warehouse=wa.name,
            status="completed",
            operator_id=ids["wh_user_id"],
        )
        # 组②：11月实际收10，12月真实退2
        in_ret = w.InOrder(
            order_no="IN-NOV-RET",
            date=date(2025, 11, 15),
            supplier_id=sup.id,
            business_type="采购入库",
            warehouse=wa.name,
            status="completed",
            operator_id=ids["wh_user_id"],
        )
        out_ret = w.OutOrder(
            order_no="PR-DEC-RET",
            date=date(2025, 12, 2),
            business_type="采购退货出库",
            warehouse=wa.name,
            status="completed",
            operator_id=ids["wh_user_id"],
        )
        w.db.session.add_all([in_corr, in_ret, out_ret])
        w.db.session.flush()
        w.db.session.add_all([
            w.InOrderItem(in_order_id=in_corr.id, material_id=m_corr.id, quantity=8.0, price=10.0, amount=80.0),
            w.InOrderItem(in_order_id=in_ret.id, material_id=m_ret.id, quantity=10.0, price=10.0, amount=100.0),
            w.OutOrderItem(out_order_id=out_ret.id, material_id=m_ret.id, quantity=2.0, price=10.0, amount=20.0),
            w.StockTransaction(
                material_id=m_corr.id, transaction_type="in", quantity=10.0,
                warehouse_id=wa.id, created_at=datetime(2025, 11, 15, 10, 0),
                reference_type="in_order", reference_id=in_corr.id,
            ),
            w.StockTransaction(
                material_id=m_corr.id, transaction_type="adjust_in_item", quantity=-2.0,
                warehouse_id=wa.id, created_at=datetime(2025, 12, 2, 10, 0),
                reference_type="in_order", reference_id=in_corr.id,
            ),
            w.StockTransaction(
                material_id=m_ret.id, transaction_type="in", quantity=10.0,
                warehouse_id=wa.id, created_at=datetime(2025, 11, 15, 10, 0),
                reference_type="in_order", reference_id=in_ret.id,
            ),
            w.StockTransaction(
                material_id=m_ret.id, transaction_type="out", quantity=-2.0,
                warehouse_id=wa.id, created_at=datetime(2025, 12, 2, 14, 0),
                reference_type="out_order", reference_id=out_ret.id,
            ),
        ])
        w.db.session.commit()

        headers = ids["login_token"]("b2_wh")

        # A. 三张库存报表漏传仓库 -> 即使存在默认仓也必须返 400 请选择仓库
        for url in (
            "/api/mobile/report/stock_daily?date=2025-11-30",
            "/api/mobile/report/in_out_detail?start_date=2025-11-01&end_date=2025-11-30",
            "/api/mobile/report/stock_ledger?material_code=M-RPT-CORR&start_date=2025-11-01&end_date=2025-11-30",
        ):
            r_miss = client.get(url, headers=headers)
            assert r_miss.status_code == 400, (url, r_miss.status_code, r_miss.get_json())
            assert "请选择仓库" in r_miss.get_json()["msg"], (url, r_miss.get_json())

        # B. 库存日报：11-30 更正料=8、退货料=10；12-31 两者均=8
        d_nov = client.get(f"/api/mobile/report/stock_daily?warehouse_id={wa.id}&date=2025-11-30", headers=headers).get_json()["data"]
        d_dec = client.get(f"/api/mobile/report/stock_daily?warehouse_id={wa.id}&date=2025-12-31", headers=headers).get_json()["data"]
        nov_map = {it["code"]: float(it["stock"]) for it in d_nov["items"]}
        dec_map = {it["code"]: float(it["stock"]) for it in d_dec["items"]}
        assert nov_map == {"M-RPT-CORR": 8.0, "M-RPT-RET": 10.0}, nov_map
        assert dec_map == {"M-RPT-CORR": 8.0, "M-RPT-RET": 8.0}, dec_map

        # C. 出入库明细：更正料 11月入8出0 且更正行标明「入库更正」、direction='in'；12月无记录
        io_corr_nov = client.get(
            f"/api/mobile/report/in_out_detail?warehouse_id={wa.id}&keyword=M-RPT-CORR&start_date=2025-11-01&end_date=2025-11-30",
            headers=headers,
        ).get_json()["data"]
        assert (float(io_corr_nov["summary"]["total_in_quantity"]), float(io_corr_nov["summary"]["total_out_quantity"])) == (8.0, 0.0)
        corr_item = next(it for it in io_corr_nov["items"] if it["transaction_type"] == "adjust_in_item")
        assert corr_item["direction"] == "in"
        assert corr_item["business_date"] == "2025-11-15"
        assert corr_item["created_at"] == "2025-12-02 10:00:00"
        assert float(corr_item["quantity"]) == -2.0
        assert "入库更正" in corr_item["transaction_type_label"], corr_item

        io_corr_dec = client.get(
            f"/api/mobile/report/in_out_detail?warehouse_id={wa.id}&keyword=M-RPT-CORR&start_date=2025-12-01&end_date=2025-12-31",
            headers=headers,
        ).get_json()["data"]
        assert io_corr_dec["summary"]["total_count"] == 0

        # 退货料 11月入10出0，12月入0出2
        io_ret_nov = client.get(
            f"/api/mobile/report/in_out_detail?warehouse_id={wa.id}&keyword=M-RPT-RET&start_date=2025-11-01&end_date=2025-11-30",
            headers=headers,
        ).get_json()["data"]
        io_ret_dec = client.get(
            f"/api/mobile/report/in_out_detail?warehouse_id={wa.id}&keyword=M-RPT-RET&start_date=2025-12-01&end_date=2025-12-31",
            headers=headers,
        ).get_json()["data"]
        assert (float(io_ret_nov["summary"]["total_in_quantity"]), float(io_ret_nov["summary"]["total_out_quantity"])) == (10.0, 0.0)
        assert (float(io_ret_dec["summary"]["total_in_quantity"]), float(io_ret_dec["summary"]["total_out_quantity"])) == (0.0, 2.0)

        # D. 库存台账：更正料 11月期末=8，逐笔保留有符号流水且更正行标明「入库更正」、out_quantity 必须为 0（不能显示为出库）
        ldg_corr_nov = client.get(
            f"/api/mobile/report/stock_ledger?warehouse_id={wa.id}&material_code=M-RPT-CORR&start_date=2025-11-01&end_date=2025-11-30",
            headers=headers,
        ).get_json()["data"]
        assert float(ldg_corr_nov["summary"]["total_in_quantity"]) == 8.0
        assert float(ldg_corr_nov["summary"]["total_out_quantity"]) == 0.0
        assert float(ldg_corr_nov["summary"]["ending_balance"]) == 8.0
        assert [(float(r["in_quantity"]), float(r["out_quantity"]), float(r["balance_quantity"])) for r in ldg_corr_nov["items"]] == [
            (10.0, 0.0, 10.0),
            (-2.0, 0.0, 8.0),
        ], ldg_corr_nov["items"]
        assert "入库更正" in ldg_corr_nov["items"][1]["reference_type"], ldg_corr_nov["items"][1]

        ldg_ret_nov = client.get(
            f"/api/mobile/report/stock_ledger?warehouse_id={wa.id}&material_code=M-RPT-RET&start_date=2025-11-01&end_date=2025-11-30",
            headers=headers,
        ).get_json()["data"]
        ldg_ret_dec = client.get(
            f"/api/mobile/report/stock_ledger?warehouse_id={wa.id}&material_code=M-RPT-RET&start_date=2025-12-01&end_date=2025-12-31",
            headers=headers,
        ).get_json()["data"]
        assert float(ldg_ret_nov["summary"]["ending_balance"]) == 10.0
        assert (float(ldg_ret_dec["summary"]["opening_balance"]), float(ldg_ret_dec["summary"]["total_out_quantity"]), float(ldg_ret_dec["summary"]["ending_balance"])) == (10.0, 2.0, 8.0)


@pytest.mark.skipif(not _IS_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离环境运行")
def test_and_def_06_write_warehouse_default_and_replay_preserves_selected_warehouse():
    """AND-DEF-06：写接口选 B 仓不串默认 A 仓、离线重放保留 B 仓、旧客户端漏传有默认仓走默认仓/无默认仓返 400。"""
    with _ctx() as (w, client, ids):
        w.set_system_setting("ai_feature_rollout_mode", "all")
        w.db.session.commit()
        wa = w.db.session.get(w.Warehouse, ids["wa_id"])
        wb = w.db.session.get(w.Warehouse, ids["wb_id"])
        mat = w.Material(code="M-WH-01", name="分仓料", unit_id=ids["unit_id"], price=5.0, stock=0.0, status="active")
        w.db.session.add(mat)
        w.db.session.flush()
        _seed_stock(w, mat, 2.0, wa)
        _seed_stock(w, mat, 10.0, wb)
        w.db.session.commit()

        headers = ids["login_token"]("b2_wh")

        # 1. 选 B 仓入库 3 件 + 相同幂等键离线重放 -> 只记 1 次且只增 B 仓，A 仓保持 2.0
        replay_key = f"b-replay-{uuid.uuid4()}"
        body_b = {"warehouse_code": "WHB", "lines": [{"material_code": "M-WH-01", "quantity": 3.0}]}
        r1 = client.post("/api/inbound", headers={**headers, "X-Idempotency-Key": replay_key}, json=body_b)
        r2 = client.post("/api/inbound", headers={**headers, "X-Idempotency-Key": replay_key}, json=body_b)
        assert r1.status_code == 200 and r2.status_code == 200
        assert r1.get_json()["data"]["order_no"] == r2.get_json()["data"]["order_no"]
        assert float(w.get_warehouse_stock_quantities(wa).get(mat.id, 0)) == 2.0
        assert float(w.get_warehouse_stock_quantities(wb).get(mat.id, 0)) == 13.0

        # 2. 旧客户端漏传仓库：已配置默认仓 A 时沿用现行规则落 A 仓
        r_def = client.post(
            "/api/inbound",
            headers={**headers, "X-Idempotency-Key": f"def-ok-{uuid.uuid4()}"},
            json={"lines": [{"material_code": "M-WH-01", "quantity": 1.0}]},
        )
        assert r_def.status_code == 200, r_def.get_json()
        assert float(w.get_warehouse_stock_quantities(wa).get(mat.id, 0)) == 3.0
        assert float(w.get_warehouse_stock_quantities(wb).get(mat.id, 0)) == 13.0

        # 3. 无默认仓时漏传仓库 -> inbound / outbound / inbound_draft / stocktake 均返 400 且零写入
        wa.is_default = False
        wb.is_default = False
        w.db.session.commit()
        in_before = w.InOrder.query.count()
        out_before = w.OutOrder.query.count()

        for path, payload in (
            ("/api/inbound", {"lines": [{"material_code": "M-WH-01", "quantity": 1.0}]}),
            ("/api/outbound", {"lines": [{"material_code": "M-WH-01", "quantity": 1.0}]}),
            ("/api/mobile/inbound_draft", {"lines": [{"material_code": "M-WH-01", "quantity": 1.0}]}),
            ("/api/stocktake", {"check_id": 1, "lines": [{"material_code": "M-WH-01", "actual_stock": 1.0}]}),
        ):
            r_no_def = client.post(
                path,
                headers={**headers, "X-Idempotency-Key": f"nodef-{uuid.uuid4()}"},
                json=payload,
            )
            assert r_no_def.status_code == 400, (path, r_no_def.status_code, r_no_def.get_json())
        assert w.InOrder.query.count() == in_before
        assert w.OutOrder.query.count() == out_before


@pytest.mark.skipif(not _IS_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离环境运行")
def test_and_def_10_ai_inbound_draft_supplier_preservation_and_disambiguation():
    """AND-DEF-10：手机 AI 入库草稿保留唯一匹配供应商，同名或未匹配留待人工选择，与规格保留分开验收。"""
    with _ctx() as (w, client, ids):
        w.set_system_setting("ai_feature_rollout_mode", "all")
        w.db.session.commit()
        sup_xd = w.Supplier(code="SUP-XD", name="鑫达轴承厂")
        sup_dup1 = w.Supplier(code="SUP-DUP1", name="宏远五金（苏州）")
        sup_dup2 = w.Supplier(code="SUP-DUP2", name="宏远五金（无锡）")
        sup_ci1 = w.Supplier(code="SUP-CI1", name="XindaCo")
        sup_ci2 = w.Supplier(code="SUP-CI2", name="xindaco")
        m1 = w.Material(code="M-6204", name="深沟球轴承", spec="6204-2RS", unit_id=ids["unit_id"], price=12.0, stock=0.0, status="active")
        m2 = w.Material(code="M-6205", name="深沟球轴承", spec="6205-2RS", unit_id=ids["unit_id"], price=15.0, stock=0.0, status="active")
        w.db.session.add_all([sup_xd, sup_dup1, sup_dup2, sup_ci1, sup_ci2, m1, m2])
        w.db.session.commit()

        headers = ids["login_token"]("b2_pur")

        # 1. 唯一匹配供应商名称 -> 准确写入 supplier_id
        r_ok = client.post(
            "/api/mobile/inbound_draft",
            headers={**headers, "X-Idempotency-Key": f"ai-sup-ok-{uuid.uuid4()}"},
            json={
                "business_type": "采购入库",
                "warehouse_code": "WHB",
                "supplier_name": "鑫达轴承厂",
                "lines": [{"material_code": "M-6204", "quantity": 100.0}],
            },
        )
        assert r_ok.status_code == 200, r_ok.get_json()
        data_ok = r_ok.get_json()["data"]
        order_ok = w.InOrder.query.filter_by(order_no=data_ok["order_no"]).first()
        assert order_ok is not None
        assert order_ok.status == "pending"
        assert order_ok.warehouse == "B仓"
        assert order_ok.supplier_id == sup_xd.id
        assert data_ok["supplier_match_status"] == "matched"
        assert data_ok["supplier_id"] == sup_xd.id

        # 2a. 简称匹配多条候选（无法唯一匹配）-> 不乱选，supplier_id=None，返回 ambiguous + 候选列表
        r_dup = client.post(
            "/api/mobile/inbound_draft",
            headers={**headers, "X-Idempotency-Key": f"ai-sup-dup-{uuid.uuid4()}"},
            json={
                "business_type": "采购入库",
                "warehouse_code": "WHB",
                "supplier_name": "宏远五金",
                "lines": [{"material_code": "M-6204", "quantity": 10.0}],
            },
        )
        assert r_dup.status_code == 200, r_dup.get_json()
        data_dup = r_dup.get_json()["data"]
        order_dup = w.InOrder.query.filter_by(order_no=data_dup["order_no"]).first()
        assert order_dup.supplier_id is None
        assert data_dup["supplier_match_status"] == "ambiguous"
        assert len(data_dup["supplier_candidates"]) == 2
        assert "宏远五金" in (order_dup.remark or "")

        # 2b. 忽略大小写同名冲突 -> 不乱选，supplier_id=None，返回 ambiguous
        r_ci = client.post(
            "/api/mobile/inbound_draft",
            headers={**headers, "X-Idempotency-Key": f"ai-sup-ci-{uuid.uuid4()}"},
            json={
                "business_type": "采购入库",
                "warehouse_code": "WHB",
                "supplier_name": "XINDACO",
                "lines": [{"material_code": "M-6204", "quantity": 10.0}],
            },
        )
        assert r_ci.status_code == 200, r_ci.get_json()
        data_ci = r_ci.get_json()["data"]
        order_ci = w.InOrder.query.filter_by(order_no=data_ci["order_no"]).first()
        assert order_ci.supplier_id is None
        assert data_ci["supplier_match_status"] == "ambiguous"
        assert len(data_ci["supplier_candidates"]) == 2

        # 3. 未建档供应商 -> supplier_id=None，返回 unmatched 并保留原名提示人工选择
        r_un = client.post(
            "/api/mobile/inbound_draft",
            headers={**headers, "X-Idempotency-Key": f"ai-sup-un-{uuid.uuid4()}"},
            json={
                "business_type": "采购入库",
                "warehouse_code": "WHB",
                "supplier_name": "未建档新厂",
                "lines": [{"material_code": "M-6204", "quantity": 5.0}],
            },
        )
        assert r_un.status_code == 200, r_un.get_json()
        data_un = r_un.get_json()["data"]
        order_un = w.InOrder.query.filter_by(order_no=data_un["order_no"]).first()
        assert order_un.supplier_id is None
        assert data_un["supplier_match_status"] == "unmatched"
        assert "未建档新厂" in (order_un.remark or "")

        # 4. 非法 supplier_id -> 400 拒绝
        r_bad = client.post(
            "/api/mobile/inbound_draft",
            headers={**headers, "X-Idempotency-Key": f"ai-sup-bad-{uuid.uuid4()}"},
            json={
                "business_type": "采购入库",
                "warehouse_code": "WHB",
                "supplier_id": 999999,
                "lines": [{"material_code": "M-6204", "quantity": 5.0}],
            },
        )
        assert r_bad.status_code == 400, r_bad.get_json()

        # 5. 与型号双行保留分开验收：同品名不同规格两行保留，库存零变动
        r_spec = client.post(
            "/api/mobile/inbound_draft",
            headers={**headers, "X-Idempotency-Key": f"ai-spec-{uuid.uuid4()}"},
            json={
                "business_type": "采购入库",
                "warehouse_code": "WHB",
                "supplier_id": sup_xd.id,
                "lines": [
                    {"material_code": "M-6204", "quantity": 100.0},
                    {"material_code": "M-6205", "quantity": 20.0},
                ],
            },
        )
        assert r_spec.status_code == 200, r_spec.get_json()
        order_spec = w.InOrder.query.filter_by(order_no=r_spec.get_json()["data"]["order_no"]).first()
        assert len(order_spec.items) == 2
        assert order_spec.supplier_id == sup_xd.id
        assert float(w.db.session.get(w.Material, m1.id).stock) == 0.0
        assert float(w.db.session.get(w.Material, m2.id).stock) == 0.0


@pytest.mark.skipif(not _IS_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离环境运行")
def test_and_def_11_outbound_preserves_user_remark_separately_from_source_tag():
    """AND-DEF-11：出库保留用户备注，来源标记另行记录在 purpose 中，不覆盖用户备注。"""
    with _ctx() as (w, client, ids):
        wa = w.db.session.get(w.Warehouse, ids["wa_id"])
        mat = w.Material(code="M-RMK-01", name="备注测试料", unit_id=ids["unit_id"], price=5.0, stock=0.0, status="active")
        w.db.session.add(mat)
        w.db.session.flush()
        _seed_stock(w, mat, 20.0, wa)
        # 开启 AI 灰度以便验证语音出库草稿
        w.set_system_setting("ai_feature_rollout_mode", "all")
        w.db.session.commit()

        headers = ids["login_token"]("b2_wh")

        # 1. Android POST /api/outbound：保留用户备注，purpose 独立记录来源标记
        r_out = client.post(
            "/api/outbound",
            headers={**headers, "X-Idempotency-Key": f"rmk-out-{uuid.uuid4()}"},
            json={
                "warehouse_code": "WHA",
                "remark": "车间三号线急领",
                "lines": [{"material_code": "M-RMK-01", "quantity": 2.0}],
            },
        )
        assert r_out.status_code == 200, r_out.get_json()
        out_order = w.OutOrder.query.filter_by(order_no=r_out.get_json()["data"]["order_no"]).first()
        assert out_order.remark == "车间三号线急领"
        assert out_order.purpose == "Android原生端提交"

        # 2. Android POST /api/mobile/voice_out_draft：显式用户备注不被来源覆盖
        r_voice = client.post(
            "/api/mobile/voice_out_draft",
            headers={**headers, "X-Idempotency-Key": f"rmk-voice-{uuid.uuid4()}"},
            json={
                "text": "领备注测试料 3个",
                "warehouse_code": "WHA",
                "dry_run": False,
                "material_code": "M-RMK-01",
                "quantity": 3.0,
                "remark": "夜班机修急用",
            },
        )
        assert r_voice.status_code == 200, r_voice.get_json()
        voice_order = w.OutOrder.query.filter_by(order_no=r_voice.get_json()["data"]["order_no"]).first()
        assert voice_order.remark == "夜班机修急用"
        assert voice_order.purpose == "语音建单（待确认）"

        # 3. 同类排查：手机网页 /mobile/api/scan_batch_draft (mode='out') 保留用户备注且 purpose 保留来源标记
        ids["login_web"](ids["wh_user_id"])
        r_h5 = client.post(
            "/mobile/api/scan_batch_draft",
            json={
                "mode": "out",
                "warehouse_code": "WHA",
                "remark": "模具班维修领用",
                "lines": [{"material_code": "M-RMK-01", "quantity": 1.0}],
            },
        )
        assert r_h5.status_code == 200, r_h5.get_json()
        h5_order = w.OutOrder.query.filter_by(order_no=r_h5.get_json()["data"]["order_no"]).first()
        assert h5_order.remark == "模具班维修领用"
        assert h5_order.purpose == "手机扫码出库（待确认）"
