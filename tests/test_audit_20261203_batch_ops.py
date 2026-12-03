# -*- coding: utf-8 -*-
"""AUD-008a/b 回归测试：入库单批量 select_all 跨仓隔离与批量删/反审三态反馈。"""
from __future__ import annotations

import ast
import contextlib
import json
import os
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
IN_ORDER_ROUTE = APP_DIR / 'routes' / 'in_order.py'
IN_ORDER_JS = APP_DIR / 'static' / 'js' / 'pages' / 'in-order-list.js'
OUT_ORDER_JS = APP_DIR / 'static' / 'js' / 'pages' / 'out-order-list.js'
_IS_LINUX_ISOLATED = sys.platform.startswith('linux') and os.environ.get('WMS_TEST_ISOLATED') == '1'


def test_aud008_batch_select_all_and_zero_effect_contracts_ast():
    """Part A（离线契约）：核对 select_all 过滤辅助函数、批量删/反审 0 生效错误契约及前端三态提示。"""
    src = IN_ORDER_ROUTE.read_text(encoding='utf-8')
    tree = ast.parse(src)
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert '_build_batch_in_order_select_all_query' in funcs
    assert 'batch_complete_in_order' in funcs
    assert 'batch_revert_in_order' in funcs
    assert 'batch_delete_in_order' in funcs

    helper_src = ast.get_source_segment(src, funcs['_build_batch_in_order_select_all_query']) or ''
    assert '_warehouse_document_match_clause' in helper_src
    assert 'Warehouse.query.count() > 1' in helper_src
    assert '多仓库模式下禁止无仓库条件全选批量操作' in helper_src
    assert 'date_start' in helper_src and 'date_end' in helper_src
    assert 'business_type' in helper_src

    comp_src = ast.get_source_segment(src, funcs['batch_complete_in_order']) or ''
    rev_src = ast.get_source_segment(src, funcs['batch_revert_in_order']) or ''
    del_src = ast.get_source_segment(src, funcs['batch_delete_in_order']) or ''
    assert '_build_batch_in_order_select_all_query' in comp_src
    assert '_build_batch_in_order_select_all_query' in rev_src
    assert "if deleted_count == 0:" in del_src and "'status': 'error'" in del_src
    assert "未反审任何入库单" in rev_src

    in_js = IN_ORDER_JS.read_text(encoding='utf-8')
    out_js = OUT_ORDER_JS.read_text(encoding='utf-8')
    assert 'data.skipped' in in_js and "isPartial ? 'warning' : 'success'" in in_js
    assert 'isZeroEffect' in in_js
    assert 'data.skipped' in out_js and "isPartial ? 'warning' : 'success'" in out_js


def test_aud008b_frontend_batch_delete_three_states_node():
    """Part A（本机 Node 实证）：验证批量删除全部跳过(error)、部分成功(warning)、全部成功(success)三态提示。"""
    node = shutil.which('node')
    assert node, '需要 node 运行前端批量操作三态回归'
    in_js = IN_ORDER_JS.read_text(encoding='utf-8')
    api_js = (APP_DIR / 'static' / 'js' / 'api.js').read_text(encoding='utf-8')
    start_sel = in_js.index('function selectedOrderIds(')
    end_sel = in_js.index('function batchInOrderAction(')
    start_act = end_sel
    end_act = in_js.index('async function submitDocumentImport(')
    snippet = in_js[start_sel:end_act]

    program = r'''
const vm = require('node:vm');
const assert = require('node:assert/strict');
const payload = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));

async function runCase(respStatus, respBody) {
  const toasts = [];
  let reloads = 0;
  const timers = [];
  const ctx = {
    FormData,
    Headers,
    document: {
      querySelector: () => ({ content: 'csrf-tok' }),
      querySelectorAll: () => [{ value: '11' }, { value: '12' }],
      getElementById: () => ({ dataset: {} }),
    },
    showToast: (m, t, d) => toasts.push({ m, t, d }),
    showConfirm: () => Promise.resolve(true),
    setTimeout: (fn, ms) => timers.push({ fn, ms }),
    location: { reload() { reloads++; } },
    fetch: () => Promise.resolve({
      ok: respStatus >= 200 && respStatus < 300,
      status: respStatus,
      headers: new Headers({ 'Content-Type': 'application/json' }),
      json: () => Promise.resolve(respBody),
    }),
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(payload.api, ctx);
  vm.runInContext(payload.snippet, ctx);
  ctx.batchInOrderAction('/in_order/batch_delete', '请选择', '确认删除？');
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  return { toasts, reloads, timers };
}

(async () => {
  const allSkipped = await runCase(400, {
    status: 'error',
    msg: '未删除任何入库单，跳过 2 张：IN-1(存在下游单据), IN-2(存在下游单据)',
    deleted: 0,
    skipped: ['IN-1(存在下游单据)', 'IN-2(存在下游单据)'],
  });
  assert.equal(allSkipped.toasts.length, 1);
  assert.equal(allSkipped.toasts[0].t, 'danger');
  assert.equal(allSkipped.timers.length, 0);

  const partial = await runCase(200, {
    status: 'success',
    msg: '批量删除完成，共删除 1 张入库单，跳过 1 张：IN-2(存在下游单据)',
    deleted: 1,
    skipped: ['IN-2(存在下游单据)'],
  });
  assert.equal(partial.toasts.length, 1);
  assert.equal(partial.toasts[0].t, 'warning');
  assert.equal(partial.timers.length, 1);
  assert.equal(partial.timers[0].ms, 2200);

  const revZero = await runCase(200, {
    status: 'success',
    msg: '未反审任何入库单，跳过 2 张：IN-1, IN-2',
    reverted: 0,
    skipped: ['IN-1', 'IN-2'],
  });
  assert.equal(revZero.toasts.length, 1);
  assert.equal(revZero.toasts[0].t, 'danger');
  assert.equal(revZero.timers.length, 0);

  const allOk = await runCase(200, {
    status: 'success',
    msg: '批量删除完成，共删除 2 张入库单',
    deleted: 2,
    skipped: [],
  });
  assert.equal(allOk.toasts.length, 1);
  assert.equal(allOk.toasts[0].t, 'success');
  assert.equal(allOk.timers.length, 1);
  assert.equal(allOk.timers[0].ms, 650);
})().catch(e => { process.stderr.write(e.stack); process.exitCode = 1; });
'''
    res = subprocess.run(
        [node, '-e', program],
        input=json.dumps({'api': api_js, 'snippet': snippet}),
        capture_output=True, text=True, encoding='utf-8', timeout=15,
    )
    assert res.returncode == 0, res.stdout + res.stderr


@contextlib.contextmanager
def _isolated_ctx():
    from scripts.verify_db_guard import require_isolated_test_runtime
    require_isolated_test_runtime()
    if str(APP_DIR) not in sys.path:
        sys.path.insert(0, str(APP_DIR))
    import app as w
    from flask import g
    from werkzeug.security import generate_password_hash

    w.app.config['TESTING'] = True
    w.app.config['WTF_CSRF_ENABLED'] = False
    if not getattr(w.app, '_aud008_clear_login_user', False):
        @w.app.before_request
        def _clear_login_user():
            g.pop('_login_user', None)
        w.app._aud008_clear_login_user = True

    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        wh_a = w.Warehouse(code='WH-A', name='甲仓', is_default=True, status='active')
        wh_b = w.Warehouse(code='WH-B', name='乙仓', is_default=False, status='active')
        unit = w.Unit(code='PCS', name='个')
        cat = w.MaterialCategory(code='CAT', name='默认')
        sup = w.Supplier(code='SUP-1', name='测试供应商')
        user = w.User(
            username='admin',
            password_hash=generate_password_hash('Admin@2026'),
            role='admin',
            must_change_password=False,
        )
        w.db.session.add_all([wh_a, wh_b, unit, cat, sup, user])
        w.db.session.flush()
        mat = w.Material(
            code='M-BATCH-01', name='轴承', spec='6204',
            category_id=cat.id, unit_id=unit.id, supplier_id=sup.id, stock=0,
        )
        w.db.session.add(mat)
        w.db.session.commit()

        c = w.app.test_client()
        with c.session_transaction() as sess:
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True
        yield w, c, {
            'wh_a_id': wh_a.id, 'wh_a_name': wh_a.name,
            'wh_b_id': wh_b.id, 'wh_b_name': wh_b.name,
            'mat_id': mat.id, 'sup_id': sup.id, 'user_id': user.id,
        }
        w.db.session.remove()


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Flask+SQLite 集成验证在隔离 Linux CI 运行')
def test_aud008a_select_all_multi_warehouse_date_type_isolation():
    """甲、乙两仓 + 不同日期 + 不同类型下验证 select_all 批量完成与批量反提交不误伤乙仓。"""
    with _isolated_ctx() as (w, c, ids):
        d1 = date.today() - timedelta(days=5)
        d2 = date.today() - timedelta(days=1)

        def _mk_order(no, wh_name, btype, dt, qty):
            o = w.InOrder(
                order_no=no, date=dt, business_type=btype,
                supplier_id=ids['sup_id'], warehouse=wh_name,
                status='pending', operator_id=ids['user_id'],
            )
            w.db.session.add(o)
            w.db.session.flush()
            w.db.session.add(w.InOrderItem(
                in_order_id=o.id, material_id=ids['mat_id'],
                quantity=qty, price=10, amount=qty * 10,
            ))
            return o

        o_a_match = _mk_order('IN-A-MATCH', '甲仓', '采购入库', d1, 5)
        o_a_other_date = _mk_order('IN-A-DATE', '甲仓', '采购入库', d2, 6)
        o_a_other_type = _mk_order('IN-A-TYPE', '甲仓', '其他入库', d1, 7)
        o_b_same = _mk_order('IN-B-SAME', '乙仓', '采购入库', d1, 8)
        w.db.session.commit()
        ids_map = {
            'a_match': o_a_match.id,
            'a_date': o_a_other_date.id,
            'a_type': o_a_other_type.id,
            'b_same': o_b_same.id,
        }

        # 1) 多仓环境下无仓库条件 select_all 必须 400 拒绝
        r_reject = c.post('/in_order/batch_complete', json={'select_all': True, 'status': 'pending'})
        assert r_reject.status_code == 400
        assert '多仓库' in (r_reject.get_json() or {}).get('msg', '')

        # 2) 按甲仓 + d1 + 采购入库 执行 select_all 批量完成
        r_comp = c.post('/in_order/batch_complete', json={
            'select_all': True,
            'status': 'pending',
            'warehouse_id': ids['wh_a_id'],
            'business_type': '采购入库',
            'date_start': d1.isoformat(),
            'date_end': d1.isoformat(),
        })
        assert r_comp.status_code == 200, r_comp.get_json()
        assert r_comp.get_json()['completed'] == 1

        w.db.session.expire_all()
        assert w.db.session.get(w.InOrder, ids_map['a_match']).status == 'completed'
        assert w.db.session.get(w.InOrder, ids_map['a_date']).status == 'pending'
        assert w.db.session.get(w.InOrder, ids_map['a_type']).status == 'pending'
        assert w.db.session.get(w.InOrder, ids_map['b_same']).status == 'pending'

        wh_a = w.db.session.get(w.Warehouse, ids['wh_a_id'])
        wh_b = w.db.session.get(w.Warehouse, ids['wh_b_id'])
        assert w.get_warehouse_stock_quantities(wh_a).get(ids['mat_id'], 0) == 5
        assert w.get_warehouse_stock_quantities(wh_b).get(ids['mat_id'], 0) == 0
        assert w.StockTransaction.query.filter_by(warehouse_id=ids['wh_b_id']).count() == 0

        # 3) 先把乙仓单单独完成，建立乙仓库存=8 与流水；再测 batch_revert select_all
        r_b_done = c.post(f"/in_order/{ids_map['b_same']}/complete", json={'force': True})
        assert r_b_done.status_code == 200 and r_b_done.get_json()['status'] == 'success'
        w.db.session.expire_all()
        b_txns_before = w.StockTransaction.query.filter_by(warehouse_id=ids['wh_b_id']).count()
        assert b_txns_before == 1

        # 无仓库条件 select_all 批量反审必须拒绝
        r_rev_reject = c.post('/in_order/batch_revert', json={'select_all': True})
        assert r_rev_reject.status_code == 400
        assert '多仓库' in (r_rev_reject.get_json() or {}).get('msg', '')

        # 指定甲仓批量反审：仅回退甲仓，乙仓状态/库存/流水全部保持原值
        r_rev = c.post('/in_order/batch_revert', json={
            'select_all': True,
            'warehouse': '甲仓',
            'type': 'purchase_in',
            'start_date': d1.isoformat(),
            'end_date': d1.isoformat(),
        })
        assert r_rev.status_code == 200, r_rev.get_json()
        assert r_rev.get_json()['reverted'] == 1
        w.db.session.expire_all()
        assert w.db.session.get(w.InOrder, ids_map['a_match']).status == 'pending'
        assert w.db.session.get(w.InOrder, ids_map['b_same']).status == 'completed'
        assert w.get_warehouse_stock_quantities(wh_b).get(ids['mat_id'], 0) == 8
        assert w.StockTransaction.query.filter_by(warehouse_id=ids['wh_b_id']).count() == b_txns_before


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Flask+SQLite 集成验证在隔离 Linux CI 运行')
def test_aud008b_batch_delete_and_revert_three_states():
    """验证批量删除与批量反提交的全部跳过(error)、部分成功(success+skipped)、全部成功三态。"""
    with _isolated_ctx() as (w, c, ids):
        def _mk_pending(no):
            o = w.InOrder(
                order_no=no, date=date.today(), business_type='采购入库',
                supplier_id=ids['sup_id'], warehouse='甲仓',
                status='pending', operator_id=ids['user_id'],
            )
            w.db.session.add(o)
            w.db.session.flush()
            item = w.InOrderItem(
                in_order_id=o.id, material_id=ids['mat_id'],
                quantity=2, price=10, amount=20,
            )
            w.db.session.add(item)
            w.db.session.flush()
            return o, item

        o_blocked, item_blocked = _mk_pending('IN-DEL-BLK')
        o_free1, _ = _mk_pending('IN-DEL-OK1')
        o_free2, _ = _mk_pending('IN-DEL-OK2')
        # 为 o_blocked 制造有效下游下推占用，使其在 batch_delete 中被跳过
        w.db.session.add(w.DocumentPushLine(
            source_type='purchase_in', source_id=o_blocked.id, source_item_id=item_blocked.id,
            target_type='requisition', target_id=99991, target_item_id=99991,
            quantity=2, status='active', request_id='req-aud008-blk', created_by=ids['user_id'],
        ))
        w.db.session.commit()
        blk_id, ok1_id, ok2_id = o_blocked.id, o_free1.id, o_free2.id

        # 1) 全部跳过 -> HTTP 400 + status='error' + deleted=0 + skipped 非空
        r_all_skip = c.post('/in_order/batch_delete', json={'ids': [blk_id]})
        assert r_all_skip.status_code == 400
        b1 = r_all_skip.get_json()
        assert b1['status'] == 'error' and b1['deleted'] == 0 and len(b1['skipped']) == 1
        assert '存在下游单据' in b1['msg']

        # 2) 部分成功 -> HTTP 200 + status='success' + deleted=1 + skipped 非空
        r_part = c.post('/in_order/batch_delete', json={'ids': [blk_id, ok1_id]})
        assert r_part.status_code == 200
        b2 = r_part.get_json()
        assert b2['status'] == 'success' and b2['deleted'] == 1 and len(b2['skipped']) == 1

        # 3) 全部成功 -> HTTP 200 + status='success' + deleted=1 + skipped=[]
        r_ok = c.post('/in_order/batch_delete', json={'ids': [ok2_id]})
        assert r_ok.status_code == 200
        b3 = r_ok.get_json()
        assert b3['status'] == 'success' and b3['deleted'] == 1 and b3['skipped'] == []

        # 4) 批量反提交全部跳过（传草稿）-> 保留既有 HTTP 200 契约同时明确 reverted=0 与跳过原因（前端按 isZeroEffect 弹 danger）
        r_rev_skip = c.post('/in_order/batch_revert', json={'ids': [blk_id]})
        b_rev = r_rev_skip.get_json()
        assert r_rev_skip.status_code == 200 and b_rev['reverted'] == 0 and len(b_rev['skipped']) == 1
        assert '未反审任何入库单' in b_rev['msg']
