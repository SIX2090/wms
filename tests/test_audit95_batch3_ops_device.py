# -*- coding: utf-8 -*-
"""95分达标整改批次3回归：WMS_NO_DB_TOUCH=1防建表旁路、/healthz版本输出与设备整台全链路校验。"""
from __future__ import annotations

from datetime import date

from sqlalchemy.exc import OperationalError
from werkzeug.security import generate_password_hash


def _setup_batch3_env(monkeypatch):
    import app as wms
    from models import (
        Material, MaterialCategory, ProductionRequisition, ProductionRequisitionItem,
        StockTransaction, SubcontractItem, SubcontractOrder, Supplier,
        Unit, User, Warehouse,
    )

    monkeypatch.setitem(wms.app.config, 'TESTING', True)
    monkeypatch.setitem(wms.app.config, 'WTF_CSRF_ENABLED', False)
    with wms.app.app_context():
        wms.db.session.remove()
        wms.db.drop_all()
        wms.db.create_all()

        wh = Warehouse(code='WH-B3', name='批次三仓', status='active', is_default=True)
        unit_dev = Unit(code='U-TAI', name='台')
        cat = MaterialCategory(code='C-B3', name='配电柜')
        sup = Supplier(code='SUP-B3', name='批次三委外商')
        admin = User(
            username='b3_admin', role='admin',
            password_hash=generate_password_hash('Pass1234!'),
            must_change_password=False,
        )
        wms.db.session.add_all([wh, unit_dev, cat, sup, admin])
        wms.db.session.flush()

        dev = Material(
            code='DEV-CAB-01', name='配电柜主机', unit_id=unit_dev.id,
            category_id=cat.id, price=5000, stock=10,
        )
        wms.db.session.add(dev)
        wms.db.session.flush()
        wms.db.session.add(StockTransaction(
            material_id=dev.id, warehouse_id=wh.id, location=wh.name,
            quantity=10.0, transaction_type='opening', reference_type='opening_stock', reference_id=1,
        ))

        req = ProductionRequisition(
            req_no='REQ-B3-DEC', warehouse=wh.name, status='pending', operator_id=admin.id,
        )
        wms.db.session.add(req)
        wms.db.session.flush()
        req_item = ProductionRequisitionItem(
            requisition_id=req.id, material_id=dev.id, quantity=2, unit_id=unit_dev.id,
        )
        wms.db.session.add(req_item)
        wms.db.session.flush()
        # 模拟历史存量草稿中遗留的小数台记录，验证完成时仍强制拦截
        wms.db.session.execute(
            wms.db.text('UPDATE production_requisition_item SET quantity = 1.5 WHERE id = :id'),
            {'id': req_item.id},
        )

        sc = SubcontractOrder(
            order_no='SC-B3-01', date=date.today(), supplier_id=sup.id,
            warehouse=wh.name, status='pending', operator_id=admin.id,
        )
        wms.db.session.add(sc)
        wms.db.session.flush()
        wms.db.session.add(SubcontractItem(
            subcontract_order_id=sc.id, material_id=dev.id, quantity=5, unit_id=unit_dev.id,
        ))
        wms.db.session.commit()

        return {
            'wms': wms, 'admin_id': admin.id, 'wh_id': wh.id, 'wh_name': wh.name,
            'dev_id': dev.id, 'dev_code': dev.code, 'req_id': req.id, 'sc_id': sc.id,
        }


def test_healthz_exposes_loaded_version_without_db_access(monkeypatch):
    """D14-14：/healthz 免认证、不查库且输出实际加载版本号。"""
    import os
    import app as wms
    from version import __version__ as APP_VERSION

    orig_isdir = os.path.isdir
    monkeypatch.setattr(os.path, 'isdir', lambda p: True if str(p).endswith('instance') else orig_isdir(p))
    resp = wms.app.test_client().get('/healthz')
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['status'] == 'ok'
    assert data['version'] == APP_VERSION
    assert data['checks']['version_loaded'] is True


def test_print_routing_respects_wms_no_db_touch_on_operational_error(monkeypatch):
    """D14-05：WMS_NO_DB_TOUCH=1 模式下 /print_routing 遇缺表异常严禁调用 db.create_all()。"""
    env = _setup_batch3_env(monkeypatch)
    wms = env['wms']

    monkeypatch.setenv('WMS_NO_DB_TOUCH', '1')
    create_calls = []
    monkeypatch.setattr(wms.db, 'create_all', lambda *a, **kw: create_calls.append(1))

    with wms.app.app_context():
        wms.db.session.execute(wms.db.text('DROP TABLE IF EXISTS print_workstation'))
        wms.db.session.commit()

    client = wms.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(env['admin_id'])
        sess['_fresh'] = True

    resp = client.get('/print_routing')
    assert resp.status_code == 503
    assert not create_calls, 'WMS_NO_DB_TOUCH=1 模式下严禁执行 db.create_all()'


def test_device_whole_unit_blocked_on_requisition_subcontract_and_check(monkeypatch):
    """D03-18：设备整台校验覆盖领料完成、委外快捷发料与盘点表保存，拒绝 1.5 台绕过。"""
    env = _setup_batch3_env(monkeypatch)
    wms = env['wms']
    client = wms.app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(env['admin_id'])
        sess['_fresh'] = True

    xhr = {'X-Requested-With': 'XMLHttpRequest'}
    # 1. 领料完成拦截存量小数台
    r_req = client.post(f"/requisition/{env['req_id']}/complete", json={}, headers=xhr)
    assert r_req.status_code == 400
    msg = (r_req.get_json() or {}).get('msg', '')
    assert '整台' in msg or '整数' in msg, msg

    # 2. 委外快捷发料拦截 1.5 台（及 1.001 不可靠舍入绕过）
    for bad_qty in ('1.5', '1.001'):
        r_sc = client.post(
            f"/subcontract/{env['sc_id']}/issue",
            data={'material_code': env['dev_code'], 'quantity': bad_qty},
            headers=xhr,
        )
        assert r_sc.status_code == 400, (bad_qty, r_sc.status_code, r_sc.get_data(as_text=True))

    # 3. 盘点表保存拦截小数台
    r_chk = client.post(
        '/check/save_table',
        json={
            'warehouse': env['wh_name'],
            'items': [{'material_id': env['dev_id'], 'code': env['dev_code'], 'actual_stock': '2.5'}],
        },
        headers=xhr,
    )
    assert r_chk.status_code == 400, r_chk.get_data(as_text=True)


def test_device_quantity_error():
    """直接覆盖 device_quantity_error 公共校验函数（A9 契约验证）。"""
    from types import SimpleNamespace
    from services.device_quantities import device_quantity_error

    dev_mat = SimpleNamespace(unit=SimpleNamespace(name='台'), category=SimpleNamespace(name='配电柜'))
    normal_mat = SimpleNamespace(unit=SimpleNamespace(name='个'), category=SimpleNamespace(name='辅料'))
    assert device_quantity_error(dev_mat, '2') is None
    assert device_quantity_error(dev_mat, '1.5') is not None
    assert device_quantity_error(dev_mat, '1.001') is not None
    assert device_quantity_error(normal_mat, '1.5') is None
