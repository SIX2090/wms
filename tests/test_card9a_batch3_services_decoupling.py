# -*- coding: utf-8 -*-
"""卡片 9A（第 3 批）纯单元测试：验证 6 个业务服务零 app/routes 反向依赖与核心行为。

本测试刻意不导入 app/app.py，在独立隔离内存 SQLite Flask 上下文中执行，覆盖：
  - AST 静态红线：6 个服务文件 0 处 app/routes 反向导入；
  - A9 覆盖：resolve_request_warehouse 等公开函数行为单测；
  - 全部 6 个服务脱离 app.py 后的核心路径回归验证。
"""
from __future__ import annotations

import ast
from datetime import date
from pathlib import Path
import sys
from types import SimpleNamespace

from flask import Flask
import pytest
from werkzeug.datastructures import MultiDict

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from db import db  # noqa: E402
from models import (  # noqa: E402
    Customer,
    InOrder,
    InOrderItem,
    Material,
    OutOrder,
    OutOrderItem,
    SalesOrder,
    SalesOrderItem,
    StockTransaction,
    SystemSetting,
    Warehouse,
)
from services.document_detail import (  # noqa: E402
    _purchase_returned_quantity_by_source_item,
    _sales_returned_quantity_by_source_item,
)
from services.document_return_guard import purchase_inbound_revert_check  # noqa: E402
from services.opening_stock_legacy import (  # noqa: E402
    _opening_stock_compat_doc,
    _parse_opening_stock_date,
)
from services.print_registry import resolve_print_model  # noqa: E402
from services.runtime_status import get_runtime_status, initialize_runtime_status  # noqa: E402
from services.stock_primitives import (  # noqa: E402
    _alert_status_for,
    resolve_request_warehouse,
)
from services.stock_print_preview import collect_stock_print_data  # noqa: E402


BATCH3_SERVICES = (
    'app/services/runtime_status.py',
    'app/services/print_registry.py',
    'app/services/opening_stock_legacy.py',
    'app/services/purchase_return_validation.py',
    'app/services/document_return_guard.py',
    'app/services/stock_print_preview.py',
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


@pytest.mark.parametrize('rel_path', BATCH3_SERVICES)
def test_batch3_service_has_zero_app_or_routes_imports(rel_path):
    """红线：本批 6 个服务模块均不得再存在任何 app 或 routes 的反向导入。"""
    hits = _find_forbidden_imports(ROOT / rel_path)
    assert not hits, f'{rel_path} 仍有反向依赖: {hits}'


@pytest.fixture
def isolated_b3_app(monkeypatch):
    flask_app = Flask('test-card9a-batch3')
    flask_app.config.update(
        TESTING=True,
        SECRET_KEY='synthetic-card9a-b3',
        SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
    )
    db.init_app(flask_app)
    initialize_runtime_status(flask_app)
    import services.opening_stock_legacy as osl
    monkeypatch.setattr(osl, 'current_user', SimpleNamespace(is_authenticated=True, id=1))
    with flask_app.app_context():
        assert str(db.engine.url) == 'sqlite:///:memory:'
        db.create_all()
        yield flask_app
        db.session.remove()
        db.drop_all()


def test_resolve_request_warehouse(isolated_b3_app):
    wh_a = Warehouse(code='WH-R1', name='解析甲仓', status='active', is_default=True)
    wh_off = Warehouse(code='WH-R2', name='停用仓', status='inactive', is_default=False)
    db.session.add_all([wh_a, wh_off])
    db.session.commit()

    assert resolve_request_warehouse({'warehouse_id': str(wh_a.id)}) == (wh_a, None)
    assert resolve_request_warehouse({'warehouse_code': 'WH-R1'}) == (wh_a, None)
    assert resolve_request_warehouse({'warehouse': '解析甲仓'}) == (wh_a, None)
    assert resolve_request_warehouse({}) == (wh_a, None)
    assert resolve_request_warehouse({}, allow_default=False) == (None, '请选择仓库')
    wh_none, err_inactive = resolve_request_warehouse({'warehouse_id': str(wh_off.id)})
    assert wh_none is None and '已停用' in err_inactive
    assert resolve_request_warehouse({'warehouse_id': str(wh_off.id)}, include_inactive=True) == (wh_off, None)


def test_runtime_status_print_registry_and_stock_print_without_app(isolated_b3_app):
    # print_registry
    assert resolve_print_model('InOrder') is InOrder
    assert resolve_print_model('NonexistentModelXYZ') is None

    # runtime_status 读取 core.settings 业务开关纳入指纹
    db.session.add(SystemSetting(key='allow_negative_stock', value='0'))
    db.session.add(SystemSetting(key='inventory_alert_enabled', value='1'))
    db.session.commit()
    fp1 = get_runtime_status()['config_fingerprint']
    SystemSetting.query.filter_by(key='allow_negative_stock').one().value = '1'
    db.session.commit()
    fp2 = get_runtime_status()['config_fingerprint']
    assert fp1 != fp2

    # _alert_status_for + collect_stock_print_data
    assert _alert_status_for(2, 5, 10) == 'low'
    assert _alert_status_for(7, 5, 10) == 'danger'
    assert _alert_status_for(20, 5, 10) == 'normal'
    assert _alert_status_for(2, 0, 0) == 'disabled'

    wh = Warehouse(code='WH-PR1', name='打印仓', status='active', is_default=True)
    mat = Material(code='M-PR1', name='打印测试件', stock=8.0, min_stock=5, reorder_point=10)
    db.session.add_all([wh, mat])
    db.session.flush()
    db.session.add(StockTransaction(
        material_id=mat.id, transaction_type='in', quantity=8.0,
        warehouse_id=wh.id, location=wh.name,
    ))
    db.session.commit()
    out_wh, materials, quantities = collect_stock_print_data(MultiDict({'warehouse_id': str(wh.id)}))
    assert out_wh.id == wh.id
    assert [m.code for m in materials] == ['M-PR1']
    assert quantities[mat.id] == pytest.approx(8.0)


def test_opening_legacy_and_return_quantities_without_app(isolated_b3_app):
    assert _parse_opening_stock_date('2026-12-01') == date(2026, 12, 1)
    with pytest.raises(ValueError):
        _parse_opening_stock_date('bad-date', strict=True)

    doc1 = _opening_stock_compat_doc('2026-12-01', None)
    doc2 = _opening_stock_compat_doc('2026-12-15', None)
    assert doc1.id == doc2.id and doc1.doc_no == 'QSLEGACY2612'

    cust = Customer(code='C-RET', name='退货客户')
    wh = Warehouse(code='WH-RET', name='退货仓', status='active')
    mat = Material(code='M-RET', name='退货物料', stock=10.0)
    db.session.add_all([cust, wh, mat])
    db.session.flush()

    in_order = InOrder(order_no='IN-RET-1', business_type='采购入库', warehouse=wh.name, status='completed')
    db.session.add(in_order)
    db.session.flush()
    in_item = InOrderItem(in_order_id=in_order.id, material_id=mat.id, quantity=10, price=1, amount=10)
    db.session.add(in_item)
    db.session.flush()

    ret_out = OutOrder(order_no='OUT-PRET-1', business_type='采购退货出库', warehouse=wh.name, status='completed')
    db.session.add(ret_out)
    db.session.flush()
    db.session.add(OutOrderItem(
        out_order_id=ret_out.id, material_id=mat.id, quantity=4,
        source_in_order_item_id=in_item.id, price=1, amount=4,
    ))

    so = SalesOrder(order_no='SO-RET-1', customer_id=cust.id, status='confirmed', warehouse_id=wh.id, warehouse=wh.name)
    db.session.add(so)
    db.session.flush()
    so_item = SalesOrderItem(sales_order_id=so.id, material_id=mat.id, quantity=6, shipped_quantity=6)
    db.session.add(so_item)
    db.session.flush()
    ret_in = InOrder(order_no='IN-SRET-1', business_type='销售退货入库', warehouse=wh.name, status='completed')
    db.session.add(ret_in)
    db.session.flush()
    db.session.add(InOrderItem(
        in_order_id=ret_in.id, material_id=mat.id, quantity=2.5,
        source_sales_order_item_id=so_item.id, price=1, amount=2.5,
    ))
    db.session.commit()

    assert _purchase_returned_quantity_by_source_item([in_item.id]) == {in_item.id: pytest.approx(4.0)}
    assert _sales_returned_quantity_by_source_item([so_item.id]) == {so_item.id: pytest.approx(2.5)}
    ok_rev, err_rev = purchase_inbound_revert_check(in_order)
    assert ok_rev is False and '采购退货' in err_rev
