# -*- coding: utf-8 -*-
"""卡片 3 隔离单元测试（零 WMS app 导入，可独立验证 A01/A02/A05 核心行为）。"""
from __future__ import annotations

import ast
import importlib.util
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask, g, jsonify
from sqlalchemy import Column, Float, Integer, create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


@pytest.fixture(autouse=True)
def _service_imports_unchanged():
    """隔离夹具退出后，后续业务测试必须继续使用原来的模块和数据库。"""
    import services
    names = ("web_document_idempotency", "in_order_completion")
    before = {n: (sys.modules.get("services." + n), getattr(services, n, None)) for n in names}
    yield
    for name, (module, attr) in before.items():
        assert sys.modules.get("services." + name) is module, name
        assert getattr(services, name, None) is attr, name


def _isolated_service(name):
    """只加载测试私有副本，保留 services 包属性和正常模块缓存。"""
    spec = importlib.util.spec_from_file_location("services." + name, APP_DIR / "services" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_idempotency_module(monkeypatch, fake_db):
    """在隔离模块环境中加载 services.web_document_idempotency（不导入 WMS app）。"""
    fake_db_mod = types.ModuleType("db")
    fake_db_mod.db = fake_db
    fake_core = types.ModuleType("models.core")
    fake_core.MobileApiRequest = SimpleNamespace(query=None)
    fake_models = types.ModuleType("models")
    fake_models.core = fake_core
    fake_guard = types.ModuleType("services.document_edit_guard")
    fake_guard.document_row_revision = lambda fam, doc: "rev-1"

    monkeypatch.setitem(sys.modules, "db", fake_db_mod)
    monkeypatch.setitem(sys.modules, "models", fake_models)
    monkeypatch.setitem(sys.modules, "models.core", fake_core)
    monkeypatch.setitem(sys.modules, "services.document_edit_guard", fake_guard)
    return _isolated_service("web_document_idempotency")


def test_merge_staged_document_response(monkeypatch):
    """A02/A9：在提交前合入联动字段到暂存回执，保留原有指纹与字段。"""
    fake_session = SimpleNamespace(flush=lambda: None, rollback=lambda: None, commit=lambda: None)
    mod = _load_idempotency_module(monkeypatch, SimpleNamespace(session=fake_session))
    flask_app = Flask(__name__)
    receipt = SimpleNamespace(
        status_code=200,
        response_json=json.dumps(
            {
                "fingerprint": "fp-123",
                "response": {"status": "success", "id": 11, "order_no": "IN-011", "completed": True, "msg": "已保存并办理"},
            },
            ensure_ascii=False,
        ),
    )
    with flask_app.test_request_context("/in_order/add", method="POST"):
        g.web_document_receipt = (receipt, "fp-123")
        mod.merge_staged_document_response(
            {
                "auto_requisition_id": 88,
                "auto_requisition_no": "OUT-088",
                "msg": "已保存并办理，已自动下推并完成领料单 OUT-088",
            }
        )
    stored = json.loads(receipt.response_json)
    assert stored["fingerprint"] == "fp-123"
    assert stored["response"]["id"] == 11
    assert stored["response"]["completed"] is True
    assert stored["response"]["auto_requisition_id"] == 88
    assert stored["response"]["auto_requisition_no"] == "OUT-088"
    assert "OUT-088" in stored["response"]["msg"]


def test_stage_saved_inbound_response(monkeypatch):
    """A02：实际领料与普通入库分别回放，处理回执本身不提交事务。"""
    commits = []

    class FakeSession:
        def flush(self):
            pass

        def expire(self, doc, attrs):
            pass

        def rollback(self):
            pass

        def commit(self):
            commits.append(1)

    mod = _load_idempotency_module(monkeypatch, SimpleNamespace(session=FakeSession()))
    flask_app = Flask(__name__)

    def stage(doc, result):
        assert mod.prepare_saved_stock(doc) is None
        payload = {"status": "success", "msg": "保存成功", "id": doc.id, "order_no": doc.order_no}
        mod.stage_saved_inbound_response(payload, result)
        return jsonify(payload)

    doc = SimpleNamespace(id=5, order_no="IN-005")
    receipt_auto = SimpleNamespace(status_code=0, response_json="")
    with flask_app.test_request_context("/in_order/add", method="POST"):
        g.web_document_receipt = (receipt_auto, "fp-auto")
        resp = stage(doc, {
            "auto_requisition_id": 77, "auto_requisition_no": "OUT-077",
            "msg": "已保存并办理，已自动下推并完成领料单 OUT-077",
        })
        first_json = resp.get_json()
    replayed_json = json.loads(receipt_auto.response_json)["response"]
    assert first_json["completed"] is True
    assert first_json["auto_requisition_id"] == 77
    assert first_json["auto_requisition_no"] == "OUT-077"
    assert "OUT-077" in first_json["msg"]
    assert replayed_json == first_json
    assert commits == [], "同事务已由 merge_staged_document_response 写入，无需额外二次 commit"

    receipt_plain = SimpleNamespace(status_code=0, response_json="")
    with flask_app.test_request_context("/in_order/add", method="POST"):
        g.web_document_receipt = (receipt_plain, "fp-plain")
        resp_plain = stage(doc, {"status": "success", "msg": "提交成功",
                                 "auto_requisition_id": None, "auto_requisition_no": None})
        plain_json = resp_plain.get_json()
    assert plain_json["completed"] is True
    assert plain_json["msg"] == "已保存并办理"
    assert "auto_requisition_id" not in plain_json
    assert json.loads(receipt_plain.response_json)["response"] == plain_json
    assert not commits


def test_check_purchase_over_receive_uses_single_group_by_query_on_sqlite(monkeypatch):
    """A05：多采购来源行写锁内超收校验合并为单条 GROUP BY 批量查询且口径等价。"""
    Base = declarative_base()

    class StubInOrderItem(Base):
        __tablename__ = "in_order_item"
        id = Column(Integer, primary_key=True)
        in_order_id = Column(Integer, nullable=False)
        source_purchase_order_item_id = Column(Integer, nullable=True)
        quantity = Column(Float, nullable=False)

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    sql_statements = []

    @event.listens_for(engine, "before_cursor_execute")
    def _count_sql(conn, cursor, statement, parameters, context, executemany):
        if "in_order_item" in statement.lower():
            sql_statements.append(statement)

    # 准备 25 个采购来源行，其中其他入库单（in_order_id=999）已各占 3 件
    for sid in range(1, 26):
        session.add(StubInOrderItem(in_order_id=999, source_purchase_order_item_id=sid, quantity=3.0))
    # 当前入库单（in_order_id=100）已有行不应计入 other_linked_qty
    session.add(StubInOrderItem(in_order_id=100, source_purchase_order_item_id=1, quantity=7.0))
    session.commit()

    fake_app_mod = types.ModuleType("app")
    fake_app_mod.InOrderItem = StubInOrderItem
    fake_app_mod.STOCK_COMPARE_EPSILON = 1e-6
    fake_app_mod.db = SimpleNamespace(session=session)
    fake_app_mod.round_to_2_decimals = lambda v: round(float(v), 2)
    fake_app_mod.should_block_purchase_over_receive = lambda: True

    fake_pf_mod = types.ModuleType("services.purchase_fulfillment")
    # 来源行 25 有 2 件退货补发量（可再多收 2 件）
    fake_pf_mod.purchase_return_disposition_totals = lambda sids, mode: {25: 2.0}

    fake_pf_mod.should_block_purchase_over_receive = fake_app_mod.should_block_purchase_over_receive
    fake_app_mod.DocumentPushLine = object
    for module in ("models", "db", "utils"):
        monkeypatch.setitem(sys.modules, module, fake_app_mod)
    monkeypatch.setitem(sys.modules, "services.purchase_fulfillment", fake_pf_mod)
    comp = _isolated_service("in_order_completion")

    # 1) 合法边界：25 行均未超收（行 1..24 订 10、他单占 3、本单收 7；行 25 订 10、他单占 3、退货补发 2、本单收 9）
    ok_items = []
    for sid in range(1, 26):
        qty = 9.0 if sid == 25 else 7.0
        src = SimpleNamespace(id=sid, quantity=10.0, received_quantity=qty)
        ok_items.append(
            SimpleNamespace(
                source_purchase_order_item_id=sid,
                source_purchase_order_item=src,
                quantity=qty,
                material=SimpleNamespace(code=f"MAT-{sid:02d}"),
                material_id=sid,
            )
        )
    sql_statements.clear()
    ok, err = comp.check_purchase_over_receive_for_order(SimpleNamespace(id=100, items=ok_items))
    assert (ok, err) == (True, None)
    assert len(sql_statements) == 1, f"期望 1 条 GROUP BY 批量查询，实际执行了 {len(sql_statements)} 次"
    assert "group by" in sql_statements[0].lower()

    # 2) 超收边界：把第 12 行改为本单收 8（他单占 3 + 本单 8 = 11 > 10），必须拒绝
    ok_items[11].quantity = 8.0
    sql_statements.clear()
    ok2, err2 = comp.check_purchase_over_receive_for_order(SimpleNamespace(id=100, items=ok_items))
    assert ok2 is False
    assert "MAT-12" in (err2 or "")
    assert len(sql_statements) == 1
    session.close()
    engine.dispose()


def test_in_order_complete_wechat_share_isolated_from_commit_try():
    """A01：单张与批量入库完成中，微信即时分享不在主 db.session.commit() 的 try 块内，且独立捕获异常。"""
    source = (APP_DIR / "routes" / "in_order.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    funcs = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name in ("complete_in_order", "batch_complete_in_order")
    }
    assert set(funcs.keys()) == {"complete_in_order", "batch_complete_in_order"}
    route = funcs.pop("complete_in_order")
    assert ast.unparse(route.body[-1]) == "return _finish_in_order(id)"
    for extra in ("db.session.commit", "_notify_completed_in_order", "_async_wechat_share_on_complete", "WechatShareConfig"):
        assert extra not in ast.unparse(route)
    funcs["_finish_in_order"] = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                                      and n.name == "_finish_in_order")

    notify = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_notify_completed_in_order")
    share_dispatch = "app_ref.extensions['wms_share_completed_receipt']"
    for fname, fnode in funcs.items():
        # 找到直接语句（不含嵌套 Try 内部）包含 db.session.commit() 的最内层 Try，
        # 以及直接语句包含 _async_wechat_share_on_complete 的最内层 Try，两者必须是不同 Try 块。
        def _direct_contains(stmts, needle):
            for st in stmts:
                if isinstance(st, ast.Try):
                    continue
                if needle in ast.unparse(st):
                    return True
            return False

        commit_try_nodes = [
            node for node in ast.walk(fnode)
            if isinstance(node, ast.Try) and _direct_contains(node.body, "db.session.commit()")
        ]
        share_try_nodes = [
            node for node in ast.walk(notify)
            if isinstance(node, ast.Try) and _direct_contains(node.body, share_dispatch)
        ]
        assert commit_try_nodes, f"{fname} 未找到直接包含 db.session.commit() 的 try 块"
        assert share_try_nodes, f"{fname} 未找到独立的微信即时分享 try 块"
        calls = [n for n in ast.walk(fnode) if isinstance(n, ast.Call)]
        commits = [n for n in calls if ast.unparse(n.func) == "db.session.commit"]
        dispatches = [n for n in calls if ast.unparse(n.func) == "_notify_completed_in_order"]
        assert len(commits) == len(dispatches) == 1
        assert commits[0].lineno < dispatches[0].lineno
        assert share_dispatch not in ast.unparse(fnode)
        assert "_async_wechat_share_on_complete" not in ast.unparse(fnode)
        assert "WechatShareConfig" not in ast.unparse(fnode)
        for c_try in commit_try_nodes:
            assert not _direct_contains(c_try.body, share_dispatch), f"{fname} 提交 try 块内仍混入即时分享"
            assert not _direct_contains(c_try.body, "_async_wechat_share_on_complete")
            assert not _direct_contains(c_try.body, "WechatShareConfig"), f"{fname} 提交 try 块内仍混入即时分享配置查询"
        for s_try in share_try_nodes:
            assert _direct_contains(s_try.body, "WechatShareConfig")
            assert s_try.handlers
            assert s_try not in commit_try_nodes, f"{fname} 微信分享与 db.session.commit() 共用同一个 try 块"
            handler_src = "\n".join(ast.unparse(h) for h in s_try.handlers)
            assert "skipped.append" not in handler_src, f"{fname} 分享异常处理不应把已提交单据加入 skipped"
            assert "500" not in handler_src, f"{fname} 分享异常处理不应返回 500"
