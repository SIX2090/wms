# -*- coding: utf-8 -*-
"""AUD-009a 回归测试：采购待收（尚未完成实收）口径、草稿占用隔离与 AI 短交业务依据。

用户拍板验收例：
- 订单 10，建 6 和 4 两张收货草稿：实收 0、待收 10、草稿占用 10、可下推 0；
- 完成第一张（6）后：实收 6、待收 4、草稿占用 4、可下推 0；
- 反提交第一张（6）后：恢复实收 0、待收 10、草稿占用 10、可下推 0；
- 正常未逾期且未结案的分批到货不报“供应商短交”；具备逾期或结案少收依据时才报短交。
"""
from __future__ import annotations

import ast
import contextlib
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
APP_PY = APP_DIR / 'app.py'
REPLENISH_TPL = APP_DIR / 'templates' / 'ai_replenishment.html'
REPLENISH_SMART_TPL = APP_DIR / 'templates' / 'ai_replenishment_smart.html'
_IS_LINUX_ISOLATED = sys.platform.startswith('linux') and os.environ.get('WMS_TEST_ISOLATED') == '1'


def test_aud009a_purchase_pending_receipt_and_short_delivery_contracts_ast():
    """Part A（离线契约）：验证采购待收子查询、短交业务依据函数及补货页文案。"""
    src = APP_PY.read_text(encoding='utf-8')
    src += '\n' + (APP_DIR / 'services/purchase_execution.py').read_text(encoding='utf-8')
    src += '\n' + (APP_DIR / 'services/purchase_monitor.py').read_text(encoding='utf-8')
    tree = ast.parse(src)
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    for name in (
        '_purchase_pending_draft_receipts_subquery',
        '_purchase_pending_receipt_line_expr',
        'get_purchase_in_transit',
        'get_purchase_in_transit_by_material',
        '_purchase_item_short_delivery_basis',
        '_ai_pf_query_short_delivery',
        '_ai_pf_query_supplier_followup_list',
    ):
        assert name in funcs, f'缺少函数 {name}'

    transit_src = ast.get_source_segment(src, funcs['get_purchase_in_transit']) or ''
    assert '_purchase_completed_receipts_subquery' in transit_src
    assert '_purchase_pending_draft_receipts_subquery' in transit_src

    short_src = ast.get_source_segment(src, funcs['_ai_pf_query_short_delivery']) or ''
    followup_src = ast.get_source_segment(src, funcs['_ai_pf_query_supplier_followup_list']) or ''
    assert '_purchase_item_short_delivery_basis' in short_src
    assert '_purchase_item_short_delivery_basis' in followup_src

    assert '采购待收' in REPLENISH_TPL.read_text(encoding='utf-8')
    assert '采购待收' in REPLENISH_SMART_TPL.read_text(encoding='utf-8')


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
    if not getattr(w.app, '_aud009_clear_login_user', False):
        @w.app.before_request
        def _clear_login_user():
            g.pop('_login_user', None)
        w.app._aud009_clear_login_user = True

    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        wh = w.Warehouse(code='WH-PO', name='采购测试仓', is_default=True, status='active')
        unit = w.Unit(code='PCS', name='件')
        cat = w.MaterialCategory(code='CAT', name='默认')
        sup = w.Supplier(code='SUP-PO', name='鑫达轴承')
        user = w.User(
            username='admin', password_hash=generate_password_hash('Admin@2026'),
            role='admin', must_change_password=False,
        )
        w.db.session.add_all([wh, unit, cat, sup, user])
        w.db.session.flush()
        mat = w.Material(
            code='M-PO-6204', name='深沟球轴承', spec='6204',
            category_id=cat.id, unit_id=unit.id, supplier_id=sup.id,
            stock=0, min_stock=12, max_stock=20,
        )
        w.db.session.add(mat)
        w.db.session.commit()

        c = w.app.test_client()
        with c.session_transaction() as sess:
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True
        yield w, c, {
            'wh_id': wh.id, 'wh_name': wh.name,
            'sup_id': sup.id, 'mat_id': mat.id, 'user_id': user.id,
        }
        w.db.session.remove()


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Flask+SQLite 集成验证在隔离 Linux CI 运行')
def test_aud009a_purchase_pending_receipt_lifecycle_and_short_delivery_basis():
    """完整跑通订单 10 → 建 6 和 4 两张草稿 → 完成第一张 → 反提交第一张，以及 AI 短交判定。"""
    with _isolated_ctx() as (w, c, ids):
        future_due = date.today() + timedelta(days=7)
        past_due = date.today() - timedelta(days=5)

        po = w.PurchaseOrder(
            order_no='PO-AUD009-01', date=date.today(), expected_date=future_due,
            supplier_id=ids['sup_id'], status='pending', total_amount=100, operator_id=ids['user_id'],
        )
        w.db.session.add(po)
        w.db.session.flush()
        po_item = w.PurchaseOrderItem(
            purchase_order_id=po.id, material_id=ids['mat_id'],
            quantity=10, received_quantity=0, price=10, amount=100,
        )
        w.db.session.add(po_item)
        w.db.session.commit()
        po_id, po_item_id = po.id, po_item.id

        # 1) 下推两张收货草稿：6 件 和 4 件
        r1 = c.post(f'/purchase_order/{po_id}/create_in_order', json={
            'warehouse': ids['wh_name'],
            'items': [{'item_id': po_item_id, 'quantity': 6}],
        })
        assert r1.status_code == 200 and r1.get_json()['status'] == 'success', r1.get_json()
        in1_id = r1.get_json()['id']

        r2 = c.post(f'/purchase_order/{po_id}/create_in_order', json={
            'warehouse': ids['wh_name'],
            'items': [{'item_id': po_item_id, 'quantity': 4}],
        })
        assert r2.status_code == 200 and r2.get_json()['status'] == 'success', r2.get_json()

        w.db.session.expire_all()
        po_obj = w.db.session.get(w.PurchaseOrder, po_id)
        exec_1 = w.build_purchase_order_execution(po_obj)[po_item_id]
        # 实收 0、草稿占用 10、可下推 0、采购待收 10
        assert exec_1['completed_quantity'] == 0
        assert exec_1['pending_receive_quantity'] == 10
        assert exec_1['remaining_to_push'] == 0
        assert w.get_purchase_in_transit(material_id=ids['mat_id']) == 10.0
        assert w.get_purchase_in_transit_by_material([ids['mat_id']]).get(ids['mat_id']) == 10.0
        on_order_1, _ = w._ai_replenishment_open_qty([ids['mat_id']])
        assert on_order_1.get(ids['mat_id']) == 10.0
        # 再次尝试下推 1 件仍应被草稿占用拦住
        r_over = c.post(f'/purchase_order/{po_id}/create_in_order', json={
            'warehouse': ids['wh_name'],
            'items': [{'item_id': po_item_id, 'quantity': 1}],
        })
        assert r_over.status_code == 400

        # 2) 完成第一张（6 件）：实收 6、待收 4、草稿占用 4、可下推 0
        r_comp = c.post(f'/in_order/{in1_id}/complete', json={'force': True})
        assert r_comp.status_code == 200 and r_comp.get_json()['status'] == 'success', r_comp.get_json()
        w.db.session.expire_all()
        po_obj = w.db.session.get(w.PurchaseOrder, po_id)
        exec_2 = w.build_purchase_order_execution(po_obj)[po_item_id]
        assert exec_2['completed_quantity'] == 6
        assert exec_2['pending_receive_quantity'] == 4
        assert exec_2['remaining_to_push'] == 0
        assert w.get_purchase_in_transit(material_id=ids['mat_id']) == 4.0
        on_order_2, _ = w._ai_replenishment_open_qty([ids['mat_id']])
        assert on_order_2.get(ids['mat_id']) == 4.0

        # 正常分批到货（未逾期、未结案）不得报为供应商短交
        short_cnt_normal, short_items_normal = w._ai_pf_query_short_delivery()
        assert short_cnt_normal == 0 and short_items_normal == []
        followups_normal = w._ai_pf_query_supplier_followup_list()
        assert all(f['short_delivery_count'] == 0 for f in followups_normal)

        # 3) 反提交第一张（6 件）：恢复实收 0、待收 10、草稿占用 10、可下推 0
        r_rev = c.post(f'/in_order/{in1_id}/revert')
        assert r_rev.status_code == 200 and r_rev.get_json()['status'] == 'success', r_rev.get_json()
        w.db.session.expire_all()
        po_obj = w.db.session.get(w.PurchaseOrder, po_id)
        exec_3 = w.build_purchase_order_execution(po_obj)[po_item_id]
        assert exec_3['completed_quantity'] == 0
        assert exec_3['pending_receive_quantity'] == 10
        assert exec_3['remaining_to_push'] == 0
        assert w.get_purchase_in_transit(material_id=ids['mat_id']) == 10.0

        # 4) 具备逾期或已关闭未收齐依据时，才认定为供应商短交
        po_overdue = w.PurchaseOrder(
            order_no='PO-AUD009-OVERDUE', date=past_due - timedelta(days=2),
            expected_date=past_due, supplier_id=ids['sup_id'],
            status='partial', total_amount=100, operator_id=ids['user_id'],
        )
        po_closed = w.PurchaseOrder(
            order_no='PO-AUD009-CLOSED', date=past_due - timedelta(days=3),
            expected_date=future_due, supplier_id=ids['sup_id'],
            status='closed', total_amount=50, operator_id=ids['user_id'],
        )
        w.db.session.add_all([po_overdue, po_closed])
        w.db.session.flush()
        w.db.session.add_all([
            w.PurchaseOrderItem(
                purchase_order_id=po_overdue.id, material_id=ids['mat_id'],
                quantity=10, received_quantity=6, price=10, amount=100,
            ),
            w.PurchaseOrderItem(
                purchase_order_id=po_closed.id, material_id=ids['mat_id'],
                quantity=5, received_quantity=2, price=10, amount=50,
            ),
        ])
        w.db.session.commit()

        short_cnt_basis, short_items_basis = w._ai_pf_query_short_delivery()
        assert short_cnt_basis == 2
        titles = {it['title'] for it in short_items_basis}
        assert any('PO-AUD009-OVERDUE' in t for t in titles)
        assert any('PO-AUD009-CLOSED' in t for t in titles)
        assert not any('PO-AUD009-01' in t for t in titles)
        assert all(it['extra'].get('basis') for it in short_items_basis)
