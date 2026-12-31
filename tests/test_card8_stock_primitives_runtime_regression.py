# -*- coding: utf-8 -*-
"""卡片 8 完整运行态回归：验证 app.py 原位重导出恒等性与三账端到端一致性。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app as app_module  # noqa: E402
import services.stock_primitives as sp  # noqa: E402
import services.warehouse_stock_service as wss  # noqa: E402


def test_app_reexports_match_stock_primitives_identity():
    """app.py 原位重导出的所有库存原语必须指向 services.stock_primitives 同一对象。"""
    for name in sp.__all__:
        assert hasattr(app_module, name), f'app.py 缺失重导出符号: {name}'
        assert getattr(app_module, name) is getattr(sp, name), (
            f'app.{name} 未指向 services.stock_primitives.{name}'
        )


def test_lock_failure_message_stays_outside_legacy_inventory_api():
    from services.stock_primitives import ORDER_NOT_LOCKED

    assert '未办理' in ORDER_NOT_LOCKED
    assert 'ORDER_NOT_LOCKED' not in sp.__all__


def test_runtime_dual_warehouse_three_ledgers_and_atomic_isolation():
    """在真实 Flask app + 隔离内存库上验证双仓入出库、调拨与三账恒等式。"""
    app_module.app.config['TESTING'] = True
    with app_module.app.test_request_context():
        assert str(app_module.db.engine.url) == 'sqlite:///:memory:'
        app_module.db.session.remove()
        app_module.db.drop_all()
        app_module.db.create_all()

        wh_a = app_module.Warehouse(code='C8-A', name='卡片8甲仓', status='active', is_default=True)
        wh_b = app_module.Warehouse(code='C8-B', name='卡片8乙仓', status='active')
        mat = app_module.Material(code='C8-M1', name='回归物料', stock=0.0)
        app_module.db.session.add_all([wh_a, wh_b, mat])
        app_module.db.session.commit()

        # 经三账入口在甲仓入库 15
        ok, err = wss.apply_stock_delta(
            mat, 15, transaction_type='in', reference_type='in_order', reference_id=10,
            warehouse=wh_a,
        )
        assert ok is True, err
        app_module.db.session.commit()

        # 乙仓无货，禁止串仓扣减
        ok_b, err_b = wss.apply_stock_delta(
            mat, -1, transaction_type='out', reference_type='out_order', reference_id=11,
            warehouse=wh_b,
        )
        assert ok_b is False and '不足' in err_b
        app_module.db.session.rollback()

        # 调拨 5 到乙仓，总账保持 15
        ok_t, err_t = wss.apply_transfer_pair(
            mat, 5, from_warehouse=wh_a, to_warehouse=wh_b, reference_id=12,
        )
        assert ok_t is True, err_t
        app_module.db.session.commit()

        assert app_module.get_warehouse_stock_quantities(wh_a)[mat.id] == pytest.approx(10.0)
        assert app_module.get_warehouse_stock_quantities(wh_b)[mat.id] == pytest.approx(5.0)
        assert app_module.get_all_warehouses_stock_quantities()[mat.id] == pytest.approx(15.0)
        ok_ledger, detail = wss.verify_material_three_ledgers(mat)
        assert ok_ledger is True, detail
