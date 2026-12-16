# -*- coding: utf-8 -*-
"""卡片 9A（第 1 批）纯单元测试：验证 8 个业务服务零 app/routes 反向依赖及核心行为。

本测试刻意不导入 app/app.py，在独立内存 SQLite Flask 上下文中执行，确保
本批 8 个服务彻底脱离 app.py 也能完整、准确地执行所有核心业务校验与查询。
"""
from __future__ import annotations

import ast
from decimal import Decimal
from pathlib import Path
import sys
from types import SimpleNamespace

from flask import Flask
import pytest
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from db import db  # noqa: E402
from models import (  # noqa: E402
    DocumentPushLine,
    InOrder,
    InOrderItem,
    LocationInventory,
    Material,
    MaterialCategory,
    OutOrder,
    OutOrderItem,
    SubcontractItem,
    SubcontractOrder,
    SubcontractProgress,
    SubcontractReceive,
    SubcontractReceiveItem,
    Unit,
    User,
)
from services.document_detail import document_list_return, get_out_order_box_numbers  # noqa: E402
from services.inventory_turnover_report import turnover_filters  # noqa: E402
from services.material_delete import delete_unused_materials  # noqa: E402
import services.material_delete_authorization as mda  # noqa: E402
from services.report_material_category import parse_report_category, report_category_clause  # noqa: E402
from services.stock_primitives import ReportFilterError  # noqa: E402
from services.stock_unit_guard import require_stock_unit  # noqa: E402
from services.subcontract_receipts import (  # noqa: E402
    refresh_subcontract_receipts,
    subcontract_receipt_balances,
    unlisted_receipt_error,
)
from services.warehouse_scope import document_warehouse_filter  # noqa: E402


BATCH1_SERVICES = (
    'app/services/inventory_turnover_report.py',
    'app/services/material_delete_authorization.py',
    'app/services/warehouse_scope.py',
    'app/services/material_delete.py',
    'app/services/stock_unit_guard.py',
    'app/services/document_detail.py',
    'app/services/report_material_category.py',
    'app/services/subcontract_receipts.py',
)


def _find_forbidden_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding='utf-8-sig'))
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split('.')[0] in ('app', 'routes'):
                    hits.append(f'L{node.lineno}: import {alias.name}')
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split('.')[0] in ('app', 'routes'):
                hits.append(f'L{node.lineno}: from {node.module} import ...')
    return hits


@pytest.mark.parametrize('rel_path', BATCH1_SERVICES)
def test_batch1_service_has_zero_app_or_routes_imports(rel_path):
    """红线：本批 8 个服务不得再存在任何 app 或 routes 的反向导入。"""
    hits = _find_forbidden_imports(ROOT / rel_path)
    assert not hits, f'{rel_path} 仍有反向依赖: {hits}'


@pytest.fixture
def isolated_service_app():
    flask_app = Flask('test-card9a-batch1')
    flask_app.config.update(
        TESTING=True,
        SECRET_KEY='synthetic-card9a',
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
    )
    db.init_app(flask_app)
    with flask_app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.create_all()
        yield flask_app
        db.session.remove()
        db.drop_all()


def test_turnover_filters_and_report_category_without_app(isolated_service_app):
    parsed = turnover_filters({'standard_days': '30.5', 'category_id': 'uncategorized'})
    assert parsed == {'standard_days': Decimal('30.5'), 'category_id': 'uncategorized'}

    with pytest.raises(ReportFilterError):
        turnover_filters({'standard_days': '-5'})
    with pytest.raises(ReportFilterError):
        parse_report_category({'category_id': 'invalid'})

    parent = MaterialCategory(code='CAT-1', name='轴承大类')
    db.session.add(parent)
    db.session.flush()
    child = MaterialCategory(code='CAT-1-1', name='深沟球轴承', parent_id=parent.id)
    db.session.add(child)
    db.session.flush()
    m1 = Material(code='C9A-M1', name='子分类物料', category_id=child.id, stock=0)
    m2 = Material(code='C9A-M2', name='未分类物料', category_id=None, stock=0)
    db.session.add_all([m1, m2])
    db.session.commit()

    clause_parent = report_category_clause(str(parent.id))
    assert [m.code for m in Material.query.filter(clause_parent).all()] == ['C9A-M1']
    clause_uncat = report_category_clause('uncategorized')
    assert [m.code for m in Material.query.filter(clause_uncat).all()] == ['C9A-M2']
    assert report_category_clause('') is None


def test_warehouse_scope_and_stock_unit_guard_without_app(isolated_service_app):
    assert document_warehouse_filter(InOrder, '', '') is None
    o1 = InOrder(order_no='IN-1', warehouse='甲仓', status='completed')
    o2 = InOrder(order_no='IN-2', warehouse='WH01', status='completed')
    o3 = InOrder(order_no='IN-3', warehouse='乙仓', status='completed')
    db.session.add_all([o1, o2, o3])
    db.session.commit()

    cond = document_warehouse_filter(InOrder, '甲仓', 'WH01')
    matched = [o.order_no for o in InOrder.query.filter(cond).order_by(InOrder.id).all()]
    assert matched == ['IN-1', 'IN-2']

    unit = Unit(code='PCS', name='个')
    db.session.add(unit)
    db.session.flush()
    mat = Material(code='C9A-U1', name='螺钉', unit_id=unit.id, stock=0)
    db.session.add(mat)
    db.session.commit()

    assert require_stock_unit(mat, unit.id) == unit.id
    with pytest.raises(ValueError, match='必须使用库存单位'):
        require_stock_unit(mat, unit.id + 1)


def test_material_delete_and_authorization_without_app(isolated_service_app, monkeypatch):
    admin = User(
        username='admin',
        role='admin',
        status='normal',
        password_hash=generate_password_hash('AdminPass123!'),
    )
    wh_user = User(
        username='warehouse_op',
        role='warehouse',
        status='normal',
        password_hash=generate_password_hash('OpPass123!'),
    )
    unused_mat = Material(code='C9A-DEL-OK', name='可删物料', stock=0)
    stocked_mat = Material(code='C9A-DEL-KEEP', name='有库存物料', stock=5)
    db.session.add_all([admin, wh_user, unused_mat, stocked_mat])
    db.session.flush()
    db.session.add(LocationInventory(material_id=stocked_mat.id, location='A-01', quantity=5))
    db.session.commit()

    monkeypatch.setattr(mda, 'current_user', SimpleNamespace(id=wh_user.id))
    resp_forbidden, status_forbidden = mda.authorize_material_removal('AdminPass123!')
    assert status_forbidden == 403 and resp_forbidden.get_json()['status'] == 'error'

    monkeypatch.setattr(mda, 'current_user', SimpleNamespace(id=admin.id))
    assert mda.authorize_material_removal('AdminPass123!') is None

    summary, snapshots = delete_unused_materials([unused_mat.id, stocked_mat.id])
    assert summary['deleted_count'] == 1
    assert summary['skipped_count'] == 1
    assert len(snapshots) == 1 and snapshots[0]['code'] == 'C9A-DEL-OK'
    assert db.session.get(Material, unused_mat.id) is None
    assert db.session.get(Material, stocked_mat.id) is not None


def test_document_detail_and_subcontract_receipts_without_app(isolated_service_app):
    assert document_list_return('/out_order?status=completed&evil=1', {'/out_order'}) == '/out_order?status=completed'
    assert document_list_return('https://evil.example/out_order', {'/out_order'}) is None

    mat = Material(code='C9A-SC1', name='机柜组件', stock=0)
    db.session.add(mat)
    db.session.flush()

    prod_in = InOrder(order_no='PIN-1', business_type='产品入库', warehouse='成品仓', status='completed')
    sales_out = OutOrder(order_no='SOUT-1', business_type='销售出库', warehouse='成品仓', status='pending')
    db.session.add_all([prod_in, sales_out])
    db.session.flush()
    in_item = InOrderItem(in_order_id=prod_in.id, material_id=mat.id, quantity=1, price=0, amount=0, box_no='BOX-08')
    out_item = OutOrderItem(out_order_id=sales_out.id, material_id=mat.id, quantity=1, price=0, amount=0)
    db.session.add_all([in_item, out_item])
    db.session.flush()
    db.session.add(DocumentPushLine(
        source_document_type='product_in_order',
        source_document_id=prod_in.id,
        source_document_no=prod_in.order_no,
        source_item_id=in_item.id,
        target_document_type='sales_out',
        target_document_id=sales_out.id,
        target_document_no=sales_out.order_no,
        target_item_id=out_item.id,
        pushed_quantity=1,
        request_id='req-c9a-1',
        created_by='tester',
        status='active',
    ))

    sc_order = SubcontractOrder(order_no='SC-1', status='processing')
    db.session.add(sc_order)
    db.session.flush()
    db.session.add(SubcontractItem(subcontract_order_id=sc_order.id, material_id=mat.id, quantity=10))
    sc_recv = SubcontractReceive(receive_no='SCR-1', subcontract_order_id=sc_order.id, status='completed')
    db.session.add(sc_recv)
    db.session.flush()
    db.session.add(SubcontractReceiveItem(receive_id=sc_recv.id, material_id=mat.id, quantity=10))
    db.session.commit()

    assert get_out_order_box_numbers(sales_out) == {out_item.id: 'BOX-08'}
    assert subcontract_receipt_balances(sc_order) == {mat.id: (Decimal('10.0'), Decimal('10.0'))}
    assert unlisted_receipt_error(sc_order, [mat.id]) is None
    assert unlisted_receipt_error(sc_order, [mat.id + 99]) is not None

    refresh_subcontract_receipts(sc_order.id)
    db.session.commit()
    assert db.session.get(SubcontractOrder, sc_order.id).status == 'completed'
    assert SubcontractProgress.query.filter_by(
        subcontract_order_id=sc_order.id, process_type='auto_receipt_close'
    ).count() == 1
