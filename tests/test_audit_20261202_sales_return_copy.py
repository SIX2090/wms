# -*- coding: utf-8 -*-
"""AUD-005a 回归测试：禁止复制已关联销售订单的销售退货单，防止绕过可退量校验重复入库。

覆盖场景：
1. Part A（纯静态契约）：copy_in_order 在创建草稿前对关联销售退货单返回 409。
2. Part B（隔离 Linux CI 端到端回归）：
   - 原销售出库发 5 件 → 已关联销售退货退满 5 件 → 再复制退货单被 409 拦截，
     不生成新草稿，累计退货仍为 5，原仓库存与库存流水无新增；
   - 仅行级 source_sales_order_item_id、仅单头 source_sales_order_no、或 purpose 含“来源销售订单”均被 409 拦截；
   - 历史无来源销售退货手工新建、完成与复制（SR 前缀）均保持可用。
"""
from __future__ import annotations

import ast
import os
import sys
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IN_ORDER_PY = ROOT / "app" / "routes" / "in_order.py"
_IS_LINUX_ISOLATED = sys.platform.startswith("linux") or os.environ.get("WMS_RUN_FULL_INTEGRATION") == "1"


def _get_func_body(path: Path, name: str) -> str:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            lines = src.splitlines()
            return "\n".join(lines[node.lineno - 1 : node.end_lineno])
    raise AssertionError(f"未在 {path} 找到函数 {name}")


def test_aud005a_copy_in_order_guards_linked_sales_return_ast():
    """静态契约：copy_in_order 在创建新单据前拦截关联销售退货单并返回 409。"""
    body = _get_func_body(IN_ORDER_PY, "copy_in_order")
    assert "source.source_sales_order_id" in body
    assert "source.source_sales_order_no" in body
    assert "row.source_sales_order_item_id" in body
    assert "'来源销售订单' in (source.purpose or '')" in body
    assert "409" in body
    assert body.index("source.source_sales_order_id") < body.index("new_order = InOrder(")


@contextmanager
def _setup_ctx():
    app_dir = str(ROOT / "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    import app as w

    with w.app.app_context():
        w.app.config["TESTING"] = True
        w.app.config["WTF_CSRF_ENABLED"] = False
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()

        user = w.User(username="sr_wh", role="warehouse", password_hash="unused", must_change_password=False)
        wh = w.Warehouse(code="SR-WH1", name="退货主仓", status="active", is_default=True)
        unit = w.Unit(code="SR-PCS", name="件")
        cust = w.Customer(code="SR-C1", name="退货测试客户")
        w.db.session.add_all([user, wh, unit, cust])
        w.db.session.flush()

        mat = w.Material(code="SR-M1", name="测试阀体", unit_id=unit.id, stock=0, price=20, status="active")
        w.db.session.add(mat)
        w.db.session.flush()

        # 通过唯一库存写入入口写入 10 件期初库存，确保三账闭合
        from services.warehouse_stock_service import apply_stock_delta
        with w.app.test_request_context("/"):
            ok, err = apply_stock_delta(
                mat, 10.0,
                transaction_type="in",
                reference_type="opening_stock",
                warehouse=wh,
            )
            assert ok, err
        w.db.session.commit()

        from flask import g
        g.pop("_login_user", None)
        orig_hooks = list(w.app.before_request_funcs.get(None, []))
        def _clear_login_user():
            g.pop("_login_user", None)
        w.app.before_request_funcs[None] = [_clear_login_user, *orig_hooks]

        client = w.app.test_client()
        with client.session_transaction() as sess:
            sess["_user_id"] = str(user.id)
            sess["_fresh"] = True

        try:
            yield w, client, {
                "user_id": user.id,
                "wh_id": wh.id,
                "wh_name": wh.name,
                "cust_id": cust.id,
                "cust_name": cust.name,
                "mat_id": mat.id,
            }
        finally:
            w.app.before_request_funcs[None] = orig_hooks


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离 Linux CI 运行")
def test_aud005a_linked_sales_return_copy_blocked_after_full_return():
    """核心场景：原销售发 5 件、已退满 5 件后，复制关联退货单被 409 拦截，累计退货与库存不变。"""
    with _setup_ctx() as (w, client, ids):
        # 1. 创建销售订单并完成 5 件销售出库
        so = w.SalesOrder(
            order_no="SO-AUD005-1",
            date=date.today(),
            customer_id=ids["cust_id"],
            warehouse=ids["wh_name"],
            status="confirmed",
            operator_id=ids["user_id"],
        )
        w.db.session.add(so)
        w.db.session.flush()
        so_item = w.SalesOrderItem(
            sales_order_id=so.id,
            material_id=ids["mat_id"],
            quantity=5.0,
            price=30.0,
            amount=150.0,
        )
        w.db.session.add(so_item)
        w.db.session.flush()

        out_order = w.OutOrder(
            order_no="OU-AUD005-1",
            date=date.today(),
            customer=ids["cust_name"],
            business_type="销售出库",
            warehouse=ids["wh_name"],
            purpose=f"来源销售订单 {so.order_no}",
            source_sales_order_id=so.id,
            status="pending",
            operator_id=ids["user_id"],
        )
        w.db.session.add(out_order)
        w.db.session.flush()
        w.db.session.add(w.OutOrderItem(
            out_order_id=out_order.id,
            material_id=ids["mat_id"],
            source_sales_order_item_id=so_item.id,
            quantity=5.0,
            price=30.0,
            amount=150.0,
        ))
        w.db.session.commit()

        r_out = client.post(f"/out_order/{out_order.id}/complete")
        assert r_out.status_code == 200 and r_out.get_json()["status"] == "success", r_out.get_json()
        w.db.session.expire_all()
        mat = w.db.session.get(w.Material, ids["mat_id"])
        assert float(mat.stock) == 5.0

        # 2. 创建关联销售退货单退满 5 件并完成
        sr_order = w.InOrder(
            order_no="SR-AUD005-1",
            date=date.today(),
            customer_id=ids["cust_id"],
            business_type="销售退货入库",
            warehouse=ids["wh_name"],
            purpose=f"来源销售订单 {so.order_no} 销售退货",
            source_sales_order_id=so.id,
            source_sales_order_no=so.order_no,
            status="pending",
            operator_id=ids["user_id"],
        )
        w.db.session.add(sr_order)
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(
            in_order_id=sr_order.id,
            material_id=ids["mat_id"],
            source_sales_order_item_id=so_item.id,
            quantity=5.0,
            price=30.0,
            amount=150.0,
        ))
        w.db.session.commit()

        r_sr = client.post(f"/in_order/{sr_order.id}/complete")
        assert r_sr.status_code == 200 and r_sr.get_json()["status"] == "success", r_sr.get_json()

        w.db.session.expire_all()
        mat = w.db.session.get(w.Material, ids["mat_id"])
        assert float(mat.stock) == 10.0
        returned_before = w._sales_returned_quantity_by_source_item([so_item.id])
        assert float(returned_before.get(so_item.id, 0)) == 5.0
        txn_count_before = w.StockTransaction.query.filter_by(material_id=ids["mat_id"]).count()
        in_count_before = w.InOrder.query.count()

        # 3. 尝试复制已关联销售退货单 -> 必须 409 拒绝
        r_copy = client.post(f"/in_order/{sr_order.id}/copy", json={})
        assert r_copy.status_code == 409, (r_copy.status_code, r_copy.get_json())
        body = r_copy.get_json()
        assert body["status"] == "error"
        assert "原销售订单" in body["msg"]

        # 4. 核对单据数、累计退货量、库存和流水均未变化
        w.db.session.expire_all()
        assert w.InOrder.query.count() == in_count_before
        returned_after = w._sales_returned_quantity_by_source_item([so_item.id])
        assert float(returned_after.get(so_item.id, 0)) == 5.0
        mat = w.db.session.get(w.Material, ids["mat_id"])
        assert float(mat.stock) == 10.0
        assert w.StockTransaction.query.filter_by(material_id=ids["mat_id"]).count() == txn_count_before

        # 5. 覆盖仅行级来源 / 仅单头单号 / 仅 purpose 标记的变体
        variants = [
            dict(order_no="SR-VAR-ITEM", source_sales_order_id=None, source_sales_order_no=None,
                 purpose="手工退货", item_source_id=so_item.id),
            dict(order_no="SR-VAR-NO", source_sales_order_id=None, source_sales_order_no=so.order_no,
                 purpose="手工退货", item_source_id=None),
            dict(order_no="SR-VAR-PURP", source_sales_order_id=None, source_sales_order_no=None,
                 purpose=f"来源销售订单 {so.order_no}", item_source_id=None),
        ]
        for v in variants:
            vo = w.InOrder(
                order_no=v["order_no"],
                date=date.today(),
                customer_id=ids["cust_id"],
                business_type="销售退货入库",
                warehouse=ids["wh_name"],
                purpose=v["purpose"],
                source_sales_order_id=v["source_sales_order_id"],
                source_sales_order_no=v["source_sales_order_no"],
                status="pending",
                operator_id=ids["user_id"],
            )
            w.db.session.add(vo)
            w.db.session.flush()
            w.db.session.add(w.InOrderItem(
                in_order_id=vo.id,
                material_id=ids["mat_id"],
                source_sales_order_item_id=v["item_source_id"],
                quantity=1.0,
                price=30.0,
                amount=30.0,
            ))
            w.db.session.commit()
            rv = client.post(f"/in_order/{vo.id}/copy", json={})
            assert rv.status_code == 409, (v["order_no"], rv.status_code, rv.get_json())


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离 Linux CI 运行")
def test_aud005a_unlinked_legacy_sales_return_manual_path_preserved():
    """兼容场景：历史无来源销售退货的手工新建、完成和复制路径均保留。"""
    with _setup_ctx() as (w, client, ids):
        legacy_sr = w.InOrder(
            order_no="SR-LEGACY-1",
            date=date.today(),
            customer_id=ids["cust_id"],
            business_type="销售退货入库",
            warehouse=ids["wh_name"],
            purpose="历史无来源销售退货",
            source_sales_order_id=None,
            source_sales_order_no=None,
            status="pending",
            operator_id=ids["user_id"],
        )
        w.db.session.add(legacy_sr)
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(
            in_order_id=legacy_sr.id,
            material_id=ids["mat_id"],
            source_sales_order_item_id=None,
            quantity=2.0,
            price=20.0,
            amount=40.0,
        ))
        w.db.session.commit()

        r_complete = client.post(f"/in_order/{legacy_sr.id}/complete")
        assert r_complete.status_code == 200 and r_complete.get_json()["status"] == "success", r_complete.get_json()
        w.db.session.expire_all()
        mat = w.db.session.get(w.Material, ids["mat_id"])
        assert float(mat.stock) == 12.0

        r_copy = client.post(f"/in_order/{legacy_sr.id}/copy", json={})
        assert r_copy.status_code == 200, (r_copy.status_code, r_copy.get_json())
        body = r_copy.get_json()
        assert body["status"] == "success"
        assert body["order_no"].startswith("SR")
