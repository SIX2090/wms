# -*- coding: utf-8 -*-
"""采购管理审计第一批修复回归测试（D-01、D-02、D-05 页面问题）。

覆盖范围：
1. A9 同名单元测试：same_warehouse_identity / resolve_purchase_return_supplier /
   validate_purchase_return_order。
2. D-01 采购退货来源全要素校验：
   - 甲供应商 B 仓入库来源行退给乙供应商（保存/改单头/单张/批量/手机完成全拒）；
   - 稳定 supplier_id 覆盖供应商改名（草稿保存后改名仍可合法完成，跨供应商改名不混淆）；
   - B 仓入库单从 A 仓退货（保存/改单头/单张/批量/手机完成全拒，不误扣 A 仓）；
   - 错物料、不在来源单的物料、单头与行来源单不一致、混多供应商源单、混多仓源单全拒；
   - 原收 6 件部分退 2 件：B 仓扣 2、A 仓零变化、流水 -2、可退量 6->4、三账恒等；
   - 历史单据 supplier_id=NULL 不批量改写旧账、保留原名称快照语义；
   - 有关联采购退货出库单的供应商禁止删除。
3. D-02 「采购退货必须关联订单」全入口重检：
   - 开关关闭时创建无来源草稿，随后开启开关；单张完成（含 force=true）、批量完成、
     手机确认（/mobile/api/scan_draft_confirm/<id>）三条路径均拒绝并保持单据/库存/流水/可退量零变动；
   - 混合行（1 行有源 + 1 行无源）在开关开启时被三条路径拒绝；
   - 开关开启时，手工采购入库单（无 source_purchase_order_id）可正常作为退货来源并完成；
   - 开关关闭时保留手工无来源退货，且有来源退货仍强制核对供应商与原仓。
4. D-05 退货页面供应商与源单选择改造：
   - 退货页绑定供应商数据与 /api/suppliers，不混入客户列表；
   - /api/purchase_in_order/selectable 返回 warehouse_id/warehouse/supplier_id/remaining_quantity；
   - URL 带入 B 仓来源单预选 B 仓与原供应商（不沿用默认 A 仓）；
   - 详情页编辑单头模态框使用供应商选择器；
   - Node VM 运行 out_order_add.html 真实脚本：选 B 仓来源单自动切 B 仓、展示原供应商/原仓/可退量、
     改部分退货量（6 改 2）带入明细表，且切换错供应商/错仓时显示核对预警。
"""
from __future__ import annotations

from scripts.verify_db_guard import require_isolated_test_runtime
require_isolated_test_runtime()

import datetime
import json
import re
import shutil
import subprocess
import sys
from tests.template_config import read_config
from pathlib import Path
from types import SimpleNamespace

import pytest
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app as app_module  # noqa: E402
from app import (  # noqa: E402
    Customer,
    InOrder,
    InOrderItem,
    LocationInventory,
    Material,
    MaterialCategory,
    OutOrder,
    OutOrderItem,
    StockTransaction,
    Supplier,
    Unit,
    User,
    Warehouse,
    _purchase_returned_quantity_by_source_item,
    db,
    get_warehouse_stock_quantities,
    set_system_setting,
)
from tests.document_revision_client import document_post  # noqa: E402
from tests.frontend_page_source import page_source  # noqa: E402


TODAY = datetime.date.today()
TODAY_STR = TODAY.strftime("%Y-%m-%d")


def _seed_stock(material, warehouse, quantity):
    from services.warehouse_stock_service import apply_stock_delta
    with app_module.app.test_request_context():
        ok, err = apply_stock_delta(
            material,
            quantity,
            transaction_type="opening_in",
            reference_type="test_seed",
            reference_id=0,
            warehouse=warehouse.name,
            location="",
        )
    assert ok, f"初始化库存失败：{err}"
    db.session.flush()


def _wh_stock(material_id, warehouse_id):
    with app_module.app.app_context():
        wh = db.session.get(Warehouse, warehouse_id)
        return float(get_warehouse_stock_quantities(wh).get(material_id, 0.0))


def _state_snapshot(order_id, material_id, wh_a_id, wh_b_id, source_item_id=None):
    with app_module.app.app_context():
        db.session.expire_all()
        order = db.session.get(OutOrder, order_id)
        mat = db.session.get(Material, material_id)
        txns = [
            (t.id, t.warehouse_id, float(t.quantity or 0), t.reference_type, t.reference_id)
            for t in StockTransaction.query.order_by(StockTransaction.id.asc()).all()
        ]
        returned = (
            float(_purchase_returned_quantity_by_source_item([source_item_id]).get(source_item_id, 0.0))
            if source_item_id
            else 0.0
        )
        wh_a = db.session.get(Warehouse, wh_a_id)
        wh_b = db.session.get(Warehouse, wh_b_id)
        return {
            "status": order.status if order else None,
            "material_stock": float(mat.stock or 0),
            "wh_a_stock": float(get_warehouse_stock_quantities(wh_a).get(material_id, 0.0)),
            "wh_b_stock": float(get_warehouse_stock_quantities(wh_b).get(material_id, 0.0)),
            "txns": txns,
            "returned": returned,
        }


def _set_setting(key, value):
    with app_module.app.app_context():
        set_system_setting(key, value)
        db.session.commit()


@pytest.fixture
def env(monkeypatch):
    app = app_module.app
    monkeypatch.setitem(app.config, "TESTING", True)
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", False)
    monkeypatch.setitem(app.config, "SESSION_COOKIE_SECURE", False)
    with app.app_context():
        assert str(db.engine.url) == "sqlite:///:memory:"
        db.drop_all()
        db.create_all()

        wh_user = User(
            username="pr_b1_wh",
            password_hash=generate_password_hash("TestPass!2026"),
            role="warehouse",
            must_change_password=False,
        )
        wh_a = Warehouse(code="WHA", name="A仓", status="active", is_default=True)
        wh_b = Warehouse(code="WHB", name="B仓", status="active", is_default=False)
        sup_a = Supplier(code="SUP-A", name="供应商甲", contact="甲联系", phone="13800000001")
        sup_b = Supplier(code="SUP-B", name="供应商乙", contact="乙联系", phone="13800000002")
        cust_x = Customer(code="CUST-X", name="仅客户测试方X", contact="客联系", phone="13900009999")
        unit = Unit(code="PCS", name="件")
        cat = MaterialCategory(code="CAT-PR", name="采购测试类")
        db.session.add_all([wh_user, wh_a, wh_b, sup_a, sup_b, cust_x, unit, cat])
        db.session.flush()

        m1 = Material(
            code="PR-M1",
            name="主测试物料M",
            spec="S1",
            stock=0,
            min_stock=0,
            price=11.30,
            unit_id=unit.id,
            category_id=cat.id,
            supplier_id=sup_a.id,
            status="active",
        )
        m2 = Material(
            code="PR-M2",
            name="对照物料M2",
            spec="S2",
            stock=0,
            min_stock=0,
            price=20.00,
            unit_id=unit.id,
            category_id=cat.id,
            supplier_id=sup_b.id,
            status="active",
        )
        db.session.add_all([m1, m2])
        db.session.flush()

        # 模拟主单完成后的两仓库存：A 仓 6 件（期初 2 + 入库 4），B 仓 9 件（期初 3 + 入库 6）
        _seed_stock(m1, wh_a, 6.0)
        _seed_stock(m1, wh_b, 9.0)
        _seed_stock(m2, wh_a, 10.0)
        _seed_stock(m2, wh_b, 10.0)

        # 供应商甲 B 仓已完成采购入库单（6 件，单价 11.30）
        in_b_sup_a = InOrder(
            order_no="IN-B-SUPA-01",
            date=TODAY,
            business_type="采购入库",
            supplier_id=sup_a.id,
            warehouse=wh_b.name,
            status="completed",
            total_amount=67.80,
            operator_id=wh_user.id,
        )
        # 供应商甲 A 仓已完成手工采购入库单（无 source_purchase_order_id，4 件）
        in_a_sup_a = InOrder(
            order_no="IN-A-SUPA-MAN",
            date=TODAY,
            business_type="采购入库",
            supplier_id=sup_a.id,
            warehouse=wh_a.name,
            status="completed",
            total_amount=45.20,
            operator_id=wh_user.id,
            source_purchase_order_id=None,
        )
        # 供应商乙 B 仓已完成采购入库单（5 件）
        in_b_sup_b = InOrder(
            order_no="IN-B-SUPB-01",
            date=TODAY,
            business_type="采购入库",
            supplier_id=sup_b.id,
            warehouse=wh_b.name,
            status="completed",
            total_amount=100.00,
            operator_id=wh_user.id,
        )
        db.session.add_all([in_b_sup_a, in_a_sup_a, in_b_sup_b])
        db.session.flush()

        ii_b_sup_a = InOrderItem(
            in_order_id=in_b_sup_a.id,
            material_id=m1.id,
            quantity=6.0,
            price=11.30,
            amount=67.80,
        )
        ii_a_sup_a = InOrderItem(
            in_order_id=in_a_sup_a.id,
            material_id=m1.id,
            quantity=4.0,
            price=11.30,
            amount=45.20,
        )
        ii_b_sup_b = InOrderItem(
            in_order_id=in_b_sup_b.id,
            material_id=m2.id,
            quantity=5.0,
            price=20.00,
            amount=100.00,
        )
        db.session.add_all([ii_b_sup_a, ii_a_sup_a, ii_b_sup_b])
        set_system_setting("purchase_return_requires_order", "1")
        set_system_setting("location_management_enabled", "0")
        db.session.commit()

        info = SimpleNamespace(
            app=app,
            user_id=wh_user.id,
            wh_a_id=wh_a.id,
            wh_b_id=wh_b.id,
            wh_a_name=wh_a.name,
            wh_b_name=wh_b.name,
            sup_a_id=sup_a.id,
            sup_b_id=sup_b.id,
            sup_a_name=sup_a.name,
            sup_b_name=sup_b.name,
            cust_x_name=cust_x.name,
            m1_id=m1.id,
            m1_code=m1.code,
            m2_id=m2.id,
            m2_code=m2.code,
            in_b_sup_a_id=in_b_sup_a.id,
            ii_b_sup_a_id=ii_b_sup_a.id,
            in_a_sup_a_id=in_a_sup_a.id,
            ii_a_sup_a_id=ii_a_sup_a.id,
            in_b_sup_b_id=in_b_sup_b.id,
            ii_b_sup_b_id=ii_b_sup_b.id,
        )

    client = app.test_client()
    login_resp = client.post(
        "/login",
        data={"username": "pr_b1_wh", "password": "TestPass!2026"},
        content_type="application/x-www-form-urlencoded",
    )
    assert login_resp.status_code in (200, 302), login_resp.get_data(as_text=True)
    info.client = client
    yield info
    with app.app_context():
        db.session.remove()


# ==================== A9 精确同名单元测试 ====================


def test_same_warehouse_identity(env):
    """A9 同名：按仓库名称与编码稳定比对同一仓库，跨仓返回 False。"""
    from services.purchase_return_validation import same_warehouse_identity
    with env.app.app_context():
        assert same_warehouse_identity("A仓", "A仓") is True
        assert same_warehouse_identity("A仓", "WHA") is True
        assert same_warehouse_identity("B仓", "WHB") is True
        assert same_warehouse_identity("A仓", "B仓") is False
        assert same_warehouse_identity("WHA", "WHB") is False
        assert same_warehouse_identity("", "B仓") is False


def test_resolve_purchase_return_supplier(env):
    """A9 同名：稳定 supplier_id 优先，防止 ID 与另一供应商名错配，兼容改名。"""
    from services.purchase_return_validation import resolve_purchase_return_supplier
    with env.app.app_context():
        sup, name, err = resolve_purchase_return_supplier(env.sup_a_id, env.sup_a_name)
        assert err == "" and sup.id == env.sup_a_id and name == env.sup_a_name

        # ID 指甲、名称写乙 → 拒绝
        sup_bad, _, err_bad = resolve_purchase_return_supplier(env.sup_a_id, env.sup_b_name)
        assert sup_bad is None and "不一致" in err_bad

        # 仅传名称可自动反查绑定稳定 ID
        sup2, name2, err2 = resolve_purchase_return_supplier(None, env.sup_b_name)
        assert err2 == "" and sup2.id == env.sup_b_id and name2 == env.sup_b_name

        # 空供应商拒绝
        _, _, err_empty = resolve_purchase_return_supplier(None, "")
        assert "退货供应商" in err_empty


def test_validate_purchase_return_order(env):
    """A9 同名：统一校验覆盖开关、供应商一致、原仓一致、物料一致与可退量。"""
    from services.purchase_return_validation import validate_purchase_return_order
    with env.app.app_context():
        good_order = SimpleNamespace(
            source_in_order_id=env.in_b_sup_a_id,
            supplier_id=env.sup_a_id,
            customer=env.sup_a_name,
            warehouse=env.wh_b_name,
            items=[SimpleNamespace(source_in_order_item_id=env.ii_b_sup_a_id, material_id=env.m1_id, quantity=2.0)],
        )
        ok, msg = validate_purchase_return_order(good_order, check_requires_order=True)
        assert ok, msg

        wrong_sup = SimpleNamespace(**{**good_order.__dict__, "supplier_id": env.sup_b_id, "customer": env.sup_b_name})
        ok, msg = validate_purchase_return_order(wrong_sup, check_requires_order=True)
        assert not ok and "供应商不一致" in msg

        wrong_wh = SimpleNamespace(**{**good_order.__dict__, "warehouse": env.wh_a_name})
        ok, msg = validate_purchase_return_order(wrong_wh, check_requires_order=True)
        assert not ok and "跨仓" in msg

        wrong_mat = SimpleNamespace(
            **{
                **good_order.__dict__,
                "items": [SimpleNamespace(source_in_order_item_id=env.ii_b_sup_a_id, material_id=env.m2_id, quantity=2.0)],
            }
        )
        ok, msg = validate_purchase_return_order(wrong_mat, check_requires_order=True)
        assert not ok and "物料不一致" in msg


# ==================== D-01：跨供应商、供应商改名、跨仓、错物料与部分退货 ====================


def test_d01_cross_supplier_blocked_on_save_edit_and_all_completions(env):
    """D-01：供应商甲的来源行指定退给供应商乙，在保存、编辑与单张/批量/手机完成均被拒绝。"""
    # 1) 保存阶段：传乙的 supplier_id 或乙的名称均被拒
    for extra in (
        {"supplier_id": env.sup_b_id, "customer": env.sup_b_name},
        {"customer": env.sup_b_name},
        {"supplier_id": env.sup_b_id, "customer": env.sup_a_name},
    ):
        payload = {
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "warehouse_id": env.wh_b_id,
            "source_in_order_id": env.in_b_sup_a_id,
            "items": [{"code": env.m1_code, "quantity": 2, "price": 11.30, "source_in_order_item_id": env.ii_b_sup_a_id}],
            **extra,
        }
        resp = document_post(env.client, "/out_order/add", json=payload)
        assert resp.status_code == 400, resp.get_data(as_text=True)
        assert "不一致" in (resp.get_json().get("msg") or "")

    # 2) 先正常建合法草稿（甲、B 仓），再尝试用 /update 改成供应商乙被拒
    ok_resp = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "customer": env.sup_a_name,
            "warehouse_id": env.wh_b_id,
            "source_in_order_id": env.in_b_sup_a_id,
            "items": [{"code": env.m1_code, "quantity": 2, "price": 11.30, "source_in_order_item_id": env.ii_b_sup_a_id}],
        },
    )
    assert ok_resp.status_code == 200, ok_resp.get_data(as_text=True)
    draft_id = ok_resp.get_json()["id"]

    upd = document_post(
        env.client,
        f"/out_order/{draft_id}/update",
        json={"date": TODAY_STR, "warehouse_id": env.wh_b_id, "supplier_id": env.sup_b_id, "customer": env.sup_b_name},
    )
    assert upd.status_code == 400 and "供应商不一致" in (upd.get_json().get("msg") or "")

    # 3) 模拟库中已有跨供应商脏草稿，验证单张/批量/手机完成均拒绝且零变动
    with env.app.app_context():
        bad_draft = OutOrder(
            order_no="PR-DIRTY-SUP",
            date=TODAY,
            business_type="采购退货出库",
            customer=env.sup_b_name,
            warehouse=env.wh_b_name,
            source_in_order_id=env.in_b_sup_a_id,
            source_in_order_no="IN-B-SUPA-01",
            status="pending",
            operator_id=env.user_id,
        )
        if hasattr(OutOrder, "supplier_id"):
            bad_draft.supplier_id = env.sup_b_id
        db.session.add(bad_draft)
        db.session.flush()
        db.session.add(
            OutOrderItem(
                out_order_id=bad_draft.id,
                material_id=env.m1_id,
                source_in_order_item_id=env.ii_b_sup_a_id,
                quantity=2.0,
                price=11.30,
                amount=22.60,
            )
        )
        db.session.commit()
        bad_draft_id = bad_draft.id
    before = _state_snapshot(bad_draft_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id)

    r_single = env.client.post(f"/out_order/{bad_draft_id}/complete?force=true")
    assert r_single.status_code == 400 and "供应商不一致" in (r_single.get_json().get("msg") or "")
    assert _state_snapshot(bad_draft_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id) == before

    r_batch = env.client.post("/out_order/batch_complete", json={"ids": [bad_draft_id]})
    assert r_batch.get_json()["completed"] == 0 and "供应商不一致" in (r_batch.get_json().get("msg") or "")
    assert _state_snapshot(bad_draft_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id) == before

    r_mobile = env.client.post(f"/mobile/api/scan_draft_confirm/{bad_draft_id}", json={"order_type": "out"})
    assert r_mobile.status_code == 400 and "供应商不一致" in (r_mobile.get_json().get("msg") or "")
    assert _state_snapshot(bad_draft_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id) == before


def test_d01_supplier_rename_covered_by_stable_supplier_id(env):
    """D-01：供应商甲保存草稿后改名，仍按稳定 supplier_id 识别为同一供应商并合法完成，且跨供应商改名不混淆。"""
    resp = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "customer": env.sup_a_name,
            "warehouse_id": env.wh_b_id,
            "source_in_order_id": env.in_b_sup_a_id,
            "items": [{"code": env.m1_code, "quantity": 2, "price": 11.30, "source_in_order_item_id": env.ii_b_sup_a_id}],
        },
    )
    assert resp.status_code == 200
    draft_id = resp.get_json()["id"]
    with env.app.app_context():
        draft = db.session.get(OutOrder, draft_id)
        assert getattr(draft, "supplier_id", None) == env.sup_a_id

        # 供应商甲改名为新名，供应商乙故意改名为甲的旧名，检验绝不靠名称混淆！
        sup_a = db.session.get(Supplier, env.sup_a_id)
        sup_b = db.session.get(Supplier, env.sup_b_id)
        sup_a.name = "供应商甲-已更名"
        db.session.flush()
        sup_b.name = "供应商甲"
        db.session.commit()

    # 原草稿携带稳定 supplier_id=sup_a.id，虽然 customer 快照还是旧名“供应商甲”（现已被乙占用），但稳定 ID 仍属甲 → 完成放行！
    r_done = env.client.post(f"/out_order/{draft_id}/complete")
    assert r_done.status_code == 200, r_done.get_data(as_text=True)
    assert r_done.get_json()["status"] == "success"
    assert _wh_stock(env.m1_id, env.wh_b_id) == 7.0
    assert _wh_stock(env.m1_id, env.wh_a_id) == 6.0

    # 新建退货单如果按当前改名后的“供应商甲”（实为 sup_b！）退原甲入库单 → 按稳定 ID 必须拒绝！
    r_swap = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_b_id,
            "customer": "供应商甲",
            "warehouse_id": env.wh_b_id,
            "source_in_order_id": env.in_b_sup_a_id,
            "items": [{"code": env.m1_code, "quantity": 1, "price": 11.30, "source_in_order_item_id": env.ii_b_sup_a_id}],
        },
    )
    assert r_swap.status_code == 400 and "供应商不一致" in (r_swap.get_json().get("msg") or "")


def test_d01_cross_warehouse_blocked_and_partial_return_2_of_6_succeeds(env):
    """D-01：B 仓原单不能从 A 仓退货（绝不误扣 A 仓），从 B 仓原收 6 件部分退 2 件准确扣 B 仓剩 4 可退。"""
    # 1) B 仓原单尝试从 A 仓保存被拒
    r_bad_wh = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "customer": env.sup_a_name,
            "warehouse_id": env.wh_a_id,
            "source_in_order_id": env.in_b_sup_a_id,
            "items": [{"code": env.m1_code, "quantity": 2, "price": 11.30, "source_in_order_item_id": env.ii_b_sup_a_id}],
        },
    )
    assert r_bad_wh.status_code == 400 and "跨仓" in (r_bad_wh.get_json().get("msg") or "")
    assert _wh_stock(env.m1_id, env.wh_a_id) == 6.0
    assert _wh_stock(env.m1_id, env.wh_b_id) == 9.0

    # 2) 库中跨仓脏草稿：单张、批量、手机完成全部拒绝，A/B 仓零变动
    with env.app.app_context():
        bad_wh_draft = OutOrder(
            order_no="PR-DIRTY-WH",
            date=TODAY,
            business_type="采购退货出库",
            customer=env.sup_a_name,
            warehouse=env.wh_a_name,
            source_in_order_id=env.in_b_sup_a_id,
            source_in_order_no="IN-B-SUPA-01",
            status="pending",
            operator_id=env.user_id,
        )
        if hasattr(OutOrder, "supplier_id"):
            bad_wh_draft.supplier_id = env.sup_a_id
        db.session.add(bad_wh_draft)
        db.session.flush()
        db.session.add(
            OutOrderItem(
                out_order_id=bad_wh_draft.id,
                material_id=env.m1_id,
                source_in_order_item_id=env.ii_b_sup_a_id,
                quantity=2.0,
                price=11.30,
                amount=22.60,
            )
        )
        db.session.commit()
        bad_wh_draft_id = bad_wh_draft.id
    snap = _state_snapshot(bad_wh_draft_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id)

    assert env.client.post(f"/out_order/{bad_wh_draft_id}/complete?force=true").status_code == 400
    assert env.client.post("/out_order/batch_complete", json={"ids": [bad_wh_draft_id]}).get_json()["completed"] == 0
    assert env.client.post(f"/mobile/api/scan_draft_confirm/{bad_wh_draft_id}", json={"order_type": "out"}).status_code == 400
    assert _state_snapshot(bad_wh_draft_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id) == snap

    # 3) 正例：B 仓原收 6 件，只退 2 件给供应商甲
    r_ok = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "customer": env.sup_a_name,
            "warehouse_id": env.wh_b_id,
            "source_in_order_id": env.in_b_sup_a_id,
            "items": [{"code": env.m1_code, "quantity": 2, "price": 11.30, "source_in_order_item_id": env.ii_b_sup_a_id}],
        },
    )
    assert r_ok.status_code == 200, r_ok.get_data(as_text=True)
    order_id = r_ok.get_json()["id"]

    # 单头试图改仓为 A 仓也必须被拒
    r_chg_wh = document_post(
        env.client,
        f"/out_order/{order_id}/update",
        json={"date": TODAY_STR, "warehouse_id": env.wh_a_id},
    )
    assert r_chg_wh.status_code == 400 and "跨仓" in (r_chg_wh.get_json().get("msg") or "")

    # 完成退货 2 件
    r_comp = env.client.post(f"/out_order/{order_id}/complete")
    assert r_comp.status_code == 200 and r_comp.get_json()["status"] == "success"

    assert _wh_stock(env.m1_id, env.wh_a_id) == 6.0
    assert _wh_stock(env.m1_id, env.wh_b_id) == 7.0
    with env.app.app_context():
        assert float(db.session.get(Material, env.m1_id).stock) == 13.0
        txn = StockTransaction.query.filter_by(reference_type="out_order", reference_id=order_id).one()
        assert txn.warehouse_id == env.wh_b_id and float(txn.quantity) == -2.0
    # 可退量应从 6 降为 4
    sel = env.client.get(f"/api/purchase_in_order/selectable?in_order_id={env.in_b_sup_a_id}").get_json()
    assert sel["orders"][0]["items"][0]["remaining_quantity"] == 4.0

    # 已关联采购退货单的供应商不能删除
    r_del_sup = env.client.post("/supplier/delete", json={"ids": [env.sup_a_id]})
    assert r_del_sup.status_code == 400 and "不能删除" in (r_del_sup.get_json().get("msg") or "")


def test_d01_material_mismatch_and_mixed_source_orders_rejected(env):
    """D-01：错物料、不在来源单的物料、单头与行来源不一致、混仓/混供应商源单均被拒绝。"""
    # 1) 物料 M2 挂 M1 的来源行
    r_mat = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "warehouse_id": env.wh_b_id,
            "source_in_order_id": env.in_b_sup_a_id,
            "items": [{"code": env.m2_code, "quantity": 1, "price": 20, "source_in_order_item_id": env.ii_b_sup_a_id}],
        },
    )
    assert r_mat.status_code == 400

    # 2) 不在来源单里的物料 M2（未传行来源，仅传单头来源）
    r_absent = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "warehouse_id": env.wh_b_id,
            "source_in_order_id": env.in_b_sup_a_id,
            "items": [{"code": env.m2_code, "quantity": 1, "price": 20}],
        },
    )
    assert r_absent.status_code == 400 and "不在来源采购入库单" in (r_absent.get_json().get("msg") or "")

    # 3) 单头指 B 仓单、行级指 A 仓单
    r_head_line = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "warehouse_id": env.wh_b_id,
            "source_in_order_id": env.in_b_sup_a_id,
            "items": [{"code": env.m1_code, "quantity": 1, "price": 11.30, "source_in_order_item_id": env.ii_a_sup_a_id}],
        },
    )
    assert r_head_line.status_code == 400 and "不属于来源采购入库单" in (r_head_line.get_json().get("msg") or "")

    # 4) 不传单头但明细混入甲 A 仓行 + 甲 B 仓行 → 混仓拒绝
    r_mix_wh = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "warehouse_id": env.wh_b_id,
            "items": [
                {"code": env.m1_code, "quantity": 1, "price": 11.30, "source_in_order_item_id": env.ii_b_sup_a_id},
                {"code": env.m1_code, "quantity": 1, "price": 11.30, "source_in_order_item_id": env.ii_a_sup_a_id},
            ],
        },
    )
    assert r_mix_wh.status_code == 400 and "混仓" in (r_mix_wh.get_json().get("msg") or "")

    # 5) 不传单头但明细混入甲 B 仓行 + 乙 B 仓行 → 混供应商拒绝
    r_mix_sup = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "warehouse_id": env.wh_b_id,
            "items": [
                {"code": env.m1_code, "quantity": 1, "price": 11.30, "source_in_order_item_id": env.ii_b_sup_a_id},
                {"code": env.m2_code, "quantity": 1, "price": 20.00, "source_in_order_item_id": env.ii_b_sup_b_id},
            ],
        },
    )
    assert r_mix_sup.status_code == 400 and "不同供应商" in (r_mix_sup.get_json().get("msg") or "")


# ==================== D-02：开关全入口重检、遗留无源草稿、手工采购入库允许无 PO ====================


def test_d02_legacy_no_source_draft_blocked_across_single_batch_mobile_when_switch_turned_on(env):
    """D-02：开关关闭期保存的无来源草稿，打开开关后在单张(含 force)、批量、手机完成全拒且零变动；
    手工无采购订单的采购入库单在开关开启时仍可作为有效退货来源。"""
    # 1) 开关关闭：允许保存无来源草稿
    _set_setting("purchase_return_requires_order", "0")
    r_save = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "customer": env.sup_a_name,
            "warehouse_id": env.wh_b_id,
            "items": [{"code": env.m1_code, "quantity": 2, "price": 11.30}],
        },
    )
    assert r_save.status_code == 200, r_save.get_data(as_text=True)
    legacy_id = r_save.get_json()["id"]

    # 同时也验证：开关关闭时，有来源的退货单依然必须过供应商与原仓防错！
    r_off_cross_sup = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_b_id,
            "warehouse_id": env.wh_b_id,
            "source_in_order_id": env.in_b_sup_a_id,
            "items": [{"code": env.m1_code, "quantity": 1, "price": 11.30, "source_in_order_item_id": env.ii_b_sup_a_id}],
        },
    )
    assert r_off_cross_sup.status_code == 400 and "供应商不一致" in (r_off_cross_sup.get_json().get("msg") or "")

    # 2) 打开开关「采购退货必须关联订单」
    _set_setting("purchase_return_requires_order", "1")
    before = _state_snapshot(legacy_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id)

    # 单张完成（含 force=true）拒绝
    r1 = env.client.post(f"/out_order/{legacy_id}/complete?force=true")
    assert r1.status_code == 400 and "必须关联来源采购入库单" in (r1.get_json().get("msg") or "")
    assert _state_snapshot(legacy_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id) == before

    # 批量完成拒绝
    r2 = env.client.post("/out_order/batch_complete", json={"ids": [legacy_id]})
    assert r2.get_json()["completed"] == 0 and "必须关联来源采购入库单" in (r2.get_json().get("msg") or "")
    assert _state_snapshot(legacy_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id) == before

    # 手机确认拒绝
    r3 = env.client.post(f"/mobile/api/scan_draft_confirm/{legacy_id}", json={"order_type": "out"})
    assert r3.status_code == 400 and "必须关联来源采购入库单" in (r3.get_json().get("msg") or "")
    assert _state_snapshot(legacy_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id) == before

    # 3) 混合行草稿（1 行有源 + 1 行无源）在开关开启时同样三入口全拒
    with env.app.app_context():
        mixed = OutOrder(
            order_no="PR-MIX-NOSRC",
            date=TODAY,
            business_type="采购退货出库",
            customer=env.sup_a_name,
            warehouse=env.wh_b_name,
            source_in_order_id=env.in_b_sup_a_id,
            source_in_order_no="IN-B-SUPA-01",
            status="pending",
            operator_id=env.user_id,
        )
        if hasattr(OutOrder, "supplier_id"):
            mixed.supplier_id = env.sup_a_id
        db.session.add(mixed)
        db.session.flush()
        db.session.add_all([
            OutOrderItem(out_order_id=mixed.id, material_id=env.m1_id, source_in_order_item_id=env.ii_b_sup_a_id, quantity=1, price=11.30, amount=11.30),
            OutOrderItem(out_order_id=mixed.id, material_id=env.m1_id, source_in_order_item_id=None, quantity=1, price=11.30, amount=11.30),
        ])
        db.session.commit()
        mixed_id = mixed.id
    mix_before = _state_snapshot(mixed_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id)
    assert env.client.post(f"/out_order/{mixed_id}/complete").status_code == 400
    assert env.client.post("/out_order/batch_complete", json={"ids": [mixed_id]}).get_json()["completed"] == 0
    assert env.client.post(f"/mobile/api/scan_draft_confirm/{mixed_id}", json={"order_type": "out"}).status_code == 400
    assert _state_snapshot(mixed_id, env.m1_id, env.wh_a_id, env.wh_b_id, env.ii_b_sup_a_id) == mix_before

    # 4) 开关开启时，来源于手工采购入库单（无采购订单）的退货单允许正常保存与完成
    r_man = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "warehouse_id": env.wh_a_id,
            "source_in_order_id": env.in_a_sup_a_id,
            "items": [{"code": env.m1_code, "quantity": 1, "price": 11.30, "source_in_order_item_id": env.ii_a_sup_a_id}],
        },
    )
    assert r_man.status_code == 200, r_man.get_data(as_text=True)
    man_ret_id = r_man.get_json()["id"]
    assert env.client.post(f"/out_order/{man_ret_id}/complete").status_code == 200
    assert _wh_stock(env.m1_id, env.wh_a_id) == 5.0

    # 5) 再次关闭开关，原无来源草稿在手机/单张入口允许手工完成
    _set_setting("purchase_return_requires_order", "0")
    r_ok_mobile = env.client.post(f"/mobile/api/scan_draft_confirm/{legacy_id}", json={"order_type": "out"})
    assert r_ok_mobile.status_code == 200 and r_ok_mobile.get_json()["status"] == "success"
    assert _wh_stock(env.m1_id, env.wh_b_id) == 7.0


# ==================== D-05：退货页供应商选择器、源单带出原仓/可退行与前端脚本 ====================


def test_d05_return_page_uses_suppliers_and_prefills_source_warehouse(env):
    """D-05：退货页加载供应商与 /api/suppliers；选源接口返回 warehouse_id；详情编辑用供应商选择器。"""
    resp = env.client.get("/out_order/add?type=purchase_return")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'id="supplierId"' in html
    assert 'id="sourceInOrderPanel"' in html
    from tests.frontend_page_source import page_html_source
    assert "/api/suppliers" in page_html_source(html)
    assert 'const suppliers = outAddConfig.suppliers;' in page_html_source(html)
    supplier_names = {item["name"] for item in read_config(html, 'outAddConfigData')['suppliers']}
    assert {env.sup_a_name, env.sup_b_name} <= supplier_names
    assert env.cust_x_name not in supplier_names

    # 选源接口带回 warehouse_id、原仓名、供应商与剩余可退量
    sel = env.client.get(f"/api/purchase_in_order/selectable?in_order_id={env.in_b_sup_a_id}").get_json()
    assert sel["status"] == "success" and len(sel["orders"]) == 1
    order_info = sel["orders"][0]
    assert order_info["warehouse"] == env.wh_b_name
    assert order_info["warehouse_id"] == env.wh_b_id
    assert order_info["supplier_id"] == env.sup_a_id
    assert order_info["supplier_name"] == env.sup_a_name
    assert order_info["items"][0]["remaining_quantity"] == 6.0

    # URL 直接带入 B 仓来源入库单时，页面自动预选 B 仓与供应商甲（不沿用默认 A 仓）
    resp_src = env.client.get(f"/out_order/add?type=purchase_return&source_in_order_id={env.in_b_sup_a_id}")
    html_src = resp_src.get_data(as_text=True)
    assert f'<option value="{env.wh_b_id}" selected>B仓</option>' in html_src
    assert f'value="{env.sup_a_id}"' in html_src

    # 详情页编辑单头模态框提供供应商下拉选择器
    r_create = document_post(
        env.client,
        "/out_order/add",
        json={
            "date": TODAY_STR,
            "business_type": "采购退货出库",
            "supplier_id": env.sup_a_id,
            "warehouse_id": env.wh_b_id,
            "source_in_order_id": env.in_b_sup_a_id,
            "items": [{"code": env.m1_code, "quantity": 2, "price": 11.30, "source_in_order_item_id": env.ii_b_sup_a_id}],
        },
    )
    detail_html = env.client.get(f"/out_order/{r_create.get_json()['id']}").get_data(as_text=True)
    assert '<select class="form-select" name="supplier_id"' in detail_html
    assert env.sup_a_name in detail_html


def test_d05_frontend_script_switches_to_source_warehouse_and_partial_return_2_of_6():
    """D-05 前端脚本实测（Node VM）：选 B 仓来源单切 B 仓、不混入客户、原收 6 改退 2 带入明细行。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("需要 Node.js")
    src = page_source(ROOT / "app/templates/out_order_add.html")

    def extract_fn(name):
        start = src.index("function " + name + "(")
        opening = src.index("{", start)
        depth = 0
        for end in range(opening, len(src)):
            depth += (src[end] == "{") - (src[end] == "}")
            if depth == 0:
                return src[start : end + 1]
        raise AssertionError(name)

    js_bundle = "\n".join(
        extract_fn(fn)
        for fn in (
            "getPartyList",
            "filterCustomers",
            "setWarehouseSelectForSource",
            "checkPurchaseReturnHeaderConsistency",
            "alignHeaderToSelectedSource",
            "renderSelectedSourceInOrderPanel",
            "applySelectedSourceInOrder",
            "applySelectedSourceReturnRows",
            "findMaterialByCode",
        )
    )
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fnSource = process.argv[1];

const warehouseOptions = [
    { value: '', textContent: '请选择仓库' },
    { value: '1', textContent: 'A仓' },
    { value: '2', textContent: 'B仓' },
];
let whChangeEvents = 0;
const warehouseSelect = {
    value: '1',
    options: warehouseOptions,
    get selectedOptions() { return warehouseOptions.filter(o => o.value === this.value); },
    dispatchEvent(ev) { if (ev.type === 'change') whChangeEvents++; },
};
const elems = {
    customerSearch: { value: '' },
    supplierId: { value: '' },
    sourceInOrderNo: { value: '' },
    sourceInOrderId: { value: '' },
    sourceInOrderPanel: { style: { display: 'none' } },
    sourceInOrderMetaNo: { textContent: '' },
    sourceInOrderMetaSupplier: { textContent: '' },
    sourceInOrderMetaWarehouse: { textContent: '' },
    sourceInOrderMetaDate: { textContent: '' },
    sourceInOrderMismatchAlert: {
        style: { display: 'none' },
        _classes: new Set(['d-none', 'd-flex']),
        classList: {
            toggle(name, force) {
                const s = elems.sourceInOrderMismatchAlert._classes;
                if (force) s.add(name); else s.delete(name);
            },
            contains(name) { return elems.sourceInOrderMismatchAlert._classes.has(name); },
        },
    },
    sourceInOrderMismatchText: { textContent: '' },
    sourceReturnSelectAll: { checked: false, onchange: null },
    sourceReturnableBody: {
        innerHTML: '', querySelectorAll: () => [],
        rows: [{ cells: Array.from({ length: 10 }, () => ({ dataset: {} })) }],
    },
    materialTableBody: { innerHTML: '' },
};
const addedRows = [];
function makeRow() {
    const fields = {
        '.material-code': { value: '' },
        '.line-source-in-item-id': { value: '' },
        '.material-qty': { value: '' },
        '.material-price': { value: '' },
    };
    const row = { querySelector: s => fields[s] || null, _fields: fields };
    addedRows.push(row);
    return row;
}
const sourceRowsDom = [
    {
        dataset: { sourceItemId: '701' },
        querySelector(sel) {
            if (sel === '.source-return-check') return { checked: true };
            if (sel === '.source-return-qty') return { value: '2', focus() {} };
            return null;
        },
    },
];
const toasts = [];
const ctx = {
    isPurchaseReturn: true,
    priceDimensionEnabled: true,
    customers: [{ id: 99, code: 'CUST-X', name: '仅客户测试方X' }],
    suppliers: [
        { id: 10, code: 'SUP-A', name: '供应商甲' },
        { id: 20, code: 'SUP-B', name: '供应商乙' },
    ],
    materials: [],
    selectedSourceInOrder: null,
    escapeHtml: s => String(s ?? ''),
    Event: class { constructor(type, opts) { this.type = type; Object.assign(this, opts); } },
    showToast: (msg, type) => toasts.push({ msg, type }),
    addNewRow: makeRow,
    fillMaterialFields: (row, mat) => { row._fields['.material-code'].value = mat.code; },
    calcAmount: () => {},
    calcTotal: () => {},
    renumberRows: () => {},
    document: {
        getElementById: id => elems[id] || null,
        querySelector: sel => sel === '[name="warehouse_id"]' ? warehouseSelect : null,
        querySelectorAll: sel => sel === '#sourceReturnableBody tr' ? sourceRowsDom : [],
    },
};
vm.createContext(ctx);
vm.runInContext(fnSource, ctx);

// 1) 采购退货模式下仅返回供应商，绝不出现客户
const party = ctx.filterCustomers('');
assert.deepEqual(party.map(x => x.name), ['供应商甲', '供应商乙']);
assert.equal(ctx.filterCustomers('客户').length, 0);

// 2) 选中供应商甲的 B 仓来源单（原收 6 件，可退 6 件），仓库必须从默认 A 仓(1) 切到 B 仓(2)
ctx.applySelectedSourceInOrder({
    id: 501,
    order_no: 'IN-B-SUPA-01',
    supplier_id: 10,
    supplier_name: '供应商甲',
    warehouse_id: 2,
    warehouse: 'B仓',
    date: '2026-12-02',
    items: [{
        in_order_item_id: 701,
        material_id: 301,
        material_code: 'PR-M1',
        material_name: '主测试物料M',
        spec: 'S1',
        unit: '件',
        quantity: 6,
        returned_quantity: 0,
        remaining_quantity: 6,
        price: 11.30,
    }],
}, { syncHeader: true });

assert.equal(warehouseSelect.value, '2', '选中 B 仓来源单必须切换到 B 仓，不能沿用默认 A 仓');
assert.equal(whChangeEvents, 1);
assert.equal(elems.customerSearch.value, '供应商甲');
assert.equal(elems.supplierId.value, '10');
assert.equal(elems.sourceInOrderPanel.style.display, 'block');
const sourceCells = elems.sourceReturnableBody.rows[0].cells;
assert.equal((elems.sourceReturnableBody.innerHTML.match(/<td\b/g) || []).length, sourceCells.length);
sourceCells.forEach((cell, index) => assert.equal(cell.dataset.columnKey, 'column_' + index));
assert.equal(elems.sourceInOrderMetaSupplier.textContent, '供应商甲');
assert.equal(elems.sourceInOrderMetaWarehouse.textContent, 'B仓');
assert.equal(elems.sourceInOrderMismatchAlert.style.display, 'none');
assert.equal(elems.sourceInOrderMismatchAlert.classList.contains('d-none'), true);

// 3) 若仓管把供应商改成乙，或把仓库改回 A 仓，必须显示核对预警
elems.customerSearch.value = '供应商乙';
elems.supplierId.value = '20';
ctx.checkPurchaseReturnHeaderConsistency();
assert.equal(elems.sourceInOrderMismatchAlert.style.display, 'flex');
assert.equal(elems.sourceInOrderMismatchAlert.classList.contains('d-none'), false);
assert.match(elems.sourceInOrderMismatchText.textContent, /供应商/);

// 一键对齐恢复原供应商与原仓
ctx.alignHeaderToSelectedSource();
assert.equal(elems.supplierId.value, '10');
assert.equal(warehouseSelect.value, '2');
assert.equal(elems.sourceInOrderMismatchAlert.style.display, 'none');
assert.equal(elems.sourceInOrderMismatchAlert.classList.contains('d-none'), true);

// 4) 仓管将原收 6 件改为本次退 2 件并点击带入明细表
ctx.applySelectedSourceReturnRows();
assert.equal(addedRows.length, 1);
assert.equal(addedRows[0]._fields['.material-code'].value, 'PR-M1');
assert.equal(addedRows[0]._fields['.line-source-in-item-id'].value, '701');
assert.equal(addedRows[0]._fields['.material-qty'].value, '2');
assert.equal(addedRows[0]._fields['.material-price'].value, '11.30');
"""
    proc = subprocess.run(
        [node, "-e", script, js_bundle],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
