# -*- coding: utf-8 -*-
"""采购管理功能审计第二批修复回归测试（D-04 关单防错与并发互斥 + D-03/AUD-009a 采购待收双口径）。

覆盖范围：
1. A9 公共函数精确绑定测试：
   - find_pending_in_orders_for_purchase_order
   - get_purchase_order_completed_receipt_signature
   - check_purchase_order_not_closed_for_inbound
2. D-04：
   - 存在未完成关联采购入库草稿（单单表头关联 & 跨单仅行级关联）时阻止关单，并列出全部草稿单号；
   - 历史已关闭采购单遗留的未完成草稿在单张完成（含 force=true）、批量完成、手机草稿确认与修改数量时均被拒绝，
     提示先重新打开采购单，既不自动删除草稿也不自动重开采购单；人工重新打开后允许完成；
   - 采购员关单与仓管完成收货并发执行互斥，不会同时成功留下矛盾状态。
3. D-03 / AUD-009a：
   - 报告原样本：两单订 10 和 8、仅建 4 件草稿、实收 0 → 补货预测、首页待办、采购单列表、
     采购到货 AI 工作台、AI 采购工作台与供应商履约分析统一展示采购待收 18、可再下推 14；
   - 不改 PurchaseOrderItem.received_quantity 占用语义，重复下推超余量继续被拦截；
   - 正常分批待收不报供应商短交，未完成草稿超量不报已到超收；
   - 采购退货后毛收、净收、退货量与可再下推口径继续按原约定分别展示。
"""
from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


@pytest.fixture
def env():
    """沿用 conftest 隔离内存库（StaticPool），遵循 R7 不在模块顶层 push app_context。"""
    import app as w
    from werkzeug.security import generate_password_hash
    from services.warehouse_stock_service import apply_opening_balance

    w.app.config['TESTING'] = True
    w.app.config['WTF_CSRF_ENABLED'] = False

    with w.app.app_context():
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()

        wh_a = w.Warehouse(code='WH-B2-A', name='二批A仓', is_default=True, status='active')
        wh_b = w.Warehouse(code='WH-B2-B', name='二批B仓', is_default=False, status='active')
        unit = w.Unit(code='PCS', name='件')
        cat = w.MaterialCategory(code='CAT-B2', name='二批分类')
        sup = w.Supplier(code='SUP-B2-A', name='二批供应商甲')
        admin_user = w.User(
            username='b2_admin', password_hash=generate_password_hash('Admin@2026'),
            role='admin', status='normal', must_change_password=False,
        )
        buyer_user = w.User(
            username='b2_buyer', password_hash=generate_password_hash('Buyer@2026'),
            role='purchase', status='normal', must_change_password=False,
        )
        wh_user = w.User(
            username='b2_warehouse', password_hash=generate_password_hash('Ware@2026'),
            role='warehouse', status='normal', must_change_password=False,
        )
        w.db.session.add_all([wh_a, wh_b, unit, cat, sup, admin_user, buyer_user, wh_user])
        w.db.session.flush()

        mat = w.Material(
            code='M-B2-001', name='二批测试轴承', spec='6204-B2',
            category_id=cat.id, unit_id=unit.id, supplier_id=sup.id,
            price=11.30, stock=2, min_stock=20, max_stock=30,
        )
        w.db.session.add(mat)
        w.db.session.flush()
        ok, err = apply_opening_balance(mat, 2, warehouse=wh_a.name, operator_id=admin_user.id)
        assert ok, err
        w.set_system_setting('purchase_return_requires_order', '1')
        w.set_system_setting('purchase_receipt_strict_order', '1')
        w.set_system_setting('purchase_over_receive_control_mode', 'forbid')
        w.db.session.commit()

        ids = {
            'wh_a_id': wh_a.id,
            'wh_a_name': wh_a.name,
            'wh_b_id': wh_b.id,
            'wh_b_name': wh_b.name,
            'sup_id': sup.id,
            'sup_name': sup.name,
            'mat_id': mat.id,
            'mat_code': mat.code,
            'admin_id': admin_user.id,
            'buyer_id': buyer_user.id,
            'wh_user_id': wh_user.id,
        }

    def _client_for(user_id):
        c = w.app.test_client()
        with c.session_transaction() as sess:
            sess['_user_id'] = str(user_id)
            sess['user_id'] = str(user_id)
            sess['_fresh'] = True
        return c

    yield w, _client_for, ids

    with w.app.app_context():
        w.db.session.remove()


def _create_po(w, ids, order_no, qty, *, expected_date=None, status='pending', price=11.30):
    po = w.PurchaseOrder(
        order_no=order_no,
        date=date.today(),
        expected_date=expected_date or (date.today() + timedelta(days=7)),
        supplier_id=ids['sup_id'],
        status=status,
        total_amount=round(qty * price, 2),
        operator_id=ids['buyer_id'],
    )
    w.db.session.add(po)
    w.db.session.flush()
    po_item = w.PurchaseOrderItem(
        purchase_order_id=po.id,
        material_id=ids['mat_id'],
        quantity=qty,
        received_quantity=0,
        price=price,
        amount=round(qty * price, 2),
    )
    w.db.session.add(po_item)
    w.db.session.commit()
    return po.id, po_item.id


def test_find_pending_in_orders_for_purchase_order(env):
    """A9 精确绑定：同时发现表头级和跨单行级未完成入库草稿，排除已完成单据。"""
    from services.in_order_completion import find_pending_in_orders_for_purchase_order

    w, _client_for, ids = env
    with w.app.app_context():
        po1_id, po1_item_id = _create_po(w, ids, 'PO-A9-01', 10)
        po2_id, po2_item_id = _create_po(w, ids, 'PO-A9-02', 10)

        # 1) 表头关联 pending 草稿
        in_hdr = w.InOrder(
            order_no='IN-A9-HDR', date=date.today(), supplier_id=ids['sup_id'],
            business_type='采购入库', warehouse=ids['wh_a_name'],
            source_purchase_order_id=po1_id, status='pending', operator_id=ids['wh_user_id'],
        )
        # 2) 跨单仅行级关联 pending 草稿（source_purchase_order_id=None）
        in_multi = w.InOrder(
            order_no='IN-A9-MULTI', date=date.today(), supplier_id=ids['sup_id'],
            business_type='采购入库', warehouse=ids['wh_a_name'],
            source_purchase_order_id=None, status='pending', operator_id=ids['wh_user_id'],
        )
        # 3) 已完成入库单不应计入未完成草稿
        in_done = w.InOrder(
            order_no='IN-A9-DONE', date=date.today(), supplier_id=ids['sup_id'],
            business_type='采购入库', warehouse=ids['wh_a_name'],
            source_purchase_order_id=po1_id, status='completed', operator_id=ids['wh_user_id'],
        )
        w.db.session.add_all([in_hdr, in_multi, in_done])
        w.db.session.flush()
        w.db.session.add_all([
            w.InOrderItem(in_order_id=in_hdr.id, material_id=ids['mat_id'],
                          source_purchase_order_item_id=po1_item_id, quantity=2, price=11.30, amount=22.60),
            w.InOrderItem(in_order_id=in_multi.id, material_id=ids['mat_id'],
                          source_purchase_order_item_id=po1_item_id, quantity=3, price=11.30, amount=33.90),
            w.InOrderItem(in_order_id=in_multi.id, material_id=ids['mat_id'],
                          source_purchase_order_item_id=po2_item_id, quantity=4, price=11.30, amount=45.20),
            w.InOrderItem(in_order_id=in_done.id, material_id=ids['mat_id'],
                          source_purchase_order_item_id=po1_item_id, quantity=1, price=11.30, amount=11.30),
        ])
        w.db.session.commit()

        po1_drafts = find_pending_in_orders_for_purchase_order(po1_id)
        po2_drafts = find_pending_in_orders_for_purchase_order(po2_id)
        assert [d.order_no for d in po1_drafts] == ['IN-A9-HDR', 'IN-A9-MULTI']
        assert [d.order_no for d in po2_drafts] == ['IN-A9-MULTI']
        assert find_pending_in_orders_for_purchase_order(None) == []


def test_get_purchase_order_completed_receipt_signature(env):
    """A9 精确绑定：已完成关联入库单数与实收数量随入库完成精确变化。"""
    from services.in_order_completion import get_purchase_order_completed_receipt_signature

    w, client_for, ids = env
    with w.app.app_context():
        po_id, po_item_id = _create_po(w, ids, 'PO-SIG-01', 10)
        assert get_purchase_order_completed_receipt_signature(po_id) == (0, 0.0)
        assert get_purchase_order_completed_receipt_signature(None) == (0, 0.0)

    wh_client = client_for(ids['wh_user_id'])
    r_push = wh_client.post(f'/purchase_order/{po_id}/create_in_order', json={
        'warehouse': ids['wh_a_name'],
        'items': [{'item_id': po_item_id, 'quantity': 4}],
    })
    assert r_push.status_code == 200, r_push.get_json()
    in_id = r_push.get_json()['id']

    with w.app.app_context():
        assert get_purchase_order_completed_receipt_signature(po_id) == (0, 0.0)

    r_done = wh_client.post(f'/in_order/{in_id}/complete?force=true')
    assert r_done.status_code == 200, r_done.get_json()
    with w.app.app_context():
        assert get_purchase_order_completed_receipt_signature(po_id) == (1, 4.0)


def test_check_purchase_order_not_closed_for_inbound(env):
    """A9 精确绑定：任一表头或行级关联采购单已关闭时拒绝完成并点名提示重新打开。"""
    from services.in_order_completion import check_purchase_order_not_closed_for_inbound

    w, _client_for, ids = env
    with w.app.app_context():
        po_open_id, po_open_item_id = _create_po(w, ids, 'PO-CHK-OPEN', 10, status='pending')
        po_closed_id, po_closed_item_id = _create_po(w, ids, 'PO-CHK-CLOSED', 10, status='closed')

        in_ok = w.InOrder(
            order_no='IN-CHK-OK', date=date.today(), supplier_id=ids['sup_id'],
            business_type='采购入库', warehouse=ids['wh_a_name'],
            source_purchase_order_id=po_open_id, status='pending', operator_id=ids['wh_user_id'],
        )
        in_bad = w.InOrder(
            order_no='IN-CHK-BAD', date=date.today(), supplier_id=ids['sup_id'],
            business_type='采购入库', warehouse=ids['wh_a_name'],
            source_purchase_order_id=None, status='pending', operator_id=ids['wh_user_id'],
        )
        w.db.session.add_all([in_ok, in_bad])
        w.db.session.flush()
        w.db.session.add_all([
            w.InOrderItem(in_order_id=in_ok.id, material_id=ids['mat_id'],
                          source_purchase_order_item_id=po_open_item_id, quantity=3, price=11.30, amount=33.90),
            w.InOrderItem(in_order_id=in_bad.id, material_id=ids['mat_id'],
                          source_purchase_order_item_id=po_open_item_id, quantity=2, price=11.30, amount=22.60),
            w.InOrderItem(in_order_id=in_bad.id, material_id=ids['mat_id'],
                          source_purchase_order_item_id=po_closed_item_id, quantity=2, price=11.30, amount=22.60),
        ])
        w.db.session.commit()

        ok1, msg1 = check_purchase_order_not_closed_for_inbound(in_ok)
        assert ok1 is True and msg1 is None

        ok2, msg2 = check_purchase_order_not_closed_for_inbound(in_bad)
        assert ok2 is False
        assert 'PO-CHK-CLOSED' in msg2
        assert '重新打开' in msg2


def test_d04_close_blocked_with_pending_drafts_header_and_line_level(env):
    """D-04：存在未完成关联采购入库草稿时阻止关单并列出草稿单号，不自动删草稿；清理草稿后方可关单。"""
    w, client_for, ids = env
    with w.app.app_context():
        po1_id, po1_item_id = _create_po(w, ids, 'PO-D04-01', 10)
        po2_id, po2_item_id = _create_po(w, ids, 'PO-D04-02', 8)

    wh_client = client_for(ids['wh_user_id'])
    buyer_client = client_for(ids['buyer_id'])

    # 1) PO-1 单单下推 4 件草稿
    r1 = wh_client.post(f'/purchase_order/{po1_id}/create_in_order', json={
        'warehouse': ids['wh_a_name'],
        'items': [{'item_id': po1_item_id, 'quantity': 4}],
    })
    assert r1.status_code == 200, r1.get_json()
    draft1_id = r1.get_json()['id']
    draft1_no = r1.get_json()['order_no']

    # 2) PO-1 + PO-2 跨单选单生成第二张草稿（source_purchase_order_id=None，纯行级关联）
    r2 = wh_client.post('/purchase_order/create_in_order_from_selection', json={
        'warehouse': ids['wh_a_name'],
        'items': [
            {'item_id': po1_item_id, 'quantity': 2},
            {'item_id': po2_item_id, 'quantity': 3},
        ],
    })
    assert r2.status_code == 200, r2.get_json()
    draft2_id = r2.get_json()['id']
    draft2_no = r2.get_json()['order_no']

    # 3) 采购员尝试关闭 PO-1：必须 400 阻止并同时列出两张草稿单号
    rc1 = buyer_client.post(f'/purchase_order/{po1_id}/close', json={'reason': '测试有草稿关单'})
    assert rc1.status_code == 400, rc1.get_json()
    body1 = rc1.get_json()
    assert draft1_no in body1['msg'] and draft2_no in body1['msg'], body1
    assert set(body1.get('pending_in_order_nos', [])) == {draft1_no, draft2_no}

    # 4) 采购员尝试关闭 PO-2（仅通过跨单选单行级关联）：同样必须 400 阻止并列出草稿单号
    rc2 = buyer_client.post(f'/purchase_order/{po2_id}/close', json={'reason': '测试跨单草稿关单'})
    assert rc2.status_code == 400, rc2.get_json()
    body2 = rc2.get_json()
    assert draft2_no in body2['msg'], body2
    assert body2.get('pending_in_order_nos') == [draft2_no]

    # 核实：两张采购单未关闭，两张草稿均未被自动删除
    with w.app.app_context():
        assert w.db.session.get(w.PurchaseOrder, po1_id).status == 'pending'
        assert w.db.session.get(w.PurchaseOrder, po2_id).status == 'pending'
        assert w.db.session.get(w.InOrder, draft1_id).status == 'pending'
        assert w.db.session.get(w.InOrder, draft2_id).status == 'pending'

    # 5) 仓管完成 draft1、删除 draft2 后，PO-1（此时 partial）与 PO-2（此时 pending）均允许正常关闭
    assert wh_client.post(f'/in_order/{draft1_id}/complete?force=true').status_code == 200
    assert wh_client.post(f'/in_order/{draft2_id}/delete').status_code == 200

    rc1_ok = buyer_client.post(f'/purchase_order/{po1_id}/close', json={'reason': '余量不再收货'})
    assert rc1_ok.status_code == 200 and rc1_ok.get_json()['status'] == 'success', rc1_ok.get_json()
    rc2_ok = buyer_client.post(f'/purchase_order/{po2_id}/close', json={'reason': '取消采购'})
    assert rc2_ok.status_code == 200 and rc2_ok.get_json()['status'] == 'success', rc2_ok.get_json()

    with w.app.app_context():
        assert w.db.session.get(w.PurchaseOrder, po1_id).status == 'closed'
        assert w.db.session.get(w.PurchaseOrder, po2_id).status == 'closed'


def test_d04_closed_po_legacy_draft_blocked_across_all_completion_and_edit_paths(env):
    """D-04：历史已关闭采购单的遗留草稿在单张/批量/手机完成与改数时均被拒且提示重开，不删草稿也不自动重开。"""
    w, client_for, ids = env
    with w.app.app_context():
        po_closed_id, po_closed_item_id = _create_po(w, ids, 'PO-D04-LEGACY', 10, status='pending')
        po_ok_id, po_ok_item_id = _create_po(w, ids, 'PO-D04-NORMAL', 10, status='pending')

    wh_client = client_for(ids['wh_user_id'])
    buyer_client = client_for(ids['buyer_id'])

    # 先正常下推两张草稿，再模拟历史数据库里 PO-D04-LEGACY 已经 closed
    r_leg = wh_client.post(f'/purchase_order/{po_closed_id}/create_in_order', json={
        'warehouse': ids['wh_a_name'],
        'items': [{'item_id': po_closed_item_id, 'quantity': 4}],
    })
    assert r_leg.status_code == 200, r_leg.get_json()
    legacy_in_id = r_leg.get_json()['id']
    legacy_in_no = r_leg.get_json()['order_no']

    r_ok = wh_client.post(f'/purchase_order/{po_ok_id}/create_in_order', json={
        'warehouse': ids['wh_a_name'],
        'items': [{'item_id': po_ok_item_id, 'quantity': 3}],
    })
    assert r_ok.status_code == 200, r_ok.get_json()
    normal_in_id = r_ok.get_json()['id']

    with w.app.app_context():
        po_leg = w.db.session.get(w.PurchaseOrder, po_closed_id)
        po_leg.status = 'closed'
        legacy_item_id = w.InOrderItem.query.filter_by(in_order_id=legacy_in_id).first().id
        stock_before = w.db.session.get(w.Material, ids['mat_id']).stock
        txn_before = w.StockTransaction.query.count()
        w.db.session.commit()

    # 1) 单张完成（不带 force & 带 force=true）均必须拒绝并提示重新打开
    for url in (f'/in_order/{legacy_in_id}/complete', f'/in_order/{legacy_in_id}/complete?force=true'):
        r_single = wh_client.post(url)
        assert r_single.status_code == 400, r_single.get_json()
        msg = r_single.get_json()['msg']
        assert 'PO-D04-LEGACY' in msg and '重新打开' in msg, msg

    # 2) 手机端草稿确认必须拒绝并提示重新打开
    r_mob = wh_client.post(f'/mobile/api/scan_draft_confirm/{legacy_in_id}', json={'order_type': 'in'})
    assert r_mob.status_code == 400, r_mob.get_json()
    assert 'PO-D04-LEGACY' in r_mob.get_json()['msg'] and '重新打开' in r_mob.get_json()['msg']

    # 3) 修改遗留草稿数量也必须拒绝并提示重新打开
    from services.document_edit_guard import HEADER as DOC_REV_HEADER, document_row_revision
    with w.app.app_context():
        legacy_rev = document_row_revision(
            'in_order', w.db.session.get(w.InOrder, legacy_in_id), user_id=ids['wh_user_id']
        )
    r_edit = wh_client.post('/in_order/item/update', data={
        'id': str(legacy_item_id),
        'quantity': '5',
        'price': '11.30',
    }, headers={DOC_REV_HEADER: legacy_rev})
    assert r_edit.status_code == 400, r_edit.get_json()
    assert 'PO-D04-LEGACY' in r_edit.get_json()['msg'] and '重新打开' in r_edit.get_json()['msg']

    # 核实：遗留草稿仍为 pending（未自动删）、采购单仍为 closed（未自动重开）、库存和流水零变动
    with w.app.app_context():
        assert w.db.session.get(w.InOrder, legacy_in_id).status == 'pending'
        assert w.db.session.get(w.PurchaseOrder, po_closed_id).status == 'closed'
        assert w.db.session.get(w.Material, ids['mat_id']).stock == stock_before
        assert w.StockTransaction.query.count() == txn_before

    # 4) 批量完成混选遗留草稿与正常草稿：遗留草稿跳过并提示重开，正常草稿正常完成
    r_batch = wh_client.post('/in_order/batch_complete', json={'ids': [legacy_in_id, normal_in_id]})
    assert r_batch.status_code == 200, r_batch.get_json()
    batch_data = r_batch.get_json()
    assert batch_data['completed'] == 1, batch_data
    assert legacy_in_no in batch_data['msg'] and '重新打开' in batch_data['msg'], batch_data

    with w.app.app_context():
        assert w.db.session.get(w.InOrder, legacy_in_id).status == 'pending'
        assert w.db.session.get(w.InOrder, normal_in_id).status == 'completed'
        assert w.db.session.get(w.PurchaseOrder, po_closed_id).status == 'closed'
        assert w.db.session.get(w.Material, ids['mat_id']).stock == stock_before + 3

    # 5) 采购员显式重新打开后，遗留草稿可以正常完成入库
    r_reopen = buyer_client.post(f'/purchase_order/{po_closed_id}/reopen')
    assert r_reopen.status_code == 200 and r_reopen.get_json()['status'] == 'success', r_reopen.get_json()
    r_after_reopen = wh_client.post(f'/in_order/{legacy_in_id}/complete?force=true')
    assert r_after_reopen.status_code == 200 and r_after_reopen.get_json()['status'] == 'success', r_after_reopen.get_json()

    with w.app.app_context():
        assert w.db.session.get(w.InOrder, legacy_in_id).status == 'completed'
        assert w.db.session.get(w.PurchaseOrder, po_closed_id).status == 'partial'
        assert w.db.session.get(w.Material, ids['mat_id']).stock == stock_before + 7


def test_d04_concurrent_close_and_complete_mutually_exclusive(monkeypatch, request):
    """D-04：真实独立连接下验证“采购员关单”与“仓管完成收货”并发互斥（覆盖 pending/partial 自由并发 + 临界区 409 拦截）。"""
    import tempfile
    import threading
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL
    from sqlalchemy.pool import NullPool
    from werkzeug.security import generate_password_hash
    from scripts.verify_db_guard import require_isolated_test_runtime, validate_owned_test_file
    from services.warehouse_stock_service import apply_opening_balance
    from services.in_order_completion import find_pending_in_orders_for_purchase_order
    import app as w

    profile = require_isolated_test_runtime()
    monkeypatch.setitem(w.app.config, 'TESTING', True)
    monkeypatch.setitem(w.app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr('routes.print_queue.enqueue_auto_print_job', lambda *a, **k: None)

    with tempfile.TemporaryDirectory(prefix='d04-close-race-', dir=profile) as directory:
        database = Path(directory) / 'd04_race.sqlite'
        with database.open('xb'):
            pass
        assert validate_owned_test_file(database) == database
        engine = create_engine(
            URL.create('sqlite', database=str(database)),
            poolclass=NullPool,
            connect_args={'timeout': 20, 'check_same_thread': False},
        )
        with w.app.app_context():
            w.db.session.remove()
            engines = w.db.engines
            previous = engines[None]
            engines[None] = engine
        try:
            with w.app.app_context():
                w.db.create_all()
                wh_a = w.Warehouse(code='WH-D04-R', name='并发A仓', is_default=True, status='active')
                unit = w.Unit(code='PCS', name='件')
                cat = w.MaterialCategory(code='CAT-D04-R', name='并发分类')
                sup = w.Supplier(code='SUP-D04-R', name='并发供应商')
                buyer_user = w.User(
                    username='d04_race_buyer', password_hash=generate_password_hash('Buyer@2026'),
                    role='purchase', status='normal', must_change_password=False,
                )
                wh_user = w.User(
                    username='d04_race_wh', password_hash=generate_password_hash('Ware@2026'),
                    role='warehouse', status='normal', must_change_password=False,
                )
                w.db.session.add_all([wh_a, unit, cat, sup, buyer_user, wh_user])
                w.db.session.flush()
                mat = w.Material(
                    code='M-D04-R', name='并发轴承', spec='6204-R',
                    category_id=cat.id, unit_id=unit.id, supplier_id=sup.id,
                    price=11.30, stock=2, min_stock=10, max_stock=30,
                )
                w.db.session.add(mat)
                w.db.session.flush()
                ok, err = apply_opening_balance(mat, 2, warehouse=wh_a.name, operator_id=wh_user.id)
                assert ok, err
                w.set_system_setting('purchase_receipt_strict_order', '1')
                w.set_system_setting('purchase_over_receive_control_mode', 'forbid')
                w.db.session.commit()
                ids = {
                    'wh_a_name': wh_a.name,
                    'sup_id': sup.id,
                    'mat_id': mat.id,
                    'buyer_id': buyer_user.id,
                    'wh_user_id': wh_user.id,
                }
                w.db.session.remove()

            def _client_for(user_id):
                c = w.app.test_client()
                with c.session_transaction() as sess:
                    sess['_user_id'] = str(user_id)
                    sess['user_id'] = str(user_id)
                    sess['_fresh'] = True
                return c

            expected_stock = 2.0

            # 1) 双独立连接自由并发竞争（pending 与 partial 两种初态）
            for case_name, pre_complete_qty, race_qty in (('from_pending', 0, 4), ('from_partial', 2, 4)):
                with w.app.app_context():
                    po_id, po_item_id = _create_po(w, ids, f'PO-RACE-{case_name}', 10)
                    w.db.session.remove()
                wh_client = _client_for(ids['wh_user_id'])
                if pre_complete_qty > 0:
                    r_pre = wh_client.post(f'/purchase_order/{po_id}/create_in_order', json={
                        'warehouse': ids['wh_a_name'],
                        'items': [{'item_id': po_item_id, 'quantity': pre_complete_qty}],
                    })
                    assert r_pre.status_code == 200
                    assert wh_client.post(f'/in_order/{r_pre.get_json()["id"]}/complete?force=true').status_code == 200
                    expected_stock += pre_complete_qty

                r_race = wh_client.post(f'/purchase_order/{po_id}/create_in_order', json={
                    'warehouse': ids['wh_a_name'],
                    'items': [{'item_id': po_item_id, 'quantity': race_qty}],
                })
                assert r_race.status_code == 200
                race_in_id = r_race.get_json()['id']

                barrier = threading.Barrier(2)
                results, errors, connections = {}, [], set()
                mutex = threading.Lock()

                def _do_close():
                    try:
                        with w.app.app_context():
                            conn = w.db.session.connection()
                            with mutex:
                                connections.add(id(conn.connection.driver_connection))
                            c = _client_for(ids['buyer_id'])
                            barrier.wait(timeout=10)
                            resp = c.post(f'/purchase_order/{po_id}/close', json={'reason': '并发关单'})
                            with mutex:
                                results['close'] = (resp.status_code, resp.get_json(silent=True))
                            w.db.session.remove()
                    except Exception as exc:
                        with mutex:
                            errors.append(('close', repr(exc)))

                def _do_complete():
                    try:
                        with w.app.app_context():
                            conn = w.db.session.connection()
                            with mutex:
                                connections.add(id(conn.connection.driver_connection))
                            c = _client_for(ids['wh_user_id'])
                            barrier.wait(timeout=10)
                            resp = c.post(f'/in_order/{race_in_id}/complete?force=true')
                            with mutex:
                                results['complete'] = (resp.status_code, resp.get_json(silent=True))
                            w.db.session.remove()
                    except Exception as exc:
                        with mutex:
                            errors.append(('complete', repr(exc)))

                t1 = threading.Thread(target=_do_close)
                t2 = threading.Thread(target=_do_complete)
                t1.start()
                t2.start()
                t1.join(timeout=30)
                t2.join(timeout=30)
                assert not errors and not t1.is_alive() and not t2.is_alive(), errors
                assert len(connections) == 2

                close_ok = results['close'][0] == 200 and (results['close'][1] or {}).get('status') == 'success'
                comp_ok = results['complete'][0] == 200 and (results['complete'][1] or {}).get('status') == 'success'
                # 存在未完成草稿时入库必先完成；关单要么被拒（400/409），要么仅在入库先提交清零草稿后顺序关单
                assert comp_ok is True, f'{case_name} 仓管完成收货应成功：{results}'
                expected_stock += race_qty
                with w.app.app_context():
                    po_row = w.db.session.get(w.PurchaseOrder, po_id)
                    in_row = w.db.session.get(w.InOrder, race_in_id)
                    po_item_row = w.db.session.get(w.PurchaseOrderItem, po_item_id)
                    assert in_row.status == 'completed'
                    assert not (po_row.status == 'closed' and in_row.status == 'pending')
                    assert float(po_item_row.received_quantity or 0) == float(pre_complete_qty + race_qty)
                    assert find_pending_in_orders_for_purchase_order(po_id) == []
                    if close_ok:
                        assert po_row.status == 'closed'
                    else:
                        assert results['close'][0] in (400, 409), results['close']
                        assert po_row.status == 'partial'
                    mat_row = w.db.session.get(w.Material, ids['mat_id'])
                    txn_sum = sum(float(t.quantity or 0) for t in w.StockTransaction.query.filter_by(material_id=ids['mat_id']).all())
                    assert float(mat_row.stock) == expected_stock == txn_sum
                    w.db.session.remove()

            # 2) 确定性临界区对撞：close 读取 before_receipt_sig 后、进写锁前，complete 提交推进收货签名 -> 必返 409
            with w.app.app_context():
                po_id, po_item_id = _create_po(w, ids, 'PO-RACE-CRITICAL', 10)
                w.db.session.remove()
            wh_client = _client_for(ids['wh_user_id'])
            r_pre = wh_client.post(f'/purchase_order/{po_id}/create_in_order', json={
                'warehouse': ids['wh_a_name'],
                'items': [{'item_id': po_item_id, 'quantity': 2}],
            })
            assert r_pre.status_code == 200
            assert wh_client.post(f'/in_order/{r_pre.get_json()["id"]}/complete?force=true').status_code == 200
            expected_stock += 2.0

            r_race = wh_client.post(f'/purchase_order/{po_id}/create_in_order', json={
                'warehouse': ids['wh_a_name'],
                'items': [{'item_id': po_item_id, 'quantity': 4}],
            })
            assert r_race.status_code == 200
            race_in_id = r_race.get_json()['id']

            close_before_lock = threading.Event()
            complete_committed = threading.Event()
            crit_results, crit_errors = {}, []
            orig_find_pending = find_pending_in_orders_for_purchase_order
            from routes import purchase_order
            orig_acquire_lock = purchase_order._acquire_order_write_lock
            precheck_calls = {'n': 0}

            def _sim_find_pending(target_po_id):
                if target_po_id == po_id and threading.current_thread().name == 'd04-crit-close':
                    precheck_calls['n'] += 1
                    if precheck_calls['n'] == 1:
                        return []
                return orig_find_pending(target_po_id)

            def _sim_acquire_lock(model, record_id, *args, **kwargs):
                if model is w.PurchaseOrder and record_id == po_id and threading.current_thread().name == 'd04-crit-close':
                    close_before_lock.set()
                    assert complete_committed.wait(timeout=15), '等待仓管完成入库提交超时'
                return orig_acquire_lock(model, record_id, *args, **kwargs)

            monkeypatch.setattr('services.in_order_completion.find_pending_in_orders_for_purchase_order', _sim_find_pending)
            monkeypatch.setattr(purchase_order, '_acquire_order_write_lock', _sim_acquire_lock)

            def _crit_close():
                try:
                    with w.app.app_context():
                        c = _client_for(ids['buyer_id'])
                        resp = c.post(f'/purchase_order/{po_id}/close', json={'reason': '临界区并发关单'})
                        crit_results['close'] = (resp.status_code, resp.get_json(silent=True))
                        w.db.session.remove()
                except Exception as exc:
                    crit_errors.append(('close', repr(exc)))

            def _crit_complete():
                try:
                    with w.app.app_context():
                        assert close_before_lock.wait(timeout=15), '等待关单进入写锁前超时'
                        c = _client_for(ids['wh_user_id'])
                        resp = c.post(f'/in_order/{race_in_id}/complete?force=true')
                        crit_results['complete'] = (resp.status_code, resp.get_json(silent=True))
                        w.db.session.remove()
                except Exception as exc:
                    crit_errors.append(('complete', repr(exc)))
                finally:
                    complete_committed.set()

            tc1 = threading.Thread(target=_crit_close, name='d04-crit-close')
            tc2 = threading.Thread(target=_crit_complete, name='d04-crit-complete')
            tc1.start()
            tc2.start()
            tc1.join(timeout=30)
            tc2.join(timeout=30)
            assert not crit_errors and not tc1.is_alive() and not tc2.is_alive(), crit_errors
            assert crit_results['complete'][0] == 200 and crit_results['complete'][1]['status'] == 'success', crit_results
            assert crit_results['close'][0] == 409, crit_results
            assert '收货状态已变更' in (crit_results['close'][1] or {}).get('msg', ''), crit_results
            expected_stock += 4.0

            with w.app.app_context():
                assert w.db.session.get(w.PurchaseOrder, po_id).status == 'partial'
                assert w.db.session.get(w.InOrder, race_in_id).status == 'completed'
                assert float(w.db.session.get(w.PurchaseOrderItem, po_item_id).received_quantity or 0) == 6.0
                mat_row = w.db.session.get(w.Material, ids['mat_id'])
                txn_sum = sum(float(t.quantity or 0) for t in w.StockTransaction.query.filter_by(material_id=ids['mat_id']).all())
                assert float(mat_row.stock) == expected_stock == txn_sum
                w.db.session.remove()
        finally:
            with w.app.app_context():
                w.db.session.remove()
                engines[None] = previous
            engine.dispose()


def test_d03_report_sample_10_and_8_with_4_draft_across_all_surfaces(env):
    """D-03 / AUD-009a 报告原样本：两单订 10 和 8、仅建 4 件草稿、实收 0 → 全链路待收 18、可再下推 14，且退货口径独立。"""
    w, client_for, ids = env
    future_due = date.today() + timedelta(days=7)
    with w.app.app_context():
        w.set_system_setting('ai_feature_rollout_mode', 'all')
        po1_id, po1_item_id = _create_po(w, ids, 'PO-D03-10', 10, expected_date=future_due)
        po2_id, po2_item_id = _create_po(w, ids, 'PO-D03-08', 8, expected_date=future_due)

    wh_client = client_for(ids['wh_user_id'])
    buyer_client = client_for(ids['buyer_id'])

    # 仅从 PO-1 下推 4 件入库草稿，不完成（已完成实收 = 0）
    r_push = wh_client.post(f'/purchase_order/{po1_id}/create_in_order', json={
        'warehouse': ids['wh_a_name'],
        'items': [{'item_id': po1_item_id, 'quantity': 4}],
    })
    assert r_push.status_code == 200, r_push.get_json()
    draft_in_id = r_push.get_json()['id']

    # 1) 不改 received_quantity 占用语义：PO-1 received_quantity 仍为 4，尝试再下推 7 件必须被拒
    with w.app.app_context():
        assert w.db.session.get(w.PurchaseOrderItem, po1_item_id).received_quantity == 4
        assert w.db.session.get(w.PurchaseOrderItem, po2_item_id).received_quantity == 0
    r_over_push = wh_client.post(f'/purchase_order/{po1_id}/create_in_order', json={
        'warehouse': ids['wh_a_name'],
        'items': [{'item_id': po1_item_id, 'quantity': 7}],
    })
    assert r_over_push.status_code == 400, r_over_push.get_json()

    # 2) 补货预测 + 汇总待办：采购待收 = 18，可再下推 = 14
    with w.app.app_context():
        assert w.get_purchase_in_transit(material_id=ids['mat_id']) == 18.0
        assert w.get_purchase_in_transit(material_id=ids['mat_id'], include_draft_as_pending=False) == 14.0
        assert w.get_purchase_in_transit_by_material([ids['mat_id']]).get(ids['mat_id']) == 18.0
        on_order, _ = w._ai_replenishment_open_qty([ids['mat_id']])
        assert on_order.get(ids['mat_id']) == 18.0

        todo_summary = w.build_purchase_order_todo_summary()
        assert todo_summary['pending_receipt_qty'] == 18.0
        assert todo_summary['remaining_qty'] == 14.0

        # 供应商履约分析：未到货数量 = 18（不得扣掉 4 件草稿）
        fulfillment_md = w._ai_stage4_supplier_performance_report(days=30, limit=10)
        assert f'| 二批供应商甲 | 2 | 0 | {w.normalize_stock_quantity(18)} |' in fulfillment_md, fulfillment_md

    # 3) 采购单列表页 HTML：同时清晰展示采购待收 18.00、草稿待入库 4.00、可再下推 14.00
    po_list_html = buyer_client.get('/purchase_order?view=list').get_data(as_text=True)
    assert '采购待收（未实收）' in po_list_html
    assert 'data-summary-pending-receipt="18.00"' in po_list_html
    assert '草稿待入库 4.00 · 可再下推 14.00' in po_list_html

    # 4) 采购到货 AI 工作台 API：待收 18、可再下推 14、正常分批短交 0、不把 4 件说成已到
    wb_resp = buyer_client.get('/api/ai/purchase_followup_workbench')
    assert wb_resp.status_code == 200
    wb = wb_resp.get_json()['workbench']
    assert wb['pending_receipt_qty'] == 18.0, wb
    assert wb['remaining_to_push_qty'] == 14.0, wb
    sec_map = {s['key']: s for s in wb['sections']}
    assert sec_map['short_delivery']['count'] == 0, sec_map['short_delivery']
    assert sec_map['over_receive']['count'] == 0, sec_map['over_receive']
    pending_items = {it['title']: it for it in sec_map['pending_arrival']['items']}
    assert 'PO-D03-10' in pending_items and 'PO-D03-08' in pending_items, pending_items
    assert f'待收 {w.normalize_stock_quantity(10)}，可再下推 {w.normalize_stock_quantity(6)}' in pending_items['PO-D03-10']['detail'], pending_items['PO-D03-10']
    assert f'待收 {w.normalize_stock_quantity(8)}，可再下推 {w.normalize_stock_quantity(8)}' in pending_items['PO-D03-08']['detail'], pending_items['PO-D03-08']
    assert '已到 4' not in pending_items['PO-D03-10']['detail']

    # 5) AI 聊天「采购工作台」：清晰展示采购待收 18（可再下推 14）
    from flask_login import login_user
    with w.app.test_request_context('/api/ai/chat'):
        login_user(w.db.session.get(w.User, ids['admin_id']))
        chat_resp = w._ai_purchase_workbench_response('采购工作台', force=True)
        chat_json = chat_resp.get_json()
        assert f'采购待收 {w.normalize_stock_quantity(18)}（可再下推 {w.normalize_stock_quantity(14)}）' in chat_json['reply'], chat_json['reply']

    # 6) 采购退货后毛收、净收和可再下推口径继续按原约定分别展示
    assert wh_client.post(f'/in_order/{draft_in_id}/complete?force=true').status_code == 200
    with w.app.app_context():
        in_item_id = w.InOrderItem.query.filter_by(in_order_id=draft_in_id).first().id
        in_order_no = w.db.session.get(w.InOrder, draft_in_id).order_no

    r_ret_add = wh_client.post('/out_order/add', json={
        'date': date.today().isoformat(),
        'business_type': '采购退货出库',
        'warehouse': ids['wh_a_name'],
        'supplier_id': ids['sup_id'],
        'customer': ids['sup_name'],
        'source_in_order_id': draft_in_id,
        'source_in_order_no': in_order_no,
        'items': [{
            'material_id': ids['mat_id'],
            'code': ids['mat_code'],
            'quantity': 2,
            'price': 11.30,
            'source_in_order_item_id': in_item_id,
        }],
    })
    assert r_ret_add.status_code == 200, r_ret_add.get_json()
    ret_out_id = r_ret_add.get_json()['id']
    r_ret_comp = wh_client.post(f'/out_order/{ret_out_id}/complete?force=true')
    assert r_ret_comp.status_code == 200, r_ret_comp.get_json()

    with w.app.app_context():
        po1 = w.db.session.get(w.PurchaseOrder, po1_id)
        exec_po1 = w.build_purchase_order_execution(po1)[po1_item_id]
        # 订单执行：毛收 4，可再下推仍为 6（退货不恢复可下推量）
        assert exec_po1['completed_quantity'] == 4.0
        assert exec_po1['remaining_to_push'] == 6.0
        # 采购执行统计表：净收 2、退货 2（分别列示）
        rows = w._collect_purchase_order_execution_rows({'all_warehouses': True})
        po1_row = next(r for r in rows if r['order_no'] == 'PO-D03-10')
        assert po1_row['received_quantity'] == 2.0
        assert po1_row['returned_quantity'] == 2.0


def test_d03_over_receive_workbench_ignores_uncompleted_draft_overage(env):
    """D-03：未完成草稿占用超量不得误报为已到超收；仅已完成实收 > 订购量才进超收队列。"""
    w, client_for, ids = env
    with w.app.app_context():
        po_id, po_item_id = _create_po(w, ids, 'PO-D03-OVER', 10)
        # 模拟关闭严格控制时建了一张 12 件未完成入库草稿（received_quantity=12，但实收=0）
        po_item = w.db.session.get(w.PurchaseOrderItem, po_item_id)
        po_item.received_quantity = 12
        draft = w.InOrder(
            order_no='IN-OVER-DRAFT', date=date.today(), supplier_id=ids['sup_id'],
            business_type='采购入库', warehouse=ids['wh_a_name'],
            source_purchase_order_id=po_id, status='pending', operator_id=ids['wh_user_id'],
        )
        w.db.session.add(draft)
        w.db.session.flush()
        w.db.session.add(w.InOrderItem(
            in_order_id=draft.id, material_id=ids['mat_id'],
            source_purchase_order_item_id=po_item_id, quantity=12, price=11.30, amount=135.60,
        ))
        w.db.session.commit()
        draft_id = draft.id

        # 仅草稿阶段：不应报已到超收
        cnt_draft, items_draft = w._ai_pf_query_over_receive()
        assert cnt_draft == 0 and items_draft == []

        # 真正完成入库后：实收 12 > 订购 10，才报超收 2
        w.set_system_setting('purchase_over_receive_control_mode', 'allow')
        w.db.session.commit()

    wh_client = client_for(ids['wh_user_id'])
    assert wh_client.post(f'/in_order/{draft_id}/complete?force=true').status_code == 200
    with w.app.app_context():
        cnt_done, items_done = w._ai_pf_query_over_receive()
        assert cnt_done == 1
        assert '订购 10.0，实收 12.0，超收 2.0' in items_done[0]['detail'] or '超收 2' in items_done[0]['detail']
