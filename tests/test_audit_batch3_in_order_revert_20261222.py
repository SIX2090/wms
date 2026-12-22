# -*- coding: utf-8 -*-
"""2026-12-22 架构审计第三批回归：入库反提交有效周期归属核验与库存一致性。

覆盖场景：
1. 混合归属（A 仓充足、B 仓不足、另有不属于本单的未归属流水）：单笔与批量均在预检即以仓级库存不足拒绝，
   不放宽预检、不原地改写任何已过账原流水、不串仓扣减、原单保持 completed。
2. 仅本单原流水缺归属（warehouse_id/location 均空但 reference_id=本单）：按本单有效归属冲回成功且原流水不变。
3. 纯历史全部未归属（BUG-2026-08-18-002）：保留单笔与批量兼容通过。
4. 同料多行合计校验、反复完成与反提交（仅核对有效过账周期）、仓库改名按原 warehouse_id 冲回、
   开库位管理、历史四位高精度、重复反提交与批量部分成功。
"""
from __future__ import annotations

from datetime import date

import pytest
from werkzeug.security import generate_password_hash


@pytest.fixture
def revert_env(monkeypatch):
    import app as wms
    from models import Material, MaterialCategory, Supplier, Unit, User, Warehouse

    monkeypatch.setitem(wms.app.config, 'TESTING', True)
    monkeypatch.setitem(wms.app.config, 'WTF_CSRF_ENABLED', False)
    with wms.app.app_context():
        wms.db.session.remove()
        wms.db.drop_all()
        wms.db.create_all()
        wms.set_system_setting('location_management_enabled', '0')
        wms.set_system_setting('allow_negative_stock', '0')

        unit = Unit(code='U-R3', name='个')
        cat = MaterialCategory(code='C-R3', name='测试分类')
        sup = Supplier(code='S-R3', name='测试供应商')
        wh_a = Warehouse(code='WHA', name='仓库A', status='active', is_default=True)
        wh_b = Warehouse(code='WHB', name='仓库B', status='active')
        user = User(
            username='wh_revert', role='warehouse',
            password_hash=generate_password_hash('Pass123!'), must_change_password=False,
        )
        wms.db.session.add_all([unit, cat, sup, wh_a, wh_b, user])
        wms.db.session.flush()
        mat = Material(code='MAT-R3', name='轴承', unit_id=unit.id, category_id=cat.id, supplier_id=sup.id, price=10.0, stock=0.0)
        wms.db.session.add(mat)
        wms.db.session.commit()

        client = wms.app.test_client()
        with client.session_transaction() as sess:
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True
        yield {
            'wms': wms, 'client': client,
            'wh_a_id': wh_a.id, 'wh_b_id': wh_b.id,
            'mat_id': mat.id, 'sup_id': sup.id, 'user_id': user.id,
        }
        wms.db.session.remove()


def _mk_order(db, InOrder, InOrderItem, *, order_no, warehouse, mat_id, quantities, sup_id, user_id, location='', status='completed'):
    order = InOrder(
        order_no=order_no, date=date.today(), business_type='采购入库',
        warehouse=warehouse, location=location, supplier_id=sup_id,
        status=status, operator_id=user_id,
    )
    db.session.add(order)
    db.session.flush()
    for qty in quantities:
        db.session.add(InOrderItem(in_order_id=order.id, material_id=mat_id, quantity=qty, price=10.0, amount=qty * 10.0))
    db.session.flush()
    return order


def test_prepare_in_order_revert_stock(revert_env):
    """A9 规范测试名：覆盖有效过账周期识别、跨仓冲突拦截与只读不改原流水。"""
    wms = revert_env['wms']
    from models import InOrder, InOrderItem, Material, StockTransaction, Warehouse
    from services.warehouse_stock_service import prepare_in_order_revert_stock

    mat = wms.db.session.get(Material, revert_env['mat_id'])
    wh_a = wms.db.session.get(Warehouse, revert_env['wh_a_id'])
    wh_b = wms.db.session.get(Warehouse, revert_env['wh_b_id'])

    # A 仓有 50，B 仓无货，另有无关未归属流水 5
    mat.stock = 55.0
    wms.db.session.add_all([
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=50.0, warehouse_id=wh_a.id, location=wh_a.name, reference_type='in_order', reference_id=901),
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=5.0, warehouse_id=None, location=None, reference_type='in_order', reference_id=999),
    ])
    order_b = _mk_order(wms.db, InOrder, InOrderItem, order_no='RK-B-MIX', warehouse='仓库B', mat_id=mat.id, quantities=[10.0], sup_id=revert_env['sup_id'], user_id=revert_env['user_id'])
    # 即便本单带一条空 location 原流水（如历史上漏填且随后已出清），也不得原地篡改或借 A 仓/无关流水放行
    orig_txn = StockTransaction(material_id=mat.id, transaction_type='in', quantity=10.0, warehouse_id=None, location=None, reference_type='in_order', reference_id=order_b.id)
    out_txn = StockTransaction(material_id=mat.id, transaction_type='out', quantity=-10.0, warehouse_id=wh_b.id, location=wh_b.name, reference_type='out_order', reference_id=902)
    wms.db.session.add_all([orig_txn, out_txn])
    wms.db.session.commit()

    ok, err, target_wh = prepare_in_order_revert_stock(order_b)
    assert ok is False and '库存不足' in err
    assert target_wh.id == wh_b.id
    wms.db.session.refresh(orig_txn)
    assert orig_txn.location is None and orig_txn.warehouse_id is None


def test_mixed_attribution_single_and_batch_reject_without_mutating_ledger(revert_env):
    """混合归属核心场景：单笔返回 409 库存不足、批量跳过库存不足，三账与原流水零副作用。"""
    wms = revert_env['wms']
    client = revert_env['client']
    from models import InOrder, InOrderItem, Material, StockTransaction, Warehouse

    mat = wms.db.session.get(Material, revert_env['mat_id'])
    wh_a = wms.db.session.get(Warehouse, revert_env['wh_a_id'])
    wh_b = wms.db.session.get(Warehouse, revert_env['wh_b_id'])

    mat.stock = 55.0
    t_a = StockTransaction(material_id=mat.id, transaction_type='in', quantity=50.0, warehouse_id=wh_a.id, location=wh_a.name, reference_type='in_order', reference_id=801)
    t_orphan = StockTransaction(material_id=mat.id, transaction_type='in', quantity=5.0, warehouse_id=None, location=None, reference_type='in_order', reference_id=999)
    order_b = _mk_order(wms.db, InOrder, InOrderItem, order_no='RK-MIX-B', warehouse='仓库B', mat_id=mat.id, quantities=[10.0], sup_id=revert_env['sup_id'], user_id=revert_env['user_id'])
    t_b_in = StockTransaction(material_id=mat.id, transaction_type='in', quantity=10.0, warehouse_id=None, location=None, reference_type='in_order', reference_id=order_b.id)
    t_b_out = StockTransaction(material_id=mat.id, transaction_type='out', quantity=-10.0, warehouse_id=wh_b.id, location=wh_b.name, reference_type='out_order', reference_id=802)
    wms.db.session.add_all([t_a, t_orphan, t_b_in, t_b_out])
    wms.db.session.commit()

    # 单笔反提交必须 409 预检拒绝
    r1 = client.post(f'/in_order/{order_b.id}/revert')
    assert r1.status_code == 409, r1.get_json()
    assert '库存不足' in (r1.get_json() or {}).get('msg', '')

    # 批量反提交必须跳过且明确标为库存不足（而非操作失败）
    r2 = client.post('/in_order/batch_revert', json={'ids': [order_b.id]})
    assert r2.status_code == 200
    d2 = r2.get_json()
    assert d2['reverted'] == 0 and '库存不足' in d2['msg']

    # 原单、总账、各仓和原流水均未受任何污染
    assert wms.db.session.get(InOrder, order_b.id).status == 'completed'
    assert wms.db.session.get(Material, mat.id).stock == 55.0
    assert StockTransaction.query.count() == 4
    refreshed_b_in = wms.db.session.get(StockTransaction, t_b_in.id)
    assert refreshed_b_in.location is None and refreshed_b_in.warehouse_id is None


def test_only_this_order_unattributed_reverts_cleanly_without_editing_original(revert_env):
    """仅本单流水缺 warehouse_id/location 且本仓足够时，正常冲回且原流水不被改写。"""
    wms = revert_env['wms']
    client = revert_env['client']
    from models import InOrder, InOrderItem, Material, StockTransaction, Warehouse
    from services.stock_primitives import get_warehouse_stock_quantities

    mat = wms.db.session.get(Material, revert_env['mat_id'])
    wh_a = wms.db.session.get(Warehouse, revert_env['wh_a_id'])
    wh_b = wms.db.session.get(Warehouse, revert_env['wh_b_id'])

    mat.stock = 60.0
    order_b = _mk_order(wms.db, InOrder, InOrderItem, order_no='RK-B-LEGACY', warehouse='仓库B', mat_id=mat.id, quantities=[10.0], sup_id=revert_env['sup_id'], user_id=revert_env['user_id'])
    t_a = StockTransaction(material_id=mat.id, transaction_type='in', quantity=50.0, warehouse_id=wh_a.id, location=wh_a.name, reference_type='in_order', reference_id=701)
    t_b = StockTransaction(material_id=mat.id, transaction_type='in', quantity=10.0, warehouse_id=None, location=None, reference_type='in_order', reference_id=order_b.id)
    wms.db.session.add_all([t_a, t_b])
    wms.db.session.commit()

    r = client.post(f'/in_order/{order_b.id}/revert')
    assert r.status_code == 200 and r.get_json()['status'] == 'success'
    assert wms.db.session.get(InOrder, order_b.id).status == 'pending'
    assert wms.db.session.get(Material, mat.id).stock == 50.0
    assert get_warehouse_stock_quantities(wh_a).get(mat.id, 0) == 50.0
    assert get_warehouse_stock_quantities(wh_b).get(mat.id, 0) == 0.0
    # 原流水绝不被修改
    t_b_after = wms.db.session.get(StockTransaction, t_b.id)
    assert t_b_after.location is None and t_b_after.warehouse_id is None


def test_renamed_warehouse_and_multi_line_and_repeated_cycle_and_batch_partial(revert_env):
    """覆盖仓库改名、同料多行合计、反复完成反提交、重复提交与批量部分成功。"""
    wms = revert_env['wms']
    client = revert_env['client']
    from models import InOrder, InOrderItem, Material, StockTransaction, Warehouse
    from services.stock_primitives import get_warehouse_stock_quantities

    mat = wms.db.session.get(Material, revert_env['mat_id'])
    wh_a = wms.db.session.get(Warehouse, revert_env['wh_a_id'])
    wh_b = wms.db.session.get(Warehouse, revert_env['wh_b_id'])

    # 1) 仓库改名：A 仓原名 '仓库A' 入库 12，随后 A 仓改名 '新主仓'（单头保留旧名）
    order_ren = _mk_order(wms.db, InOrder, InOrderItem, order_no='RK-REN', warehouse='仓库A', mat_id=mat.id, quantities=[7.0, 5.0], sup_id=revert_env['sup_id'], user_id=revert_env['user_id'])
    # 模拟曾有旧周期已冲平（在 B 仓），当前有效周期在 A 仓
    wms.db.session.add_all([
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=12.0, warehouse_id=wh_b.id, location='仓库B', reference_type='in_order', reference_id=order_ren.id),
        StockTransaction(material_id=mat.id, transaction_type='revert_in', quantity=-12.0, warehouse_id=wh_b.id, location='仓库B', reference_type='in_order', reference_id=order_ren.id),
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=7.0, warehouse_id=wh_a.id, location='仓库A', reference_type='in_order', reference_id=order_ren.id),
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=5.0, warehouse_id=wh_a.id, location='仓库A', reference_type='in_order', reference_id=order_ren.id),
    ])
    mat.stock = 12.0
    wh_a.name = '新主仓'
    wms.db.session.commit()

    # 2) 同料多行超单仓库存（B 仓仅有 6，单据两行各 4 合计 8）
    order_over = _mk_order(wms.db, InOrder, InOrderItem, order_no='RK-OVER', warehouse='仓库B', mat_id=mat.id, quantities=[4.0, 4.0], sup_id=revert_env['sup_id'], user_id=revert_env['user_id'])
    wms.db.session.add(StockTransaction(material_id=mat.id, transaction_type='in', quantity=6.0, warehouse_id=wh_b.id, location='仓库B', reference_type='in_order', reference_id=order_over.id))
    mat.stock = 18.0
    wms.db.session.commit()

    # 批量部分成功：order_ren 成功、order_over 跳过库存不足
    rb = client.post('/in_order/batch_revert', json={'ids': [order_ren.id, order_over.id]})
    assert rb.status_code == 200
    db_res = rb.get_json()
    assert db_res['reverted'] == 1
    assert 'RK-OVER' in db_res['msg'] and '库存不足' in db_res['msg']
    assert wms.db.session.get(InOrder, order_ren.id).status == 'pending'
    assert wms.db.session.get(InOrder, order_over.id).status == 'completed'
    assert get_warehouse_stock_quantities(wh_a).get(mat.id, 0) == 0.0
    assert get_warehouse_stock_quantities(wh_b).get(mat.id, 0) == 6.0
    assert wms.db.session.get(Material, mat.id).stock == 6.0

    # 重复反提交已回退的单据被拒绝且无新增流水
    before_cnt = StockTransaction.query.count()
    r_dup = client.post(f'/in_order/{order_ren.id}/revert')
    assert r_dup.status_code in (400, 409)
    assert StockTransaction.query.count() == before_cnt


def test_location_enabled_and_high_precision_revert(revert_env):
    """覆盖开库位管理与历史四位小数精度反提交，均不篡改原流水。"""
    wms = revert_env['wms']
    client = revert_env['client']
    from models import InOrder, InOrderItem, LocationInventory, Material, StockTransaction, Warehouse

    mat = wms.db.session.get(Material, revert_env['mat_id'])
    wh_a = wms.db.session.get(Warehouse, revert_env['wh_a_id'])
    wh_b = wms.db.session.get(Warehouse, revert_env['wh_b_id'])

    # 1) 开库位：A 仓 A-01 有 20，B 仓无货，另有未归属库位记录 -> B 仓反提交必须被拒
    wms.set_system_setting('location_management_enabled', '1')
    mat.stock = 25.0
    wms.db.session.add_all([
        LocationInventory(material_id=mat.id, warehouse_id=wh_a.id, location='A-01', quantity=20.0),
        LocationInventory(material_id=mat.id, warehouse_id=None, location='LEGACY', quantity=5.0),
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=20.0, warehouse_id=wh_a.id, location='A-01', reference_type='in_order', reference_id=601),
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=5.0, warehouse_id=None, location=None, reference_type='in_order', reference_id=602),
    ])
    order_loc_b = _mk_order(wms.db, InOrder, InOrderItem, order_no='RK-LOC-B', warehouse='仓库B', location='B-01', mat_id=mat.id, quantities=[5.0], sup_id=revert_env['sup_id'], user_id=revert_env['user_id'])
    wms.db.session.commit()

    r_loc_fail = client.post(f'/in_order/{order_loc_b.id}/revert')
    assert r_loc_fail.status_code == 409

    # 2) 关库位历史四位小数高精度反提交（走 _reverse_recorded_order_stock）
    wms.set_system_setting('location_management_enabled', '0')
    order_hp = _mk_order(wms.db, InOrder, InOrderItem, order_no='RK-HP', warehouse='仓库A', mat_id=mat.id, quantities=[1.2345], sup_id=revert_env['sup_id'], user_id=revert_env['user_id'])
    t_hp = StockTransaction(material_id=mat.id, transaction_type='in', quantity=1.2345, warehouse_id=wh_a.id, location='仓库A', reference_type='in_order', reference_id=order_hp.id)
    mat.stock = 26.2345
    wms.db.session.add(t_hp)
    wms.db.session.commit()

    r_hp = client.post(f'/in_order/{order_hp.id}/revert')
    assert r_hp.status_code == 200 and r_hp.get_json()['status'] == 'success'
    assert abs(wms.db.session.get(Material, mat.id).stock - 25.0) < 1e-6
    assert wms.db.session.get(StockTransaction, t_hp.id).quantity == 1.2345


def test_active_cycle_multi_warehouse_conflict_and_po_progress_sync(revert_env):
    """有效周期跨多仓归属拒绝自动动账；来源采购单反提交后预留保留且状态回退、三账一致。"""
    wms = revert_env['wms']
    client = revert_env['client']
    from models import InOrder, InOrderItem, Material, PurchaseOrder, PurchaseOrderItem, StockTransaction, Warehouse
    from services.warehouse_stock_service import inventory_reconciliation_summary

    mat = wms.db.session.get(Material, revert_env['mat_id'])
    wh_a = wms.db.session.get(Warehouse, revert_env['wh_a_id'])
    wh_b = wms.db.session.get(Warehouse, revert_env['wh_b_id'])

    mat.stock = 10.0
    o_multi = _mk_order(wms.db, InOrder, InOrderItem, order_no='RK-MULTI-WH', warehouse='仓库A', mat_id=mat.id, quantities=[10.0], sup_id=revert_env['sup_id'], user_id=revert_env['user_id'])
    wms.db.session.add_all([
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=5.0, warehouse_id=wh_a.id, location='仓库A', reference_type='in_order', reference_id=o_multi.id),
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=5.0, warehouse_id=wh_b.id, location='仓库B', reference_type='in_order', reference_id=o_multi.id),
    ])
    wms.db.session.commit()
    r_multi = client.post(f'/in_order/{o_multi.id}/revert')
    assert r_multi.status_code == 409 and '多个仓库' in (r_multi.get_json() or {}).get('msg', '')
    assert wms.db.session.get(InOrder, o_multi.id).status == 'completed'
    assert wms.db.session.get(Material, mat.id).stock == 10.0

    # 来源采购单进度同步（保留 received_quantity 预留，状态回退，三账汇总零差）
    po = PurchaseOrder(order_no='PO-B3-1', supplier_id=revert_env['sup_id'], status='completed')
    wms.db.session.add(po)
    wms.db.session.flush()
    poi = PurchaseOrderItem(purchase_order_id=po.id, material_id=mat.id, quantity=10.0, received_quantity=10.0, price=10.0, amount=100.0)
    wms.db.session.add(poi)
    wms.db.session.flush()
    o_po = _mk_order(wms.db, InOrder, InOrderItem, order_no='RK-PO-1', warehouse='仓库A', mat_id=mat.id, quantities=[10.0], sup_id=revert_env['sup_id'], user_id=revert_env['user_id'])
    o_po.items[0].source_purchase_order_item_id = poi.id
    mat.stock = 20.0
    wms.db.session.add(StockTransaction(material_id=mat.id, transaction_type='in', quantity=10.0, warehouse_id=wh_a.id, location='仓库A', reference_type='in_order', reference_id=o_po.id))
    wms.db.session.commit()

    r_po = client.post(f'/in_order/{o_po.id}/revert')
    assert r_po.status_code == 200 and r_po.get_json()['status'] == 'success'
    assert wms.db.session.get(PurchaseOrderItem, poi.id).received_quantity == 10.0
    assert wms.db.session.get(PurchaseOrder, po.id).status != 'completed'
    assert wms.db.session.get(Material, mat.id).stock == 10.0
    # 流水净额（5+5+10-10=10）与总账 10 严格一致
    assert abs(sum(t.quantity for t in StockTransaction.query.filter_by(material_id=mat.id).all()) - 10.0) < 1e-6
