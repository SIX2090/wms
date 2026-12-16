# -*- coding: utf-8 -*-
"""卡片 9A（第 2 批）纯单元测试：验证 7 个业务服务及 material_lookup 零 app 依赖与核心行为。

本测试刻意不导入 app/app.py，在独立内存 SQLite Flask 上下文中执行，同时覆盖
本次迁出至 utils / stock_primitives / warehouse_scope / document_detail / material_lookup
的全部公开函数（满足 A9 规则）及核心解耦路径。
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys

from flask import Flask
import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from db import db  # noqa: E402
from models import (  # noqa: E402
    Customer,
    DocumentPushLine,
    InOrder,
    Material,
    OutOrder,
    OutOrderItem,
    SalesOrder,
    SalesOrderItem,
    Warehouse,
)
from services.document_detail import (  # noqa: E402
    _release_document_push_lines,
    find_pending_sales_outbound_by_source_line,
)
from services.import_material_guard import inspect_import_unknown_materials  # noqa: E402
from services.material_lookup import (  # noqa: E402
    _material_dedupe_key,
    find_material_by_name_spec_brand,
    material_selectable_filter,
)
from services.stock_primitives import get_committed_quantities  # noqa: E402
from services.warehouse_scope import _warehouse_document_match_clause  # noqa: E402
from utils import sanitize_text_input  # noqa: E402


BATCH2_SERVICES = (
    'app/services/material_lookup.py',
    'app/services/import_material_guard.py',
    'app/services/product_receipt_materials.py',
    'app/services/subcontract_returns.py',
    'app/services/production_reconciliation.py',
    'app/services/material_location_import.py',
    'app/services/stocktake.py',
    'app/services/work_order_sales.py',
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


@pytest.mark.parametrize('rel_path', BATCH2_SERVICES)
def test_batch2_service_has_zero_app_or_routes_imports(rel_path):
    """红线：本批 8 个服务模块均不得再存在任何 app 或 routes 的反向导入。"""
    hits = _find_forbidden_imports(ROOT / rel_path)
    assert not hits, f'{rel_path} 仍有反向依赖: {hits}'


@pytest.fixture
def isolated_b2_app():
    flask_app = Flask('test-card9a-batch2')
    flask_app.config.update(
        TESTING=True,
        SECRET_KEY='synthetic-card9a-b2',
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
    )
    db.init_app(flask_app)
    with flask_app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.create_all()
        yield flask_app
        db.session.remove()
        db.drop_all()


def test_sanitize_text_input():
    assert sanitize_text_input(None) == ''
    assert sanitize_text_input('  <script>alert(1)</script>\x00  ') == 'scriptalert(1)/script'
    assert sanitize_text_input('JavaScript:doEvil()') == 'doEvil()'
    assert sanitize_text_input('a' * 600, max_len=10) == 'a' * 10
    assert sanitize_text_input('line1\n\tline2\x07') == 'line1\n\tline2'


def test_material_selectable_filter(isolated_b2_app):
    m_active = Material(code='M-ACT', name='启用料', status='active', stock=0)
    m_legacy = Material(code='M-LEG', name='历史空状态料', status=None, stock=0)
    m_inactive = Material(code='M-OFF', name='停用料', status='inactive', stock=0)
    db.session.add_all([m_active, m_legacy, m_inactive])
    db.session.commit()

    assert material_selectable_filter(True) is None
    cond = material_selectable_filter(False)
    codes = {m.code for m in Material.query.filter(cond).all()}
    assert codes == {'M-ACT', 'M-LEG'}


def test_find_material_by_name_spec_brand(isolated_b2_app):
    assert _material_dedupe_key(' LA38-11 绿色\u3000') == 'la38-11绿色'
    m1 = Material(code='M-DUP-1', name='LA38-11 绿色', spec='25kA', brand='正泰', status='active', stock=0)
    m2 = Material(code='M-DUP-2', name='停用开关', spec='10A', brand='德力西', status='inactive', stock=0)
    m3 = Material(code='M-DUP-3', name='M8螺母', spec='304', brand=None, status='active', stock=0)
    db.session.add_all([m1, m2, m3])
    db.session.commit()

    hit = find_material_by_name_spec_brand('la38-11绿色', '25KA ', '正泰', active_only=True)
    assert hit is not None and hit.id == m1.id
    assert find_material_by_name_spec_brand('la38-11绿色', '25KA', '正泰', exclude_id=m1.id) is None
    assert find_material_by_name_spec_brand('停用开关', '10a', '德力西', active_only=True) is None
    assert find_material_by_name_spec_brand('停用开关', '10a', '德力西', active_only=False).id == m2.id

    # 连带验证 import_material_guard 零 app 依赖工作
    summary = inspect_import_unknown_materials([
        {'row_no': 2, 'order_no': 'PO-1', 'material_code': 'NEW-CODE', 'material_name': 'm8 螺母', 'spec': '304', 'unit': '个'},
    ])
    assert summary['unknown_count'] == 0
    assert summary['reusable_materials'][0]['reused_code'] == 'M-DUP-3'


def test_get_committed_quantities(isolated_b2_app):
    cust = Customer(code='C-COM-1', name='测试客户甲')
    wh_a = Warehouse(code='WH-C1', name='承诺甲仓', status='active')
    wh_b = Warehouse(code='WH-C2', name='承诺乙仓', status='active')
    mat = Material(code='M-COM-1', name='占用物料', stock=0)
    db.session.add_all([cust, wh_a, wh_b, mat])
    db.session.flush()

    so_confirmed = SalesOrder(
        order_no='SO-C1', customer_id=cust.id, status='confirmed', shipment_status='partial',
        warehouse_id=wh_a.id, warehouse=wh_a.name,
    )
    so_draft = SalesOrder(
        order_no='SO-D1', customer_id=cust.id, status='draft', shipment_status='pending',
        warehouse_id=wh_a.id, warehouse=wh_a.name,
    )
    so_other_wh = SalesOrder(
        order_no='SO-C2', customer_id=cust.id, status='confirmed', shipment_status='pending',
        warehouse_id=wh_b.id, warehouse=wh_b.name,
    )
    db.session.add_all([so_confirmed, so_draft, so_other_wh])
    db.session.flush()
    db.session.add_all([
        SalesOrderItem(sales_order_id=so_confirmed.id, material_id=mat.id, quantity=10, shipped_quantity=3),
        SalesOrderItem(sales_order_id=so_draft.id, material_id=mat.id, quantity=50, shipped_quantity=0),
        SalesOrderItem(sales_order_id=so_other_wh.id, material_id=mat.id, quantity=20, shipped_quantity=0),
    ])
    db.session.commit()

    assert get_committed_quantities(None) == {}
    assert get_committed_quantities(wh_a.id) == {mat.id: pytest.approx(7.0)}
    assert get_committed_quantities(wh_a.id, exclude_sales_order_id=so_confirmed.id) == {}
    assert get_committed_quantities(wh_b.id) == {mat.id: pytest.approx(20.0)}


def test_find_pending_sales_outbound_by_source_line(isolated_b2_app):
    cust = Customer(code='C-SO-1', name='测试客户乙')
    wh_a = Warehouse(code='WH-S1', name='销售甲仓', status='active')
    mat = Material(code='M-SO-1', name='成品A', stock=0)
    db.session.add_all([cust, wh_a, mat])
    db.session.flush()

    so = SalesOrder(order_no='SO-LINK-1', customer_id=cust.id, status='confirmed', warehouse_id=wh_a.id, warehouse=wh_a.name)
    db.session.add(so)
    db.session.flush()
    so_item = SalesOrderItem(sales_order_id=so.id, material_id=mat.id, quantity=5)
    db.session.add(so_item)
    db.session.flush()

    draft_out = OutOrder(order_no='OUT-D1', business_type='销售出库', warehouse=wh_a.name, status='pending')
    db.session.add(draft_out)
    db.session.flush()
    db.session.add(OutOrderItem(
        out_order_id=draft_out.id, material_id=mat.id, quantity=5,
        source_sales_order_item_id=so_item.id, price=0, amount=0,
    ))
    db.session.add(DocumentPushLine(
        source_document_type='subcontract_issue',
        source_document_id=1,
        source_document_no='ISS-1',
        source_item_id=1,
        target_document_type='subcontract_return',
        target_document_id=99,
        target_document_no='RET-99',
        target_item_id=1,
        pushed_quantity=2,
        request_id='req-b2-1',
        created_by='tester',
        status='active',
    ))
    db.session.add_all([
        InOrder(order_no='IN-W1', warehouse='销售甲仓', status='completed'),
        InOrder(order_no='IN-W2', warehouse='WH-S1', status='completed'),
    ])
    db.session.commit()

    found = find_pending_sales_outbound_by_source_line(so)
    assert found is not None and found.id == draft_out.id

    released = _release_document_push_lines('subcontract_return', 99, '测试释放')
    assert released == 1
    db.session.commit()
    assert DocumentPushLine.query.filter_by(target_document_id=99, status='active').count() == 0

    clause = _warehouse_document_match_clause(InOrder.warehouse, warehouse=wh_a)
    matched = sorted(o.order_no for o in InOrder.query.filter(clause).all())
    assert matched == ['IN-W1', 'IN-W2']
