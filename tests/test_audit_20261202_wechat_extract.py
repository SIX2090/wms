# -*- coding: utf-8 -*-
"""AUD-004a/b 回归测试：微信发货通知保留型号且同名不同型号不丢行，型号与编码冲突须人工确认。

覆盖场景：
1. Part A（纯函数 + AST，本机与 Linux CI 均运行）：
   - 样本 B：“明天发鑫达，6204 轴承 100 套，6205 轴承 20 套”（含无逗号、带【鑫达】、带“送货单：”变体）；
   - 样本 A：“明天发鑫达，6204 轴承 100 套，M8 螺母 500 个”（含无空格旧格式）；
   - 防误伤样本：“开关 10 个，送风机 2 台”、“开领料草稿A0012套”。
2. Part B（隔离 Linux CI 真实草稿入口端到端验证）：
   - 通过 /api/ai/warehouse_assistant -> GET /ai/document_confirm/<token> -> POST /ai/document_confirm/<token>
     完整链路验证样本 B 与样本 A：确认页与落库 InOrderItem 均保留 2 行，型号/数量/单位逐行对应；
   - 型号“6204”同时作为某物料档案编码（密封圈）与另一物料规格（轴承 6204）时，
     不得错配，必须标为需人工确认并由经办人在确认页显式选择。
"""
from __future__ import annotations

import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = str(ROOT / "app")
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

_IS_LINUX_ISOLATED = sys.platform.startswith("linux") or os.environ.get("WMS_RUN_FULL_INTEGRATION") == "1"


def test_aud004_parse_material_segments_preserves_models_and_same_name_rows():
    """纯函数测试：空格分隔的型号+品名全部保留，不吞同名行，不误伤普通品名。"""
    from ai.read_queries import parse_material_segments, supplier_label

    def parse_notice(text: str):
        sup = supplier_label(text)
        stripped = text.replace(sup, "", 1) if sup else text
        return sup, parse_material_segments(stripped)

    # 样本 B（带逗号、不带逗号、带转发头、带单据前缀）
    for sample_b in (
        "明天发鑫达，6204 轴承 100 套，6205 轴承 20 套",
        "明天发鑫达 6204 轴承 100 套，6205 轴承 20 套",
        "【鑫达】明天发货 6204 轴承 100 套，6205 轴承 20 套",
        "送货单：6204 轴承 100 套，6205 轴承 20 套",
    ):
        _, rows = parse_notice(sample_b)
        assert len(rows) == 2, (sample_b, rows)
        assert (rows[0].get("code"), rows[0].get("name"), rows[0].get("quantity"), rows[0].get("unit")) == ("6204", "轴承", 100.0, "套")
        assert (rows[1].get("code"), rows[1].get("name"), rows[1].get("quantity"), rows[1].get("unit")) == ("6205", "轴承", 20.0, "套")

    # 样本 A（不同品名带空格与无空格）
    for sample_a in (
        "明天发鑫达，6204 轴承 100 套，M8 螺母 500 个",
        "明天发鑫达 6204 轴承 100 套，M8 螺母 500 个",
    ):
        sup, rows = parse_notice(sample_a)
        assert sup == "鑫达"
        assert len(rows) == 2, (sample_a, rows)
        assert (rows[0].get("code"), rows[0].get("name"), rows[0].get("quantity"), rows[0].get("unit")) == ("6204", "轴承", 100.0, "套")
        assert (rows[1].get("code"), rows[1].get("name"), rows[1].get("quantity"), rows[1].get("unit")) == ("M8", "螺母", 500.0, "个")

    # 防误伤：普通动词开头的物料名保持原样，歧义串不猜测
    _, literal_rows = parse_notice("开关 10 个，送风机 2 台")
    assert [(r["name"], r["quantity"], r["unit"]) for r in literal_rows] == [("开关", 10.0, "个"), ("送风机", 2.0, "台")]
    assert parse_material_segments("开领料草稿A0012套") == []


@contextmanager
def _setup_ctx():
    import app as w
    from flask import g
    from ai.history import _AI_CHAT_HISTORY, _CHANNEL_CONVERSATION
    from ai.rate_guard import reset as reset_ai_rate

    reset_ai_rate()
    _AI_CHAT_HISTORY.clear()
    _CHANNEL_CONVERSATION.clear()

    with w.app.app_context():
        w.app.config["TESTING"] = True
        w.app.config["WTF_CSRF_ENABLED"] = False
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()

        # 开启仓管角色的 AI 助手灰度权限（生产默认 off 仅 admin，此处开启 all 验证仓管真实入口）
        w.set_system_setting("ai_feature_rollout_mode", "all")
        g.pop("_system_setting_cache", None)
        g.pop("_login_user", None)

        user = w.User(username="wx_wh", role="warehouse", password_hash="unused", must_change_password=False)
        wh = w.Warehouse(code="WX-WH1", name="微信主仓", status="active", is_default=True)
        u_tao = w.Unit(code="TAO", name="套")
        u_ge = w.Unit(code="GE", name="个")
        sup = w.Supplier(code="SUP-XD", name="鑫达")
        w.db.session.add_all([user, wh, u_tao, u_ge, sup])
        w.db.session.flush()

        m_6204 = w.Material(code="WL-001", name="轴承", spec="6204", unit_id=u_tao.id, stock=0, price=15, status="active")
        m_6205 = w.Material(code="WL-002", name="轴承", spec="6205", unit_id=u_tao.id, stock=0, price=18, status="active")
        m_m8 = w.Material(code="WL-003", name="螺母", spec="M8", unit_id=u_ge.id, stock=0, price=0.5, status="active")
        w.db.session.add_all([m_6204, m_6205, m_m8])
        w.db.session.commit()

        client = w.app.test_client()
        with client.session_transaction() as sess:
            sess["_user_id"] = str(user.id)
            sess["_fresh"] = True

        try:
            yield w, client, {
                "m_6204": m_6204.id,
                "m_6205": m_6205.id,
                "m_m8": m_m8.id,
                "u_ge": u_ge.id,
            }
        finally:
            _AI_CHAT_HISTORY.clear()
            _CHANNEL_CONVERSATION.clear()
            reset_ai_rate()


def _extract_confirm_token(resp_json: dict) -> str:
    actions = resp_json.get("actions") or []
    for action in actions:
        url = str(action.get("url") or "")
        match = re.search(r"/ai/document_confirm/([^/?#]+)", url)
        if match:
            return match.group(1)
    raise AssertionError(f"响应中未找到确认页链接：{resp_json}")


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离 Linux CI 运行")
@pytest.mark.parametrize("message", [
    "明天发鑫达，6204 轴承 100 套，6205 轴承 20 套",
    "明天发鑫达 6204 轴承 100 套，6205 轴承 20 套",
])
def test_aud004_wechat_same_name_different_models_end_to_end_draft(message):
    """样本 B 端到端：确认页与最终保存草稿均保留 2 行轴承，型号、数量、单位逐行对应。"""
    with _setup_ctx() as (w, client, ids):
        r_ai = client.post("/api/ai/warehouse_assistant", json={"request_id": str(uuid4()), "message": message})
        assert r_ai.status_code == 200, r_ai.get_json()
        data = r_ai.get_json()
        token = _extract_confirm_token(data)

        # 确认页展示校验
        r_get = client.get(f"/ai/document_confirm/{token}")
        assert r_get.status_code == 200
        html = r_get.get_data(as_text=True)
        assert "6204" in html and "6205" in html and "套" in html

        with client.session_transaction() as sess:
            payload = (sess.get("_ai_document_confirmations") or {}).get(token)
        assert payload is not None
        rows = payload["rows"]
        assert len(rows) == 2, rows
        assert (rows[0]["material_id"], rows[0]["spec"], float(rows[0]["quantity"]), rows[0]["unit"]) == (ids["m_6204"], "6204", 100.0, "套")
        assert (rows[1]["material_id"], rows[1]["spec"], float(rows[1]["quantity"]), rows[1]["unit"]) == (ids["m_6205"], "6205", 20.0, "套")

        # 提交确认页生成真实入库草稿
        form_data = {
            "row_count": "2",
            "inbound_business_type": "purchase_in",
            "use_row_0": "1",
            "material_id_0": str(rows[0]["material_id"]),
            "quantity_0": str(rows[0]["quantity"]),
            "use_row_1": "1",
            "material_id_1": str(rows[1]["material_id"]),
            "quantity_1": str(rows[1]["quantity"]),
        }
        r_post = client.post(f"/ai/document_confirm/{token}", data=form_data, follow_redirects=False)
        assert r_post.status_code == 302, r_post.get_data(as_text=True)[:400]

        order = w.InOrder.query.order_by(w.InOrder.id.desc()).first()
        assert order is not None and order.status == "pending"
        saved_items = sorted(order.items, key=lambda x: x.id)
        assert len(saved_items) == 2
        summary = [
            (it.material.code, it.material.name, it.material.spec, float(it.quantity), it.material.unit.name)
            for it in saved_items
        ]
        assert summary == [
            ("WL-001", "轴承", "6204", 100.0, "套"),
            ("WL-002", "轴承", "6205", 20.0, "套"),
        ]


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离 Linux CI 运行")
def test_aud004_wechat_different_names_end_to_end_draft():
    """样本 A 端到端：“6204 轴承 100 套，M8 螺母 500 个”确认页与草稿逐行对应。"""
    with _setup_ctx() as (w, client, ids):
        r_ai = client.post(
            "/api/ai/warehouse_assistant",
            json={"request_id": str(uuid4()), "message": "明天发鑫达，6204 轴承 100 套，M8 螺母 500 个"},
        )
        assert r_ai.status_code == 200
        token = _extract_confirm_token(r_ai.get_json())

        with client.session_transaction() as sess:
            rows = (sess.get("_ai_document_confirmations") or {})[token]["rows"]
        assert len(rows) == 2, rows
        assert (rows[0]["material_id"], rows[0]["spec"], float(rows[0]["quantity"]), rows[0]["unit"]) == (ids["m_6204"], "6204", 100.0, "套")
        assert (rows[1]["material_id"], rows[1]["spec"], float(rows[1]["quantity"]), rows[1]["unit"]) == (ids["m_m8"], "M8", 500.0, "个")

        r_post = client.post(
            f"/ai/document_confirm/{token}",
            data={
                "row_count": "2",
                "inbound_business_type": "purchase_in",
                "use_row_0": "1",
                "material_id_0": str(rows[0]["material_id"]),
                "quantity_0": "100",
                "use_row_1": "1",
                "material_id_1": str(rows[1]["material_id"]),
                "quantity_1": "500",
            },
            follow_redirects=False,
        )
        assert r_post.status_code == 302
        order = w.InOrder.query.order_by(w.InOrder.id.desc()).first()
        saved = [
            (it.material.code, it.material.name, it.material.spec, float(it.quantity), it.material.unit.name)
            for it in sorted(order.items, key=lambda x: x.id)
        ]
        assert saved == [
            ("WL-001", "轴承", "6204", 100.0, "套"),
            ("WL-003", "螺母", "M8", 500.0, "个"),
        ]


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离 Linux CI 运行")
def test_aud004_model_vs_material_code_ambiguity_requires_manual_confirmation():
    """歧义保护：当存在档案编码恰好等于型号 6204 的其他物料时，不得盲目按编码错配。"""
    with _setup_ctx() as (w, client, ids):
        # 新增一件编码恰好为 6204 但品名是“密封圈”的物料，制造编码与型号冲突
        m_conflict = w.Material(code="6204", name="密封圈", spec="Φ20", unit_id=ids["u_ge"], stock=0, price=3, status="active")
        w.db.session.add(m_conflict)
        w.db.session.commit()

        r_ai = client.post(
            "/api/ai/warehouse_assistant",
            json={"request_id": str(uuid4()), "message": "明天发鑫达，6204 轴承 100 套"},
        )
        assert r_ai.status_code == 200
        token = _extract_confirm_token(r_ai.get_json())

        with client.session_transaction() as sess:
            rows = (sess.get("_ai_document_confirmations") or {})[token]["rows"]
        assert len(rows) == 1
        # 不得自动错配为密封圈（6204），应交由人工确认
        assert rows[0]["match_status"] == "unmatched"
        assert rows[0]["material_id"] is None
        assert "多个物料" in rows[0].get("reason", "")
        assert rows[0]["name"] == "轴承" and rows[0]["spec"] == "6204"
        assert float(rows[0]["quantity"]) == 100.0 and rows[0]["unit"] == "套"
