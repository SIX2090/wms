# -*- coding: utf-8 -*-
"""95分达标整改批次2回归：多对象写锁重入不静默回滚、MRP多行下推工单完整性及委外仓编码匹配。"""
from __future__ import annotations

from datetime import date, timedelta
import json

from werkzeug.security import generate_password_hash


def _setup_mrp_env(monkeypatch):
    import app as wms
    from models import (
        BOM, BOMItem, Customer, Material, MaterialCategory,
        MrpRun, MrpRunItem, SalesOrder, SalesOrderItem, Supplier,
        SubcontractItem, SubcontractOrder, Unit, User, Warehouse,
    )

    monkeypatch.setitem(wms.app.config, 'TESTING', True)
    monkeypatch.setitem(wms.app.config, 'WTF_CSRF_ENABLED', False)
    with wms.app.app_context():
        wms.db.session.remove()
        wms.db.drop_all()
        wms.db.create_all()

        wh = Warehouse(code='WH-B2', name='批次二仓', status='active', is_default=True)
        unit = Unit(code='U-B2', name='件')
        cat = MaterialCategory(code='C-B2', name='批次二类')
        cust = Customer(code='CUST-B2', name='批次二客户')
        sup = Supplier(code='SUP-B2', name='批次二供应商')
        user = User(
            username='b2_prod', role='admin',
            password_hash=generate_password_hash('Pass1234!'),
            must_change_password=False,
        )
        wms.db.session.add_all([wh, unit, cat, cust, sup, user])
        wms.db.session.flush()

        fg1 = Material(code='FG-B2-1', name='成品甲', unit_id=unit.id, category_id=cat.id, price=100, stock=0)
        fg2 = Material(code='FG-B2-2', name='成品乙', unit_id=unit.id, category_id=cat.id, price=120, stock=0)
        rm = Material(code='RM-B2-1', name='原料甲', unit_id=unit.id, category_id=cat.id, price=10, stock=0)
        wms.db.session.add_all([fg1, fg2, rm])
        wms.db.session.flush()

        bom1 = BOM(bom_no='BOM-B2-1', product_code=fg1.code, product_name=fg1.name, version='V1.0', status='active')
        bom2 = BOM(bom_no='BOM-B2-2', product_code=fg2.code, product_name=fg2.name, version='V1.0', status='active')
        wms.db.session.add_all([bom1, bom2])
        wms.db.session.flush()
        wms.db.session.add_all([
            BOMItem(bom_id=bom1.id, material_id=rm.id, quantity=2, unit_id=unit.id),
            BOMItem(bom_id=bom2.id, material_id=rm.id, quantity=3, unit_id=unit.id),
        ])

        so1 = SalesOrder(
            order_no='SO-B2-1', date=date.today(), delivery_date=date.today() + timedelta(days=5),
            customer_id=cust.id, warehouse=wh.name, warehouse_id=wh.id, status='confirmed', operator_id=user.id,
        )
        so2 = SalesOrder(
            order_no='SO-B2-2', date=date.today(), delivery_date=date.today() + timedelta(days=7),
            customer_id=cust.id, warehouse=wh.name, warehouse_id=wh.id, status='confirmed', operator_id=user.id,
        )
        wms.db.session.add_all([so1, so2])
        wms.db.session.flush()
        soi1 = SalesOrderItem(sales_order_id=so1.id, material_id=fg1.id, quantity=5, price=100, amount=500)
        soi2 = SalesOrderItem(sales_order_id=so2.id, material_id=fg2.id, quantity=4, price=120, amount=480)
        wms.db.session.add_all([soi1, soi2])
        wms.db.session.flush()

        run = MrpRun(
            run_no='MRP-B2-001', warehouse_id=wh.id, status='computed',
            source_ids_json=json.dumps({'sales_order_ids': [so1.id, so2.id]}),
            operator_id=user.id,
        )
        wms.db.session.add(run)
        wms.db.session.flush()
        it1 = MrpRunItem(
            mrp_run_id=run.id, material_id=fg1.id, supply_type='manufacture',
            gross_requirement=5, net_requirement=5, suggested_qty=5, pushed_qty=0,
            required_date=date.today() + timedelta(days=5),
            suggested_order_date=date.today(),
            source_breakdown_json=json.dumps([{
                'source_type': 'sales_order', 'source_id': so1.id, 'sales_line_id': soi1.id,
                'bom_id': bom1.id, 'net_qty': 5,
            }]),
        )
        it2 = MrpRunItem(
            mrp_run_id=run.id, material_id=fg2.id, supply_type='manufacture',
            gross_requirement=4, net_requirement=4, suggested_qty=4, pushed_qty=0,
            required_date=date.today() + timedelta(days=7),
            suggested_order_date=date.today(),
            source_breakdown_json=json.dumps([{
                'source_type': 'sales_order', 'source_id': so2.id, 'sales_line_id': soi2.id,
                'bom_id': bom2.id, 'net_qty': 4,
            }]),
        )
        wms.db.session.add_all([it1, it2])

        # 用仓库编码写法登记委外订单，验证轻 MRP 按仓聚合不漏算历史编码写法
        sc = SubcontractOrder(
            order_no='SC-B2-CODE', date=date.today(), supplier_id=sup.id,
            warehouse=wh.code, status='processing', operator_id=user.id,
        )
        wms.db.session.add(sc)
        wms.db.session.flush()
        wms.db.session.add(SubcontractItem(
            subcontract_order_id=sc.id, material_id=fg1.id, quantity=3, unit_id=unit.id,
        ))
        wms.db.session.commit()

        return {
            'wms': wms, 'user_id': user.id, 'wh_id': wh.id, 'run_id': run.id,
            'it1_id': it1.id, 'it2_id': it2.id, 'so1_id': so1.id, 'so2_id': so2.id,
        }


def test_mrp_push_multiple_sales_linked_work_orders_without_idempotency_key_persists_all(monkeypatch):
    """D02-01：无 X-Idempotency-Key 批量下推两条关联销售行的工单时，全部工单均真实落库，不得回滚蒸发前序工单。"""
    env = _setup_mrp_env(monkeypatch)
    wms = env['wms']
    from models import MrpRun, WorkOrder

    client = wms.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(env['user_id'])
        sess['_fresh'] = True

    resp = client.post(
        f"/mrp/{env['run_id']}/push_work_order",
        json={
            'issue_warehouse_id': env['wh_id'],
            'receipt_warehouse_id': env['wh_id'],
            'items': [
                {'item_id': env['it1_id'], 'quantity': 5},
                {'item_id': env['it2_id'], 'quantity': 4},
            ],
        },
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert len(body['created']) == 2
    created_ids = {row['id'] for row in body['created']}

    with wms.app.app_context():
        persisted = WorkOrder.query.filter(WorkOrder.id.in_(created_ids)).all()
        assert len(persisted) == 2, f'前序工单被静默回滚丢失: expected={created_ids}, persisted={[w.id for w in persisted]}'
        run = wms.db.session.get(MrpRun, env['run_id'])
        assert run.status == 'pushed'


def test_nested_acquire_order_write_lock_preserves_prior_flush(monkeypatch):
    """D02-01：同一 SQLite 写事务内重入 _acquire_order_write_lock 不得执行 rollback 丢弃已 flush 数据。"""
    env = _setup_mrp_env(monkeypatch)
    wms = env['wms']
    from models import SalesOrder, WorkOrder
    from services.stock_primitives import _acquire_order_write_lock

    with wms.app.app_context():
        so1, ok1 = _acquire_order_write_lock(SalesOrder, env['so1_id'], 'confirmed')
        assert ok1 and so1 is not None
        wo = WorkOrder(
            work_order_no='WO-B2-NESTED', source_type='manual',
            material_id=so1.items[0].material_id, planned_quantity=2,
            issue_warehouse_id=env['wh_id'], receipt_warehouse_id=env['wh_id'],
            status='draft', operator_id=env['user_id'],
        )
        wms.db.session.add(wo)
        wms.db.session.flush()
        wo_id = wo.id

        so2, ok2 = _acquire_order_write_lock(SalesOrder, env['so2_id'], 'confirmed')
        assert ok2 and so2 is not None
        wms.db.session.commit()

        assert wms.db.session.get(WorkOrder, wo_id) is not None


def test_work_order_release_sales_linked_succeeds_and_blocks_duplicate_release(monkeypatch):
    """D02-01/D07-07：关联销售行的工单下达正常提交且再次下达被拒绝。"""
    env = _setup_mrp_env(monkeypatch)
    wms = env['wms']
    from models import WorkOrder

    client = wms.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(env['user_id'])
        sess['_fresh'] = True

    push = client.post(
        f"/mrp/{env['run_id']}/push_work_order",
        json={
            'issue_warehouse_id': env['wh_id'],
            'receipt_warehouse_id': env['wh_id'],
            'items': [{'item_id': env['it1_id'], 'quantity': 5}],
        },
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert push.status_code == 200
    wo_id = push.get_json()['created'][0]['id']

    r1 = client.post(f'/work_order/{wo_id}/release', json={}, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r1.status_code == 200, r1.get_data(as_text=True)
    r2 = client.post(f'/work_order/{wo_id}/release', json={}, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r2.status_code in (400, 409)
    with wms.app.app_context():
        assert wms.db.session.get(WorkOrder, wo_id).status == 'released'


def test_warehouse_matches_target():
    """直接覆盖 warehouse_matches_target（A9 契约验证）。"""
    from types import SimpleNamespace
    from services.sqlite_tx_guard import warehouse_matches_target

    wh = SimpleNamespace(name='主仓', code='WH01')
    assert warehouse_matches_target('主仓', wh) is True
    assert warehouse_matches_target('WH01', wh) is True
    assert warehouse_matches_target('WH02', wh) is False
    assert warehouse_matches_target('', None) is True


def test_prepare_and_lock_mrp_wo_plans():
    """直接覆盖 prepare_and_lock_mrp_wo_plans 按升序预锁销售单（A9 契约验证）。"""
    from types import SimpleNamespace
    from services.sqlite_tx_guard import prepare_and_lock_mrp_wo_plans

    locked_order = []
    fake_items = {
        1: SimpleNamespace(
            material=SimpleNamespace(code='M1'),
            source_breakdown_json='[]',
            pushed_qty=0,
        )
    }
    batches, locked = prepare_and_lock_mrp_wo_plans(
        [{'item_id': 1, 'quantity': 3}],
        fake_items,
        {'M1': 9},
        allocate_fn=lambda *a, **kw: [((9, 20, 201), 1.0), ((9, 10, 101), 2.0)],
        lock_sales_fn=lambda sid: (locked_order.append(sid) or SimpleNamespace(shipment_status='pending'), True),
    )
    assert len(batches) == 1
    assert locked_order == [10, 20]
    assert set(locked.keys()) == {10, 20}


def test_ensure_sqlite_write_lock(monkeypatch):
    """直接覆盖 ensure_sqlite_write_lock 重入不回滚（A9 契约验证）。"""
    from services.sqlite_tx_guard import ensure_sqlite_write_lock

    env = _setup_mrp_env(monkeypatch)
    wms = env['wms']
    with wms.app.app_context():
        ensure_sqlite_write_lock(wms.db)
        ensure_sqlite_write_lock(wms.db)
        wms.db.session.rollback()
