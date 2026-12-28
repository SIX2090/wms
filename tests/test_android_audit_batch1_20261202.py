# -*- coding: utf-8 -*-
"""Android 专项审计第一批修复回归测试（AND-DEF-01 / AND-DEF-03 + 打印基线定位）。

覆盖：
1. Part A（Node 虚拟 DOM 运行时 + Android/模板静态契约，无需数据库）：
   - mobile_scan.html 的 draftCard / confirmDraft：
     a) 列表加载后把 document_revision 绑定到确认按钮；
     b) 弹窗打开前已锁定旧版本，即使弹窗打开后服务端单据被他人改为 30，
        点击确认仍带回弹窗前所见的旧版本，绝不静默覆盖；
     c) 服务端返回 409 DOCUMENT_EDIT_CONFLICT 时，清掉旧 requestId、弹出明确重核提示并自动刷新草稿列表；
   - Android 原生 NavGraph.kt / HomeScreen.kt / OfflineQueueManager.kt 权限收口与 403 停重试契约。
2. Part B（隔离端到端集成，LPAC/Linux CI 运行）：
   - AND-DEF-01：production 调用 POST /api/outbound/preflight 与 POST /api/outbound 均返回 403，
     核对单据数、A 仓库余额、库存流水均零变动；仓管正常扫码出库仍返 200 且只扣一次；
   - AND-DEF-03：手机网页确认草稿（入库 & 出库）：
     a) 乙通过列表拿到数量=3 的 document_revision → 甲在电脑把数量改成 30 → 乙旧页提交返 409，
        单据仍为 pending、库存与流水零变动；
     b) 模拟“确认框打开后才改数”：先取到弹窗前旧 revision，再改数，点击确认携带旧 revision 仍返 409；
     c) 乙刷新拿新 revision 后提交返 200，准确按 30 过账；
     d) 空串/伪造/他人账号的 document_revision 均返 409 拒绝；
   - 打印队列：只测合成内存库的入库确认，核对允许、设置关闭及外部操作暂停三种状态。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _extract_js_script_block(html: str, marker: str) -> str:
    idx = html.index(marker)
    start = html.rindex("<script>", 0, idx) + len("<script>")
    end = html.index("</script>", idx)
    return html[start:end]


def test_and_def_03_mobile_scan_confirm_carries_locked_revision_and_handles_409_node():
    """Node 运行时验证：确认草稿锁定弹窗前版本（弹窗打开期间改数仍带旧版），409 时提示并刷新。"""
    node = shutil.which("node")
    assert node, "需要 Node 运行手机网页确认草稿前端脚本验证"

    html = (ROOT / "app/templates/mobile_scan.html").read_text(encoding="utf-8")
    api_js = (ROOT / "app/static/js/api.js").read_text(encoding="utf-8")
    confirm_script = _extract_js_script_block(html, "var confirmPanel = document.getElementById('confirmPanel');")

    program = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const payload = JSON.parse(fs.readFileSync(0, 'utf8'));

function parseButtonsFromHtml(html) {
    const buttons = [];
    const re = /<button[^>]*data-confirm="1"[^>]*>/g;
    let m;
    while ((m = re.exec(html)) !== null) {
        const tag = m[0];
        const attr = (name) => {
            const mm = new RegExp(name + '="([^"]*)"').exec(tag);
            return mm ? mm[1] : undefined;
        };
        const btn = {
            disabled: false,
            innerHTML: '',
            dataset: {
                confirm: attr('data-confirm'),
                type: attr('data-type'),
                id: attr('data-id'),
                revision: attr('data-revision'),
            },
            _listeners: {},
            addEventListener(ev, fn) { this._listeners[ev] = fn; },
            click() { if (this._listeners.click) return this._listeners.click(); },
        };
        buttons.push(btn);
    }
    return buttons;
}

async function main() {
    let phase = 'initial'; // initial -> edited_during_dialog -> refreshed
    let loadInCount = 0;
    let postCalls = [];
    let toasts = [];
    let currentButtons = [];

    const listEl = {
        _html: '',
        set innerHTML(v) { this._html = v; currentButtons = parseButtonsFromHtml(v); },
        get innerHTML() { return this._html; },
        insertAdjacentHTML(_pos, h) { this._html += h; currentButtons = parseButtonsFromHtml(this._html); },
        querySelectorAll(sel) { return sel === '[data-confirm]' ? currentButtons : []; },
        appendChild() {},
        removeChild() {},
    };
    const confirmPanel = {
        closest() { return { dataset: { canWrite: '1' } }; },
    };

    const ctx = {
        Headers, FormData, URLSearchParams, Promise, Math, Date,
        crypto: { randomUUID: () => 'req-' + (postCalls.length + 1) },
        document: {
            querySelector: (s) => s.includes('csrf') ? { content: 'csrf-tok' } : null,
            getElementById: (id) => {
                if (id === 'confirmPanel') return confirmPanel;
                if (id === 'confirmList') return listEl;
                if (id === 'confirmWarehouseSelect') return { value: 'A仓', addEventListener() {} };
                if (id === 'confirmRefreshBtn') return { addEventListener() {} };
                return null;
            },
            createElement: () => ({ className: '', textContent: '', innerHTML: '', addEventListener() {}, appendChild() {} }),
        },
        showToast: (m, t) => toasts.push({ m, t }),
        confirm: () => {
            // 模拟：确认框打开后，甲在电脑端把数量从 3 改成 30，同时把按钮 DOM 上假若有人篡改也不影响锁定的旧版本
            if (phase === 'initial') {
                phase = 'edited_during_dialog';
                // 即使外部异步刷新或变更发生，本次确认必须发送弹窗打开前锁定的 rev-v1
                if (currentButtons[0]) currentButtons[0].dataset.revision = 'rev-mutated-after-dialog-open';
            }
            return true;
        },
        fetch: (url, opts) => {
            const method = (opts && opts.method) || 'GET';
            if (method === 'GET' && url.includes('/api/mobile/in_order/list')) {
                loadInCount++;
                const rev = loadInCount === 1 ? 'rev-v1-qty3' : 'rev-v2-qty30';
                const qty = loadInCount === 1 ? 3 : 30;
                return Promise.resolve({
                    ok: true, status: 200,
                    json: () => Promise.resolve({
                        status: 'success',
                        data: {
                            total: 1, total_pages: 1,
                            items: [{ id: 101, order_no: 'IN-001', warehouse: 'A仓', item_count: 1, total_quantity: qty, created_at: '2026-12-02T10:00:00', document_revision: rev }],
                        },
                    }),
                });
            }
            if (method === 'GET' && url.includes('/api/mobile/out_order/list')) {
                return Promise.resolve({
                    ok: true, status: 200,
                    json: () => Promise.resolve({ status: 'success', data: { total: 0, total_pages: 1, items: [] } }),
                });
            }
            if (method === 'POST' && url.includes('/mobile/api/scan_draft_confirm/101')) {
                const body = JSON.parse(opts.body);
                const h = new Headers(opts.headers);
                postCalls.push({ url, body, headerRev: h.get('X-WMS-Document-Revision') });
                if (body.document_revision === 'rev-v1-qty3') {
                    return Promise.resolve({
                        ok: false, status: 409,
                        json: () => Promise.resolve({
                            status: 'error', success: false, code: 'DOCUMENT_EDIT_CONFLICT',
                            msg: '单据已被他人更新，请刷新核对最新数量后再提交',
                        }),
                    });
                }
                return Promise.resolve({
                    ok: true, status: 200,
                    json: () => Promise.resolve({ status: 'success', success: true, msg: '确认成功：IN-001', data: { order_no: 'IN-001' } }),
                });
            }
            throw new Error('Unexpected fetch: ' + method + ' ' + url);
        },
    };
    ctx.window = ctx;
    vm.createContext(ctx);
    vm.runInContext(payload.api, ctx);
    vm.runInContext(payload.confirmScript, ctx);

    // 等待首屏 loadPending 完成
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(currentButtons.length, 1);
    assert.equal(currentButtons[0].dataset.revision, 'rev-v1-qty3');
    assert(listEl.innerHTML.includes('共 3'), '卡片应展示当前数量 3 便于核对');

    // 1. 点击确认（confirm 回调中模拟弹窗打开后甲在电脑改数）
    currentButtons[0].click();
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));

    assert.equal(postCalls.length, 1);
    assert.equal(postCalls[0].body.document_revision, 'rev-v1-qty3', '弹窗打开后改数必须仍提交弹窗前锁定的旧版本');
    assert.equal(postCalls[0].headerRev, 'rev-v1-qty3');
    assert.equal(toasts.at(-1).t, 'danger');
    assert(toasts.at(-1).m.includes('更新'), '409 必须明确提示单据已更新需重新核对');
    assert.equal(loadInCount, 2, '收到 409 冲突后必须自动重新拉取最新草稿列表');
    assert(listEl.innerHTML.includes('共 30'), '刷新后卡片应显示最新数量 30');
    assert.equal(currentButtons[0].dataset.revision, 'rev-v2-qty30');

    // 2. 核对 30 后重新确认（使用新 requestId 和新 revision）
    currentButtons[0].click();
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));

    assert.equal(postCalls.length, 2);
    assert.equal(postCalls[1].body.document_revision, 'rev-v2-qty30');
    assert.notEqual(postCalls[1].body.request_id, postCalls[0].body.request_id, '冲突刷新后不得复用旧 request_id');
    assert.equal(toasts.at(-1).t, 'success');
}

main().catch((err) => { console.error(err); process.exit(1); });
"""
    proc = subprocess.run(
        [node, "-e", program],
        input=json.dumps({"api": api_js, "confirmScript": confirm_script}),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, f"Node 前端回归失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_and_def_01_android_source_guards_for_production_role():
    """静态契约验证：Android 原生对 production 隐藏直接出库入口且离线队列遇 403 停重试。"""
    nav = (ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms/ui/navigation/NavGraph.kt").read_text(encoding="utf-8")
    home = (ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms/ui/screens/HomeScreen.kt").read_text(encoding="utf-8")
    queue = (ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms/data/repository/OfflineQueueManager.kt").read_text(encoding="utf-8")
    assert "fun canDirectOutboundForRole(role: String)" in nav
    assert "bottomTabs().filter" in nav and "caps.canDirectOutbound" in nav
    assert "if (!caps.canDirectOutbound)" in nav
    assert "canDirectOutboundForRole(role)" in home
    assert "if (code == 401 || code == 403) throw AuthenticationRequired(msg)" in queue
    assert "PendingOperationEntity.STATUS_AUTH_REQUIRED" in queue


def _isolated_ready() -> bool:
    return sys.platform.startswith("linux") or os.environ.get("WMS_SYNTHETIC_LPAC") == "1" or os.environ.get("WMS_RUN_FULL_INTEGRATION") == "1"


def _setup_isolated_env():
    from werkzeug.security import generate_password_hash
    from app import (
        Material,
        MaterialCategory,
        SystemSetting,
        Unit,
        User,
        Warehouse,
        app as flask_app,
        db,
    )
    from services.warehouse_stock_service import apply_stock_delta

    flask_app.config["TESTING"] = True
    flask_app.config["WTF_CSRF_ENABLED"] = False
    db.session.remove()
    db.drop_all()
    db.create_all()
    for k, v in (
        ("allow_negative_stock", "0"),
        ("location_management_enabled", "0"),
        ("approval_flow_enabled", "0"),
    ):
        db.session.add(SystemSetting(key=k, value=v))
    wh_a = Warehouse(code="WHA", name="A仓", status="active", is_default=True)
    wh_b = Warehouse(code="WHB", name="B仓", status="active", is_default=False)
    unit = Unit(code="U1", name="件")
    cat = MaterialCategory(code="C1", name="轴承")
    u_wh1 = User(username="b1_wh1", role="warehouse", password_hash=generate_password_hash("Pass!2026"))
    u_wh2 = User(username="b1_wh2", role="warehouse", password_hash=generate_password_hash("Pass!2026"))
    u_prod = User(username="b1_prod", role="production", password_hash=generate_password_hash("Pass!2026"))
    db.session.add_all([wh_a, wh_b, unit, cat, u_wh1, u_wh2, u_prod])
    db.session.flush()
    mat = Material(code="M-B1-01", name="深沟球轴承", spec="6204", unit_id=unit.id, category_id=cat.id, price=10.0, stock=0.0, status="active")
    db.session.add(mat)
    db.session.flush()
    ok, err = apply_stock_delta(
        mat, 10.0, transaction_type="opening", reference_type="opening",
        reference_id=0, remark="期初A", warehouse="A仓", location="A仓", operator_id=u_wh1.id,
    )
    assert ok, err
    db.session.commit()
    return flask_app, wh_a, mat, u_wh1, u_wh2, u_prod


def _api_token(client, username: str) -> str:
    resp = client.post("/api/login", json={"username": username, "password": "Pass!2026"})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json() or {}
    return (data.get("data") or {}).get("token") or data.get("token")


def test_and_def_01_production_cannot_direct_outbound_and_warehouse_deducts_once():
    """AND-DEF-01 隔离实测：production 调预检与出库均 403 且账务零变动；仓管正常出库只扣一次。"""
    from app import OutOrder, StockTransaction, app as flask_app, get_warehouse_stock_quantities

    with flask_app.app_context():
        app_inst, wh_a, mat, u_wh1, _, u_prod = _setup_isolated_env()
        client = app_inst.test_client()
        tok_prod = _api_token(client, u_prod.username)
        tok_wh1 = _api_token(client, u_wh1.username)

        orders_before = OutOrder.query.count()
        txns_before = StockTransaction.query.count()
        stock_before = get_warehouse_stock_quantities(wh_a).get(mat.id, 0.0)
        assert stock_before == 10.0

        # 1. production 预检被拒
        r_pre = client.post(
            "/api/outbound/preflight",
            json={"warehouse": "WHA", "lines": [{"material_code": mat.code, "quantity": 2}]},
            headers={"Authorization": f"Bearer {tok_prod}"},
        )
        assert r_pre.status_code == 403

        # 2. production 提交直接出库被拒，核对单据/余额/流水均零变动
        r_out = client.post(
            "/api/outbound",
            json={"warehouse": "WHA", "lines": [{"material_code": mat.code, "quantity": 2}]},
            headers={"Authorization": f"Bearer {tok_prod}", "X-Idempotency-Key": str(uuid.uuid4())},
        )
        assert r_out.status_code == 403
        assert OutOrder.query.count() == orders_before
        assert StockTransaction.query.count() == txns_before
        assert get_warehouse_stock_quantities(wh_a).get(mat.id, 0.0) == 10.0

        # 3. 仓管正常扫码出库（含同幂等键重试）仍成功且只扣一次
        idem = str(uuid.uuid4())
        r_wh_pre = client.post(
            "/api/outbound/preflight",
            json={"warehouse": "WHA", "lines": [{"material_code": mat.code, "quantity": 2}]},
            headers={"Authorization": f"Bearer {tok_wh1}"},
        )
        assert r_wh_pre.status_code == 200
        r_wh1 = client.post(
            "/api/outbound",
            json={"warehouse": "WHA", "lines": [{"material_code": mat.code, "quantity": 2}]},
            headers={"Authorization": f"Bearer {tok_wh1}", "X-Idempotency-Key": idem},
        )
        r_wh2 = client.post(
            "/api/outbound",
            json={"warehouse": "WHA", "lines": [{"material_code": mat.code, "quantity": 2}]},
            headers={"Authorization": f"Bearer {tok_wh1}", "X-Idempotency-Key": idem},
        )
        assert r_wh1.status_code == 200 and r_wh2.status_code == 200
        assert r_wh1.get_json()["data"]["order_no"] == r_wh2.get_json()["data"]["order_no"]
        assert OutOrder.query.count() == orders_before + 1
        assert StockTransaction.query.count() == txns_before + 1
        assert get_warehouse_stock_quantities(wh_a).get(mat.id, 0.0) == 8.0


def test_and_def_03_mobile_draft_confirm_revision_guard_in_and_out():
    """AND-DEF-03 隔离实测：手机网页确认草稿在写锁内复核单据版本，拦住 3→30 与弹窗打开后改数。"""
    from app import (
        InOrder,
        InOrderItem,
        OutOrder,
        OutOrderItem,
        StockTransaction,
        app as flask_app,
        db,
        get_warehouse_stock_quantities,
    )

    with flask_app.app_context():
        app_inst, wh_a, mat, u_wh1, u_wh2, _ = _setup_isolated_env()
        c_wh2 = app_inst.test_client()
        tok_wh2 = _api_token(c_wh2, u_wh2.username)
        tok_wh1 = _api_token(app_inst.test_client(), u_wh1.username)

        # ---- 1. 入库草稿：3 -> 30 ----
        in_draft = InOrder(
            order_no="IN-B1-001", date=date.today(), warehouse="A仓",
            business_type="其他入库", status="pending", operator_id=u_wh1.id, total_amount=30.0,
        )
        db.session.add(in_draft)
        db.session.flush()
        in_item = InOrderItem(in_order_id=in_draft.id, material_id=mat.id, quantity=3.0, price=10.0, amount=30.0)
        db.session.add(in_item)
        db.session.commit()

        # 乙从移动端列表拉取草稿（拿到数量=3 的 document_revision）
        list_resp = c_wh2.get("/api/mobile/in_order/list?status=pending&warehouse=A仓", headers={"Authorization": f"Bearer {tok_wh2}"})
        assert list_resp.status_code == 200
        row = list_resp.get_json()["data"]["items"][0]
        assert row["total_quantity"] == 3.0
        old_rev = row["document_revision"]
        assert old_rev

        # 甲在电脑把数量从 3 改成 30
        in_item.quantity = 30.0
        in_item.amount = 300.0
        in_draft.total_amount = 300.0
        db.session.commit()

        txns_before = StockTransaction.query.count()
        # 乙持旧页面版本（或确认框打开期间被改数后带回的旧版本）提交确认 -> 必须 409 拒绝
        r_conflict = c_wh2.post(
            f"/mobile/api/scan_draft_confirm/{in_draft.id}",
            json={"order_type": "in", "document_revision": old_rev, "request_id": str(uuid.uuid4())},
            headers={"Authorization": f"Bearer {tok_wh2}"},
        )
        assert r_conflict.status_code == 409
        body_c = r_conflict.get_json()
        assert body_c["code"] == "DOCUMENT_EDIT_CONFLICT"
        assert "更新" in body_c["msg"]
        db.session.expire_all()
        assert db.session.get(InOrder, in_draft.id).status == "pending"
        assert get_warehouse_stock_quantities(wh_a).get(mat.id, 0.0) == 10.0
        assert StockTransaction.query.count() == txns_before

        # 空串 / 篡改 / 他人账号签发的 revision 也全部 409 拒绝
        other_list = app_inst.test_client().get("/api/mobile/in_order/list?status=pending&warehouse=A仓", headers={"Authorization": f"Bearer {tok_wh1}"})
        wh1_rev = other_list.get_json()["data"]["items"][0]["document_revision"]
        for bad_rev in ("", "tampered-token", wh1_rev):
            r_bad = c_wh2.post(
                f"/mobile/api/scan_draft_confirm/{in_draft.id}",
                json={"order_type": "in", "document_revision": bad_rev, "request_id": str(uuid.uuid4())},
                headers={"Authorization": f"Bearer {tok_wh2}"},
            )
            assert r_bad.status_code == 409
        assert db.session.get(InOrder, in_draft.id).status == "pending"

        # 乙刷新核对 30 后持新 revision 提交确认 -> 200 准确按 30 过账
        fresh_list = c_wh2.get("/api/mobile/in_order/list?status=pending&warehouse=A仓", headers={"Authorization": f"Bearer {tok_wh2}"})
        fresh_row = fresh_list.get_json()["data"]["items"][0]
        assert fresh_row["total_quantity"] == 30.0
        r_ok = c_wh2.post(
            f"/mobile/api/scan_draft_confirm/{in_draft.id}",
            json={"order_type": "in", "document_revision": fresh_row["document_revision"], "request_id": str(uuid.uuid4())},
            headers={"Authorization": f"Bearer {tok_wh2}"},
        )
        assert r_ok.status_code == 200, r_ok.get_data(as_text=True)
        assert get_warehouse_stock_quantities(wh_a).get(mat.id, 0.0) == 40.0

        # ---- 2. 出库草稿：确认框打开后才改数（2 -> 5）----
        out_draft = OutOrder(
            order_no="OU-B1-001", date=date.today(), warehouse="A仓",
            business_type="领料单", status="pending", operator_id=u_wh1.id, total_amount=20.0,
        )
        db.session.add(out_draft)
        db.session.flush()
        out_item = OutOrderItem(out_order_id=out_draft.id, material_id=mat.id, quantity=2.0, price=10.0, amount=20.0)
        db.session.add(out_item)
        db.session.commit()

        out_list = c_wh2.get("/api/mobile/out_order/list?status=pending&warehouse=A仓", headers={"Authorization": f"Bearer {tok_wh2}"})
        out_old_rev = out_list.get_json()["data"]["items"][0]["document_revision"]
        # 确认弹窗打开期间，甲把数量 2 改成 5
        out_item.quantity = 5.0
        out_item.amount = 50.0
        out_draft.total_amount = 50.0
        db.session.commit()

        r_out_conflict = c_wh2.post(
            f"/mobile/api/scan_draft_confirm/{out_draft.id}",
            json={"order_type": "out", "request_id": str(uuid.uuid4())},
            headers={"Authorization": f"Bearer {tok_wh2}", "X-WMS-Document-Revision": out_old_rev},
        )
        assert r_out_conflict.status_code == 409
        assert db.session.get(OutOrder, out_draft.id).status == "pending"
        assert get_warehouse_stock_quantities(wh_a).get(mat.id, 0.0) == 40.0


def _mobile_print_case(monkeypatch, *, configured, paused=False):
    """只核实内存库排队。外部暂停状态只允许收紧，既不放开设备也不启动消费者。"""
    from app import PrintJob, StockTransaction, SystemSetting, app as flask_app, db
    from core.settings import get_system_setting_bool
    from scripts.verify_db_guard import require_isolated_test_runtime
    from services import print_dispatch, print_submit_policy
    from services.runtime_status import external_operations_paused
    from app import get_warehouse_stock_quantities

    require_isolated_test_runtime()
    with flask_app.app_context():
        assert flask_app.testing and str(db.engine.url) == "sqlite:///:memory:"
        app_inst, wh, mat, u_wh1, _, _ = _setup_isolated_env()
        if configured is not None:
            db.session.add(SystemSetting(key="auto_print_on_submit", value=str(int(configured))))
            db.session.commit()
        assert get_system_setting_bool("auto_print_on_submit", True) is (configured is not False)
        observed = []
        if paused:
            state = flask_app.extensions.get("wms_runtime_status", {})
            monkeypatch.setitem(flask_app.extensions, "wms_runtime_status", dict(state, paused=True))
            assert external_operations_paused() and not print_submit_policy.auto_print_on_submit_enabled()
        else:
            def queue_setting():
                # 只模拟内存队列可用。仍然核对原开关、暂停保护及配置表实际值。
                assert flask_app.testing and str(db.engine.url) == "sqlite:///:memory:"
                enabled = get_system_setting_bool("auto_print_on_submit", True)
                actual = print_submit_policy.auto_print_on_submit_enabled()
                assert actual is (enabled and not external_operations_paused())
                observed.append(enabled)
                return enabled

            monkeypatch.setattr(print_dispatch, "auto_print_on_submit_enabled", queue_setting)
        assert PrintJob.query.count() == 0
        assert get_warehouse_stock_quantities(wh)[mat.id] == 10
        before = StockTransaction.query.count()
        client = app_inst.test_client()
        tok = _api_token(client, u_wh1.username)
        r_draft = client.post(
            "/mobile/api/scan_batch_draft",
            json={"mode": "in", "warehouse": "A仓", "lines": [{"material_code": mat.code, "quantity": 4}]},
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert r_draft.status_code == 200
        d = r_draft.get_json()["data"]
        assert d.get("document_revision")
        assert PrintJob.query.count() == 0
        assert StockTransaction.query.count() == before
        r_conf = client.post(
            f"/mobile/api/scan_draft_confirm/{d['order_id']}",
            json={"order_type": "in", "document_revision": d["document_revision"]},
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert r_conf.status_code == 200
        assert get_warehouse_stock_quantities(wh)[mat.id] == 14
        assert StockTransaction.query.count() == before + 1
        queued = PrintJob.query.filter_by(job_type="in_order", target_id=d["order_id"])
        if paused or configured is False:
            assert PrintJob.query.count() == 0
            assert observed == ([] if paused else [False])
            return
        job = queued.one_or_none()
        assert job is not None
        assert PrintJob.query.count() == 1
        assert (job.status, job.source_event, job.created_by) == ("pending", "scan_draft_confirm_in", u_wh1.id)
        assert observed == [True]


def test_mobile_confirm_print_job_when_external_ops_not_paused(monkeypatch):
    _mobile_print_case(monkeypatch, configured=None)


def test_mobile_confirm_print_job_setting_off(monkeypatch):
    _mobile_print_case(monkeypatch, configured=False)


def test_mobile_confirm_print_job_paused(monkeypatch):
    _mobile_print_case(monkeypatch, configured=True, paused=True)
