# -*- coding: utf-8 -*-
"""移动端出入库明细 API 测试（AI-MOB-RPT-F01 缺口项）。

GET /api/mobile/report/in_out_detail：按仓库查看指定日期范围的出入库流水明细（只读）。

覆盖：
S1. 端点已注册。
S2. 未登录访问返回 401。
S3. 仓库必填：未配置默认仓且未传仓库参数 → 400（AGENTS.md §二）。
S4. 多仓库隔离：A/B 两仓流水互不串仓（R2）。
S5. 汇总与分页解耦：page_size=2 时 summary 仍反映过滤后全集（R1）。
S6. 分页元数据完整：total / page / page_size / total_pages（R1）。
S7. 方向过滤：direction=in 只列入库、direction=out 只列出库。
S8. 日期校验：非法格式 / 未来日期 / 起 > 止 → 400；自定义历史范围生效。
S9. keyword 过滤 + sort 校验（非法 sort → 400；编码升序排序正确）。
S10. 合同和工程按单据、物料配对，保留缺失和歧义。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime as _dt, timedelta as _td
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
sys.path.insert(0, str(APP_DIR))
os.chdir(APP_DIR)

os.environ.setdefault("WMS_BOOTSTRAP_PASSWORD", "admin")
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["WMS_DATABASE_URI"] = "sqlite:///:memory:"
os.environ.setdefault("WMS_DEBUG", "0")

import app as app_module  # noqa: E402
from app import db  # noqa: E402

app_module.app.config["TESTING"] = True
app_module.app.config["WTF_CSRF_ENABLED"] = False

ENDPOINT = "mobile_api_report_in_out_detail"
URL = "/api/mobile/report/in_out_detail"


def _reset_db():
    db.drop_all()
    db.create_all()


def _make_client():
    return app_module.app.test_client()


def _login(client):
    return client.post(
        "/login",
        data={"username": "admin", "password": "admin"},
        content_type="application/x-www-form-urlencoded",
    )


def _seed_admin():
    from werkzeug.security import generate_password_hash
    from app import User
    u = User(username="admin", password_hash=generate_password_hash("admin"),
             role="admin", must_change_password=False)
    db.session.add(u)
    db.session.commit()


def _seed_warehouse(code, name):
    from app import Warehouse
    w = Warehouse(code=code, name=name, status="active")
    db.session.add(w)
    db.session.commit()
    return w.id


def _seed_material(code, name):
    from app import Material
    m = Material(code=code, name=name)
    db.session.add(m)
    db.session.commit()
    return m.id


def _seed_txn(material_id, warehouse_id, quantity, created_at=None, txn_type="in"):
    """造一条仓库级库存流水（warehouse_id 精确归属，R2 治本 B1 口径）。"""
    from app import StockTransaction
    txn = StockTransaction(
        material_id=material_id,
        transaction_type=txn_type,
        quantity=quantity,
        warehouse_id=warehouse_id,
        created_at=created_at or _dt.now(),
    )
    db.session.add(txn)
    db.session.commit()


class TestMobileInOutDetailApi:
    def _setup(self, with_default_warehouse=False):
        with app_module.app.app_context():
            _reset_db()
            _seed_admin()
            wh_a = _seed_warehouse("WHA", "A仓")
            wh_b = _seed_warehouse("WHB", "B仓")
            if with_default_warehouse:
                from app import Warehouse
                w = db.session.get(Warehouse, wh_a)
                w.is_default = True
                db.session.commit()
        return _make_client(), wh_a, wh_b

    def test_endpoint_registered(self):
        """S1：端点已注册。"""
        assert ENDPOINT in app_module.app.view_functions, f"{ENDPOINT} 未注册"

    def test_unauthorized_401(self):
        """S2：未登录返回 401。"""
        client, _, _ = self._setup()
        r = client.get(URL)
        assert r.status_code == 401, r.get_data(as_text=True)

    def test_warehouse_required_400(self):
        """S3：无默认仓且未传仓库 → 400 请选择仓库。"""
        client, _, _ = self._setup()
        _login(client)
        r = client.get(URL)
        assert r.status_code == 400, r.get_data(as_text=True)
        body = r.get_json()
        assert "仓库" in (body.get("msg") or body.get("message") or "")

    def test_multi_warehouse_isolation(self):
        """S4：A/B 两仓隔离——查 A 仓只见 A 仓流水，查 B 仓只见 B 仓流水（R2）。"""
        client, wh_a, wh_b = self._setup()
        with app_module.app.app_context():
            m1 = _seed_material("M001", "6204轴承")
            _seed_txn(m1, wh_a, 100)   # A 仓入库
            _seed_txn(m1, wh_b, 30)    # B 仓入库
        _login(client)

        r = client.get(f"{URL}?warehouse_id={wh_a}")
        assert r.status_code == 200, r.get_data(as_text=True)
        data = r.get_json()["data"]
        assert data["warehouse"]["id"] == wh_a
        assert data["summary"]["total_count"] == 1, "A仓应只见 1 条流水"
        assert data["items"][0]["material_code"] == "M001"
        assert data["items"][0]["quantity"] == 100
        assert data["summary"]["total_in_quantity"] == 100

        r = client.get(f"{URL}?warehouse_id={wh_b}")
        assert r.status_code == 200, r.get_data(as_text=True)
        data = r.get_json()["data"]
        assert data["summary"]["total_in_quantity"] == 30, "B仓应只见 30"

    def test_ledger_contract_terms(self):
        """同号入、出库单不串单，行合同优先，领料单可继承表头。"""
        from app import InOrder, InOrderItem, OutOrder, OutOrderItem, StockTransaction

        client, wh_a, _ = self._setup()
        with app_module.app.app_context():
            first = _seed_material("M001", "互感器")
            second = _seed_material("M002", "开关")
            cleared = _seed_material("M003", "端子")
            inbound = InOrder(order_no="RK01", warehouse="A仓", status="completed",
                              contract_no="HEAD", project_name="表头工程")
            issue = OutOrder(order_no="LL01", warehouse="A仓", status="completed",
                             business_type="领料单", contract_no="LL-1", project_name="车间改造")
            db.session.add_all([inbound, issue])
            db.session.flush()
            line = dict(quantity=1, price=1, amount=1)
            db.session.add_all([
                InOrderItem(in_order_id=inbound.id, material_id=first, contract_no="HT-1",
                            project_name="一号站", **line),
                InOrderItem(in_order_id=inbound.id, material_id=second, contract_no="HT-2", **line),
                InOrderItem(in_order_id=inbound.id, material_id=cleared, contract_no="", project_name="", **line),
                StockTransaction(material_id=cleared, warehouse_id=wh_a, transaction_type="in",
                                 quantity=1, reference_type="in_order", reference_id=inbound.id),
                OutOrderItem(out_order_id=issue.id, material_id=first, **line),
                OutOrderItem(out_order_id=issue.id, material_id=second, contract_no="LL-2",
                             project_name="二号站", **line),
                OutOrderItem(out_order_id=issue.id, material_id=second, contract_no="LL-3",
                             project_name="三号站", **line),
            ])
            for mid in (first, second):
                db.session.add_all([
                    StockTransaction(material_id=mid, warehouse_id=wh_a, transaction_type="in",
                                     quantity=1, reference_type="in_order", reference_id=inbound.id),
                    StockTransaction(material_id=mid, warehouse_id=wh_a, transaction_type="out",
                                     quantity=-1, reference_type="out_order", reference_id=issue.id),
                ])
            db.session.commit()
            _seed_txn(first, wh_a, 3)

        _login(client)
        response = client.get(URL, query_string={"warehouse_id": wh_a})
        assert response.status_code == 200
        data = response.get_json()["data"]
        assert data["summary"]["total_count"] == len(data["items"]) == 6
        assert {(r["reference_no"], r["material_code"]): (r["contract_no"], r["project_name"])
                for r in data["items"]} == {
            ("RK01", "M001"): ("HT-1", "一号站"),
            ("RK01", "M002"): ("HT-2", ""),
            ("RK01", "M003"): ("", ""),
            ("LL01", "M001"): ("LL-1", "车间改造"),
            # 同物料同数量对应两个不同工程时，不能把提示语当合同号或任选一个。
            ("LL01", "M002"): ("", ""),
            ("", "M001"): ("", ""),
        }
        assert all(row["business_date"] and row["created_at"] for row in data["items"])

    def test_repeated_material_matches_original_line_across_pages(self):
        """同单同物料，按实际入库、领料数量区分原单行，不能按顺序或本页猜测。"""
        from app import InOrder, InOrderItem, OutOrder, OutOrderItem, StockTransaction

        client, wh_a, _ = self._setup()
        with app_module.app.app_context():
            mid = _seed_material("M001", "互感器")
            for kind, model, item_model, number, business, sign in (
                ("in_order", InOrder, InOrderItem, "RK02", "采购入库", 1),
                ("out_order", OutOrder, OutOrderItem, "LL02", "领料单", -1),
            ):
                order = model(order_no=number, warehouse="A仓", status="completed",
                              business_type=business, contract_no="HEAD", project_name="表头工程")
                db.session.add(order)
                db.session.flush()
                for qty, suffix in ((3, "A"), (6, "B"), (2, "C"), (2, "D")):
                    db.session.add(item_model(**{kind + "_id": order.id}, material_id=mid,
                                              quantity=qty, price=1, amount=qty,
                                              contract_no=number + suffix, project_name="工程" + suffix))
                for qty in (6, 2, 3, 2):
                    db.session.add(StockTransaction(
                        material_id=mid, warehouse_id=wh_a, transaction_type="in" if sign > 0 else "out",
                        quantity=sign * qty, reference_type=kind, reference_id=order.id))
            db.session.commit()

        _login(client)
        for direction, number, sign in (("in", "RK02", 1), ("out", "LL02", -1)):
            seen = []
            for page in (1, 2):
                response = client.get(URL, query_string=dict(warehouse_id=wh_a, direction=direction,
                                                             page=page, page_size=2, sort="time_asc"))
                assert response.status_code == 200
                data = response.get_json()["data"]
                assert data["total"] == data["summary"]["total_count"] == 4
                assert data["summary"][f"total_{direction}_quantity"] == 13
                seen.extend((r["quantity"], r["contract_no"], r["project_name"]) for r in data["items"])
            assert seen == [(sign * 6, number + "B", "工程B"), (sign * 2, "", ""),
                            (sign * 3, number + "A", "工程A"), (sign * 2, "", "")]

        # 同物料有过更正，不能把数量碰巧相同的旧流水归给当前合同。
        with app_module.app.app_context():
            receipt = InOrder.query.filter_by(order_no="RK02").one()
            db.session.add(StockTransaction(
                material_id=mid, warehouse_id=wh_a, transaction_type="adjust_in_item",
                quantity=3, reference_type="in_order", reference_id=receipt.id))
            db.session.commit()
        response = client.get(URL, query_string=dict(warehouse_id=wh_a, direction="in"))
        rows = response.get_json()["data"]["items"]
        assert len(rows) == 5
        assert all((r["contract_no"], r["project_name"]) == ("", "") for r in rows)

    def test_current_lines_do_not_relabel_deleted_or_reverted_movements(self):
        from app import InOrder, InOrderItem, StockTransaction

        client, wh_a, _ = self._setup()
        with app_module.app.app_context():
            mid = _seed_material("M004", "互感器")
            for number, events in (
                ("RK03", [("in", 3), ("in", 6), ("delete_in_item", -3)]),
                ("RK04", [("in", 6), ("revert_in", -6), ("in", 6)]),
            ):
                order = InOrder(order_no=number, warehouse="A仓", status="completed")
                db.session.add(order)
                db.session.flush()
                db.session.add(InOrderItem(in_order_id=order.id, material_id=mid, quantity=6,
                                           price=1, amount=6, contract_no=number, project_name="现工程"))
                for event, qty in events:
                    db.session.add(StockTransaction(
                        material_id=mid, warehouse_id=wh_a, transaction_type=event,
                        quantity=qty, reference_type="in_order", reference_id=order.id))
            db.session.commit()
        _login(client)
        response = client.get(URL, query_string=dict(warehouse_id=wh_a, sort="time_asc"))
        rows = response.get_json()["data"]["items"]
        assert [(r["contract_no"], r["project_name"]) for r in rows] == [
            ("", ""), ("RK03", "现工程"), ("", ""), ("", ""), ("", ""), ("RK04", "现工程")]

    def test_requisition_contract_from_project_revision(self):
        from app import Contract, ProductionRequisition, StockTransaction, User
        from models.documents import ProjectBOMRevision

        client, wh_a, _ = self._setup()
        with app_module.app.app_context():
            mid = _seed_material("M003", "接触器")
            contract = Contract(contract_no="GC-3", project_name="三号站")
            db.session.add(contract)
            db.session.flush()
            revision = ProjectBOMRevision(contract_id=contract.id, number=1, operator_id=User.query.one().id)
            db.session.add(revision)
            db.session.flush()
            issue = ProductionRequisition(req_no="LL03", warehouse="A仓", status="completed",
                                          project_bom_revision_id=revision.id)
            db.session.add(issue)
            db.session.flush()
            db.session.add(StockTransaction(material_id=mid, warehouse_id=wh_a, transaction_type="requisition",
                                            quantity=-2, reference_type="requisition", reference_id=issue.id))
            db.session.commit()
        _login(client)
        response = client.get(URL, query_string={"warehouse_id": wh_a, "direction": "out"})
        assert response.status_code == 200
        row, = response.get_json()["data"]["items"]
        assert (row["contract_no"], row["project_name"], row["quantity"]) == ("GC-3", "三号站", -2)

    def test_summary_decoupled_from_pagination(self):
        """S5：page_size=2 时 summary 仍覆盖全集（汇总与分页解耦，R1）。"""
        client, wh_a, _ = self._setup()
        with app_module.app.app_context():
            for idx in range(5):
                mid = _seed_material(f"M{idx:03d}", f"物料{idx}")
                _seed_txn(mid, wh_a, 10 + idx)
        _login(client)

        r = client.get(f"{URL}?warehouse_id={wh_a}&page_size=2&page=1")
        assert r.status_code == 200, r.get_data(as_text=True)
        data = r.get_json()["data"]
        assert len(data["items"]) == 2
        assert data["summary"]["total_count"] == 5
        # 全集合计 10+11+12+13+14 = 60，不受分页影响
        assert data["summary"]["total_in_quantity"] == 60

    def test_pagination_metadata_complete(self):
        """S6：分页元数据完整且正确（R1）。"""
        client, wh_a, _ = self._setup()
        with app_module.app.app_context():
            for idx in range(5):
                mid = _seed_material(f"M{idx:03d}", f"物料{idx}")
                _seed_txn(mid, wh_a, 1)
        _login(client)

        r = client.get(f"{URL}?warehouse_id={wh_a}&page_size=2&page=2")
        assert r.status_code == 200, r.get_data(as_text=True)
        data = r.get_json()["data"]
        assert data["total"] == 5
        assert data["page"] == 2
        assert data["page_size"] == 2
        assert data["total_pages"] == 3
        assert len(data["items"]) == 2
        # 翻页合并后应为全集：第 3 页剩 1 条
        r = client.get(f"{URL}?warehouse_id={wh_a}&page_size=2&page=3")
        assert len(r.get_json()["data"]["items"]) == 1

    def test_direction_filter(self):
        """S7：direction=in 只列入库、direction=out 只列出库。"""
        client, wh_a, _ = self._setup()
        with app_module.app.app_context():
            m1 = _seed_material("M001", "6204轴承")
            _seed_txn(m1, wh_a, 50, txn_type="in")    # 入库
            _seed_txn(m1, wh_a, -20, txn_type="out")  # 出库
        _login(client)

        r = client.get(f"{URL}?warehouse_id={wh_a}&direction=in")
        data = r.get_json()["data"]
        assert data["summary"]["total_count"] == 1
        assert data["items"][0]["direction"] == "in"
        assert data["summary"]["total_in_quantity"] == 50
        assert data["summary"]["total_out_quantity"] == 0

        r = client.get(f"{URL}?warehouse_id={wh_a}&direction=out")
        data = r.get_json()["data"]
        assert data["summary"]["total_count"] == 1
        assert data["items"][0]["direction"] == "out"
        assert data["summary"]["total_out_quantity"] == 20

    def test_date_range_and_validation(self):
        """S8：默认今天命中；非法格式 / 未来日期 / 起 > 止 → 400；历史范围生效。"""
        client, wh_a, _ = self._setup()
        with app_module.app.app_context():
            m1 = _seed_material("M001", "6204轴承")
            _seed_txn(m1, wh_a, 100, created_at=_dt.now())
        _login(client)

        # 默认今天范围应命中
        r = client.get(f"{URL}?warehouse_id={wh_a}")
        assert r.status_code == 200 and r.get_json()["data"]["summary"]["total_count"] == 1

        # 非法格式 → 400
        r = client.get(f"{URL}?warehouse_id={wh_a}&start_date=2026-13-01")
        assert r.status_code == 400, r.get_data(as_text=True)

        # 未来日期 → 400
        future = (_dt.now().date() + _td(days=1)).isoformat()
        r = client.get(f"{URL}?warehouse_id={wh_a}&end_date={future}")
        assert r.status_code == 400, r.get_data(as_text=True)

        # 起 > 止 → 400
        r = client.get(f"{URL}?warehouse_id={wh_a}&start_date=2026-09-10&end_date=2026-09-01")
        assert r.status_code == 400, r.get_data(as_text=True)

        # 自定义历史范围（昨天）应无命中
        yesterday = (_dt.now().date() - _td(days=1)).isoformat()
        r = client.get(f"{URL}?warehouse_id={wh_a}&start_date={yesterday}&end_date={yesterday}")
        assert r.status_code == 200
        assert r.get_json()["data"]["summary"]["total_count"] == 0

    def test_keyword_and_sort_validation(self):
        """S9：非法 sort → 400；keyword 命中 M8螺母；code_asc 排序正确。"""
        client, wh_a, _ = self._setup()
        with app_module.app.app_context():
            m1 = _seed_material("M001", "6204轴承")
            m2 = _seed_material("M002", "M8螺母")
            _seed_txn(m1, wh_a, 50)
            _seed_txn(m2, wh_a, 7)
        _login(client)

        # 非法 sort → 400
        r = client.get(f"{URL}?warehouse_id={wh_a}&sort=bogus")
        assert r.status_code == 400, r.get_data(as_text=True)

        # keyword 命中 M8螺母
        r = client.get(f"{URL}?warehouse_id={wh_a}&keyword=螺母")
        assert r.status_code == 200, r.get_data(as_text=True)
        data = r.get_json()["data"]
        assert data["summary"]["total_count"] == 1
        assert data["items"][0]["material_code"] == "M002"

        # code_asc 排序
        r = client.get(f"{URL}?warehouse_id={wh_a}&sort=code_asc")
        codes = [i["material_code"] for i in r.get_json()["data"]["items"]]
        assert codes == ["M001", "M002"]


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
