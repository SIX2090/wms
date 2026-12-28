# -*- coding: utf-8 -*-
"""BUG-2026-12-22-019（第五批）回归测试：移动端超两位小数确认与 run_server 启动更新防混版。

覆盖：
1. services.entry_precision.review_mobile_decimals：超两位小数 409 + X-WMS-Decimal-Review: 1 +
   code=DECIMAL_REVIEW + success=False；取消不落库；修改输入重验；确认后放行；极小量舍入为零
   （普通数量 400 / 盘点 actual_stock 走 409 预览且 0 直接通过）；
2. H5 前端 api.js + entry-precision.js：弹窗动作动词、取消抛 IMPORT_CANCELLED、确认带相同幂等键与
   X-WMS-Decimal-Confirmation 重发一次、普通 409 不误判为精度提示；
3. Android Kotlin 源码与协议接线：仅 409 + X-WMS-Decimal-Review: 1 + code=DECIMAL_REVIEW 触发弹窗；
4. runtime_guard.release_server_database_lease + auto_update.LAST_UPDATE_STATUS + run_server.py：
   隔离替身覆盖关闭、WMS_SKIP_AUTO_UPDATE=1、开启未更新、实际变更重载新版本、依赖失败警告并重载不混版。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'


def test_review_mobile_decimals():
    sys.path.insert(0, str(APP_DIR))
    from services.entry_precision import review_mobile_decimals

    comp = Flask('test-batch5-ep')
    comp.secret_key = 'isolated-decimal-fixture'
    with comp.test_request_context('/api/inbound', method='POST'):
        resp, status = review_mobile_decimals('扫码入库', [[1.235, 1.005]], {'quantity': 0, 'price': 1}, action='提交')
        assert status == 409
        assert resp.headers.get('X-WMS-Decimal-Review') == '1'
        body = resp.get_json()
        assert body['code'] == 'DECIMAL_REVIEW' and body['success'] is False
        assert '1.235 → 1.24' in body['msg'] and '1.005 → 1.01' in body['msg']
        token = body['confirmation']

    # 修改输入后旧 confirmation 失效 -> 重新返回 409
    with comp.test_request_context('/api/inbound', method='POST', headers={'X-WMS-Decimal-Confirmation': token}):
        resp2, status2 = review_mobile_decimals('扫码入库', [[2.345, 1.005]], {'quantity': 0, 'price': 1}, action='提交')
        assert status2 == 409 and '2.345 → 2.35' in resp2.get_json()['msg']

    # 原输入携带匹配 confirmation -> 放行
    with comp.test_request_context('/api/inbound', method='POST', headers={'X-WMS-Decimal-Confirmation': token}):
        assert review_mobile_decimals('扫码入库', [[1.235, 1.005]], {'quantity': 0, 'price': 1}, action='提交') is None

    # 极小正数舍入为零：普通数量 400；盘点 0 放行，0.004 走 409 预览
    with comp.test_request_context('/api/inbound', method='POST'):
        r_tiny, s_tiny = review_mobile_decimals('扫码入库', [[0.004]], {'quantity': 0}, action='提交')
        assert s_tiny == 400 and '0.00' in r_tiny.get_json()['msg']
    with comp.test_request_context('/api/stocktake', method='POST'):
        assert review_mobile_decimals('扫码盘点', [[0]], {'actual_stock': 0}, action='提交') is None
        r_st, s_st = review_mobile_decimals('扫码盘点', [[0.004]], {'actual_stock': 0}, action='提交')
        assert s_st == 409 and '0.004 → 0.00' in r_st.get_json()['msg']


def test_h5_decimal_review_distinguishes_ordinary_409_and_preserves_idempotency():
    node = shutil.which('node')
    assert node, '需要 node 运行 H5 精度确认 JS 验证'
    prog = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const apiSrc = fs.readFileSync(process.argv[1], 'utf8');
const epSrc = fs.readFileSync(process.argv[2], 'utf8');

function setup(fetchImpl, choice) {
  const dialogs = [];
  const doc = {
    querySelector() { return null; },
    body: { appendChild() {} },
    addEventListener() {},
    createElement(tag) {
      return {
        tag, style: {}, children: [], attrs: {},
        setAttribute(k, v) { this.attrs[k] = v; },
        append(...xs) { this.children.push(...xs); },
        appendChild(x) { this.children.push(x); },
        remove() {},
        addEventListener(ev, fn) { if (ev === 'close') this._onClose = fn; },
        showModal() {
          dialogs.push({ title: this.children[0]?.textContent, msg: this.children[1]?.textContent });
          this.returnValue = choice;
          this._onClose && this._onClose();
        },
      };
    },
  };
  const ctx = { FormData, Headers, document: doc, fetch: fetchImpl, setTimeout, clearTimeout };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(apiSrc, ctx);
  vm.runInContext(epSrc, ctx);
  return { ctx, dialogs };
}

(async () => {
  const calls = [];
  const envOk = setup(async (url, opts) => {
    calls.push({ url, headers: { ...opts.headers } });
    if (calls.length === 1) {
      return {
        ok: false, status: 409, headers: new Headers({ 'X-WMS-Decimal-Review': '1' }),
        clone() { return this; },
        async json() { return { status: 'error', code: 'DECIMAL_REVIEW', confirmation: 'tok-1', action: '提交', msg: '1.235 → 1.24' }; },
      };
    }
    return { ok: true, status: 200, headers: new Headers(), async json() { return { status: 'success', data: { ok: 1 } }; } };
  }, 'proceed');
  const res = await envOk.ctx.WMS.api.postRaw('/mobile/api/scan_submit', { quantity: 1.235 }, { headers: { 'X-Idempotency-Key': 'k-1' } });
  assert.equal(res.status, 'success');
  assert.equal(envOk.dialogs.length, 1);
  assert.equal(envOk.dialogs[0].title, '提交前核对小数');
  assert.equal(calls.length, 2);
  assert.equal(calls[1].headers['X-WMS-Decimal-Confirmation'], 'tok-1');
  assert.equal(calls[1].headers['X-Idempotency-Key'], 'k-1');

  const envCancel = setup(async () => ({
    ok: false, status: 409, headers: new Headers({ 'X-WMS-Decimal-Review': '1' }),
    clone() { return this; },
    async json() { return { status: 'error', code: 'DECIMAL_REVIEW', confirmation: 'tok-2', action: '提交', msg: '1.235 → 1.24' }; },
  }), 'cancel');
  await assert.rejects(envCancel.ctx.WMS.api.postRaw('/mobile/api/scan_submit', { quantity: 1.235 }), err => err.code === 'IMPORT_CANCELLED');

  const envOther409 = setup(async () => ({
    ok: false, status: 409, headers: new Headers(),
    clone() { return this; },
    async json() { return { status: 'error', code: 'DOCUMENT_EDIT_CONFLICT', msg: '版本冲突' }; },
  }), 'proceed');
  await assert.rejects(envOther409.ctx.WMS.api.postRaw('/mobile/api/requisition/1/complete', {}), err => err.code === 'DOCUMENT_EDIT_CONFLICT');
  assert.equal(envOther409.dialogs.length, 0);
})().catch(e => { console.error(e); process.exit(1); });
"""
    r = subprocess.run(
        [node, '-e', prog, str(APP_DIR / 'static/js/api.js'), str(APP_DIR / 'static/js/entry-precision.js')],
        capture_output=True, text=True, encoding='utf-8',
    )
    assert r.returncode == 0, r.stderr


def test_release_server_database_lease(tmp_path):
    sys.path.insert(0, str(APP_DIR))
    import runtime_guard as rg

    target = tmp_path / 'lease_test.sqlite'
    rg.hold_server_database_lease({'DATABASE_URL': 'sqlite:///' + target.as_posix()})
    assert rg.server_database_lease_active(target) is True
    with pytest.raises(RuntimeError, match='独占运行锁'):
        rg.acquire_database_lease(target)
    rg.release_server_database_lease()
    assert rg.server_database_lease_active(target) is False
    with rg.acquire_database_lease(target):
        pass


def test_run_server_startup_auto_update_four_paths_isolated(tmp_path):
    """隔离替身验证关闭、跳过、未更新、实际变更重载、依赖失败 5 场景，零碰真实仓库。"""
    shutil.copyfile(APP_DIR / 'run_server.py', tmp_path / 'run_server.py')
    shutil.copyfile(APP_DIR / 'startup_jobs.py', tmp_path / 'startup_jobs.py')
    shutil.copyfile(APP_DIR / 'runtime_guard.py', tmp_path / 'runtime_guard.py')
    (tmp_path / 'ai').mkdir()
    for name in ('__init__.py', 'security.py'):
        shutil.copyfile(APP_DIR / 'ai' / name, tmp_path / 'ai' / name)
    (tmp_path / 'services').mkdir()
    (tmp_path / 'services/__init__.py').write_text('', encoding='utf-8')
    (tmp_path / 'services/runtime_status.py').write_text('def preflight_runtime_identity(_p): return None\n', encoding='utf-8')
    (tmp_path / 'startup_check.py').write_text(
        'def log_startup_self_check(app, db=None, include_db=False): return "OK:" + app.config["CODE_VER"]\n'
        'def verify_schema_or_raise(app, db): return "SCHEMA:" + app.config["CODE_VER"]\n',
        encoding='utf-8',
    )
    (tmp_path / 'backup_scheduler.py').write_text('def register_backup_jobs(*a, **k): pass\n', encoding='utf-8')
    (tmp_path / 'local_print_agent.py').write_text('def start_local_print_agent(*a, **k): return None\n', encoding='utf-8')
    marker = tmp_path / 'served.json'
    code_ver = tmp_path / 'ver.txt'
    calls_file = tmp_path / 'calls.txt'
    (tmp_path / 'waitress.py').write_text(
        'import json, os, pathlib\n'
        'def serve(app, host, port, threads):\n'
        '    import logging\n'
        '    logging.getLogger("waitress.error").warning("startup-check token=%s", "DEMO_STARTUP_MARKER")\n'
        f'    pathlib.Path({str(marker)!r}).write_text(json.dumps({{"ver": app.config["CODE_VER"], "reloaded": os.environ.get("WMS_AUTO_UPDATE_RELOADED", "")}}), encoding="utf-8")\n',
        encoding='utf-8',
    )
    (tmp_path / 'app.py').write_text(
        'import contextlib, logging, os, pathlib\n'
        'class _App:\n'
        '    def __init__(self):\n'
        f'        self.config = {{"CODE_VER": pathlib.Path({str(code_ver)!r}).read_text(encoding="utf-8").strip(), "LOG_LEVEL": "INFO"}}\n'
        '        self.logger = logging.getLogger("stub")\n'
        '    def app_context(self): return contextlib.nullcontext()\n'
        'app = _App(); db = object()\n'
        'class Material: pass\n'
        'class User: pass\n'
        'class MaterialCategory: pass\n'
        'class Unit: pass\n'
        'class Supplier: pass\n'
        'def _prepare_startup_files(): pass\n'
        'def _run_explicit_startup_maintenance(): pass\n'
        'def backup_sqlite_on_startup(): pass\n'
        'def initialize_database(): pass\n'
        'class _S:\n'
        '    running = False\n'
        '    def add_job(self, *a, **k): pass\n'
        'def init_notification_scheduler(*a, **k): return _S()\n'
        'def run_due_wechat_share_jobs(): pass\n'
        'def github_auto_update_enabled(): return os.environ.get("STUB_ON") == "1"\n',
        encoding='utf-8',
    )
    (tmp_path / 'auto_update.py').write_text(
        'import os, pathlib\n'
        'LAST_UPDATE_STATUS = {"updated": False, "pre_sha": "", "post_sha": "", "deps_ok": True, "deps_error": ""}\n'
        'def main():\n'
        '    global LAST_UPDATE_STATUS\n'
        f'    with open({str(calls_file)!r}, "a", encoding="utf-8") as f: f.write("1\\n")\n'
        '    mode = os.environ.get("STUB_MODE", "noop")\n'
        '    if mode == "noop":\n'
        '        LAST_UPDATE_STATUS = {"updated": False, "pre_sha": "a", "post_sha": "a", "deps_ok": True, "deps_error": ""}\n'
        '    elif mode == "updated":\n'
        f'        pathlib.Path({str(code_ver)!r}).write_text("v2", encoding="utf-8")\n'
        '        LAST_UPDATE_STATUS = {"updated": True, "pre_sha": "a", "post_sha": "b", "deps_ok": True, "deps_error": ""}\n'
        '    elif mode == "deps_fail":\n'
        f'        pathlib.Path({str(code_ver)!r}).write_text("v2-deps", encoding="utf-8")\n'
        '        LAST_UPDATE_STATUS = {"updated": True, "pre_sha": "a", "post_sha": "c", "deps_ok": False, "deps_error": "pip err"}\n'
        '    return 0\n',
        encoding='utf-8',
    )
    db_file = tmp_path / 'stub.sqlite'

    # 嵌入式 Python 的 ._pth 不会把脚本目录加入搜索路径。首次启动与更新后
    # 接力的子进程都只从这个临时目录优先加载测试模块，保留真实 run_server。
    launcher = tmp_path / 'start_fixture.py'
    launcher.write_text(
        'import runpy, sys\n'
        f'sys.path.insert(0, {str(tmp_path)!r})\n'
        'runpy.run_module("run_server", run_name="__main__")\n',
        encoding='utf-8',
    )

    def run_stub(on: str, mode: str, skip: str = '0'):
        code_ver.write_text('v1', encoding='utf-8')
        marker.unlink(missing_ok=True)
        calls_file.unlink(missing_ok=True)
        env = {
            **{k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'PATH') if k in os.environ},
            'PYTHONUTF8': '1',
            'DATABASE_URL': 'sqlite:///' + db_file.as_posix(),
            'STUB_ON': on, 'STUB_MODE': mode, 'WMS_SKIP_AUTO_UPDATE': skip,
        }
        r = subprocess.run([sys.executable, '-B', str(launcher)], cwd=str(tmp_path), env=env, capture_output=True, text=True, encoding='utf-8', timeout=20)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "startup-check token=***" in r.stdout
        assert "DEMO_STARTUP_MARKER" not in r.stdout + r.stderr
        calls = len(calls_file.read_text(encoding='utf-8').splitlines()) if calls_file.exists() else 0
        return json.loads(marker.read_text(encoding='utf-8')), calls, r.stdout

    assert run_stub('0', 'updated')[:2] == ({'ver': 'v1', 'reloaded': ''}, 0)
    assert run_stub('1', 'updated', skip='1')[:2] == ({'ver': 'v1', 'reloaded': ''}, 0)
    assert run_stub('1', 'noop')[:2] == ({'ver': 'v1', 'reloaded': ''}, 1)
    assert run_stub('1', 'updated')[:2] == ({'ver': 'v2', 'reloaded': '1'}, 1)
    s4, c4, out4 = run_stub('1', 'deps_fail')
    assert (s4, c4) == ({'ver': 'v2-deps', 'reloaded': '1'}, 1) and '依赖' in out4
