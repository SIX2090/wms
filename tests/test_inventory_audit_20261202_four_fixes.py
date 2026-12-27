# -*- coding: utf-8 -*-
"""2026-12-02 库存管理最终审计 4 类缺陷（A-DIFF-01、C-DEF-01、C-DEF-02、C-DEF-03）及同类回归测试。

覆盖范围：
1. A-DIFF-01 及同类：/adjustment、/check、/after_sale_out、/sales 只读角色列表展示导出按钮、
   隐藏写操作按钮、导出 Excel 与筛选一致，且写接口仍 403 拦截。
2. C-DEF-01：/api/ai/replenishment_suggestions 与 /api/ai/inventory_health 拒权时统一返回
   HTTP 403 + status='error'（无受限业务数据泄露），同时聊天型 /api/ai/chat 保持原有会话协议。
3. C-DEF-02：/ai/warehouse_workbench、/ai/purchase_workbench、/ai/sales_workbench 页面、
   菜单与对应 API 三端授权集合严格一致，无权角色不再看到 200 空壳页。
4. C-DEF-03：ai_feature_rollout_mode='off' 与 'all' 下，/ai/supplier_evaluation、
   /ai/location_recommendation、/ai/demand_forecast 的菜单、页面与 API 门禁严格一致；
   同时独立保留 location_management_enabled 对智能库位推荐菜单的开关条件，且不误伤纯规则页。
"""
from __future__ import annotations

import io
from datetime import date

import openpyxl
import pytest
from bs4 import BeautifulSoup
from werkzeug.security import generate_password_hash

import app as w

ALL_ROLES = (
    "admin",
    "warehouse",
    "purchase",
    "sales",
    "finance",
    "viewer",
    "production",
    "manager",
    "user",
)
READONLY_STOCK_ROLES = ("purchase", "sales", "finance", "viewer", "production", "manager", "user")
XHR = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"}


@pytest.fixture()
def isolated_env(monkeypatch):
    monkeypatch.setitem(w.app.config, "TESTING", True)
    monkeypatch.setitem(w.app.config, "WTF_CSRF_ENABLED", False)
    with w.app.app_context():
        assert w.db.engine.url.database in (None, ":memory:")
        w.db.drop_all()
        w.db.create_all()

        unit = w.Unit(code="U-FIX", name="件")
        wh_a = w.Warehouse(code="WH-FIX-A", name="审计甲仓", status="active", is_default=True)
        wh_b = w.Warehouse(code="WH-FIX-B", name="审计乙仓", status="active", is_default=False)
        w.db.session.add_all([unit, wh_a, wh_b])
        w.db.session.flush()

        mat = w.Material(code="FIX-MAT-01", name="审计物料R&D+1", spec="S1", unit=unit, stock=10, price=5)
        w.db.session.add(mat)
        w.db.session.flush()

        # 建两条不同仓库的盘点单与调整单用于筛选与导出核对
        adj_a = w.AdjustmentOrder(
            adjustment_no="AJ-FIX-A-001",
            adjustment_type="surplus",
            date=date.today(),
            warehouse=wh_a.name,
            status="pending",
            remark="R&D+1",
        )
        adj_b = w.AdjustmentOrder(
            adjustment_no="AJ-FIX-B-001",
            adjustment_type="surplus",
            date=date.today(),
            warehouse=wh_b.name,
            status="pending",
            remark="OTHER",
        )
        w.db.session.add_all([adj_a, adj_b])
        w.db.session.flush()
        w.db.session.add_all([
            w.AdjustmentOrderItem(
                adjustment_order_id=adj_a.id, material_id=mat.id, quantity=2.5,
                reason="盘盈核对",
            ),
            w.AdjustmentOrderItem(
                adjustment_order_id=adj_b.id, material_id=mat.id, quantity=1.0,
                reason="乙仓对照",
            ),
        ])

        chk_a = w.InventoryCheck(
            check_no="CH-FIX-A-001",
            date=date.today(),
            warehouse=wh_a.name,
            status="pending",
            remark="R&D+1",
        )
        chk_b = w.InventoryCheck(
            check_no="CH-FIX-B-001",
            date=date.today(),
            warehouse=wh_b.name,
            status="pending",
            remark="OTHER",
        )
        w.db.session.add_all([chk_a, chk_b])
        w.db.session.flush()
        w.db.session.add_all([
            w.InventoryCheckItem(
                inventory_check_id=chk_a.id, material_id=mat.id, system_stock=10, actual_stock=12.5,
                difference=2.5,
            ),
            w.InventoryCheckItem(
                inventory_check_id=chk_b.id, material_id=mat.id, system_stock=5, actual_stock=5,
                difference=0,
            ),
        ])

        users = {}
        for role in ALL_ROLES:
            u = w.User(
                username=f"u_{role}",
                password_hash="fixture-only",
                role=role,
                must_change_password=False,
            )
            w.db.session.add(u)
            users[role] = u
        w.db.session.commit()
        user_ids = {r: u.id for r, u in users.items()}
        wh_a_id = wh_a.id
        mat_id = mat.id

    def client_for(role: str):
        c = w.app.test_client()
        with c.session_transaction() as sess:
            sess["_user_id"] = str(user_ids[role])
            sess["_fresh"] = True
        return c

    yield {"client_for": client_for, "wh_a_id": wh_a_id, "mat_id": mat_id}

    with w.app.app_context():
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()



def _assert_blocked_workbook(client, path, wh_id):
    query = {"warehouse_id": wh_id, "status": "pending", "search": "R&D+1"}
    web = client.get(path, query_string=query)
    assert web.status_code == 302 and web.location == "/"
    xhr = client.get(path, query_string=query, headers=XHR)
    assert xhr.status_code == 403 and xhr.json["status"] == "error"
    assert "没有权限" in xhr.json["msg"]
    for response in (web, xhr):
        assert "Content-Disposition" not in response.headers
        assert not response.data.startswith(b"PK")
        assert not any(key in response.data for key in (b"AJ-FIX", b"CH-FIX"))


# ------------------------------------------------------------------------------
# 修复包 1：A-DIFF-01 及全仓同类只读列表导出按钮
# ------------------------------------------------------------------------------
@pytest.mark.parametrize("role", ALL_ROLES)
def test_a_diff_01_adjustment_and_check_readonly_export_toolbar(isolated_env, role):
    client = isolated_env["client_for"](role)
    wh_a_id = isolated_env["wh_a_id"]
    can_edit = role in ("admin", "warehouse")
    can_export = role not in ("viewer", "user")

    # 1) 库存调整列表
    adj_resp = client.get(
        "/adjustment",
        query_string={"warehouse_id": wh_a_id, "status": "pending", "search": "R&D+1", "embedded": "1"},
    )
    assert adj_resp.status_code == 200
    adj_soup = BeautifulSoup(adj_resp.get_data(as_text=True), "html.parser")
    adj_export = adj_soup.select_one('.wms-entry-toolbar a[href^="/adjustment/export?"]')
    assert (adj_export is not None) == can_export, f"{role} 在 /adjustment 列表导出按钮与权限不符"
    assert ("wms-read-only-actionbar" in (adj_soup.body.get("class") or [])) == (not can_edit)
    assert bool(adj_soup.select_one('.wms-entry-toolbar a[href="/adjustment/add"]')) == can_edit
    assert bool(adj_soup.select_one("#adjustmentImportFileButton")) == can_edit
    assert bool(adj_soup.select_one('.wms-entry-toolbar button[onclick="batchAdjustmentDelete()"]')) == can_edit

    if can_export:
        # 实际沿页面 href 导出工作簿，核对筛选一致（仅甲仓 AJ-FIX-A-001，不含乙仓）
        exp_adj = client.get(adj_export["href"])
        assert exp_adj.status_code == 200
        wb_adj = openpyxl.load_workbook(io.BytesIO(exp_adj.data))
        adj_text = "\n".join(str(cell) for row in wb_adj.active.iter_rows(values_only=True) for cell in row if cell is not None)
        assert "AJ-FIX-A-001" in adj_text
        assert "AJ-FIX-B-001" not in adj_text
        wb_adj.close()
    else:
        _assert_blocked_workbook(client, "/adjustment/export", wh_a_id)

    # 2) 库存盘点列表
    chk_resp = client.get(
        "/check",
        query_string={"warehouse_id": wh_a_id, "status": "pending", "search": "R&D+1", "embedded": "1"},
    )
    assert chk_resp.status_code == 200
    chk_soup = BeautifulSoup(chk_resp.get_data(as_text=True), "html.parser")
    chk_export = chk_soup.select_one('.wms-entry-toolbar a[href^="/check/export?"]')
    assert (chk_export is not None) == can_export, f"{role} 在 /check 列表导出按钮与权限不符"
    assert ("wms-read-only-actionbar" in (chk_soup.body.get("class") or [])) == (not can_edit)
    assert bool(chk_soup.select_one('.wms-entry-toolbar button[data-bs-target="#addModal"]')) == can_edit
    assert bool(chk_soup.select_one("#checkImportFileButton")) == can_edit
    assert bool(chk_soup.select_one(".wms-entry-toolbar #batchDeleteBtn")) == can_edit

    if can_export:
        exp_chk = client.get(chk_export["href"])
        assert exp_chk.status_code == 200
        wb_chk = openpyxl.load_workbook(io.BytesIO(exp_chk.data))
        chk_text = "\n".join(str(cell) for row in wb_chk.active.iter_rows(values_only=True) for cell in row if cell is not None)
        assert "CH-FIX-A-001" in chk_text
        assert "CH-FIX-B-001" not in chk_text
        wb_chk.close()
    else:
        _assert_blocked_workbook(client, "/check/export", wh_a_id)

    # 3) 只读角色写接口仍被 403 拒绝且单据/库存零变动
    if not can_edit:
        assert client.post("/adjustment/add", json={}, headers=XHR).status_code == 403
        assert client.post("/check/save_table", json={}, headers=XHR).status_code == 403


@pytest.mark.parametrize("role", ("finance", "viewer", "production", "user"))
def test_a_diff_01_sibling_after_sale_and_sales_order_export_visible(isolated_env, role):
    """只读入口按各自导出的后台权限显示，禁止显示写按钮。"""
    client = isolated_env["client_for"](role)

    aso = BeautifulSoup(client.get("/after_sale_out?embedded=1").get_data(as_text=True), "html.parser")
    assert aso.select_one('.wms-entry-toolbar a[href^="/after_sale_out/export?"]') is not None
    assert aso.select_one('.wms-entry-toolbar a[href="/after_sale_out/add"]') is None

    so = BeautifulSoup(client.get("/sales?embedded=1").get_data(as_text=True), "html.parser")
    export_link = so.select_one('.wms-entry-toolbar a[href^="/sales/export?"]')
    if role == 'finance':
        assert export_link is not None
        assert client.get(export_link["href"]).data.startswith(b"PK")
    else:
        assert export_link is None
        assert client.get('/sales/export', headers=XHR).status_code == 403
    assert so.select_one('.wms-entry-toolbar a[href="/sales/add"]') is None


# ------------------------------------------------------------------------------
# 修复包 2：C-DEF-01 结构化 AI API 拒权统一返 403 + 保留聊天协议
# ------------------------------------------------------------------------------
@pytest.mark.parametrize("endpoint", ("/api/ai/replenishment_suggestions", "/api/ai/inventory_health"))
@pytest.mark.parametrize("role", ("sales", "viewer", "production", "manager", "user", "finance"))
def test_c_def_01_structured_ai_endpoints_return_403_error(isolated_env, endpoint, role):
    with w.app.app_context():
        w.set_system_setting("ai_feature_rollout_mode", "all")
        w.db.session.commit()
    client = isolated_env["client_for"](role)
    resp = client.post(endpoint, json={})
    assert resp.status_code == 403, f"{role} POST {endpoint} -> {resp.status_code}: {resp.get_data(as_text=True)}"
    body = resp.get_json() or {}
    assert body.get("status") == "error", body
    assert "FIX-MAT-01" not in str(body)


@pytest.mark.parametrize("endpoint", ("/api/ai/replenishment_suggestions", "/api/ai/inventory_health"))
@pytest.mark.parametrize("role", ("warehouse", "purchase"))
def test_c_def_01_rollout_off_blocks_with_403_and_all_allows_200(isolated_env, endpoint, role):
    client = isolated_env["client_for"](role)

    with w.app.app_context():
        w.set_system_setting("ai_feature_rollout_mode", "off")
        w.db.session.commit()
    r_off = client.post(endpoint, json={})
    assert r_off.status_code == 403
    assert (r_off.get_json() or {}).get("status") == "error"

    with w.app.app_context():
        w.set_system_setting("ai_feature_rollout_mode", "all")
        w.db.session.commit()
    r_all = client.post(endpoint, json={})
    assert r_all.status_code == 200
    assert (r_all.get_json() or {}).get("status") == "success"


def test_c_def_01_chat_handler_keeps_conversational_protocol(isolated_env):
    """聊天型能力处理器 _ai_replenishment_planning_response 保持原有 HTTP 200 会话拒权契约。"""
    client = isolated_env["client_for"]("sales")
    with w.app.app_context():
        w.set_system_setting("ai_feature_rollout_mode", "all")
        w.db.session.commit()
    resp = client.post(
        "/api/ai/warehouse_assistant",
        json={
            "request_id": "fix-verify-chat-001",
            "message": "补货建议",
            "history": [],
            "page_url": "/stock_query",
        },
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json() or {}
    assert body.get("status") == "success"
    assert "权限" in str(body.get("reply", ""))


# ------------------------------------------------------------------------------
# 修复包 3：C-DEF-02 全部 AI 工作台（仓库/采购/销售）页面 + API + 菜单三端一致
# ------------------------------------------------------------------------------
WORKBENCHES = [
    ("/ai/warehouse_workbench", "/api/ai/warehouse_workbench", {"admin", "warehouse"}),
    ("/ai/purchase_workbench", "/api/ai/purchase_followup_workbench", {"admin", "purchase", "warehouse"}),
    ("/ai/sales_workbench", "/api/ai/sales_followup_workbench", {"admin", "sales", "warehouse"}),
]


@pytest.mark.parametrize("page_url,api_url,allowed_roles", WORKBENCHES)
@pytest.mark.parametrize("role", ALL_ROLES)
def test_c_def_02_workbenches_page_api_and_menu_aligned(isolated_env, page_url, api_url, allowed_roles, role):
    with w.app.app_context():
        w.set_system_setting("ai_feature_rollout_mode", "all")
        w.db.session.commit()
    client = isolated_env["client_for"](role)
    allowed = role in allowed_roles

    # 页面 HTML 访问与 JSON/XHR 访问
    page_html = client.get(page_url)
    page_xhr = client.get(page_url, headers=XHR)
    api_resp = client.get(api_url)

    if allowed:
        assert page_html.status_code == 200, f"{role} GET {page_url} -> {page_html.status_code}"
        assert api_resp.status_code == 200, f"{role} GET {api_url} -> {api_resp.status_code}"
        assert (api_resp.get_json() or {}).get("status") == "success"
    else:
        assert page_html.status_code in (302, 403), f"{role} GET {page_url} 不应 200 空壳，实际 {page_html.status_code}"
        assert page_xhr.status_code == 403, f"{role} XHR GET {page_url} -> {page_xhr.status_code}"
        assert api_resp.status_code == 403, f"{role} GET {api_url} -> {api_resp.status_code}"

    # 菜单可见性与授权一致（通过首页/任意允许页渲染 base.html 检查）
    home = client.get("/")
    if home.status_code == 200:
        links = {a.get("href") for a in BeautifulSoup(home.get_data(as_text=True), "html.parser").select("a[href]")}
        assert (page_url in links) == allowed, f"{role} 菜单中 {page_url} 可见性与授权({allowed})不一致"


# ------------------------------------------------------------------------------
# 修复包 4：C-DEF-03 AI 灰度关闭时，菜单、页面与 API 门禁三端统一 + 库位开关独立保留
# ------------------------------------------------------------------------------
GATED_AI_PAGES = [
    ("/ai/supplier_evaluation", "/api/ai/supplier_evaluation", {"admin", "warehouse", "purchase"}),
    ("/ai/location_recommendation", "/api/ai/recommend_location", {"admin", "warehouse"}),
    ("/ai/demand_forecast", "/api/ai/demand_forecast", {"admin", "warehouse", "purchase"}),
]


@pytest.mark.parametrize("mode", ("off", "all"))
@pytest.mark.parametrize("role", ("admin", "warehouse", "purchase"))
def test_c_def_03_rollout_gate_aligned_across_menu_page_and_api(isolated_env, mode, role):
    with w.app.app_context():
        w.set_system_setting("ai_feature_rollout_mode", mode)
        w.set_system_setting("location_management_enabled", "1")
        w.db.session.commit()

    client = isolated_env["client_for"](role)
    home_links = {
        a.get("href")
        for a in BeautifulSoup(client.get("/").get_data(as_text=True), "html.parser").select("a[href]")
    }

    for page_url, api_url, allowed_roles in GATED_AI_PAGES:
        should_allow = (role == "admin") or (mode == "all" and role in allowed_roles)
        page_html = client.get(page_url)
        page_xhr = client.get(page_url, headers=XHR)
        api_resp = client.post(api_url, json={})

        if should_allow:
            assert page_html.status_code == 200, f"{mode}/{role} GET {page_url} -> {page_html.status_code}"
            assert api_resp.status_code == 200, f"{mode}/{role} POST {api_url} -> {api_resp.status_code}"
            if role in ("admin", "warehouse"):
                assert page_url in home_links, f"{mode}/{role} 菜单应显示 {page_url}"
        else:
            assert page_html.status_code in (302, 403), f"{mode}/{role} GET {page_url} 应被拦，实际 {page_html.status_code}"
            assert page_xhr.status_code == 403, f"{mode}/{role} XHR GET {page_url} -> {page_xhr.status_code}"
            assert api_resp.status_code == 403, f"{mode}/{role} POST {api_url} -> {api_resp.status_code}"
            assert page_url not in home_links, f"{mode}/{role} 菜单不应显示 {page_url}"


def test_c_def_03_location_recommendation_keeps_location_toggle_and_live_pages_unaffected(isolated_env):
    """库位管理关闭时，即使灰度为 all 且为 admin/warehouse，菜单仍隐藏库位推荐；规则页不受灰度误伤。"""
    with w.app.app_context():
        w.set_system_setting("ai_feature_rollout_mode", "all")
        w.set_system_setting("location_management_enabled", "0")
        w.db.session.commit()

    for role in ("admin", "warehouse"):
        client = isolated_env["client_for"](role)
        links = {
            a.get("href")
            for a in BeautifulSoup(client.get("/").get_data(as_text=True), "html.parser").select("a[href]")
        }
        assert "/ai/location_recommendation" not in links
        assert "/ai/supplier_evaluation" in links
        assert "/ai/demand_forecast" in links

    # 灰度关闭时，纯规则页 /ai/replenishment_live、/ai/inventory_health_live 仍对仓管可用
    with w.app.app_context():
        w.set_system_setting("ai_feature_rollout_mode", "off")
        w.db.session.commit()
    wh_client = isolated_env["client_for"]("warehouse")
    assert wh_client.get("/ai/replenishment_live").status_code == 200
    assert wh_client.get("/ai/inventory_health_live").status_code == 200
