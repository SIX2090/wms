# -*- coding: utf-8 -*-
"""卡片 3 端到端回归（BUG-2026-12-15-025）：A01 分享异常隔离 + A02 整单自动领料回执 + A05 批量防超收查询。"""
from __future__ import annotations

import pytest
from sqlalchemy import event

import app as w


@pytest.fixture
def card3_env(monkeypatch):
    monkeypatch.setitem(w.app.config, "TESTING", True)
    monkeypatch.setitem(w.app.config, "WTF_CSRF_ENABLED", False)
    with w.app.app_context():
        assert str(w.db.engine.url) == "sqlite:///:memory:"
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()
        unit = w.Unit(code="PCS", name="个")
        wh_a = w.Warehouse(code="WH_A", name="主仓A", status="active", is_default=True)
        wh_b = w.Warehouse(code="WH_B", name="备仓B", status="active", is_default=False)
        supplier = w.Supplier(code="SUP_C3", name="卡片3供应商")
        user = w.User(
            username="card3_admin",
            role="admin",
            password_hash="unused",
            status="normal",
            must_change_password=False,
        )
        mat = w.Material(code="MAT_C3", name="卡片3物料", unit=unit, stock=7, price=10)
        w.db.session.add_all([unit, wh_a, wh_b, supplier, user, mat])
        w.db.session.flush()
        # 给备仓 B 放 7 件期初流水以检验 R2 多仓隔离
        w.db.session.add(
            w.StockTransaction(
                material_id=mat.id,
                transaction_type="opening",
                quantity=7,
                warehouse_id=wh_b.id,
                reference_type="opening",
                reference_id=0,
                operator_id=user.id,
            )
        )
        w.db.session.commit()
        ids = {
            "user_id": user.id,
            "wh_a_id": wh_a.id,
            "wh_b_id": wh_b.id,
            "supplier_id": supplier.id,
            "mat_id": mat.id,
            "unit_id": unit.id,
        }
    client = w.app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(ids["user_id"])
        sess["_fresh"] = True
    yield client, ids
    with w.app.app_context():
        w.db.session.remove()


def test_a01_single_and_batch_complete_survive_wechat_share_failure(card3_env, monkeypatch):
    """A01：提交后微信即时分享启线程抛错，单张仍返 200，批量不把已提交单塞入 skipped。"""
    client, ids = card3_env
    with w.app.app_context():
        cfg = w.WechatShareConfig(
            enabled=True,
            immediate_on_complete=True,
            share_in_order=True,
            auto_send=False,
        )
        w.db.session.add(cfg)
        w.db.session.commit()

    def _boom(*args, **kwargs):
        raise RuntimeError("synthetic share thread failure")

    monkeypatch.setattr(w, "_async_wechat_share_on_complete", _boom)

    # 1) 单张完成
    r_add = client.post(
        "/in_order/add",
        json={
            "business_type": "采购入库",
            "supplier_id": ids["supplier_id"],
            "warehouse_id": ids["wh_a_id"],
            "items": [{"code": "MAT_C3", "quantity": 4, "price": 10}],
        },
    )
    assert r_add.status_code == 200 and r_add.json["status"] == "success", r_add.json
    order_id = r_add.json["id"]

    r_comp = client.post(f"/in_order/{order_id}/complete?force=1")
    assert r_comp.status_code == 200, r_comp.json
    assert r_comp.json["status"] == "success", r_comp.json
    with w.app.app_context():
        assert w.db.session.get(w.InOrder, order_id).status == "completed"
        assert w.db.session.get(w.Material, ids["mat_id"]).stock == 11

    # 2) 批量完成
    r_add2 = client.post(
        "/in_order/add",
        json={
            "business_type": "采购入库",
            "supplier_id": ids["supplier_id"],
            "warehouse_id": ids["wh_a_id"],
            "items": [{"code": "MAT_C3", "quantity": 3, "price": 10}],
        },
    )
    assert r_add2.status_code == 200
    order2_id = r_add2.json["id"]
    order2_no = r_add2.json["order_no"]

    r_batch = client.post("/in_order/batch_complete", json={"ids": [order2_id]})
    assert r_batch.status_code == 200, r_batch.json
    assert r_batch.json["status"] == "success"
    assert r_batch.json["completed"] == 1
    assert order2_no in r_batch.json["completed_orders"]
    assert not r_batch.json.get("skipped"), f"已提交单据不应出现在 skipped: {r_batch.json}"
    with w.app.app_context():
        assert w.db.session.get(w.InOrder, order2_id).status == "completed"
        assert w.db.session.get(w.Material, ids["mat_id"]).stock == 14


def test_a02_save_and_complete_auto_requisition_replay_and_save_result(card3_env):
    """A02：收 10 件勾选自动领料整单保存，首调、同键重放与回查均返回真实领料单号且多仓三账一致。"""
    client, ids = card3_env
    payload = {
        "business_type": "采购入库",
        "supplier_id": ids["supplier_id"],
        "warehouse_id": ids["wh_a_id"],
        "auto_push_requisition": True,
        "save_and_complete": True,
        "items": [{"code": "MAT_C3", "quantity": 10, "price": 10}],
    }
    headers = {"X-Idempotency-Key": "card3-auto-req-10"}

    first = client.post("/in_order/add", json=payload, headers=headers)
    assert first.status_code == 200, first.json
    f_json = first.json
    assert f_json["status"] == "success"
    assert f_json["completed"] is True
    assert f_json.get("auto_requisition_id")
    assert f_json.get("auto_requisition_no")
    assert f_json["auto_requisition_no"] in f_json["msg"]

    # 同一请求键重试：返回载荷与首次逐字一致，不重复建单或过账
    second = client.post("/in_order/add", json=payload, headers=headers)
    assert second.status_code == 200, second.json
    assert second.json == f_json

    # save-result 回查接口也带出自动领料单号
    res_check = client.get("/in_order/save-result", headers=headers)
    assert res_check.status_code == 200, res_check.json
    assert res_check.json["data"]["order_status"] == "completed"
    assert res_check.json["data"]["auto_requisition_id"] == f_json["auto_requisition_id"]
    assert res_check.json["data"]["auto_requisition_no"] == f_json["auto_requisition_no"]

    # 核对单据、双向相反流水、R2 多仓隔离与总账一致（主仓 A 净变 0，备仓 B 保持 7）
    with w.app.app_context():
        assert w.InOrder.query.count() == 1
        assert w.OutOrder.query.count() == 1
        out_order = w.db.session.get(w.OutOrder, f_json["auto_requisition_id"])
        assert out_order is not None and out_order.order_no == f_json["auto_requisition_no"]
        assert out_order.status == "completed"
        txns = (
            w.StockTransaction.query.filter_by(material_id=ids["mat_id"], warehouse_id=ids["wh_a_id"])
            .order_by(w.StockTransaction.id.asc())
            .all()
        )
        assert [t.quantity for t in txns] == [10, -10]
        assert w.db.session.get(w.Material, ids["mat_id"]).stock == 7
        wh_stocks = w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, ids["wh_a_id"]))
        assert wh_stocks.get(ids["mat_id"], 0) == 0
        wh_b_stocks = w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, ids["wh_b_id"]))
        assert wh_b_stocks.get(ids["mat_id"], 0) == 7


def test_a05_over_receive_check_batches_source_item_queries(card3_env, monkeypatch):
    """A05：严格禁止超收时，多来源行采购入库完成仅发 1 条 GROUP BY 查询且仍拦截超收。"""
    client, ids = card3_env
    from services import purchase_fulfillment
    monkeypatch.setattr(purchase_fulfillment, "should_block_purchase_over_receive", lambda: True)

    with w.app.app_context():
        po = w.PurchaseOrder(
            order_no="PO-C3-BATCH",
            supplier_id=ids["supplier_id"],
            status="pending",
            operator_id=ids["user_id"],
        )
        w.db.session.add(po)
        w.db.session.flush()
        po_items = []
        for idx in range(1, 16):
            mat = w.Material(code=f"MAT_PO_{idx:02d}", name=f"采购料{idx}", unit_id=ids["unit_id"], stock=0, price=5)
            w.db.session.add(mat)
            w.db.session.flush()
            poi = w.PurchaseOrderItem(
                purchase_order_id=po.id,
                material_id=mat.id,
                quantity=10,
                received_quantity=6,
                price=5,
                amount=50,
            )
            w.db.session.add(poi)
            w.db.session.flush()
            po_items.append((poi.id, mat.id))

        # 另一张草稿占 2 件，本单占 4 件（合计 6 <= 10）
        other = w.InOrder(
            order_no="IN-C3-OTHER",
            business_type="采购入库",
            supplier_id=ids["supplier_id"],
            warehouse="主仓A",
            status="pending",
            operator_id=ids["user_id"],
        )
        target = w.InOrder(
            order_no="IN-C3-TARGET",
            business_type="采购入库",
            supplier_id=ids["supplier_id"],
            warehouse="主仓A",
            status="pending",
            operator_id=ids["user_id"],
        )
        w.db.session.add_all([other, target])
        w.db.session.flush()
        for poi_id, mid in po_items:
            w.db.session.add(
                w.InOrderItem(
                    in_order_id=other.id,
                    material_id=mid,
                    quantity=2,
                    price=5,
                    amount=10,
                    source_purchase_order_item_id=poi_id,
                )
            )
            w.db.session.add(
                w.InOrderItem(
                    in_order_id=target.id,
                    material_id=mid,
                    quantity=4,
                    price=5,
                    amount=20,
                    source_purchase_order_item_id=poi_id,
                )
            )
        w.db.session.commit()
        target_id = target.id

        agg_queries = []

        def _track(conn, cursor, statement, parameters, context, executemany):
            s = statement.lower()
            if (
                "from in_order_item" in s
                and "source_purchase_order_item_id" in s
                and "in_order_id !=" in s
                and "sum(" in s
            ):
                agg_queries.append(statement)

        event.listen(w.db.engine, "before_cursor_execute", _track)

    try:
        resp = client.post(f"/in_order/{target_id}/complete?force=1")
        assert resp.status_code == 200, resp.json
        assert resp.json["status"] == "success"
        assert len(agg_queries) == 1, f"期望 1 条批量聚合查询，实际 {len(agg_queries)} 条"
        assert "group by" in agg_queries[0].lower()
    finally:
        with w.app.app_context():
            event.remove(w.db.engine, "before_cursor_execute", _track)
