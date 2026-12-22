"""阶段五隔离综合回归：数据库加固与 106->全模型离线升级/唯一冲突回滚/3次幂等/合成恢复 + 库存12链路与四仓/开关库位/三账守恒全验。"""
import ast
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _make_isolated_app(uri='sqlite:///:memory:'):
    from db import db
    import models  # noqa: F401
    import ai.models  # noqa: F401

    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = uri
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['SECRET_KEY'] = 'db-stock-isolated'
    db.init_app(app)
    with app.app_context():
        db.create_all()
    return app, db


def _extract_set_sqlite_pragma():
    app_py = APP_DIR / 'app.py'
    tree = ast.parse(app_py.read_text(encoding='utf-8'), filename=str(app_py))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_set_sqlite_pragma')
    ns = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(app_py), 'exec'), ns)
    return ns['_set_sqlite_pragma']


def test_sqlite_pragma_sets_busy_timeout_before_wal_and_handles_readonly_db(tmp_path):
    """专项 05：busy_timeout 必须先于 journal_mode=WAL 执行，且只读库上不阻断 foreign_keys=ON。"""
    set_pragma = _extract_set_sqlite_pragma()

    # 1. 顺序断言
    executed = []

    class _RecordingCursor:
        def execute(self, sql):
            executed.append(sql)

        def close(self):
            pass

    class _FakeConn:
        def cursor(self):
            return _RecordingCursor()

    set_pragma(_FakeConn(), None)
    assert executed.index('PRAGMA busy_timeout=30000') < executed.index('PRAGMA journal_mode=WAL')
    assert 'PRAGMA foreign_keys=ON' in executed

    # 2. 真实只读 SQLite 文件库（mode=ro）下不因 WAL 报错中断，仍启用 busy_timeout=30000 与 foreign_keys=ON
    db_file = tmp_path / 'ro_test.db'
    rw = sqlite3.connect(str(db_file))
    rw.execute('CREATE TABLE t (id INTEGER PRIMARY KEY)')
    rw.commit()
    rw.close()

    ro = sqlite3.connect(f'file:{db_file.as_posix()}?mode=ro', uri=True)
    try:
        set_pragma(ro, None)
        assert ro.execute('PRAGMA busy_timeout').fetchone()[0] == 30000
        assert ro.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    finally:
        ro.close()


def test_runtime_ddl_respects_no_db_touch_and_login_schema_is_idempotent(monkeypatch):
    """专项 05：WMS_NO_DB_TOUCH=1 时登录路由与内置打印代理绝不执行运行期隐式 DDL。"""
    import routes.native_api as native_api
    import local_print_agent as lpa

    app, db = _make_isolated_app()
    native_api._LOGIN_SCHEMA_READY_ENGINES.clear()

    with app.app_context():
        # 1. WMS_NO_DB_TOUCH=1 时 _ensure_login_schema 立即跳过，不碰数据库
        monkeypatch.setenv('WMS_NO_DB_TOUCH', '1')
        assert native_api._ensure_login_schema() is False

        # 2. WMS_NO_DB_TOUCH=1 时内置打印代理 _heartbeat 不调用 ensure_builtin_print_workstation 隐式建表/插行
        called_ensure = []
        monkeypatch.setattr(lpa, 'ensure_builtin_print_workstation', lambda *a, **kw: called_ensure.append(True))
        state = {}
        assert lpa._heartbeat(state) is False
        assert called_ensure == []
        assert state.get('no_touch_noted') is True

        # 3. 解除 WMS_NO_DB_TOUCH 后 _ensure_login_schema 按引擎幂等只检一次
        monkeypatch.setenv('WMS_NO_DB_TOUCH', '0')
        assert native_api._ensure_login_schema() is True
        assert id(db.engine) in native_api._LOGIN_SCHEMA_READY_ENGINES
        # 第二次命中进程级引擎缓存直接返回 True
        assert native_api._ensure_login_schema() is True


def test_offline_schema_upgrade_106_to_full_idempotent_conflict_rollback_and_recovery(tmp_path):
    """专项 05/16：离线升级 106->全模型、缺列补齐、唯一冲突整事务回滚、3次幂等、合成异机恢复与损坏拒绝。"""
    import scripts.upgrade_schema as upg
    from db import db
    import models  # noqa: F401

    full_tables = set(upg.METADATA.tables.keys())
    ai_and_evidence_5 = {
        t for t in full_tables
        if t in {'ai_conversation_session', 'ai_conversation_message', 'ai_draft_idempotency', 'ai_operation_audit', 'document_evidence'}
        or t.startswith('ai_')
    }
    # 选取真实模型集合中 5 张后增表（含 ai.* 与 document_evidence）模拟 106 表旧库
    target_drop_tables = sorted(t for t in full_tables if t in {
        'ai_audit_log', 'ai_confirmation', 'ai_draft_idempotency', 'ai_session',
        'ai_conversation_session', 'ai_conversation_message', 'ai_operation_audit',
        'document_evidence',
    })[:5]
    if len(target_drop_tables) < 5:
        target_drop_tables = sorted(full_tables)[-5:]

    # 1. 构建隔离合成旧库（通过 METADATA 全建表后剔除目标 5 张表，并写入真实业务基线行）
    db_path = tmp_path / 'legacy_106.db'
    app, _db = _make_isolated_app(f'sqlite:///{db_path.as_posix()}')
    with app.app_context():
        upg.METADATA.create_all(_db.engine)
        u = models.Unit(code='PCS', name='件')
        wh = models.Warehouse(code='WH1', name='主仓', is_default=True, status='active')
        _db.session.add_all([u, wh])
        _db.session.flush()
        _db.session.add(models.Material(code='KEEP-001', name='历史留存料', unit_id=u.id, stock=88.25, price=12.34))
        _db.session.commit()
        _db.engine.dispose()

    conn = sqlite3.connect(str(db_path))
    for t in target_drop_tables:
        conn.execute(f'DROP TABLE IF EXISTS "{t}"')
    # 同时构造真实缺列场景（重建 warehouse 表剔除 remark 列，保留主仓数据行）
    conn.execute('PRAGMA foreign_keys=OFF')
    conn.execute('''
        CREATE TABLE warehouse_legacy (
            id INTEGER PRIMARY KEY,
            code VARCHAR(50) NOT NULL UNIQUE,
            name VARCHAR(100) NOT NULL UNIQUE,
            type VARCHAR(50),
            location VARCHAR(200),
            status VARCHAR(20),
            created_at DATETIME,
            is_default BOOLEAN NOT NULL
        )
    ''')
    conn.execute('''
        INSERT INTO warehouse_legacy (id, code, name, type, location, status, created_at, is_default)
        SELECT id, code, name, type, location, status, created_at, is_default FROM warehouse
    ''')
    conn.execute('DROP TABLE warehouse')
    conn.execute('ALTER TABLE warehouse_legacy RENAME TO warehouse')
    conn.commit()
    before_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    before_wh_cols = {r[1] for r in conn.execute("PRAGMA table_info('warehouse')").fetchall()}
    conn.close()
    assert not (before_tables & set(target_drop_tables))
    assert 'remark' not in before_wh_cols

    # 2. 离线升级预览（含缺表 + 缺列 ALTER TABLE ADD COLUMN）-> 执行升级（含先验备份）-> 连续 3 次幂等检查
    backup_path = tmp_path / 'backups' / 'pre_upgrade.db'
    rc_preview = upg.main(['--db', str(db_path)])
    assert rc_preview == 0
    with sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True) as ro_src:
        plan1 = upg.plan_schema_upgrade(ro_src, upg.METADATA)
    assert len(plan1['statements']) >= 6
    assert any('ALTER TABLE "warehouse" ADD COLUMN "remark"' in s for s in plan1['statements'])
    assert not plan1['blocked']

    rc_apply = upg.main(['--db', str(db_path), '--apply', '--backup', str(backup_path)])
    assert rc_apply == 0
    assert backup_path.is_file()

    # 历史数据行 100% 零篡改 & 全模型表和缺失列齐备
    conn = sqlite3.connect(str(db_path))
    row = conn.execute("SELECT code, name, stock, price FROM material WHERE code='KEEP-001'").fetchone()
    wh_row = conn.execute("SELECT code, name, remark FROM warehouse WHERE code='WH1'").fetchone()
    after_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.close()
    assert row == ('KEEP-001', '历史留存料', 88.25, 12.34)
    assert wh_row == ('WH1', '主仓', None)
    assert full_tables.issubset(after_tables)

    # 连续第 2、3 次预览均为空（幂等）
    for _ in range(2):
        with sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True) as ro_src:
            plan_repeat = upg.plan_schema_upgrade(ro_src, upg.METADATA)
        assert plan_repeat['statements'] == []
        assert not plan_repeat['blocked']

    # 3. 调用真实 schema_upgrade.apply_schema_upgrade 触发唯一约束冲突时的整事务原子回滚验证
    from sqlalchemy import Column, Index, Integer, MetaData, String, Table
    from schema_upgrade import apply_schema_upgrade

    conflict_db = tmp_path / 'conflict.db'
    shutil.copy2(db_path, conflict_db)
    c_conn = sqlite3.connect(str(conflict_db))
    c_conn.execute('CREATE TABLE dup_test (id INTEGER PRIMARY KEY, code TEXT)')
    c_conn.execute("INSERT INTO dup_test VALUES (1, 'DUP'), (2, 'DUP')")
    c_conn.commit()

    conflict_meta = MetaData()
    Table('should_rollback_tbl', conflict_meta, Column('id', Integer, primary_key=True))
    Table(
        'dup_test', conflict_meta,
        Column('id', Integer, primary_key=True),
        Column('code', String(50)),
        Index('uq_dup_code', 'code', unique=True),
    )
    with pytest.raises(sqlite3.IntegrityError):
        apply_schema_upgrade(c_conn, conflict_meta)

    tables_after_rb = {r[0] for r in c_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    rows_after_rb = c_conn.execute('SELECT id, code FROM dup_test ORDER BY id').fetchall()
    c_conn.close()
    assert 'should_rollback_tbl' not in tables_after_rb
    assert rows_after_rb == [(1, 'DUP'), (2, 'DUP')]

    # 4. 合成异机恢复 + 损坏备份拒绝验证
    restore_dir = tmp_path / 'remote_restore'
    restore_dir.mkdir()
    restored_db = restore_dir / 'inventory.db'
    shutil.copy2(backup_path, restored_db)
    rc_conn = sqlite3.connect(str(restored_db))
    assert rc_conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert rc_conn.execute("SELECT stock FROM material WHERE code='KEEP-001'").fetchone()[0] == 88.25
    rc_conn.close()

    corrupt_db = restore_dir / 'corrupt.db'
    corrupt_db.write_bytes(b'NOT-A-VALID-SQLITE-HEADER-0000')
    with pytest.raises(sqlite3.DatabaseError):
        bad = sqlite3.connect(str(corrupt_db))
        try:
            bad.execute('PRAGMA integrity_check').fetchall()
        finally:
            bad.close()


def test_inventory_12_flows_four_warehouses_locations_and_three_ledger_invariants():
    """专项 06：12 类库存流转 × 4 仓隔离 × 开关库位 × 同料多行 × 仓库改名 × 历史空仓 × 反提交三账恒等式验证。"""
    from models import LocationInventory, Material, StockTransaction, SystemSetting, Unit, Warehouse
    from services.stock_primitives import (
        deduct_stock_atomic,
        get_all_warehouses_stock_quantities,
        get_warehouse_stock_quantities,
        get_warehouse_stock_quantities_for_materials,
    )
    from services.warehouse_stock_service import (
        apply_opening_balance,
        apply_stock_delta,
        apply_transfer_pair,
    )

    app, db = _make_isolated_app()
    with app.app_context():
        u = Unit(code='PCS', name='件')
        whs = [Warehouse(code=f'WH{i}', name=f'{i}号仓', is_default=(i == 1), status='active') for i in range(1, 5)]
        db.session.add(u)
        db.session.add_all(whs)
        db.session.flush()
        m1 = Material(code='INV-01', name='四仓核心件', unit_id=u.id, stock=0.0, price=10.0)
        m2 = Material(code='INV-LEGACY', name='历史未归属件', unit_id=u.id, stock=0.0, price=5.0)
        m3 = Material(code='INV-PREC', name='历史超精度件', unit_id=u.id, stock=0.0, price=8.0)
        db.session.add_all([m1, m2, m3])
        db.session.commit()

        def _assert_three_ledgers(mat, check_locations=False):
            db.session.expire_all()
            mat_fresh = db.session.get(Material, mat.id)
            wh_sum = sum(get_warehouse_stock_quantities_for_materials(w, [mat.id]).get(mat.id, 0.0) for w in whs)
            txn_sum = float(db.session.query(db.func.coalesce(db.func.sum(StockTransaction.quantity), 0.0))
                            .filter(StockTransaction.material_id == mat.id).scalar() or 0.0)
            assert abs((mat_fresh.stock or 0.0) - txn_sum) < 1e-6, f'{mat.code} 总账({mat_fresh.stock}) != 流水和({txn_sum})'
            if mat.code != 'INV-LEGACY':
                assert abs(wh_sum - txn_sum) < 1e-6, f'{mat.code} 四仓和({wh_sum}) != 流水和({txn_sum})'
            if check_locations:
                loc_sum = float(db.session.query(db.func.coalesce(db.func.sum(LocationInventory.quantity), 0.0))
                                .filter(LocationInventory.material_id == mat.id).scalar() or 0.0)
                assert abs(loc_sum - txn_sum) < 1e-6, f'{mat.code} 库位和({loc_sum}) != 流水和({txn_sum})'

        # 1) 期初建账（1号仓 +100，2号仓 +50；总账按 opening 契约同步累加后写建账原语）
        m1.stock = (m1.stock or 0.0) + 100.0
        apply_opening_balance(m1, 100.0, warehouse=whs[0].name, location='A-01', reference_id=1, operator_id=1)
        m1.stock = (m1.stock or 0.0) + 50.0
        apply_opening_balance(m1, 50.0, warehouse=whs[1].name, location='B-01', reference_id=2, operator_id=1)
        db.session.flush()
        # 2) 采购入库（1号仓 +40）+ 采购退货（1号仓 -10）
        apply_stock_delta(m1, 40.0, transaction_type='in', reference_type='in_order', reference_id=10, warehouse=whs[0].name, location='A-01', operator_id=1)
        ok, err, _ = deduct_stock_atomic(m1.id, 10.0, transaction_type='out', reference_type='out_order', reference_id=11, warehouse=whs[0].name, location='A-01', operator_id=1)
        assert ok, err
        # 3) 产品入库（3号仓 +30）+ 其他入库（4号仓 +20）
        apply_stock_delta(m1, 30.0, transaction_type='in', reference_type='in_order', reference_id=12, warehouse=whs[2].name, location='C-01', operator_id=1)
        apply_stock_delta(m1, 20.0, transaction_type='in', reference_type='in_order', reference_id=13, warehouse=whs[3].name, location='D-01', operator_id=1)
        # 4) 销售出库（1号仓 -25）+ 销售退货（2号仓 +5）
        ok, err, _ = deduct_stock_atomic(m1.id, 25.0, transaction_type='out', reference_type='out_order', reference_id=14, warehouse=whs[0].name, location='A-01', operator_id=1)
        assert ok, err
        apply_stock_delta(m1, 5.0, transaction_type='in', reference_type='in_order', reference_id=15, warehouse=whs[1].name, location='B-01', operator_id=1)
        # 5) 售后出库（2号仓 -5）
        ok, err, _ = deduct_stock_atomic(m1.id, 5.0, transaction_type='out', reference_type='after_sale_out', reference_id=16, warehouse=whs[1].name, location='B-01', operator_id=1)
        assert ok, err
        # 6) 生产领料（1号仓同料两行 -15 和 -5）+ 退料（1号仓 +4）+ 补料（1号仓 -4）
        for seq, qty in ((17, 15.0), (18, 5.0)):
            ok, err, _ = deduct_stock_atomic(m1.id, qty, transaction_type='out', reference_type='out_order', reference_id=seq, warehouse=whs[0].name, location='A-01', operator_id=1)
            assert ok, err
        apply_stock_delta(m1, 4.0, transaction_type='in', reference_type='in_order', reference_id=19, warehouse=whs[0].name, location='A-01', operator_id=1)
        ok, err, _ = deduct_stock_atomic(m1.id, 4.0, transaction_type='out', reference_type='out_order', reference_id=20, warehouse=whs[0].name, location='A-01', operator_id=1)
        assert ok, err
        # 7) 委外发料（3号仓 -10）+ 委外收货（3号仓 +10）
        ok, err, _ = deduct_stock_atomic(m1.id, 10.0, transaction_type='out', reference_type='subcontract_issue', reference_id=21, warehouse=whs[2].name, location='C-01', operator_id=1)
        assert ok, err
        apply_stock_delta(m1, 10.0, transaction_type='in', reference_type='subcontract_receive', reference_id=22, warehouse=whs[2].name, location='C-01', operator_id=1)
        # 8) 调拨（1号仓 -> 4号仓 15）
        apply_transfer_pair(m1, 15.0, from_warehouse=whs[0].name, to_warehouse=whs[3].name, from_location='A-01', to_location='D-01', reference_id=23)
        # 9) 盘点调整（4号仓盘亏 -5）+ 调整（2号仓 +2）
        apply_stock_delta(m1, -5.0, transaction_type='adjust', reference_type='inventory_check', reference_id=24, warehouse=whs[3].name, location='D-01', operator_id=1)
        apply_stock_delta(m1, 2.0, transaction_type='adjust', reference_type='inventory_adjustment', reference_id=25, warehouse=whs[1].name, location='B-01', operator_id=1)
        # 10) 入库单反提交冲回（冲回采购入库 +40 中的 10，原流水保留不改写，新增冲回负流水）
        apply_stock_delta(m1, -10.0, transaction_type='in_reverse', reference_type='in_order', reference_id=10, warehouse=whs[0].name, location='A-01', operator_id=1)
        db.session.commit()

        # 四仓隔离精确值校验：
        # 1号仓: 100+40-10-25-15-5+4-4-15-10 = 60
        # 2号仓: 50+5-5+2 = 52
        # 3号仓: 30-10+10 = 30
        # 4号仓: 20+15-5 = 30
        assert get_warehouse_stock_quantities(whs[0])[m1.id] == 60.0
        assert get_warehouse_stock_quantities(whs[1])[m1.id] == 52.0
        assert get_warehouse_stock_quantities(whs[2])[m1.id] == 30.0
        assert get_warehouse_stock_quantities(whs[3])[m1.id] == 30.0
        assert get_all_warehouses_stock_quantities([m1.id])[m1.id] == 172.0
        _assert_three_ledgers(m1)

        # 四仓防串仓校验：4号仓仅 30，试图从 4号仓扣 50 必须被拒绝（不能拿 1号仓 60 掩护！）
        ok_cross, err_cross, _ = deduct_stock_atomic(m1.id, 50.0, transaction_type='out', reference_type='out_order', reference_id=99, warehouse=whs[3].name, operator_id=1)
        assert not ok_cross and '不足' in err_cross
        db.session.rollback()

        # 仓库改名后按 warehouse_id 外键连续性不丢账
        whs[0].name = '一号主仓(改名)'
        db.session.commit()
        assert get_warehouse_stock_quantities(whs[0])[m1.id] == 60.0
        _assert_three_ledgers(m1)

        # 历史未归属空仓兼容（m2 仅有 warehouse_id=NULL, location='' 的旧流水 +15，允许扣 5）
        db.session.add(StockTransaction(material_id=m2.id, warehouse_id=None, location='', transaction_type='in', quantity=15.0, reference_type='legacy', reference_id=0))
        m2.stock = 15.0
        db.session.commit()
        ok_leg, err_leg, _ = deduct_stock_atomic(m2.id, 5.0, transaction_type='out', reference_type='out_order', reference_id=100, warehouse=whs[0].name, operator_id=1)
        assert ok_leg, err_leg
        db.session.commit()
        _assert_three_ledgers(m2)

        # 历史 4 位超精度原值结清（先直接落历史 4 位流水 1.2345，再用 _sales_source=True 全额出清不留尾差）
        db.session.add(StockTransaction(
            material_id=m3.id, warehouse_id=whs[0].id, location=whs[0].name,
            transaction_type='in', quantity=1.2345, reference_type='in_order', reference_id=200,
        ))
        m3.stock = 1.2345
        db.session.commit()
        ok_p, err_p, _ = deduct_stock_atomic(m3.id, 1.2345, transaction_type='out', reference_type='out_order', reference_id=201, warehouse=whs[0].name, operator_id=1, _sales_source=True)
        assert ok_p, err_p
        db.session.commit()
        assert db.session.get(Material, m3.id).stock == 0.0
        assert get_warehouse_stock_quantities(whs[0]).get(m3.id, 0.0) == 0.0
        _assert_three_ledgers(m3)

        # 开启库位模式验证三账（总账=流水=库位账）
        db.session.add(SystemSetting(key='location_management_enabled', value='1'))
        db.session.commit()
        m4 = Material(code='INV-LOC', name='库位开启料', unit_id=u.id, stock=0.0, price=3.0)
        db.session.add(m4)
        db.session.commit()
        apply_stock_delta(m4, 25.0, transaction_type='in', reference_type='in_order', reference_id=300, warehouse=whs[0].name, location='LOC-A1', operator_id=1)
        apply_transfer_pair(m4, 10.0, from_warehouse=whs[0].name, to_warehouse=whs[1].name, from_location='LOC-A1', to_location='LOC-B2', reference_id=301)
        db.session.commit()
        _assert_three_ledgers(m4, check_locations=True)
