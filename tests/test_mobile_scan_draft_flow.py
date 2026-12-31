# -*- coding: utf-8 -*-
"""手机扫码出入库草稿制回归测试。

流程：
1. 批量提交 /mobile/api/scan_batch_draft 生成 status='pending' 草稿，
   不动库存、不打印（审核兜底）。
2. 手机端 /mobile/api/scan_draft_confirm/<id> 人工确认后才动库存，
   并触发打印任务（enqueue_auto_print_job）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
sys.path.insert(0, str(APP_DIR))
os.chdir(APP_DIR)

os.environ.setdefault("WMS_BOOTSTRAP_PASSWORD", "admin")
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["WMS_DATABASE_URI"] = "sqlite:///:memory:"
os.environ.setdefault("WMS_DEBUG", "0")

from werkzeug.security import generate_password_hash  # noqa: E402

import app as app_module  # noqa: E402
from app import db  # noqa: E402

app_module.app.config["TESTING"] = True
app_module.app.config["WTF_CSRF_ENABLED"] = False


def _reset_db():
    db.drop_all()
    db.create_all()


def _seed_admin():
    from app import User
    db.session.add(User(username="admin", password_hash=generate_password_hash("admin"),
                        role="admin", must_change_password=False))
    db.session.commit()


def _seed_warehouse(code, name, is_default=False):
    from app import Warehouse
    w = Warehouse(code=code, name=name, status="active", is_default=is_default)
    db.session.add(w)
    db.session.commit()
    return w


def _seed_material(code, name, stock=0, price=5):
    from app import Material, Unit
    unit = Unit.query.first()
    if not unit:
        unit = Unit(code="U1", name="个")
        db.session.add(unit)
        db.session.commit()
    m = Material(code=code, name=name, stock=stock, price=price, unit=unit)
    db.session.add(m)
    db.session.commit()
    return m


def _login(client):
    return client.post(
        "/login",
        data={"username": "admin", "password": "admin"},
        content_type="application/x-www-form-urlencoded",
    )


@pytest.fixture()
def client():
    with app_module.app.app_context():
        _reset_db()
        _seed_admin()
        _seed_warehouse("W001", "默认仓", is_default=True)
    c = app_module.app.test_client()
    _login(c)
    yield c


def _stock_of(material_id):
    from app import get_warehouse_stock_quantities, Warehouse
    from app import location_management_enabled
    wh = Warehouse.query.filter_by(name="默认仓").first()
    with app_module.app.app_context():
        qty = get_warehouse_stock_quantities(wh).get(material_id, 0)
        return qty


class TestScanBatchDraft:
    """批量提交生成 pending 草稿，不动库存。"""

    @pytest.mark.parametrize("mode,model_name", [("in", "InOrder"), ("out", "OutOrder")])
    @pytest.mark.parametrize(
        "header,locations,status",
        [(None, ["A-07", " A-07 "], 200), ("A-07", ["A-07", ""], 200),
         (None, ["A-07", "B-02"], 400), ("B-02", ["A-07", ""], 400),
         (None, ["", ""], 400)],
    )
    def test_batch_draft_uses_one_location(self, client, mode, model_name, header, locations, status):
        from app import SystemSetting

        with app_module.app.app_context():
            _seed_material("LOC", "测试库位")
            db.session.add(SystemSetting(key="location_management_enabled", value="1"))
            db.session.commit()

        response = client.post("/mobile/api/scan_batch_draft", json={
            "mode": mode, "warehouse": "默认仓", "location": header,
            "lines": [{"material_code": "LOC", "quantity": 1, "location": loc} for loc in locations],
        })
        assert response.status_code == status
        with app_module.app.app_context():
            orders = getattr(app_module, model_name).query.all()
            if status == 200:
                order, = orders
                assert (order.warehouse, order.location, order.status) == ("默认仓", "A-07", "pending")
                assert len(order.items) == 2
            else:
                assert not orders
            assert app_module.StockTransaction.query.count() == 0

    @pytest.mark.parametrize("mode", ["in", "out"])
    @pytest.mark.parametrize("note", ["", "夜班领用"])
    def test_user_remark_is_independent_of_scan_source(self, client, mode, note):
        with app_module.app.app_context():
            _seed_material("REMARK", "合成物料")
        response = client.post("/mobile/api/scan_batch_draft", json={
            "mode": mode, "warehouse": "默认仓", "remark": note,
            "lines": [{"material_code": "REMARK", "quantity": 1}],
        })
        assert response.status_code == 200
        with app_module.app.app_context():
            model = app_module.InOrder if mode == "in" else app_module.OutOrder
            order = db.session.get(model, response.get_json()["data"]["order_id"])
            assert order.remark == note and order.purpose == ("手机扫码入库（待确认）" if mode == "in" else "手机扫码出库（待确认）")
            assert order.status == "pending" and app_module.StockTransaction.query.count() == 0

    def test_batch_draft_in_generates_single_pending_order(self, client):
        with app_module.app.app_context():
            m1 = _seed_material("M001", "物料A", stock=0)
            m2 = _seed_material("M002", "物料B", stock=0)
            m1_id, m2_id = m1.id, m2.id
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={
                "mode": "in",
                "lines": [
                    {"material_code": "M001", "quantity": 3},
                    {"material_code": "M002", "quantity": 5},
                ],
            },
        )
        assert resp.status_code == 200, resp.get_data(as_text=True)
        body = resp.get_json()
        assert body["status"] == "success", body
        assert body["data"]["order_type"] == "in"
        assert body["data"]["item_count"] == 2

        from app import InOrder
        with app_module.app.app_context():
            order = InOrder.query.get(body["data"]["order_id"])
            assert order is not None
            assert order.status == "pending"
            assert len(order.items) == 2
            # 未确认前库存不变
            assert _stock_of(m1_id) == 0
            assert _stock_of(m2_id) == 0

    def test_batch_draft_requires_valid_material(self, client):
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={"mode": "in", "lines": [{"material_code": "NOPE", "quantity": 1}]},
        )
        assert resp.status_code == 404
        assert resp.get_json()["status"] == "error"

    def test_batch_draft_requires_lines(self, client):
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={"mode": "in", "lines": []},
        )
        assert resp.status_code == 400
        assert resp.get_json()["status"] == "error"

    def test_batch_draft_rejects_check_mode(self, client):
        """盘点(check)模式不应被批量接口静默当成入库，必须校验失败。"""
        with app_module.app.app_context():
            _seed_material("M001", "物料A", stock=0)
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={"mode": "check", "lines": [{"material_code": "M001", "quantity": 1}]},
        )
        assert resp.status_code == 400
        assert resp.get_json()["status"] == "error"
        # 不应生成任何待确认草稿
        from app import InOrder, OutOrder
        with app_module.app.app_context():
            assert InOrder.query.filter_by(purpose="手机扫码入库（待确认）").count() == 0
            assert OutOrder.query.filter_by(purpose="手机扫码出库（待确认）").count() == 0


@pytest.fixture
def isolated_print_queue(client, monkeypatch):
    """只验证内存库入队。先核实际暂停保护，不启动消费者或接触打印机。"""
    from core.settings import get_system_setting_bool
    from services import print_dispatch, print_submit_policy
    from services.runtime_status import external_operations_paused

    checks = []

    def queue_setting():
        assert app_module.app.testing and str(db.engine.url) == "sqlite:///:memory:"
        enabled = get_system_setting_bool('auto_print_on_submit', True)
        assert print_submit_policy.auto_print_on_submit_enabled() is (enabled and not external_operations_paused())
        checks.append(enabled)
        return enabled

    monkeypatch.setattr(print_dispatch, "auto_print_on_submit_enabled", queue_setting)
    yield
    assert checks == [True]


class TestScanDraftConfirm:
    """确认草稿才动库存并打印。"""

    def test_confirm_in_moves_stock_and_prints(self, client, isolated_print_queue):
        with app_module.app.app_context():
            m = _seed_material("M001", "物料A", stock=0)
            m_id = m.id
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={"mode": "in", "lines": [{"material_code": "M001", "quantity": 4}]},
        )
        order_id = resp.get_json()["data"]["order_id"]

        confirm = client.post(
            f"/mobile/api/scan_draft_confirm/{order_id}",
            json={"order_type": "in"},
        )
        assert confirm.status_code == 200, confirm.get_data(as_text=True)
        assert confirm.get_json()["status"] == "success"

        from app import InOrder, PrintJob
        with app_module.app.app_context():
            order = InOrder.query.get(order_id)
            assert order.status == "completed"
            assert _stock_of(m_id) == 4
            job = PrintJob.query.filter_by(job_type="in_order", target_id=order_id).first()
            assert job is not None, "确认后应发送打印任务"

    def test_confirm_out_deducts_stock(self, client, isolated_print_queue):
        from services.warehouse_stock_service import apply_opening_balance, verify_material_three_ledgers

        def assert_balanced(expected):
            ok, balances = verify_material_three_ledgers(m_id)
            assert ok, balances
            assert balances["one"] == balances["three"] == expected

        with app_module.app.app_context():
            m = _seed_material("M001", "物料A", stock=10)
            m_id = m.id
            warehouse = app_module.Warehouse.query.filter_by(code="W001").one()
            operator_id = app_module.User.query.filter_by(username="admin").one().id
            ok, error = apply_opening_balance(m, 10, warehouse=warehouse, operator_id=operator_id)
            assert ok, error
            db.session.commit()
            assert_balanced(10)
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={"mode": "out", "lines": [{"material_code": "M001", "quantity": 3}]},
        )
        assert resp.status_code == 200, resp.get_data(as_text=True)
        order_id = resp.get_json()["data"]["order_id"]
        with app_module.app.app_context():
            assert db.session.get(app_module.OutOrder, order_id).status == "pending"
            assert_balanced(10)

        confirm = client.post(
            f"/mobile/api/scan_draft_confirm/{order_id}",
            json={"order_type": "out"},
        )
        assert confirm.status_code == 200, confirm.get_data(as_text=True)
        from app import OutOrder, PrintJob
        with app_module.app.app_context():
            order = OutOrder.query.get(order_id)
            assert order.status == "completed"
            assert _stock_of(m_id) == 7
            assert_balanced(7)
            job = PrintJob.query.filter_by(job_type="out_order", target_id=order_id).first()
            assert job is not None

    def test_confirm_in_sufficient_stock_check_for_out(self, client):
        """出库草稿库存不足时确认必须失败，且状态保持 pending。"""
        with app_module.app.app_context():
            m = _seed_material("M001", "物料A", stock=0)
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={"mode": "out", "lines": [{"material_code": "M001", "quantity": 5}]},
        )
        order_id = resp.get_json()["data"]["order_id"]

        confirm = client.post(
            f"/mobile/api/scan_draft_confirm/{order_id}",
            json={"order_type": "out"},
        )
        assert confirm.status_code == 400
        assert confirm.get_json()["status"] == "error"
        from app import OutOrder
        with app_module.app.app_context():
            assert OutOrder.query.get(order_id).status == "pending"

    def test_confirm_already_confirmed_rejected(self, client):
        with app_module.app.app_context():
            _seed_material("M001", "物料A", stock=0)
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={"mode": "in", "lines": [{"material_code": "M001", "quantity": 1}]},
        )
        order_id = resp.get_json()["data"]["order_id"]
        assert client.post(f"/mobile/api/scan_draft_confirm/{order_id}", json={"order_type": "in"}).status_code == 200
        # 二次确认必须失败
        second = client.post(f"/mobile/api/scan_draft_confirm/{order_id}", json={"order_type": "in"})
        assert second.status_code == 400

    def test_confirm_wrong_order_type_rejected(self, client):
        with app_module.app.app_context():
            _seed_material("M001", "物料A", stock=0)
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={"mode": "in", "lines": [{"material_code": "M001", "quantity": 1}]},
        )
        order_id = resp.get_json()["data"]["order_id"]
        # in 草稿用 out 确认 → 加锁失败
        resp2 = client.post(f"/mobile/api/scan_draft_confirm/{order_id}", json={"order_type": "out"})
        assert resp2.status_code == 400


class TestConfirmWarehouseIsolation:
    """待确认列表必须按仓库隔离（AGENTS.md 仓库必填 + BUG-2026-08-12-004）。"""

    def test_pending_list_filtered_by_warehouse(self, client):
        from app import Warehouse
        with app_module.app.app_context():
            _seed_warehouse("W002", "第二仓", is_default=False)
            _seed_material("M001", "物料A", stock=0)
        # 在第二仓生成待确认草稿
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={
                "mode": "in",
                "warehouse": "第二仓",
                "lines": [{"material_code": "M001", "quantity": 2}],
            },
        )
        assert resp.status_code == 200, resp.get_data(as_text=True)

        # 查第二仓：应返回该草稿
        in_list = client.get("/api/mobile/in_order/list?status=pending&warehouse=%E7%AC%AC%E4%BA%8C%E4%BB%93")
        assert in_list.status_code == 200, in_list.get_data(as_text=True)
        body = in_list.get_json()
        assert body["status"] == "success"
        assert body["data"]["total"] == 1

        # 查默认仓：不应返回第二仓的草稿
        default_list = client.get("/api/mobile/in_order/list?status=pending&warehouse=%E9%BB%98%E8%AE%A4%E4%BB%93")
        assert default_list.status_code == 200
        assert default_list.get_json()["data"]["total"] == 0


class TestScanSubmitPydanticValidation:
    """主扫码提交流程 /mobile/api/scan_submit 必须用 pydantic 输入校验（A8）：

    1. mode 非法 → 400 参数校验失败，而不是静默走到错误分支。
    2. code 缺失/为空 → 400 参数校验失败。
    3. 合法参数仍能正常入库（兼容性）。
    """

    def test_invalid_mode_rejected_by_pydantic(self, client):
        resp = client.post(
            "/mobile/api/scan_submit",
            json={"mode": "not-a-mode", "code": "M001", "quantity": 1},
        )
        assert resp.status_code == 400
        body = resp.get_json()
        assert body["status"] == "error"
        assert "参数校验失败" in body["msg"]

    def test_missing_code_rejected_by_pydantic(self, client):
        resp = client.post(
            "/mobile/api/scan_submit",
            json={"mode": "in", "code": "", "quantity": 1},
        )
        assert resp.status_code == 400
        body = resp.get_json()
        assert body["status"] == "error"
        assert "参数校验失败" in body["msg"]

    def test_valid_in_submit_still_works(self, client):
        with app_module.app.app_context():
            _seed_material("M001", "物料A", stock=0)
        resp = client.post(
            "/mobile/api/scan_submit",
            json={"mode": "in", "code": "M001", "quantity": 3},
        )
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert resp.get_json()["status"] == "success"
        from app import InOrder
        with app_module.app.app_context():
            assert InOrder.query.filter_by(purpose="手机扫码入库").count() == 1


class TestBatchDraftLocationNameConsistency:
    """批量草稿库位/仓库名一致性（BUG-2026-08-20-011）：

    未开启库位管理时，草稿 location 应等于仓库名；若客户端把仓库编号
    当作 location 传入，须规范化为仓库名，避免与流水/后续确认不一致。
    """

    def test_warehouse_code_as_location_normalized_to_name(self, client):
        from app import InOrder
        with app_module.app.app_context():
            _seed_material("M001", "物料A", stock=0)
        # warehouse 传仓库编号 W001，location 也传编号 W001
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={
                "mode": "in",
                "warehouse": "W001",
                "location": "W001",
                "lines": [{"material_code": "M001", "quantity": 2}],
            },
        )
        assert resp.status_code == 200, resp.get_data(as_text=True)
        order_id = resp.get_json()["data"]["order_id"]
        with app_module.app.app_context():
            order = InOrder.query.get(order_id)
            assert order.warehouse == "默认仓"
            # location 被规范化为仓库名而不是编号
            assert order.location == "默认仓"

    def test_explicit_warehouse_name_location_preserved(self, client):
        from app import InOrder
        with app_module.app.app_context():
            _seed_material("M001", "物料A", stock=0)
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={
                "mode": "in",
                "warehouse": "默认仓",
                "location": "默认仓",
                "lines": [{"material_code": "M001", "quantity": 1}],
            },
        )
        assert resp.status_code == 200, resp.get_data(as_text=True)
        order_id = resp.get_json()["data"]["order_id"]
        with app_module.app.app_context():
            assert InOrder.query.get(order_id).location == "默认仓"

class TestMobileInboundBusinessType:
    """F2.15：手机扫码入库口径 = 采购入库（与 PC/Android 对齐，审计 §4.3）。

    此前手机端硬编码 business_type='产品入库'，导致按「采购入库」归集的报表
    永久缺失手机端数据。经用户拍板：手机扫码入库实际就是采购入库。
    """

    def test_scan_submit_in_uses_purchase_business_type(self, client):
        from app import InOrder
        with app_module.app.app_context():
            _seed_material("M001", "物料A", stock=0)
        resp = client.post(
            "/mobile/api/scan_submit",
            json={"mode": "in", "code": "M001", "quantity": 3},
        )
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert resp.get_json()["status"] == "success"
        with app_module.app.app_context():
            order = InOrder.query.filter_by(purpose="手机扫码入库").first()
            assert order is not None
            assert order.business_type == "采购入库"

    def test_scan_batch_draft_in_uses_purchase_business_type(self, client):
        from app import InOrder
        with app_module.app.app_context():
            _seed_material("M001", "物料A", stock=0)
        resp = client.post(
            "/mobile/api/scan_batch_draft",
            json={"mode": "in", "lines": [{"material_code": "M001", "quantity": 2}]},
        )
        assert resp.status_code == 200, resp.get_data(as_text=True)
        order_id = resp.get_json()["data"]["order_id"]
        with app_module.app.app_context():
            order = InOrder.query.get(order_id)
            assert order.business_type == "采购入库"


@pytest.mark.parametrize("mode,model", [("in", "InOrder"), ("out", "OutOrder")])
@pytest.mark.parametrize("raw,unit,expected", [(1.005,"个",1.01), (.004,"个",None), (1.004,"台",None)])
def test_scan_draft_two_places_after_equipment_check(client, mode, model, raw, unit, expected):
    with app_module.app.app_context():
        m = _seed_material("ROUND", "合成扫码")
        m.unit.name = unit
        db.session.commit()
    result = client.post("/mobile/api/scan_batch_draft", json={"mode":mode, "warehouse":"默认仓",
        "lines":[{"material_code":"ROUND","quantity":raw,"price":1.005}]})
    with app_module.app.app_context():
        rows = getattr(app_module, model).query.all()
        if expected is None:
            assert result.status_code == 400 and not rows, result.json
        else:
            # BUG-2026-12-22-019：超两位小数首次提交返回 409 DECIMAL_REVIEW 预览且不落库，确认后落库
            assert result.status_code == 409 and result.headers.get("X-WMS-Decimal-Review") == "1"
            assert result.json["code"] == "DECIMAL_REVIEW" and not rows
            confirmed = client.post(
                "/mobile/api/scan_batch_draft",
                json={"mode": mode, "warehouse": "默认仓",
                      "lines": [{"material_code": "ROUND", "quantity": raw, "price": 1.005}]},
                headers={"X-WMS-Decimal-Confirmation": result.json["confirmation"]},
            )
            assert confirmed.status_code == 200, confirmed.json
            rows = getattr(app_module, model).query.all()
            assert len(rows) == 1
            item, = rows[0].items
            assert (item.quantity, item.price, float(item.amount)) == (expected, 1.01, 1.02)
            assert rows[0].status == "pending"
