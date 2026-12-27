# -*- coding: utf-8 -*-
"""全栈审计收尾 6 项回归测试：AUD-005b/c、AUD-009b、AUD-010、AUD-001b、AUD-011b。"""
from __future__ import annotations

import ast
import contextlib
import sys
from datetime import date
from pathlib import Path

import pytest

from tests.audit_memory import ISOLATED_MEMORY, audit_app_context

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
IN_ORDER_PY = APP_DIR / 'routes' / 'in_order.py'
PO_PY = APP_DIR / 'routes' / 'purchase_order.py'
APP_PY = APP_DIR / 'app.py'
RUN_SERVER_PY = APP_DIR / 'run_server.py'
ANDROID_DIR = APP_DIR / 'android-native-wms' / 'app' / 'src' / 'main' / 'java' / 'com' / 'factory' / 'wms'


def test_aud_tail_six_items_static_contracts():
    """Part A（离线契约）：核对 6 项收尾修复的源码结构与签名收紧。"""
    # 1) AUD-005b / AUD-005c: copy_in_order 显式行锁 + 停用仓校验
    in_src = IN_ORDER_PY.read_text(encoding='utf-8')
    in_tree = ast.parse(in_src)
    in_funcs = {n.name: n for n in ast.walk(in_tree) if isinstance(n, ast.FunctionDef)}
    copy_src = ast.get_source_segment(in_src, in_funcs['copy_in_order']) or ''
    assert 'assert_warehouse_active(source.warehouse' in copy_src
    assert '_locked_purchase_push_items(' in copy_src

    # 2) AUD-009b: create_in_order_from_purchase_order_selection 锁后校验早退分支显式 rollback
    po_src = PO_PY.read_text(encoding='utf-8')
    po_tree = ast.parse(po_src)
    po_funcs = {n.name: n for n in ast.walk(po_tree) if isinstance(n, ast.FunctionDef)}
    sel_src = ast.get_source_segment(po_src, po_funcs['create_in_order_from_purchase_order_selection']) or ''
    lock_pos = sel_src.index('_locked_purchase_push_items(')
    try_pos = sel_src.index('try:', lock_pos)
    between = sel_src[lock_pos:try_pos]
    assert between.count('db.session.rollback()') >= 5, between

    # 3) AUD-010: app.py 备用入口与 run_server.py 均注册 print_health_check
    jobs = ast.parse((APP_DIR / 'startup_jobs.py').read_bytes())
    register, = [n for n in jobs.body if isinstance(n, ast.FunctionDef) and n.name == '_register_server_jobs']
    health, = [n for n in register.body if isinstance(n, ast.FunctionDef) and n.name == '_print_health_check']
    assert any(isinstance(n, ast.Call) and ast.unparse(n) == 'check_print_health()' for n in ast.walk(health))
    for file, scheduler in ((APP_PY, 'scheduler'), (RUN_SERVER_PY, '_scheduler')):
        tree = ast.parse(file.read_bytes())
        if file == RUN_SERVER_PY:
            phase, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main']
        else:
            phase, = [n for n in tree.body if isinstance(n, ast.If)
                      and ast.unparse(n.test) == "__name__ == '__main__'"
                      and any(isinstance(c, ast.Call) and ast.unparse(c.func) == 'serve' for c in ast.walk(n))]
        imports = [n.module for n in ast.walk(phase) if isinstance(n, ast.ImportFrom)
                   for alias in n.names if alias.name == '_register_server_jobs' and not alias.asname]
        assert imports == ['startup_jobs']
        calls = [ast.unparse(n) for n in ast.walk(phase) if isinstance(n, ast.Call)
                 and ast.unparse(n.func) == '_register_server_jobs']
        assert calls == [f'_register_server_jobs({scheduler}, app, lambda: run_due_wechat_share_jobs())']
    tasks = {}
    for node in ast.walk(register):
        if isinstance(node, ast.Call) and ast.unparse(node.func) == 'scheduler.add_job':
            job_id, = [ast.literal_eval(k.value) for k in node.keywords if k.arg == 'id']
            assert job_id not in tasks
            tasks[job_id] = ast.unparse(node.args[0])
    assert tasks['print_health_check'] == '_print_health_check'
    assert tasks['wechat_share_due_check'] == 'run_due_wechat_share_jobs'

    # 4) AUD-001b: Android daily_detail 客户端签名收紧为非空 String
    api_kt = (ANDROID_DIR / 'data' / 'api' / 'WmsApiService.kt').read_text(encoding='utf-8')
    repo_kt = (ANDROID_DIR / 'data' / 'repository' / 'WmsRepository.kt').read_text(encoding='utf-8')
    vm_kt = (ANDROID_DIR / 'ui' / 'viewmodel' / 'report' / 'ReportViewModel.kt').read_text(encoding='utf-8')
    assert '@Query("warehouse_id") warehouseId: String,' in api_kt
    assert 'warehouseId: String\n    ): Result<DailyReportData>' in repo_kt
    assert 'fetchReport: suspend (String, String?, String) -> Result<DailyReportData>' in vm_kt

    # 5) AUD-011b: Android 台账更正行自动补齐“入库更正/出库更正”展示标签
    ledger_kt = (ANDROID_DIR / 'ui' / 'screens' / 'StockLedgerReportScreen.kt').read_text(encoding='utf-8')
    assert 'internal fun stockLedgerReferenceLabel(' in ledger_kt
    assert 'stockLedgerReferenceLabel(item, movement)' in ledger_kt


@contextlib.contextmanager
def _isolated_ctx():
    from scripts.verify_db_guard import require_isolated_test_runtime
    require_isolated_test_runtime()
    if str(APP_DIR) not in sys.path:
        sys.path.insert(0, str(APP_DIR))
    import app as w
    from werkzeug.security import generate_password_hash

    with audit_app_context(w):
        w.db.drop_all()
        w.db.create_all()
        wh_a = w.Warehouse(code='WH-TA', name='收尾甲仓', is_default=True, status='active')
        wh_off = w.Warehouse(code='WH-TOFF', name='停用仓', is_default=False, status='inactive')
        unit = w.Unit(code='PCS', name='件')
        cat = w.MaterialCategory(code='CAT', name='默认')
        sup1 = w.Supplier(code='SUP-1', name='供应商甲')
        sup2 = w.Supplier(code='SUP-2', name='供应商乙')
        user = w.User(
            username='admin', password_hash=generate_password_hash('Admin@2026'),
            role='admin', must_change_password=False,
        )
        w.db.session.add_all([wh_a, wh_off, unit, cat, sup1, sup2, user])
        w.db.session.flush()
        mat = w.Material(
            code='M-TAIL-01', name='收尾测试料', category_id=cat.id,
            unit_id=unit.id, supplier_id=sup1.id, stock=0, price=10,
        )
        w.db.session.add(mat)
        w.db.session.commit()

        c = w.app.test_client()
        with c.session_transaction() as sess:
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True
        yield w, c, {
            'wh_a': wh_a.name, 'wh_off': wh_off.name,
            'sup1_id': sup1.id, 'sup2_id': sup2.id,
            'mat_id': mat.id, 'user_id': user.id,
        }
        w.db.session.remove()


@pytest.mark.skipif(not ISOLATED_MEMORY, reason='Flask+SQLite 集成验证需要项目隔离内存库')
def test_aud005b_005c_009b_copy_guards_and_selection_rollback():
    """集成验证：停用仓不可复制、采购复制加锁不超占、跨单选单失败回滚后下一次合法写入正常。"""
    with _isolated_ctx() as (w, c, ids):
        # 1) AUD-005c: 停用仓的入库单不能复制
        in_off = w.InOrder(
            order_no='IN-OFF-WH', date=date.today(), business_type='其他入库',
            warehouse=ids['wh_off'], status='pending', operator_id=ids['user_id'],
        )
        w.db.session.add(in_off)
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(
            in_order_id=in_off.id, material_id=ids['mat_id'], quantity=5, price=10, amount=50,
        ))
        w.db.session.commit()

        r_off = c.post(f'/in_order/{in_off.id}/copy', json={})
        assert r_off.status_code == 400, r_off.get_json()
        assert '停用' in (r_off.get_json() or {}).get('msg', '')
        w.db.session.expire_all()
        assert w.InOrder.query.count() == 1

        # 2) AUD-005b: 采购订单 10，先下推 6；复制该 6 件草稿会超剩余 4 被拒，再下推 4 成功
        po1 = w.PurchaseOrder(
            order_no='PO-TAIL-1', date=date.today(), supplier_id=ids['sup1_id'],
            status='pending', total_amount=100, operator_id=ids['user_id'],
        )
        po2 = w.PurchaseOrder(
            order_no='PO-TAIL-2', date=date.today(), supplier_id=ids['sup2_id'],
            status='pending', total_amount=50, operator_id=ids['user_id'],
        )
        w.db.session.add_all([po1, po2])
        w.db.session.flush()
        po1_item = w.PurchaseOrderItem(
            purchase_order_id=po1.id, material_id=ids['mat_id'],
            quantity=10, received_quantity=0, price=10, amount=100,
        )
        po2_item = w.PurchaseOrderItem(
            purchase_order_id=po2.id, material_id=ids['mat_id'],
            quantity=5, received_quantity=0, price=10, amount=50,
        )
        w.db.session.add_all([po1_item, po2_item])
        w.db.session.commit()
        po1_id, po1_item_id, po2_item_id = po1.id, po1_item.id, po2_item.id

        r_push1 = c.post(f'/purchase_order/{po1_id}/create_in_order', json={
            'warehouse': ids['wh_a'],
            'items': [{'item_id': po1_item_id, 'quantity': 6}],
        })
        assert r_push1.status_code == 200 and r_push1.get_json()['status'] == 'success'
        pushed_in_id = r_push1.get_json()['id']

        r_copy_over = c.post(f'/in_order/{pushed_in_id}/copy', json={})
        assert r_copy_over.status_code == 400
        w.db.session.expire_all()
        assert w.db.session.get(w.PurchaseOrderItem, po1_item_id).received_quantity == 6

        # 3) AUD-009b: 跨供应商选单失败早退并显式回滚后，第二个合法选单请求正常写入、无残留
        before_in_cnt = w.InOrder.query.count()
        r_cross_sup = c.post('/purchase_order/create_in_order_from_selection', json={
            'warehouse': ids['wh_a'],
            'items': [
                {'purchase_order_item_id': po1_item_id, 'quantity': 2},
                {'purchase_order_item_id': po2_item_id, 'quantity': 2},
            ],
        })
        assert r_cross_sup.status_code == 400
        assert '同一供应商' in (r_cross_sup.get_json() or {}).get('msg', '')
        w.db.session.expire_all()
        assert w.InOrder.query.count() == before_in_cnt
        assert w.db.session.get(w.PurchaseOrderItem, po1_item_id).received_quantity == 6
        assert w.db.session.get(w.PurchaseOrderItem, po2_item_id).received_quantity == 0

        r_valid_sel = c.post('/purchase_order/create_in_order_from_selection', json={
            'warehouse': ids['wh_a'],
            'items': [{'purchase_order_item_id': po1_item_id, 'quantity': 4}],
        })
        assert r_valid_sel.status_code == 200 and r_valid_sel.get_json()['status'] == 'success'
        w.db.session.expire_all()
        assert w.InOrder.query.count() == before_in_cnt + 1
        assert w.db.session.get(w.PurchaseOrderItem, po1_item_id).received_quantity == 10
