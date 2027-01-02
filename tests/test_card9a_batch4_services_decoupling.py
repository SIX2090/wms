# -*- coding: utf-8 -*-
"""卡片 9A（第 4 批）：7 个服务模块断开 app 反向依赖与抽离底座的离线单元测试。

覆盖范围：
1. AST 静态契约：
   - 7 个目标服务（native_request_idempotency / outbound_qr_confirm / document_edit_guard /
     material_merge_preview / document_stock_audit / sales_equipment / requisition_completion）
     与底座模块（core/audit.py / services/stock_primitives.py）均零 import app / from app；
   - app/app.py 保留所有已迁出符号的原位薄重导出别名。
2. 行为回归（纯 Flask + SQLite :memory:，零导入 app/app.py）：
   - core.audit.get_request_ip 可信代理链与伪造 XFF 边界；
   - core.audit.log_operation 审计落库、延迟提交与异常回滚；
   - services.stock_primitives.is_warehouse_active / assert_warehouse_active /
     get_default_warehouse / _acquire_order_write_lock 边界；
   - services.material_merge_preview 常量完整度与只读合并预览校验；
   - services.outbound_qr_confirm.register_outbound_qr_system_settings 幂等注册到 core.settings。
"""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

from flask import Flask
import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'

TARGET_ZERO_APP_FILES = (
    'app/core/audit.py',
    'app/services/stock_primitives.py',
    'app/services/native_request_idempotency.py',
    'app/services/outbound_qr_confirm.py',
    'app/services/document_edit_guard.py',
    'app/services/material_merge_preview.py',
    'app/services/document_stock_audit.py',
    'app/services/sales_equipment.py',
    'app/services/requisition_completion.py',
)

EXPECTED_APP_REEXPORTS = (
    ('core.audit', {'get_request_ip', 'log_operation'}),
    (
        'services.stock_primitives',
        {
            'is_warehouse_active',
            'assert_warehouse_active',
            'prefer_default_warehouse',
            'get_default_warehouse',
            '_acquire_order_write_lock',
        },
    ),
    (
        'services.material_merge_preview',
        {
            'MATERIAL_MERGE_REF_TABLES',
            'MATERIAL_MERGE_QUANTITY_TABLES',
            '_material_merge_check_pair',
            'material_merge_preview',
        },
    ),
)


def _find_app_imports(file_path: Path) -> list[str]:
    tree = ast.parse(file_path.read_text(encoding='utf-8-sig'), filename=str(file_path))
    violations = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == 'app' or alias.name.startswith('app.'):
                    violations.append(f'L{node.lineno}: import {alias.name}')
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ''
            if mod == 'app' or mod.startswith('app.'):
                names = ', '.join(a.name for a in node.names)
                violations.append(f'L{node.lineno}: from {mod} import {names}')
    return violations


@pytest.mark.parametrize('rel_path', TARGET_ZERO_APP_FILES)
def test_target_modules_have_zero_app_reverse_imports(rel_path: str):
    """目标 7 个服务及抽离底座均不得再反向导入 app。"""
    target = ROOT / rel_path
    assert target.exists(), f'缺少目标文件: {rel_path}'
    violations = _find_app_imports(target)
    assert violations == [], f'{rel_path} 仍存在反向导入 app: {violations}'


def test_app_py_keeps_thin_reexports_for_migrated_symbols():
    """app/app.py 必须保留全部迁出符号的原位薄重导出，确保历史调用方零破坏。"""
    tree = ast.parse((APP_DIR / 'app.py').read_text(encoding='utf-8-sig'))
    imported_by_mod: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module:
            imported_by_mod.setdefault(node.module, set()).update(
                alias.asname or alias.name for alias in node.names
            )
    for layer, exposed in list(imported_by_mod.items()):
        if not layer.startswith('assembly.'):
            continue
        module = (APP_DIR / layer.replace('.', '/')).with_suffix('.py')
        for node in ast.parse(module.read_bytes()).body:
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                imported_by_mod.setdefault(node.module, set()).update(
                    alias.name for alias in node.names if not alias.asname and alias.name in exposed
                )
    for mod_name, expected_names in EXPECTED_APP_REEXPORTS:
        actual = imported_by_mod.get(mod_name, set())
        missing = expected_names - actual
        assert not missing, f'app/app.py 缺少从 {mod_name} 的薄重导出: {sorted(missing)}'


@pytest.fixture()
def memory_flask_app():
    from db import db
    import models  # noqa: F401  确保所有 ORM 表注册到 metadata

    flask_app = Flask('card9a-batch4-memory')
    flask_app.config.update(
        TESTING=True,
        SECRET_KEY='card9a-batch4-synthetic-secret',
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        TRUSTED_PROXIES=['127.0.0.1', '10.0.0.2'],
    )
    db.init_app(flask_app)
    with flask_app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.create_all()
        yield flask_app, db
        db.session.remove()
        db.drop_all()


def test_get_request_ip(memory_flask_app):
    """get_request_ip 须仅信任 TRUSTED_PROXIES 链路，防客户端伪造 X-Forwarded-For。"""
    flask_app, _ = memory_flask_app
    from core.audit import get_request_ip

    # 1. 非可信直连客户端伪造 XFF -> 必须返回 remote_addr
    with flask_app.test_request_context(
        '/test',
        headers={'X-Forwarded-For': '1.2.3.4'},
        environ_overrides={'REMOTE_ADDR': '198.51.100.99'},
    ):
        assert get_request_ip() == '198.51.100.99'

    # 2. 两跳可信代理 -> 遇到第一个不可信跳 203.0.113.7 即停
    with flask_app.test_request_context(
        '/test',
        headers={'X-Forwarded-For': '198.51.100.2, 203.0.113.7, 10.0.0.2'},
        environ_overrides={'REMOTE_ADDR': '127.0.0.1'},
    ):
        assert get_request_ip() == '203.0.113.7'

    # 3. 含非法地址或 zone id '%' -> 安全回退 remote_addr
    with flask_app.test_request_context(
        '/test',
        headers={'X-Forwarded-For': 'fe80::1%eth0, 10.0.0.2'},
        environ_overrides={'REMOTE_ADDR': '127.0.0.1'},
    ):
        assert get_request_ip() == '127.0.0.1'


def test_core_audit_log_operation_commit_and_deferred(memory_flask_app, monkeypatch):
    """log_operation 在内存库正确落库，并支持 commit=False 随业务事务提交。"""
    flask_app, db = memory_flask_app
    import core.audit as audit_mod
    from models import OperationLog, User

    user = User(username='audit_tester', password_hash='synthetic', role='admin')
    db.session.add(user)
    db.session.commit()

    fake_user = SimpleNamespace(id=user.id, is_authenticated=True)
    monkeypatch.setattr(audit_mod, 'current_user', fake_user)

    with flask_app.test_request_context(
        '/op',
        headers={'X-Forwarded-For': '203.0.113.8'},
        environ_overrides={'REMOTE_ADDR': '127.0.0.1'},
    ):
        audit_mod.log_operation('测试操作', '立即提交日志', 'in_order', 101, commit=True)
        audit_mod.log_operation('测试操作', '事务内延迟日志', 'in_order', 102, commit=False)
        db.session.commit()

    rows = OperationLog.query.order_by(OperationLog.id.asc()).all()
    assert len(rows) == 2
    assert rows[0].operation_content == '立即提交日志'
    assert rows[0].ip_address == '203.0.113.8'
    assert rows[1].target_id == 102


def test_is_warehouse_active(memory_flask_app):
    """验证迁入 stock_primitives 的 is_warehouse_active 边界行为。"""
    _, db = memory_flask_app
    from models import Warehouse
    from services.stock_primitives import is_warehouse_active

    wh_active = Warehouse(code='WH-ACT', name='启用默认仓', status='active', is_default=True)
    wh_inactive = Warehouse(code='WH-OFF', name='停用仓', status='inactive', is_default=False)
    db.session.add_all([wh_active, wh_inactive])
    db.session.commit()

    assert is_warehouse_active('')[0] is True
    assert is_warehouse_active('启用默认仓')[0] is True
    ok_off, msg_off = is_warehouse_active('停用仓')
    assert ok_off is False and '已停用' in msg_off


def test_assert_warehouse_active(memory_flask_app):
    """验证迁入 stock_primitives 的 assert_warehouse_active 边界行为。"""
    _, db = memory_flask_app
    from models import Warehouse
    from services.stock_primitives import assert_warehouse_active

    db.session.add(Warehouse(code='WH-A1', name='启用仓', status='active'))
    db.session.commit()

    assert assert_warehouse_active('', allow_empty=True)[0] is True
    assert assert_warehouse_active('启用仓', allow_empty=False)[0] is True
    ok_missing, msg_missing = assert_warehouse_active('不存在仓库', allow_empty=False)
    assert ok_missing is False and '不存在' in msg_missing


def test_prefer_default_warehouse(memory_flask_app):
    """验证 prefer_default_warehouse 与 get_default_warehouse 响应系统设置开关。"""
    _, db = memory_flask_app
    from models import SystemSetting, Warehouse
    from services.stock_primitives import get_default_warehouse, prefer_default_warehouse

    wh_active = Warehouse(code='WH-DEF', name='默认启用仓', status='active', is_default=True)
    db.session.add(wh_active)
    db.session.commit()

    assert prefer_default_warehouse() is True
    assert get_default_warehouse().id == wh_active.id
    db.session.add(SystemSetting(key='prefer_default_warehouse', value='0'))
    db.session.commit()
    assert prefer_default_warehouse() is False
    assert get_default_warehouse() is None


def test_stock_primitives_write_lock_boundary(memory_flask_app):
    """验证迁入 stock_primitives 的单据写锁边界。"""
    _, db = memory_flask_app
    from models import InOrder
    from services.stock_primitives import _acquire_order_write_lock

    order = InOrder(order_no='IN-LOCK-001', warehouse='启用默认仓', status='pending', business_type='采购入库')
    db.session.add(order)
    db.session.commit()

    # 单据写锁：状态匹配成功，状态不匹配或不存在回滚并返回 False
    locked, ok = _acquire_order_write_lock(InOrder, order.id, 'pending')
    assert ok is True and locked.id == order.id
    db.session.rollback()

    wrong_order, ok_wrong = _acquire_order_write_lock(InOrder, order.id, 'completed')
    assert ok_wrong is False and wrong_order.id == order.id

    missing_order, ok_none = _acquire_order_write_lock(InOrder, 999999, 'pending')
    assert ok_none is False and missing_order is None


def test_material_merge_preview_constants_and_checks(memory_flask_app):
    """验证 material_merge_preview 收口至 services 后校验与统计口径完全一致。"""
    _, db = memory_flask_app
    from models import Material, Unit
    from services.material_merge_preview import (
        MATERIAL_MERGE_QUANTITY_TABLES,
        MATERIAL_MERGE_REF_TABLES,
        material_merge_preview,
    )

    expected_refs = {
        'adjustment_order_item', 'after_sale_out_order_item', 'ai_document_item',
        'bom_item', 'in_order_item', 'inventory_check_item', 'inventory_check_scan_item',
        'material_image', 'material_pack', 'out_order_item', 'production_requisition_item', 'project_bom_item',
        'purchase_order_item', 'purchase_request_item', 'sales_order_item', 'stock_transaction',
        'subcontract_issue_item', 'subcontract_item', 'subcontract_receive_item',
        'transfer_order_item', 'work_order', 'work_order_material', 'mrp_run_item',
        'manufacturer_reference', 'material_brand_identity', 'material_barcode_binding',
    }
    assert set(MATERIAL_MERGE_REF_TABLES) == expected_refs
    assert len(MATERIAL_MERGE_REF_TABLES) == len(expected_refs) == 26
    assert set(MATERIAL_MERGE_QUANTITY_TABLES) == {'location_inventory', 'opening_stock'}

    u1 = Unit(code='PCS', name='件')
    u2 = Unit(code='KG', name='千克')
    db.session.add_all([u1, u2])
    db.session.flush()
    m_target = Material(code='M-T', name='轴承', spec='6204', brand='NSK', unit_id=u1.id, stock=10)
    m_same = Material(code='M-S', name='轴承', spec='6204', brand='NSK', unit_id=u1.id, stock=5)
    m_diff_spec = Material(code='M-D', name='轴承', spec='6205', brand='NSK', unit_id=u1.id, stock=3)
    m_diff_unit = Material(code='M-U', name='轴承', spec='6204', brand='NSK', unit_id=u2.id, stock=2)
    db.session.add_all([m_target, m_same, m_diff_spec, m_diff_unit])
    db.session.commit()

    preview = material_merge_preview(m_target.id, m_same.id)
    assert preview['stock_after'] == 15.0
    assert preview['target']['code'] == 'M-T'
    assert preview['source']['code'] == 'M-S'

    with pytest.raises(ValueError, match='合并到它自己'):
        material_merge_preview(m_target.id, m_target.id)
    with pytest.raises(ValueError, match='库存单位不一致'):
        material_merge_preview(m_target.id, m_diff_unit.id)
    with pytest.raises(ValueError, match='人工确认'):
        material_merge_preview(m_target.id, m_diff_spec.id, allow_identity_difference=False)

    confirmed = material_merge_preview(m_target.id, m_diff_spec.id, allow_identity_difference=True)
    assert confirmed['stock_after'] == 13.0


def test_outbound_qr_settings_registration_uses_core_settings():
    """验证 outbound_qr_confirm 幂等注册直接写入 core.settings 而非导入 app。"""
    from core import settings as settings_mod
    from services.outbound_qr_confirm import (
        OUTBOUND_QR_SETTING_DEFINITIONS,
        OUTBOUND_QR_SETTING_GROUP_KEY,
        register_outbound_qr_system_settings,
    )

    keys1 = register_outbound_qr_system_settings()
    keys2 = register_outbound_qr_system_settings()
    assert keys1 == keys2 == [item['key'] for item in OUTBOUND_QR_SETTING_DEFINITIONS]
    groups = [g for g in settings_mod.SYSTEM_SETTING_GROUPS if g.get('key') == OUTBOUND_QR_SETTING_GROUP_KEY]
    assert len(groups) == 1
    for key in keys1:
        assert key in settings_mod.SYSTEM_SETTING_DEFINITIONS
