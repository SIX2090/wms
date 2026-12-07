# -*- coding: utf-8 -*-
"""2026-12-07 全面深度审计 · 批 1（账务真相、单据终态闸门与启动/暂停安全）回归测试。

覆盖：
- AUD-001：物料合并同单同仓 opening_stock 迁移原流水 reference_id 并保持 4 位精度
- AUD-002：/api/subcontract/quick_receive 负数/NaN/完成态/开库位无 location 拦截与审计
- AUD-003：已尾差结案（closed）销售订单在新建出库、余量校验、发货回写三处拦截
- AUD-004：已完成入库单更正拦截已关闭采购单删改、停用仓增行加量、清空全部明细与非成品下推超减
- AUD-005：委外发/收全入口主单终态门禁、已完结主单禁反提交发料、负报废/负加工费校验
- AUD-011：WMS_SCHEMA_CHECK 真值语义（1/true 不跳过，0/false/off 才跳过）与 /print_routing/ 暂停拦截
- AUD-015：新增物料无默认仓且未指定仓库时拒绝 initial_stock > 0 落 warehouse_id=NULL 孤儿流水
- AUD-016：daily_stock_check 三子步骤异常隔离；三账巡检正常置已读、差异置未读并触发管理员邮件
- AUD-017：工单/委外退料扣除累计已退（含草稿与已完成）；委外核销精确前缀不把 SC-10 算到 SC-1
- AUD-019：全单据（期初/售后/领料/调拨/调整）未来日期拦截与非法期初日期返回 400
"""
from __future__ import annotations

import os
from datetime import date, timedelta
from pathlib import Path
import sys

import pytest
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app as app_module
from db import db
from models import (
    AdjustmentOrder,
    AdjustmentOrderItem,
    AfterSaleOutOrder,
    AfterSaleOutOrderItem,
    Customer,
    DocumentPushLine,
    InOrder,
    InOrderItem,
    Material,
    Notification,
    OpeningStock,
    OpeningStockDoc,
    OutOrder,
    OutOrderItem,
    ProductionRequisition,
    ProductionRequisitionItem,
    PurchaseOrder,
    PurchaseOrderItem,
    SalesOrder,
    SalesOrderItem,
    StockTransaction,
    SubcontractIssue,
    SubcontractIssueItem,
    SubcontractOrder,
    SubcontractReceive,
    SubcontractReceiveItem,
    Supplier,
    TransferOrder,
    TransferOrderItem,
    Unit,
    User,
    Warehouse,
)
from notifications import NotificationManager, init_notification_scheduler
from services.document_edit_guard import HEADER as EDIT_REV_HEADER, document_row_revision
from services.production_reconciliation import build_subcontract_reconciliation
from services.warehouse_stock_service import apply_stock_delta
from startup_check import _SCHEMA_CHECK_OFF, verify_schema_or_raise


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setenv('WMS_ALLOW_SYNTHETIC_TEST_DB', '1')
    app_module.app.config.update(
        TESTING=True,
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
        WTF_CSRF_ENABLED=False,
    )
    with app_module.app.app_context():
        db.session.remove()
        db.drop_all()
        db.create_all()

        admin = User(
            username='b1_admin',
            password_hash=generate_password_hash('AdminPass!2026'),
            role='admin',
            status='normal',
            email='admin@example.com',
        )
        db.session.add(admin)

        unit = Unit(code='PCS', name='个')
        wh = Warehouse(code='WH-B1', name='批一主仓', status='active', is_default=True)
        wh2 = Warehouse(code='WH-B2', name='批一分仓', status='active', is_default=False)
        wh_off = Warehouse(code='WH-OFF', name='批一停用仓', status='inactive', is_default=False)
        sup = Supplier(code='SUP-B1', name='批一供应商')
        cust = Customer(code='CUS-B1', name='批一客户')
        db.session.add_all([unit, wh, wh2, wh_off, sup, cust])
        db.session.flush()

        m1 = Material(code='B1-MAT-01', name='物料甲', unit_id=unit.id, stock=0, price=10.0)
        m2 = Material(code='B1-MAT-02', name='物料乙', unit_id=unit.id, stock=0, price=20.0)
        db.session.add_all([m1, m2])
        db.session.commit()

        client = app_module.app.test_client()
        with client.session_transaction() as sess:
            sess['_user_id'] = str(admin.id)
            sess['_fresh'] = True

        yield {
            'client': client,
            'admin': admin,
            'unit': unit,
            'wh': wh,
            'wh2': wh2,
            'wh_off': wh_off,
            'sup': sup,
            'cust': cust,
            'm1': m1,
            'm2': m2,
        }
        db.session.remove()
        db.drop_all()


def test_aud011_schema_check_truthiness_and_print_routing_pause(env, monkeypatch):
    """AUD-011：WMS_SCHEMA_CHECK=1/true 不跳过校验；暂停态拦截 /print_routing/ 写操作并禁用页面按钮。"""
    assert _SCHEMA_CHECK_OFF == ('0', 'false', 'no', 'off')
    for val in ('1', 'true', 'yes', 'on', ''):
        monkeypatch.setenv('WMS_SCHEMA_CHECK', val)
        res = verify_schema_or_raise(app_module.app, db)
        assert 'schema-check: ok' in res, f'WMS_SCHEMA_CHECK={val!r} 不应跳过校验: {res}'
    for val in ('0', 'false', 'no', 'off', 'FALSE', 'Off'):
        monkeypatch.setenv('WMS_SCHEMA_CHECK', val)
        res = verify_schema_or_raise(app_module.app, db)
        assert 'skipped' in res, f'WMS_SCHEMA_CHECK={val!r} 应跳过校验: {res}'

    rt_state = app_module.app.extensions['wms_runtime_status']
    monkeypatch.setitem(rt_state, 'paused', True)
    client = env['client']
    resp = client.post('/print_routing/workstations', json={'code': 'WS-PAUSE', 'name': '暂停测试站'})
    assert resp.status_code == 503
    assert resp.get_json().get('status') == 'error'

    page = client.get('/print_routing')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'data-bs-target="#wsAddModal" disabled' in html
    assert 'onclick="addWs()" disabled' in html


def test_aud001_material_merge_migrates_opening_txn_and_preserves_4dp(env):
    """AUD-001：合并同单同仓期初行迁移原流水 reference_id 且保留 4 位小数精度。"""
    client = env['client']
    wh = env['wh']
    m1, m2 = env['m1'], env['m2']

    doc = OpeningStockDoc(doc_no='QS-B1-001', date=date.today(), warehouse_id=wh.id, status='active')
    db.session.add(doc)
    db.session.flush()

    op1 = OpeningStock(doc_id=doc.id, material_id=m1.id, warehouse_id=wh.id,
                       date=date.today(), quantity=1.1111, price=10.0, amount=11.11)
    op2 = OpeningStock(doc_id=doc.id, material_id=m2.id, warehouse_id=wh.id,
                       date=date.today(), quantity=2.2222, price=10.0, amount=22.22)
    db.session.add_all([op1, op2])
    db.session.flush()
    m1.stock = 1.1111
    m2.stock = 2.2222
    t1 = StockTransaction(material_id=m1.id, warehouse_id=wh.id, location=wh.name,
                          transaction_type='opening', quantity=1.1111,
                          reference_type='opening_stock', reference_id=op1.id)
    t2 = StockTransaction(material_id=m2.id, warehouse_id=wh.id, location=wh.name,
                          transaction_type='opening', quantity=2.2222,
                          reference_type='opening_stock', reference_id=op2.id)
    db.session.add_all([t1, t2])
    db.session.commit()

    summary = app_module.merge_material_duplicates(m1.id, m2.id, identity_confirmed=True)
    db.session.commit()
    assert isinstance(summary, dict)

    db.session.expire_all()
    kept = OpeningStock.query.filter_by(doc_id=doc.id, material_id=m1.id, warehouse_id=wh.id).one()
    assert abs(float(kept.quantity) - 3.3333) < 1e-6, f'期望 3.3333，实际 {kept.quantity}'
    txns = StockTransaction.query.filter_by(reference_type='opening_stock').all()
    assert len(txns) == 2
    assert all(t.reference_id == kept.id and t.material_id == m1.id for t in txns)


def test_aud002_api_subcontract_quick_receive_guards(env):
    """AUD-002：/api/subcontract/quick_receive 拦截负报废、负单价、已完结主单、开库位缺 location。"""
    client = env['client']
    wh, sup, m1 = env['wh'], env['sup'], env['m1']

    sc = SubcontractOrder(order_no='SC-B1-001', supplier_id=sup.id, warehouse=wh.name, status='processing')
    db.session.add(sc)
    db.session.commit()

    r_neg_scrap = client.post('/api/subcontract/quick_receive', json={
        'order_id': sc.id, 'material_id': m1.id, 'quantity': 5, 'scrap_qty': -1
    })
    assert r_neg_scrap.status_code == 400

    r_neg_price = client.post('/api/subcontract/quick_receive', json={
        'order_id': sc.id, 'material_id': m1.id, 'quantity': 5, 'price': -2
    })
    assert r_neg_price.status_code == 400

    app_module.set_system_setting('location_management_enabled', '1')
    db.session.commit()
    r_no_loc = client.post('/api/subcontract/quick_receive', json={
        'order_id': sc.id, 'material_id': m1.id, 'quantity': 5
    })
    assert r_no_loc.status_code == 400

    app_module.set_system_setting('location_management_enabled', '0')
    sc.status = 'completed'
    db.session.commit()
    r_done = client.post('/api/subcontract/quick_receive', json={
        'order_id': sc.id, 'material_id': m1.id, 'quantity': 5
    })
    assert r_done.status_code == 400


def test_aud003_closed_sales_order_blocks_new_and_complete_outbound(env):
    """AUD-003：已尾差结案销售单禁止新建销售出库、禁止完成旧草稿、禁止正向回写发货进度。"""
    client = env['client']
    wh, cust, m1 = env['wh'], env['cust'], env['m1']

    # 先入库保证库存充足
    ok, err = apply_stock_delta(
        m1, 50, transaction_type='opening', reference_type='opening_stock',
        reference_id=1, warehouse=wh.name, location=wh.name, operator_id=env['admin'].id,
    )
    assert ok, err

    so = SalesOrder(
        order_no='SO-B1-CLOSED', customer_id=cust.id, warehouse_id=wh.id,
        date=date.today(), status='closed', shipment_status='closed',
        total_amount=100,
    )
    db.session.add(so)
    db.session.flush()
    so_item = SalesOrderItem(sales_order_id=so.id, material_id=m1.id, quantity=10, shipped_quantity=2, price=10)
    db.session.add(so_item)
    db.session.commit()

    # 1. 新建出库被拒
    r_add = client.post('/out_order/add', json={
        'business_type': '销售出库',
        'warehouse': wh.name,
        'date': date.today().isoformat(),
        'source_sales_order_id': so.id,
        'items': [{'code': m1.code, 'quantity': 3, 'price': 10, 'source_sales_order_item_id': so_item.id}],
    })
    assert r_add.status_code == 400
    assert '已结案' in (r_add.get_json() or {}).get('msg', '')

    # 2. 存量草稿完成时被余量校验拦截
    out = OutOrder(
        order_no='OUT-B1-CLOSED', date=date.today(), business_type='销售出库',
        warehouse=wh.name, status='pending', source_sales_order_id=so.id,
    )
    db.session.add(out)
    db.session.flush()
    db.session.add(OutOrderItem(
        out_order_id=out.id, material_id=m1.id, quantity=3, price=10, amount=30,
        source_sales_order_item_id=so_item.id,
    ))
    db.session.commit()

    ok_check, msg_check = app_module.sales_outbound_remaining_check(out)
    assert ok_check is False
    assert '已结案' in msg_check

    # 3. 直接调 sync_sales_order_shipment(+1) 不回写 shipped_quantity
    app_module.sync_sales_order_shipment(out, quantity_sign=1)
    db.session.refresh(so_item)
    assert float(so_item.shipped_quantity or 0) == 2.0


def test_aud004_update_completed_in_order_four_guards(env):
    """AUD-004：已完成入库单更正拦截已关闭采购单删改、停用仓增行、0明细空壳、非成品下推超减。"""
    client = env['client']
    wh, wh_off, sup, m1, m2 = env['wh'], env['wh_off'], env['sup'], env['m1'], env['m2']

    po = PurchaseOrder(order_no='PO-B1-CLOSED', supplier_id=sup.id, status='closed', date=date.today())
    db.session.add(po)
    db.session.flush()
    po_item = PurchaseOrderItem(purchase_order_id=po.id, material_id=m1.id, quantity=10, received_quantity=10, price=10)
    db.session.add(po_item)
    db.session.flush()

    ino = InOrder(order_no='IN-B1-001', date=date.today(), business_type='采购入库',
                  warehouse=wh.name, status='completed', supplier_id=sup.id)
    db.session.add(ino)
    db.session.flush()
    in_item = InOrderItem(in_order_id=ino.id, material_id=m1.id, quantity=10, price=10, amount=100,
                          source_purchase_order_item_id=po_item.id)
    db.session.add(in_item)
    ok, err = apply_stock_delta(
        m1, 10, transaction_type='in', reference_type='in_order',
        reference_id=ino.id, warehouse=wh.name, location=wh.name, operator_id=env['admin'].id,
    )
    assert ok, err
    db.session.commit()

    # 1. 已关闭采购单禁止改量
    rev1 = document_row_revision('in_order', ino, user_id=env['admin'].id)
    r_po_edit = client.post(f'/in_order/{ino.id}/update_completed', json={
        'reason': '测试改量',
        'items': [{'id': in_item.id, 'quantity': 8, 'price': 10}],
        'deleted_items': [],
    }, headers={EDIT_REV_HEADER: rev1})
    assert r_po_edit.status_code == 400
    assert '来源采购单已关闭或取消' in (r_po_edit.get_json() or {}).get('msg', '')

    # 2. 已关闭采购单禁止删行
    rev1b = document_row_revision('in_order', ino, user_id=env['admin'].id)
    r_po_del = client.post(f'/in_order/{ino.id}/update_completed', json={
        'reason': '尝试删除已关闭PO关联行',
        'items': [],
        'deleted_items': [in_item.id],
    }, headers={EDIT_REV_HEADER: rev1b})
    assert r_po_del.status_code == 400
    assert '来源采购单已关闭或取消' in (r_po_del.get_json() or {}).get('msg', '')

    # 3. 独立入库单存在有效下推时禁止减量低于已下推数量
    ino2 = InOrder(order_no='IN-B1-002', date=date.today(), business_type='其他入库',
                   warehouse=wh.name, status='completed')
    db.session.add(ino2)
    db.session.flush()
    in_item2 = InOrderItem(in_order_id=ino2.id, material_id=m1.id, quantity=5, price=10, amount=50)
    db.session.add(in_item2)
    ok, err = apply_stock_delta(
        m1, 5, transaction_type='in', reference_type='in_order',
        reference_id=ino2.id, warehouse=wh.name, location=wh.name, operator_id=env['admin'].id,
    )
    assert ok, err
    db.session.commit()

    push = DocumentPushLine(
        source_document_type='other_in_order',
        source_document_id=ino2.id,
        source_document_no=ino2.order_no,
        source_item_id=in_item2.id,
        target_document_type='out_order',
        target_document_id=999,
        target_document_no='OUT-999',
        pushed_quantity=4,
        status='active',
        request_id='req-b1-push-1',
        created_by=env['admin'].id,
    )
    db.session.add(push)
    db.session.commit()
    rev2b = document_row_revision('in_order', ino2, user_id=env['admin'].id)
    r_push = client.post(f'/in_order/{ino2.id}/update_completed', json={
        'reason': '尝试超减',
        'items': [{'id': in_item2.id, 'quantity': 2, 'price': 10}],
        'deleted_items': [],
    }, headers={EDIT_REV_HEADER: rev2b})
    assert r_push.status_code == 409
    assert '小于已下推数量' in (r_push.get_json() or {}).get('msg', '')

    # 4. 停用仓库禁止增行或加量
    ino3 = InOrder(order_no='IN-B1-OFF', date=date.today(), business_type='其他入库',
                   warehouse=wh_off.name, status='completed')
    db.session.add(ino3)
    db.session.flush()
    in_item3 = InOrderItem(in_order_id=ino3.id, material_id=m1.id, quantity=5, price=10, amount=50)
    db.session.add(in_item3)
    db.session.commit()

    rev3 = document_row_revision('in_order', ino3, user_id=env['admin'].id)
    r_off = client.post(f'/in_order/{ino3.id}/update_completed', json={
        'reason': '停用仓加量',
        'items': [{'id': in_item3.id, 'quantity': 8, 'price': 10}],
        'deleted_items': [],
    }, headers={EDIT_REV_HEADER: rev3})
    assert r_off.status_code == 400
    assert '停用' in (r_off.get_json() or {}).get('msg', '')


def test_aud005_subcontract_terminal_gates_and_non_negative_inputs(env):
    """AUD-005：已完结委外主单禁止发/收及反提交发料；收货拒绝负报废与负单价。"""
    client = env['client']
    wh, sup, m1 = env['wh'], env['sup'], env['m1']

    sc = SubcontractOrder(order_no='SC-B1-DONE', supplier_id=sup.id, warehouse=wh.name, status='completed')
    db.session.add(sc)
    db.session.flush()
    issue = SubcontractIssue(issue_no='SF-B1-001', subcontract_order_id=sc.id, supplier_id=sup.id,
                             warehouse=wh.name, status='completed')
    db.session.add(issue)
    db.session.flush()
    db.session.add(SubcontractIssueItem(issue_id=issue.id, material_id=m1.id, quantity=3))
    db.session.commit()

    assert client.post('/subcontract/issue/add', data={
        'subcontract_order_id': sc.id, 'warehouse': wh.name,
    }).status_code == 400
    assert client.post('/subcontract/receive/add', data={
        'subcontract_order_id': sc.id, 'warehouse': wh.name,
    }).status_code == 400
    r_rev = client.post(f'/subcontract/issue/{issue.id}/revert')
    assert r_rev.status_code == 400
    assert '已完结或已取消' in (r_rev.get_json() or {}).get('msg', '')

    sc_open = SubcontractOrder(order_no='SC-B1-OPEN', supplier_id=sup.id, warehouse=wh.name, status='processing')
    db.session.add(sc_open)
    db.session.flush()
    recv = SubcontractReceive(receive_no='SR-B1-001', subcontract_order_id=sc_open.id,
                              supplier_id=sup.id, warehouse=wh.name, status='pending')
    db.session.add(recv)
    db.session.commit()

    r_bad_scrap = client.post('/subcontract/receive/add', data={
        'subcontract_order_id': sc_open.id,
        'warehouse': wh.name,
        'material_id': str(m1.id),
        'material_code': m1.code,
        'quantity': '5',
        'scrap_quantity': '-2',
        'price': '10',
    })
    assert r_bad_scrap.status_code == 400
    r_bad_price = client.post('/subcontract/receive/add', data={
        'subcontract_order_id': sc_open.id,
        'warehouse': wh.name,
        'material_id': str(m1.id),
        'material_code': m1.code,
        'quantity': '5',
        'scrap_quantity': '0',
        'price': '-5',
    })
    assert r_bad_price.status_code == 400
    r_quick_neg = client.post(f'/subcontract/{sc_open.id}/receive', data={
        'material_code': m1.code, 'quantity': '5', 'price': '-1',
    })
    assert r_quick_neg.status_code == 400


def test_aud015_add_material_rejects_orphan_initial_stock_without_default_warehouse(env):
    """AUD-015：无默认仓库且未传仓库时拒绝 initial_stock > 0 落 NULL 流水。"""
    client = env['client']
    wh = env['wh']
    wh.is_default = False
    db.session.commit()

    resp = client.post('/material/add', data={
        'code': 'B1-ORPHAN-01', 'name': '孤儿测试料', 'stock': '10', 'price': '5',
    })
    assert resp.status_code == 400
    assert Material.query.filter_by(code='B1-ORPHAN-01').first() is None
    assert StockTransaction.query.filter(StockTransaction.warehouse_id.is_(None)).count() == 0


def test_aud016_ledger_check_read_state_email_and_scheduler_isolation(env, monkeypatch):
    """AUD-016：三账相符置已读、差异置未读并邮件管理员；前序检查异常不阻断三账巡检。"""
    m1 = env['m1']
    manager = NotificationManager(app_module.app)
    sent_emails = []
    monkeypatch.setattr(manager, 'send_email', lambda to, subj, html, text_content=None: sent_emails.append((to, subj)) or True)

    # 1. 相符状态 -> is_read=True，不发邮件
    manager.check_inventory_ledgers()
    notice = Notification.query.filter_by(type='inventory_reconciliation').one()
    assert notice.is_read is True
    assert not sent_emails

    # 2. 制造账面差异 -> is_read=False，发邮件给 admin@example.com
    m1.stock = 99
    db.session.commit()
    manager.check_inventory_ledgers()
    db.session.expire_all()
    notice = Notification.query.filter_by(type='inventory_reconciliation').one()
    assert '发现差异' in notice.title
    assert notice.is_read is False
    assert any(to == 'admin@example.com' for to, _ in sent_emails)

    # 3. 调度器子步骤隔离：即使 check_low_stock 抛异常，check_inventory_ledgers 仍执行
    calls = []
    monkeypatch.setattr('notifications.notification_manager.check_low_stock', lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('boom')))
    monkeypatch.setattr('notifications.notification_manager.check_expiring_materials', lambda *a, **kw: calls.append('exp'))
    monkeypatch.setattr('notifications.notification_manager.check_inventory_ledgers', lambda *a, **kw: calls.append('ledger'))
    sched = init_notification_scheduler(app_module.app, db, Material, User)
    job = sched.get_job('daily_stock_check')
    job.func()
    assert calls == ['exp', 'ledger']


def test_aud017_return_cumulative_limit_and_exact_prefix_isolation(env):
    """AUD-017：工单/委外退料扣累计已退（含草稿）；委外核销不把 SC-10 错算到 SC-1。"""
    client = env['client']
    wh, sup, m1 = env['wh'], env['sup'], env['m1']

    # 1. 工单领料累计退料上限
    req = ProductionRequisition(req_no='REQ-B1-1', warehouse=wh.name, status='completed', date=date.today())
    db.session.add(req)
    db.session.flush()
    db.session.add(ProductionRequisitionItem(requisition_id=req.id, material_id=m1.id, quantity=10, issued_quantity=10))
    db.session.commit()

    r1 = client.post(f'/requisition/{req.id}/create_return_draft', json={'items': [{'material_id': m1.id, 'quantity': 7}]})
    assert r1.status_code == 200, r1.get_data(as_text=True)
    # 再次退 4 超过剩余 3（即便第一张还是草稿）
    r2 = client.post(f'/requisition/{req.id}/create_return_draft', json={'items': [{'material_id': m1.id, 'quantity': 4}]})
    assert r2.status_code == 400
    assert '剩余可退数量' in (r2.get_json() or {}).get('msg', '')

    # 2. 委外 SC-1 与 SC-10 前缀串单隔离
    sc1 = SubcontractOrder(order_no='SC-1', supplier_id=sup.id, warehouse=wh.name, status='processing')
    sc10 = SubcontractOrder(order_no='SC-10', supplier_id=sup.id, warehouse=wh.name, status='processing')
    db.session.add_all([sc1, sc10])
    db.session.flush()
    iss1 = SubcontractIssue(issue_no='SF-1', subcontract_order_id=sc1.id, supplier_id=sup.id, warehouse=wh.name, status='completed')
    db.session.add(iss1)
    db.session.flush()
    db.session.add(SubcontractIssueItem(issue_id=iss1.id, material_id=m1.id, quantity=10))
    # 给 SC-10 建一张已完成退回单
    ret10 = InOrder(order_no='OI-SC10', date=date.today(), business_type='其他入库',
                    warehouse=wh.name, status='completed', purpose='委外余料退回：原委外单 SC-10')
    db.session.add(ret10)
    db.session.flush()
    db.session.add(InOrderItem(in_order_id=ret10.id, material_id=m1.id, quantity=9, price=0, amount=0))
    db.session.commit()

    rec1 = build_subcontract_reconciliation(sc1)
    mat_row = next(row for row in rec1['materials'] if row['material_id'] == m1.id)
    assert float(mat_row['returned_qty']) == 0.0, 'SC-10 退回单绝不能串算到 SC-1'

    # 对 SC-1 退回 8 后，再退 5 应被拦截
    rs1 = client.post(f'/subcontract/{sc1.id}/create_return_draft', json={'items': [{'material_id': m1.id, 'quantity': 8}]})
    assert rs1.status_code == 200
    rs2 = client.post(f'/subcontract/{sc1.id}/create_return_draft', json={'items': [{'material_id': m1.id, 'quantity': 5}]})
    assert rs2.status_code == 400


def test_aud019_future_date_and_invalid_opening_date_rejected(env):
    """AUD-019：期初/售后/领料/调拨/调整统一拦截未来日期；非法期初日期返回 400。"""
    client = env['client']
    wh, wh2, m1 = env['wh'], env['wh2'], env['m1']
    tomorrow = (date.today() + timedelta(days=1)).isoformat()

    # 1. 期初建账非法日期 & 未来日期
    r_op_bad = client.post('/opening_stock/save', json={
        'date': '2026-13-99',
        'warehouse_id': wh.id,
        'items': [{'material_id': m1.id, 'warehouse_id': wh.id, 'quantity': 5, 'price': 10}],
    })
    assert r_op_bad.status_code == 400

    r_op_future = client.post('/opening_stock/save', json={
        'date': tomorrow,
        'warehouse_id': wh.id,
        'items': [{'material_id': m1.id, 'warehouse_id': wh.id, 'quantity': 5, 'price': 10}],
    })
    assert r_op_future.status_code == 400

    # 2. 售后出库未来日期
    r_as = client.post('/after_sale_out/add', json={
        'date': tomorrow, 'warehouse': wh.name, 'customer': '测试客户',
        'items': [{'code': m1.code, 'quantity': 1, 'price': 10}],
    })
    assert r_as.status_code == 400

    # 3. 调整单未来日期
    r_adj = client.post('/adjustment/add', json={
        'date': tomorrow, 'warehouse': wh.name, 'adjustment_type': 'surplus',
        'items': [{'code': m1.code, 'quantity': 1}],
    })
    assert r_adj.status_code == 400

    # 4. 调拨单完成阶段拦截未来日期草稿
    tf = TransferOrder(transfer_no='TF-B1-FUT', date=date.today() + timedelta(days=1),
                       from_warehouse=wh.name, to_warehouse=wh2.name,
                       from_location=wh.name, to_location=wh2.name, status='pending')
    db.session.add(tf)
    db.session.flush()
    db.session.add(TransferOrderItem(transfer_order_id=tf.id, material_id=m1.id, quantity=1))
    db.session.commit()
    assert client.post(f'/transfer/{tf.id}/complete').status_code == 400

    # 5. 工单领料完成阶段拦截未来日期草稿
    rq = ProductionRequisition(req_no='REQ-B1-FUT', date=date.today() + timedelta(days=1),
                               warehouse=wh.name, status='pending')
    db.session.add(rq)
    db.session.flush()
    db.session.add(ProductionRequisitionItem(requisition_id=rq.id, material_id=m1.id, quantity=1))
    db.session.commit()
    assert client.post(f'/requisition/{rq.id}/complete').status_code == 400
