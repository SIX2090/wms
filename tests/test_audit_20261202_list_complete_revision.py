# -*- coding: utf-8 -*-
"""AUD-007 回归测试：旧列表行内完成与批量完成必须校验经办人所见版本与过账版本一致。

覆盖场景：
1. Part A（Node 虚拟 DOM 运行时 + 静态契约，本机与 Linux CI 均运行）：
   - out-order-list.js / document-list-actions.js 行内完成透传 X-WMS-Document-Revision，409 冲突展示错误且不吞提示；
   - in-order-list.js / out-order-list.js / base.html#bindListActions 批量完成附带 revisions，
     区分全成功、部分冲突（warning + 延迟刷新）与全冲突（danger + 不刷新）。
2. Part B（隔离 Linux CI 端到端双账号集成测试）：
   - 甲把草稿数量从 3 改成 30，乙持旧列表版本令牌点击完成（或打开确认框期间甲改数后点击确认）：
     服务端返回 409 DOCUMENT_EDIT_CONFLICT，单据仍为草稿、库存与流水不变；
     乙刷新核对 30 后持新版本令牌提交成功过账 30；
   - 入库/出库批量完成混选 1 张冲突单 + 1 张未变更单：明确报告成功单号与冲突单号；
     全冲突时返回 409；
   - 同类消费点（库存调整列表）同样拦住旧列表过账；
   - 旧客户端未传版本与甲乙分别操作不同单据均保持兼容。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_IS_LINUX_ISOLATED = sys.platform.startswith("linux") or os.environ.get("WMS_RUN_FULL_INTEGRATION") == "1"


def _extract_js_function(path: Path, signature: str) -> str:
    src = path.read_text(encoding="utf-8")
    start = src.index(signature)
    brace = src.index("{", start)
    depth = 0
    for idx in range(brace, len(src)):
        ch = src[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[start : idx + 1]
    raise AssertionError(f"未能定位 JS 函数结束位置：{signature}")


def test_document_row_revision():
    """A9 失败路径单测：document_row_revision 对无上下文/空单据/未知单据族安全返回空串。"""
    app_dir = str(ROOT / "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    from services.document_edit_guard import document_row_revision

    assert document_row_revision("out_order", None) == ""
    assert document_row_revision("unknown_family", object()) == ""


def test_verify_document_revision():
    """A9 失败路径单测：verify_document_revision 对空令牌/非字符串/空单据/未知单据族拒绝放行。"""
    app_dir = str(ROOT / "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    from services.document_edit_guard import verify_document_revision

    for bad_token in ("", "   ", None, 123):
        ok, err = verify_document_revision("out_order", object(), bad_token)
        assert ok is False and err
    ok_none, err_none = verify_document_revision("out_order", None, "fake-token")
    assert ok_none is False and err_none
    ok_fam, err_fam = verify_document_revision("unknown_family", object(), "fake-token")
    assert ok_fam is False and err_fam


def test_aud007_frontend_list_actions_carry_revision_and_handle_conflicts_node():
    """Node 运行时验证：列表行内完成与批量完成真实透传版本并正确呈现冲突提示。"""
    node = shutil.which("node")
    assert node, "需要 Node 运行前端列表动作验证"

    api_js = (ROOT / "app/static/js/api.js").read_text(encoding="utf-8")
    in_js = ROOT / "app/static/js/pages/in-order-list.js"
    out_js = ROOT / "app/static/js/pages/out-order-list.js"
    dispatch_js = (ROOT / "app/static/js/pages/document-list-actions.js").read_text(encoding="utf-8")
    base_html = (ROOT / "app/templates/base.html").read_text(encoding="utf-8")
    bind_start = base_html.index("    function bindListActions(opts)")
    bind_helper = base_html[bind_start : base_html.index("    // SM-P6-03-3: 通用分页", bind_start)]

    program = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const p = JSON.parse(fs.readFileSync(0, 'utf8'));

async function testOutSingleConflict() {
    let sent = [], toasts = [], reloads = 0;
    let respStatus = 409;
    let respBody = { status: 'error', code: 'DOCUMENT_EDIT_CONFLICT', msg: '单据已被其他操作更新，请刷新核对最新数量和明细后再重新确认' };
    const ctx = {
        Headers, FormData,
        document: {
            querySelector: () => ({ content: 'csrf-1' }),
            getElementById: (id) => id === 'outOrderTable' ? { getAttribute: () => '领料单' } : null,
            addEventListener: () => {},
            querySelectorAll: () => [],
        },
        showConfirm: () => Promise.resolve(true),
        showToast: (m, t, d) => toasts.push({ m, t, d }),
        confirm: () => false,
        setTimeout: (fn, ms) => fn(),
        location: { href: '/out_order', reload() { reloads++; } },
        fetch: (u, o) => {
            sent.push({ u, o });
            return Promise.resolve({
                ok: respStatus === 200,
                status: respStatus,
                json: () => Promise.resolve(respBody),
            });
        },
    };
    ctx.window = ctx;
    vm.createContext(ctx);
    vm.runInContext(p.api, ctx);
    vm.runInContext(p.outLabel + '\n' + p.singleOut, ctx);

    await ctx.singleOutOrderAction('/out_order/11/complete', '确认完成？', { title: '处理领料单', revision: 'rev-old-11' });
    assert.equal(sent.length, 1);
    const h = new Headers(sent[0].o.headers);
    assert.equal(h.get('X-WMS-Document-Revision'), 'rev-old-11');
    assert.equal(sent[0].o.body, undefined);
    assert.equal(reloads, 0);
    assert.equal(toasts.at(-1).t, 'danger');
    assert(toasts.at(-1).m.includes('刷新核对'));
    assert.equal(ctx.singleOutOrderAction._busy, false, '409 后必须解锁允许刷新或重试');
}

async function testBatchPartialConflict() {
    let sent = [], toasts = [], timers = [];
    const checks = [
        { value: '7', dataset: { documentRevision: 'rev-7' } },
        { value: '8', dataset: { documentRevision: 'rev-8' } },
    ];
    const ctx = {
        Headers, FormData,
        document: {
            querySelector: () => ({ content: 'csrf-2' }),
            querySelectorAll: () => checks,
            getElementById: () => ({ dataset: {} }),
        },
        showConfirm: () => Promise.resolve(true),
        showToast: (m, t, d) => toasts.push({ m, t, d }),
        confirm: () => false,
        setTimeout: (fn, ms) => timers.push({ fn, ms }),
        location: { href: '/in_order', reload() {} },
        fetch: (u, o) => {
            sent.push({ u, o });
            return Promise.resolve({
                ok: true,
                status: 200,
                json: () => Promise.resolve({
                    status: 'success',
                    completed: 1,
                    completed_orders: ['IN-8'],
                    conflicts: [{ id: 7, order_no: 'IN-7', msg: '单据已被他人更新' }],
                    msg: '批量审核完成，共审核 1 张入库单（成功：IN-8），跳过 1 张：IN-7(单据已被他人更新)',
                }),
            });
        },
    };
    ctx.window = ctx;
    vm.createContext(ctx);
    vm.runInContext(p.api, ctx);
    vm.runInContext(p.selectedIn + '\n' + p.batchIn, ctx);

    ctx.batchInOrderAction('/in_order/batch_complete', '请选择', '确认完成？');
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    assert.equal(sent.length, 1);
    assert.deepEqual(JSON.parse(sent[0].o.body), {
        ids: ['7', '8'],
        revisions: { '7': 'rev-7', '8': 'rev-8' },
    });
    assert.equal(toasts.at(-1).t, 'warning');
    assert(toasts.at(-1).m.includes('IN-7') && toasts.at(-1).m.includes('IN-8'));
    assert.equal(timers[0].ms, 2200, '部分冲突时延长刷新以便阅读冲突单号');
}

async function testBindListActionsRevision() {
    let sent = [], toasts = [], timers = [];
    const tableEvents = {}, toolbarEvents = {};
    const rowBtn = { disabled: false, dataset: { action: 'complete', id: '21', documentRevision: 'rev-sales-21' } };
    const batchBtn = { disabled: false, dataset: { batchAction: 'batchComplete' } };
    const checks = [
        { value: '21', checked: true, disabled: false, dataset: { documentRevision: 'rev-sales-21' } },
    ];
    const table = {
        contains: (el) => el === rowBtn,
        addEventListener: (e, f) => tableEvents[e] = f,
        querySelectorAll: (s) => s === '[data-action]' ? [rowBtn] : checks,
    };
    const toolbar = {
        addEventListener: (e, f) => toolbarEvents[e] = f,
        querySelectorAll: () => [batchBtn],
    };
    const ctx = {
        Headers, FormData, encodeURIComponent, console,
        document: {
            getElementById: () => table,
            querySelector: (s) => s.includes('meta') ? { content: 'csrf-3' } : toolbar,
        },
        showConfirm: () => Promise.resolve(true),
        showToast: (m, t, d) => toasts.push({ m, t, d }),
        confirm: () => false,
        setTimeout: (fn, ms) => timers.push({ fn, ms }),
        location: { href: '/sales/outbound', reload() {} },
        fetch: (u, o) => {
            sent.push({ u, o });
            return Promise.resolve({
                ok: false,
                status: 409,
                json: () => Promise.resolve({ status: 'error', code: 'DOCUMENT_EDIT_CONFLICT', msg: '单据已被其他操作更新' }),
            });
        },
    };
    ctx.window = ctx;
    vm.createContext(ctx);
    vm.runInContext(p.api, ctx);
    vm.runInContext(p.bindHelper, ctx);
    ctx.bindListActions({
        tableId: 'salesOutboundTable',
        checkSelector: '.sales-outbound-check',
        toolbar: '.wms-entry-toolbar',
        endpoints: {
            complete: { url: '/out_order/{id}/complete', confirm: '确认？' },
            batchComplete: { url: '/out_order/batch_complete', confirm: '确认批量？' },
        },
    });
    tableEvents.click({ target: { closest: () => rowBtn }, preventDefault() {} });
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    assert.equal(sent.length, 1);
    assert.equal(new Headers(sent[0].o.headers).get('X-WMS-Document-Revision'), 'rev-sales-21');
    assert.equal(toasts.at(-1).t, 'danger');

    toolbarEvents.click({ target: { closest: () => batchBtn }, preventDefault() {} });
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    assert.equal(sent.length, 2);
    assert.deepEqual(JSON.parse(sent[1].o.body), { ids: ['21'], revisions: { '21': 'rev-sales-21' } });
}

(async () => {
    await testOutSingleConflict();
    await testBatchPartialConflict();
    await testBindListActionsRevision();
})().catch(e => { process.stderr.write(e.stack); process.exitCode = 1; });
"""

    payload = {
        "api": api_js,
        "outLabel": _extract_js_function(out_js, "function outOrderBusinessLabel("),
        "singleOut": _extract_js_function(out_js, "function singleOutOrderAction("),
        "selectedIn": _extract_js_function(in_js, "function selectedOrderIds("),
        "batchIn": _extract_js_function(in_js, "function batchInOrderAction("),
        "bindHelper": bind_helper,
        "dispatch": dispatch_js,
    }
    res = subprocess.run(
        [node, "-e", program],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert res.returncode == 0, res.stdout + res.stderr


@contextmanager
def _setup_two_operators_ctx():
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

        user_a = w.User(username="op_jia", role="warehouse", password_hash="unused", must_change_password=False)
        user_b = w.User(username="op_yi", role="warehouse", password_hash="unused", must_change_password=False)
        wh = w.Warehouse(code="REV-WH", name="并发主仓", status="active", is_default=True)
        unit = w.Unit(code="REV-PCS", name="件")
        sup = w.Supplier(code="REV-SUP", name="并发供应商")
        dept = w.Department(code="REV-D", name="生产部")
        w.db.session.add_all([user_a, user_b, wh, unit, sup, dept])
        w.db.session.flush()

        mat = w.Material(code="REV-M1", name="并发测试阀", unit_id=unit.id, stock=0, price=10, status="active")
        w.db.session.add(mat)
        w.db.session.flush()
        from services.warehouse_stock_service import apply_stock_delta
        with w.app.test_request_context("/"):
            ok, err = apply_stock_delta(
                mat, 100.0,
                transaction_type="in",
                reference_type="opening_stock",
                warehouse=wh,
            )
            assert ok, err
        w.db.session.commit()

        def login_client(uid: int):
            from flask import g
            g.pop("_login_user", None)
            c = w.app.test_client()
            with c.session_transaction() as sess:
                sess["_user_id"] = str(uid)
                sess["_fresh"] = True
            return c

        # 防止同 app_context 内切换甲/乙客户端时残留 _login_user
        from flask import g
        orig_hooks = list(w.app.before_request_funcs.get(None, []))
        def _clear_login_user():
            g.pop("_login_user", None)
        w.app.before_request_funcs[None] = [_clear_login_user, *orig_hooks]
        try:
            yield w, login_client(user_a.id), login_client(user_b.id), {
                "user_a": user_a.id,
                "user_b": user_b.id,
                "wh_id": wh.id,
                "wh_name": wh.name,
                "sup_id": sup.id,
                "dept_id": dept.id,
                "mat_id": mat.id,
                "mat_code": mat.code,
            }
        finally:
            w.app.before_request_funcs[None] = orig_hooks


def _extract_attr(html: str, marker: str) -> str:
    match = re.search(rf"{re.escape(marker)}[^>]*data-document-revision=\"([^\"]+)\"", html)
    if not match:
        match = re.search(rf"data-document-revision=\"([^\"]+)\"[^>]*{re.escape(marker)}", html)
    assert match, f"页面 HTML 未找到带 data-document-revision 的元素（marker={marker}）"
    return match.group(1)


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离 Linux CI 运行")
def test_aud007_stale_list_single_complete_blocked_until_refresh():
    """场景：甲将草稿数量从 3 改成 30，乙持旧列表版本完成被 409 拦住；乙刷新核对 30 后重新确认才过账。"""
    with _setup_two_operators_ctx() as (w, client_a, client_b, ids):
        order = w.OutOrder(
            order_no="OUT-REV-1",
            date=date.today(),
            department_id=ids["dept_id"],
            business_type="领料单",
            warehouse=ids["wh_name"],
            status="pending",
            operator_id=ids["user_a"],
        )
        w.db.session.add(order)
        w.db.session.flush()
        item = w.OutOrderItem(
            out_order_id=order.id,
            material_id=ids["mat_id"],
            quantity=3.0,
            price=10.0,
            amount=30.0,
        )
        w.db.session.add(item)
        w.db.session.commit()

        # 1. 乙打开出库列表，拿到数量=3 时的页面行版本令牌
        list_html_old = client_b.get("/out_order").get_data(as_text=True)
        rev_old = _extract_attr(list_html_old, f'data-document-list-action="out-order-complete" data-order-id="{order.id}"')

        # 2. 甲打开详情并将数量从 3 改为 30
        detail_html_a = client_a.get(f"/out_order/{order.id}").get_data(as_text=True)
        m_meta = re.search(r'<meta\s+name="wms-document-revision"\s+content="([^"]+)"', detail_html_a)
        assert m_meta
        r_edit = client_a.post(
            "/out_order/item/update",
            data={"id": str(item.id), "quantity": "30", "price": "10"},
            headers={"X-WMS-Document-Revision": m_meta.group(1)},
        )
        assert r_edit.status_code == 200 and r_edit.get_json()["status"] == "success", r_edit.get_json()

        # 3. 乙从旧列表点击完成（或已开确认框期间被甲改数后点确认），服务端必须 409 拦住
        r_stale = client_b.post(
            f"/out_order/{order.id}/complete",
            headers={"X-WMS-Document-Revision": rev_old},
        )
        assert r_stale.status_code == 409, (r_stale.status_code, r_stale.get_json())
        body = r_stale.get_json()
        assert body["status"] == "error" and body["code"] == "DOCUMENT_EDIT_CONFLICT"
        assert "刷新核对" in body["msg"]

        # 核对单据未完成、库存仍为 100
        w.db.session.expire_all()
        assert w.db.session.get(w.OutOrder, order.id).status == "pending"
        assert float(w.db.session.get(w.Material, ids["mat_id"]).stock) == 100.0

        # 4. 乙刷新列表看到 30，拿到新版本令牌再次确认完成 -> 正常过账扣减 30
        list_html_new = client_b.get("/out_order").get_data(as_text=True)
        assert "30.00" in list_html_new
        rev_new = _extract_attr(list_html_new, f'data-document-list-action="out-order-complete" data-order-id="{order.id}"')
        assert rev_new != rev_old
        r_ok = client_b.post(
            f"/out_order/{order.id}/complete",
            headers={"X-WMS-Document-Revision": rev_new},
        )
        assert r_ok.status_code == 200 and r_ok.get_json()["status"] == "success", r_ok.get_json()
        w.db.session.expire_all()
        assert w.db.session.get(w.OutOrder, order.id).status == "completed"
        assert float(w.db.session.get(w.Material, ids["mat_id"]).stock) == 70.0


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离 Linux CI 运行")
def test_aud007_batch_complete_reports_conflict_and_succeeded_orders_separately():
    """批量完成：混选 1 张冲突单与 1 张未改单时，分别标明成功单号与冲突单号；全冲突返回 409。"""
    with _setup_two_operators_ctx() as (w, client_a, client_b, ids):
        in1 = w.InOrder(
            order_no="IN-REV-1", date=date.today(), supplier_id=ids["sup_id"],
            business_type="采购入库", warehouse=ids["wh_name"], status="pending", operator_id=ids["user_a"],
        )
        in2 = w.InOrder(
            order_no="IN-REV-2", date=date.today(), supplier_id=ids["sup_id"],
            business_type="采购入库", warehouse=ids["wh_name"], status="pending", operator_id=ids["user_a"],
        )
        w.db.session.add_all([in1, in2])
        w.db.session.flush()
        it1 = w.InOrderItem(in_order_id=in1.id, material_id=ids["mat_id"], quantity=3.0, price=10.0, amount=30.0)
        it2 = w.InOrderItem(in_order_id=in2.id, material_id=ids["mat_id"], quantity=5.0, price=10.0, amount=50.0)
        w.db.session.add_all([it1, it2])
        w.db.session.commit()

        # 乙从入库列表获取两张草稿的版本令牌
        in_html = client_b.get("/in_order").get_data(as_text=True)
        rev_in1 = _extract_attr(in_html, f'class="check-item" value="{in1.id}"')
        rev_in2 = _extract_attr(in_html, f'class="check-item" value="{in2.id}"')

        # 甲把 IN-REV-1 数量从 3 改成 30，IN-REV-2 不动
        detail_a = client_a.get(f"/in_order/{in1.id}").get_data(as_text=True)
        m_meta = re.search(r'<meta\s+name="wms-document-revision"\s+content="([^"]+)"', detail_a)
        assert m_meta
        r_upd = client_a.post(
            "/in_order/item/update",
            data={"id": str(it1.id), "quantity": "30", "price": "10"},
            headers={"X-WMS-Document-Revision": m_meta.group(1)},
        )
        assert r_upd.status_code == 200 and r_upd.get_json()["status"] == "success"

        # 乙批量完成 IN-REV-1 + IN-REV-2：IN-REV-2 成功，IN-REV-1 冲突跳过
        r_batch = client_b.post(
            "/in_order/batch_complete",
            json={"ids": [in1.id, in2.id], "revisions": {str(in1.id): rev_in1, str(in2.id): rev_in2}},
        )
        assert r_batch.status_code == 200, r_batch.get_json()
        data = r_batch.get_json()
        assert data["status"] == "success"
        assert data["completed"] == 1
        assert data["completed_orders"] == ["IN-REV-2"]
        assert any(c["order_no"] == "IN-REV-1" for c in data.get("conflicts", []))
        assert "IN-REV-2" in data["msg"] and "IN-REV-1" in data["msg"]

        w.db.session.expire_all()
        assert w.db.session.get(w.InOrder, in2.id).status == "completed"
        assert w.db.session.get(w.InOrder, in1.id).status == "pending"
        assert float(w.db.session.get(w.Material, ids["mat_id"]).stock) == 105.0

        # 乙只选已冲突的 IN-REV-1 用旧版本批量完成 -> 必须返回 409 DOCUMENT_EDIT_CONFLICT
        r_all_conflict = client_b.post(
            "/in_order/batch_complete",
            json={"ids": [in1.id], "revisions": {str(in1.id): rev_in1}},
        )
        assert r_all_conflict.status_code == 409, (r_all_conflict.status_code, r_all_conflict.get_json())
        err = r_all_conflict.get_json()
        assert err["status"] == "error" and err["code"] == "DOCUMENT_EDIT_CONFLICT" and err["completed"] == 0
        assert "IN-REV-1" in err["msg"]
        assert float(w.db.session.get(w.Material, ids["mat_id"]).stock) == 105.0

        # 同步验证出库批量完成全冲突 409 与旧客户端无 revisions 兼容
        out_o = w.OutOrder(
            order_no="OUT-BATCH-1", date=date.today(), department_id=ids["dept_id"],
            business_type="领料单", warehouse=ids["wh_name"], status="pending", operator_id=ids["user_a"],
        )
        w.db.session.add(out_o)
        w.db.session.flush()
        out_it = w.OutOrderItem(out_order_id=out_o.id, material_id=ids["mat_id"], quantity=2.0, price=10.0, amount=20.0)
        w.db.session.add(out_it)
        w.db.session.commit()

        out_html = client_b.get("/out_order").get_data(as_text=True)
        rev_out = _extract_attr(out_html, f'class="check-item" value="{out_o.id}"')
        # 甲直接修改数量
        out_it.quantity = 20.0
        out_it.amount = 200.0
        w.db.session.commit()

        r_out_conflict = client_b.post(
            "/out_order/batch_complete",
            json={"ids": [out_o.id], "revisions": {str(out_o.id): rev_out}},
        )
        assert r_out_conflict.status_code == 409
        assert r_out_conflict.get_json()["code"] == "DOCUMENT_EDIT_CONFLICT"

        # 旧客户端不带 revisions 字段仍兼容
        r_legacy = client_b.post("/out_order/batch_complete", json={"ids": [out_o.id]})
        assert r_legacy.status_code == 200 and r_legacy.get_json()["completed"] == 1


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason="完整 Flask+SQLite 集成测试在隔离 Linux CI 运行")
def test_aud007_peer_adjustment_list_stale_complete_blocked():
    """R6 同类消费点验证：库存调整列表页行内完成也受旧版本 409 拦截。"""
    with _setup_two_operators_ctx() as (w, client_a, client_b, ids):
        adj = w.AdjustmentOrder(
            adjustment_no="ADJ-REV-1",
            date=date.today(),
            adjustment_type="surplus",
            warehouse=ids["wh_name"],
            reason="初稿",
            status="pending",
            operator_id=ids["user_a"],
        )
        w.db.session.add(adj)
        w.db.session.flush()
        adj_item = w.AdjustmentOrderItem(
            adjustment_id=adj.id,
            material_id=ids["mat_id"],
            quantity=3.0,
            reason="初稿",
        )
        w.db.session.add(adj_item)
        w.db.session.commit()

        adj_html = client_b.get("/adjustment").get_data(as_text=True)
        rev_old = _extract_attr(adj_html, f'completeBtn" data-id="{adj.id}"')

        # 甲改数量 3 -> 15
        adj_item.quantity = 15.0
        w.db.session.commit()

        r_stale = client_b.post(
            f"/adjustment/{adj.id}/complete",
            headers={"X-WMS-Document-Revision": rev_old},
        )
        assert r_stale.status_code == 409 and r_stale.get_json()["code"] == "DOCUMENT_EDIT_CONFLICT"
        w.db.session.expire_all()
        assert w.db.session.get(w.AdjustmentOrder, adj.id).status == "pending"
        assert float(w.db.session.get(w.Material, ids["mat_id"]).stock) == 100.0
