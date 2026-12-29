# -*- coding: utf-8 -*-
"""卡片 8 纯单元测试：验证 app/services/stock_primitives.py 与分仓服务零 app 依赖及核心库存行为。

本文件刻意不导入 app/app.py，仅挂载独立内存 SQLite Flask 实例与模型表，
可在本机 Windows（无应用导入）与 Linux CI 均直接实跑，覆盖：
  1. AST 依赖红线：stock_primitives.py / warehouse_stock_service.py /
     warehouse_material_scope.py 均 0 次导入 app 或 routes；
  2. A9 全覆盖：stock_primitives.py 全部 12 个公开函数均有精确命名的行为单测；
  3. R2 多仓库边界：双仓严格隔离（A 仓绝不掩护 B 仓）、全仓汇总=各仓之和、
     单仓短路兜底、历史空 warehouse_id 流水兼容、开/关库位管理与三账入口一致性。
"""
from __future__ import annotations

import ast
from datetime import datetime, timedelta
from pathlib import Path
import sys
from types import SimpleNamespace

from flask import Flask
import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import core.settings as core_settings  # noqa: E402
from db import db  # noqa: E402
from models import (  # noqa: E402
    InOrder,
    LocationInventory,
    Material,
    OpeningStock,
    StockTransaction,
    SystemSetting,
    Warehouse,
)
import services.stock_primitives as sp  # noqa: E402
import services.warehouse_material_scope as wms_scope  # noqa: E402
import services.warehouse_stock_service as wss  # noqa: E402


def _collect_forbidden_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding='utf-8-sig'))
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split('.')[0]
                if root_mod in ('app', 'routes'):
                    hits.append(f'L{node.lineno}: import {alias.name}')
        elif isinstance(node, ast.ImportFrom) and node.module:
            root_mod = node.module.split('.')[0]
            if root_mod in ('app', 'routes'):
                hits.append(f'L{node.lineno}: from {node.module} import ...')
    return hits


def test_stock_primitives_and_warehouse_services_zero_app_or_routes_imports():
    """核心红线：库存原语、三账写入服务与分仓范围服务均不得反向依赖 app 或 routes。"""
    for rel in (
        'app/services/stock_primitives.py',
        'app/services/warehouse_stock_service.py',
        'app/services/warehouse_material_scope.py',
    ):
        hits = _collect_forbidden_imports(ROOT / rel)
        assert not hits, f'{rel} 出现禁止的反向依赖: {hits}'


@pytest.fixture
def isolated_stock_env(monkeypatch):
    """独立内存 SQLite 测试上下文，零 app/app.py 依赖。"""
    flask_app = Flask('test-stock-primitives-isolated')
    flask_app.config.update(
        TESTING=True,
        SECRET_KEY='synthetic-stock-primitives',
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
    )
    db.init_app(flask_app)
    monkeypatch.setattr(
        sp, 'current_user', SimpleNamespace(is_authenticated=True, id=7, username='tester')
    )
    with flask_app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.create_all()
        yield flask_app
        db.session.remove()
        db.drop_all()


def _set_flag(key: str, value: str) -> None:
    row = SystemSetting.query.filter_by(key=key).first()
    if row is None:
        db.session.add(SystemSetting(key=key, value=value))
    else:
        row.value = value
    db.session.flush()


def _seed_two_warehouses_and_material():
    wh_a = Warehouse(code='WH-A', name='甲仓', status='active', is_default=True)
    wh_b = Warehouse(code='WH-B', name='乙仓', status='active', is_default=False)
    wh_off = Warehouse(code='WH-Z', name='停用仓', status='inactive', is_default=False)
    mat = Material(code='M-001', name='测试轴承', stock=0.0)
    db.session.add_all([wh_a, wh_b, wh_off, mat])
    db.session.commit()
    return wh_a, wh_b, wh_off, mat


def test_get_active_warehouses(isolated_stock_env):
    wh_a, wh_b, _wh_off, _mat = _seed_two_warehouses_and_material()
    active = sp.get_active_warehouses()
    assert [w.code for w in active] == [wh_a.code, wh_b.code]


def test_resolve_inventory_warehouse_id(isolated_stock_env):
    wh_a, wh_b, _wh_off, _mat = _seed_two_warehouses_and_material()
    assert sp.resolve_inventory_warehouse_id(None) is None
    assert sp.resolve_inventory_warehouse_id('   ') is None
    assert sp.resolve_inventory_warehouse_id(wh_a) == wh_a.id
    assert sp.resolve_inventory_warehouse_id(wh_b.id) == wh_b.id
    assert sp.resolve_inventory_warehouse_id('甲仓') == wh_a.id
    assert sp.resolve_inventory_warehouse_id('WH-B') == wh_b.id
    assert sp.resolve_inventory_warehouse_id('不存在的仓') is None
    assert sp.resolve_inventory_warehouse_id(SimpleNamespace(id=99)) == 99


def test_add_stock(isolated_stock_env):
    wh_a, _wh_b, _wh_off, mat = _seed_two_warehouses_and_material()
    assert sp.add_stock(None, 5) == (False, '物料不存在')
    assert sp.add_stock(mat, 0) == (False, '入库数量必须大于 0')
    assert sp.add_stock(mat, -3) == (False, '入库数量必须大于 0')

    ok, err = sp.add_stock(
        mat, 12.5, transaction_type='in', reference_type='in_order', reference_id=101,
        remark='采购入库', warehouse=wh_a,
    )
    assert ok is True and err == ''
    db.session.commit()
    assert db.session.get(Material, mat.id).stock == pytest.approx(12.5)
    txn = StockTransaction.query.one()
    assert txn.quantity == pytest.approx(12.5)
    assert txn.warehouse_id == wh_a.id
    assert txn.location == '甲仓'
    assert txn.operator_id == 7


def test_deduct_stock_atomic(isolated_stock_env):
    """R2 双仓隔离：A 仓有 10、B 仓有 0 时，从 B 仓扣减必须失败，绝不能用 A 仓掩护。"""
    wh_a, wh_b, _wh_off, mat = _seed_two_warehouses_and_material()
    ok, err = sp.add_stock(mat, 10, transaction_type='in', warehouse=wh_a)
    assert ok is True, err
    db.session.commit()

    # B 仓扣减必须失败
    ok_b, err_b, _ = sp.deduct_stock_atomic(mat.id, 3, transaction_type='out', warehouse=wh_b)
    assert ok_b is False
    assert '乙仓' in err_b and '不足' in err_b

    # 无效数量/物料校验
    assert sp.deduct_stock_atomic(mat.id, 0)[0] is False
    assert sp.deduct_stock_atomic(999999, 1)[0] is False

    # A 仓正常扣减 4 → 剩余 6
    ok_a, err_a, _ = sp.deduct_stock_atomic(mat.id, 4, transaction_type='out', warehouse=wh_a)
    assert ok_a is True and err_a == ''
    db.session.commit()
    assert db.session.get(Material, mat.id).stock == pytest.approx(6.0)
    assert sp.get_warehouse_stock_quantities(wh_a)[mat.id] == pytest.approx(6.0)
    assert sp.get_warehouse_stock_quantities(wh_b).get(mat.id, 0.0) == pytest.approx(0.0)


def test_add_stock_transaction(isolated_stock_env):
    wh_a, _wh_b, _wh_off, mat = _seed_two_warehouses_and_material()
    sp.add_stock_transaction(None, 5, 'transfer_in')
    sp.add_stock_transaction(mat, 5, '')
    assert StockTransaction.query.count() == 0

    sp.add_stock_transaction(
        mat, 8, 'transfer_in', reference_type='transfer', reference_id=12,
        location='A-01', remark='调拨入', warehouse=wh_a,
    )
    db.session.commit()
    txn = StockTransaction.query.one()
    assert txn.quantity == pytest.approx(8.0)
    assert txn.warehouse_id == wh_a.id
    assert txn.location == 'A-01'
    # 只写流水不动总账
    assert db.session.get(Material, mat.id).stock == pytest.approx(0.0)


def test_add_location_inventory_atomic(isolated_stock_env):
    wh_a, wh_b, _wh_off, mat = _seed_two_warehouses_and_material()
    assert sp.add_location_inventory_atomic(mat.id, 'A-01', -1, warehouse_id=wh_a.id)[0] is False
    assert sp.add_location_inventory_atomic(mat.id, '', 5, warehouse_id=wh_a.id) == (True, '')

    ok1, _ = sp.add_location_inventory_atomic(mat.id, 'SAME-BIN', 6, warehouse_id=wh_a.id)
    ok2, _ = sp.add_location_inventory_atomic(mat.id, 'SAME-BIN', 4, warehouse_id=wh_a.id)
    ok3, _ = sp.add_location_inventory_atomic(mat.id, 'SAME-BIN', 9, warehouse_id=wh_b.id)
    assert (ok1, ok2, ok3) == (True, True, True)
    db.session.commit()

    # 不同仓库的同名库位严格隔离
    row_a = LocationInventory.query.filter_by(material_id=mat.id, warehouse_id=wh_a.id, location='SAME-BIN').one()
    row_b = LocationInventory.query.filter_by(material_id=mat.id, warehouse_id=wh_b.id, location='SAME-BIN').one()
    assert row_a.quantity == pytest.approx(10.0)
    assert row_b.quantity == pytest.approx(9.0)


def test_deduct_location_inventory_atomic(isolated_stock_env):
    wh_a, _wh_b, _wh_off, mat = _seed_two_warehouses_and_material()
    assert sp.add_location_inventory_atomic(mat.id, 'B-02', 5, warehouse_id=wh_a.id) == (True, '')
    db.session.commit()

    ok_over, err_over = sp.deduct_location_inventory_atomic(mat.id, 'B-02', 6, warehouse_id=wh_a.id)
    assert ok_over is False and '不足' in err_over

    ok_exact, err_exact = sp.deduct_location_inventory_atomic(mat.id, 'B-02', 5, warehouse_id=wh_a.id)
    assert ok_exact is True and err_exact == ''
    db.session.commit()
    row = LocationInventory.query.filter_by(material_id=mat.id, warehouse_id=wh_a.id, location='B-02').one()
    assert row.quantity == pytest.approx(0.0)


def test_update_location_inventory(isolated_stock_env):
    wh_a, _wh_b, _wh_off, mat = _seed_two_warehouses_and_material()
    _set_flag('location_management_enabled', '1')
    db.session.commit()

    # 开库位管理时，空库位必须显式失败
    ok_empty, err_empty = sp.update_location_inventory(mat, '   ', 5, warehouse=wh_a)
    assert ok_empty is False and '未指定库位' in err_empty

    # 无库位记录时扣减必须显式失败
    ok_missing, err_missing = sp.update_location_inventory(mat, 'C-01', -2, warehouse=wh_a)
    assert ok_missing is False and '无库位库存记录' in err_missing

    # 正常先增后减
    assert sp.update_location_inventory(mat, 'C-01', 7, warehouse=wh_a) == (True, '')
    assert sp.update_location_inventory(mat, 'C-01', -3, warehouse=wh_a) == (True, '')
    db.session.commit()
    row = LocationInventory.query.filter_by(material_id=mat.id, warehouse_id=wh_a.id, location='C-01').one()
    assert row.quantity == pytest.approx(4.0)


def test_get_warehouse_stock_quantities(isolated_stock_env):
    wh_a, wh_b, _wh_off, mat = _seed_two_warehouses_and_material()
    assert sp.get_warehouse_stock_quantities(None) == {}

    # 关库位模式 + 双仓：流水按仓库隔离，历史空 warehouse_id + 来源单据也能正确归仓
    in_doc = InOrder(order_no='IN-LEGACY-1', warehouse=wh_b.name, status='completed')
    db.session.add(in_doc)
    db.session.flush()
    db.session.add_all([
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=10, warehouse_id=wh_a.id, location=wh_a.name),
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=5, warehouse_id=None, location='',
                         reference_type='in_order', reference_id=in_doc.id),
    ])
    mat.stock = 15.0
    db.session.commit()

    assert sp.get_warehouse_stock_quantities(wh_a) == {mat.id: pytest.approx(10.0)}
    assert sp.get_warehouse_stock_quantities(wh_b) == {mat.id: pytest.approx(5.0)}


def test_get_warehouse_stock_quantities_for_materials(isolated_stock_env):
    wh_a, _wh_b, _wh_off, mat1 = _seed_two_warehouses_and_material()
    mat2 = Material(code='M-002', name='垫片', stock=0.0)
    db.session.add(mat2)
    db.session.commit()

    assert sp.add_stock(mat1, 11, transaction_type='in', warehouse=wh_a) == (True, '')
    assert sp.add_stock(mat2, 22, transaction_type='in', warehouse=wh_a) == (True, '')
    db.session.commit()

    assert sp.get_warehouse_stock_quantities_for_materials(None, [mat1.id]) == {}
    assert sp.get_warehouse_stock_quantities_for_materials(wh_a, []) == {}
    scoped = sp.get_warehouse_stock_quantities_for_materials(wh_a, [mat1.id])
    assert scoped == {mat1.id: pytest.approx(11.0)}
    assert mat2.id not in scoped


def test_get_all_warehouses_stock_quantities(isolated_stock_env):
    """R2 汇总=各仓之和（停用仓不纳入活跃全仓汇总）。"""
    wh_a, wh_b, wh_off, mat = _seed_two_warehouses_and_material()
    assert sp.add_stock(mat, 10, transaction_type='in', warehouse=wh_a) == (True, '')
    assert sp.add_stock(mat, 7, transaction_type='in', warehouse=wh_b) == (True, '')
    assert sp.add_stock(mat, 3, transaction_type='in', warehouse=wh_off) == (True, '')
    db.session.commit()

    qa = sp.get_warehouse_stock_quantities(wh_a).get(mat.id, 0.0)
    qb = sp.get_warehouse_stock_quantities(wh_b).get(mat.id, 0.0)
    total = sp.get_all_warehouses_stock_quantities()
    assert total[mat.id] == pytest.approx(qa + qb)
    assert total[mat.id] == pytest.approx(17.0)


def test_get_warehouse_txn_delta_map(isolated_stock_env):
    wh_a, wh_b, _wh_off, mat = _seed_two_warehouses_and_material()
    t0 = datetime(2026, 12, 1, 10, 0, 0)
    t1 = t0 + timedelta(days=2)
    db.session.add_all([
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=10, warehouse_id=wh_a.id,
                         location=wh_a.name, created_at=t0),
        StockTransaction(material_id=mat.id, transaction_type='out', quantity=-3, warehouse_id=wh_a.id,
                         location=wh_a.name, created_at=t1),
        StockTransaction(material_id=mat.id, transaction_type='in', quantity=99, warehouse_id=wh_b.id,
                         location=wh_b.name, created_at=t1),
    ])
    db.session.commit()

    assert sp.get_warehouse_txn_delta_map(None, t1) == {}
    assert sp.get_warehouse_txn_delta_map(wh_a, None) == {}
    assert sp.get_warehouse_txn_delta_map(wh_a, t0 + timedelta(days=1)) == {mat.id: pytest.approx(-3.0)}
    assert sp.get_warehouse_txn_delta_map(wh_b, t0 + timedelta(days=1)) == {mat.id: pytest.approx(99.0)}


def test_warehouse_stock_service_and_scope_work_without_importing_app(isolated_stock_env):
    """验证断开 app 反向依赖后，三账写入入口与本仓物料范围服务在纯服务栈完整闭环。"""
    wh_a, wh_b, _wh_off, mat = _seed_two_warehouses_and_material()
    _set_flag('location_management_enabled', '1')
    db.session.commit()
    assert core_settings.location_management_enabled() is True

    # 1. 入库：三账同步
    ok, err = wss.apply_stock_delta(
        mat, 20, transaction_type='in', reference_type='in_order', reference_id=1,
        warehouse=wh_a, location='A-01',
    )
    assert ok is True, err
    # 2. 调拨：A -> B 数量 6，总账不变、双仓流水净增 0、库位账搬移
    ok_t, err_t = wss.apply_transfer_pair(
        mat, 6, from_warehouse=wh_a, to_warehouse=wh_b,
        from_location='A-01', to_location='B-01', reference_id=2,
    )
    assert ok_t is True, err_t
    db.session.commit()

    ok_ledger, detail = wss.verify_material_three_ledgers(mat)
    assert ok_ledger is True, detail
    assert detail['one'] == pytest.approx(20.0)
    assert detail['two'] == pytest.approx(20.0)
    assert detail['three'] == pytest.approx(20.0)
    assert sp.get_warehouse_stock_quantities(wh_a)[mat.id] == pytest.approx(14.0)
    assert sp.get_warehouse_stock_quantities(wh_b)[mat.id] == pytest.approx(6.0)

    # 3. 本仓物料范围服务同样零 app 依赖工作
    assert mat.id in wms_scope.get_warehouse_scoped_material_ids(wh_a)
    assert mat.id in wms_scope.get_warehouse_scoped_material_ids(wh_b)
    # 4. 期初流水归属校验同样正常工作
    opening = OpeningStock(material_id=mat.id, warehouse_id=wh_a.id, quantity=0.0, location='A-01')
    db.session.add(opening)
    db.session.commit()
    ids, err_ids = sp._opening_stock_line_transaction_ids(opening)
    assert ids == [] and err_ids == ''


def test_regular_receipt_does_not_require_maintenance(isolated_stock_env, monkeypatch):
    import sys
    warehouse, _, _, material = _seed_two_warehouses_and_material()
    before = material.stock or 0
    monkeypatch.setitem(sys.modules, 'services.stock_maintenance', None)
    ok, reason = wss.apply_stock_delta(
        material, 3, transaction_type='in', reference_type='in_order', reference_id=1,
        warehouse=warehouse, location='A-01',
    )
    assert ok, reason
    db.session.flush()
    db.session.refresh(material)
    assert material.stock == before + 3
