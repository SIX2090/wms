# -*- coding: utf-8 -*-
"""AUD-003b 回归测试：/report/inout/print 与 /report/inout/export 共同出口遵循价格开关。

口径确认：
- 关闭价格（price_dimension_enabled='0'）时，金额单元格留空（None），绝不填 0 冒充真实零金额；
- 开启价格（price_dimension_enabled='1'）时，真实零金额保留 0、非零金额保留原值；
- 现有只读账号（如 finance）列表导出资格保持不变。
"""
from __future__ import annotations

import ast
import contextlib
import io
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
REPORT_ROUTE = APP_DIR / 'routes' / 'report.py'
# Platform controls selection; _isolated_ctx verifies the current runtime proof.
_IS_LINUX = sys.platform.startswith('linux')


def test_aud003b_inout_export_price_switch_contract_ast():
    """Part A（离线契约）：验证共同出口读取 price_dimension_enabled，关闭时金额写 None。"""
    src = REPORT_ROUTE.read_text(encoding='utf-8')
    tree = ast.parse(src)
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    print_src = ast.get_source_segment(src, funcs['report_inout_print']) or ''
    export_src = ast.get_source_segment(src, funcs['report_inout_export']) or ''
    assert 'include_prices = price_dimension_enabled()' in print_src
    assert 'if include_prices else None' in print_src
    assert 'return report_inout_print()' in export_src


@contextlib.contextmanager
def _isolated_ctx(monkeypatch):
    from scripts.verify_db_guard import require_isolated_test_runtime
    require_isolated_test_runtime()
    if str(APP_DIR) not in sys.path:
        sys.path.insert(0, str(APP_DIR))
    import app as w
    from werkzeug.security import generate_password_hash

    monkeypatch.setitem(w.app.config, 'TESTING', True)
    monkeypatch.setitem(w.app.config, 'WTF_CSRF_ENABLED', False)

    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        wh = w.Warehouse(code='WH-P', name='价格测试仓', is_default=True, status='active')
        unit = w.Unit(code='PCS', name='个')
        cat = w.MaterialCategory(code='CAT', name='默认')
        sup = w.Supplier(code='SUP-P', name='测试供应商')
        dept = w.Department(code='DEPT-P', name='装配车间')
        admin_u = w.User(
            username='admin', password_hash=generate_password_hash('Admin@2026'),
            role='admin', must_change_password=False,
        )
        fin_u = w.User(
            username='finance_ro', password_hash=generate_password_hash('Fin@2026'),
            role='finance', must_change_password=False,
        )
        w.db.session.add_all([wh, unit, cat, sup, dept, admin_u, fin_u])
        w.db.session.flush()
        mat_zero = w.Material(
            code='M-ZERO', name='零元样品', category_id=cat.id, unit_id=unit.id, supplier_id=sup.id, stock=0,
        )
        mat_paid = w.Material(
            code='M-PAID', name='正常计价件', category_id=cat.id, unit_id=unit.id, supplier_id=sup.id, stock=0,
        )
        w.db.session.add_all([mat_zero, mat_paid])
        w.db.session.flush()

        # 入库：一条真实零金额、一条非零金额
        in_zero = w.InOrder(
            order_no='IN-ZERO-01', date=date(2025, 11, 10), business_type='采购入库',
            supplier_id=sup.id, warehouse=wh.name, status='completed', total_amount=0, operator_id=admin_u.id,
        )
        in_paid = w.InOrder(
            order_no='IN-PAID-01', date=date(2025, 11, 11), business_type='采购入库',
            supplier_id=sup.id, warehouse=wh.name, status='completed', total_amount=123.45, operator_id=admin_u.id,
        )
        # 出库：一条真实零金额、一条非零金额
        out_zero = w.OutOrder(
            order_no='OUT-ZERO-01', date=date(2025, 11, 12), business_type='领料单',
            department_id=dept.id, warehouse=wh.name, status='completed', total_amount=0, operator_id=admin_u.id,
        )
        out_paid = w.OutOrder(
            order_no='OUT-PAID-01', date=date(2025, 11, 13), business_type='领料单',
            department_id=dept.id, warehouse=wh.name, status='completed', total_amount=88.5, operator_id=admin_u.id,
        )
        w.db.session.add_all([in_zero, in_paid, out_zero, out_paid])
        w.db.session.flush()
        w.db.session.add_all([
            w.InOrderItem(in_order_id=in_zero.id, material_id=mat_zero.id, quantity=5, price=0, amount=0),
            w.InOrderItem(in_order_id=in_paid.id, material_id=mat_paid.id, quantity=3, price=41.15, amount=123.45),
            w.OutOrderItem(out_order_id=out_zero.id, material_id=mat_zero.id, quantity=2, price=0, amount=0),
            w.OutOrderItem(out_order_id=out_paid.id, material_id=mat_paid.id, quantity=1, price=88.5, amount=88.5),
        ])
        w.db.session.commit()

        ids = {'wh_id': wh.id, 'admin_id': admin_u.id, 'fin_id': fin_u.id}

    # Leave the setup app context so each request gets a fresh Flask g.
    def _client(uid):
        c = w.app.test_client()
        with c.session_transaction() as sess:
            sess['_user_id'] = str(uid)
            sess['_fresh'] = True
        return c

    try:
        yield w, _client, ids
    finally:
        with w.app.app_context():
            w.db.session.remove()


@pytest.mark.skipif(not _IS_LINUX, reason='Flask+SQLite 集成验证在隔离 Linux CI 运行')
@pytest.mark.parametrize('endpoint', ['/report/inout/print', '/report/inout/export'])
def test_aud003b_inout_excel_blank_when_price_off_and_exact_when_price_on(endpoint, monkeypatch):
    """验证真实 0 金额与非零金额样本在价格开关关/开两种状态下的 Excel 单元格实际值。"""
    from openpyxl import load_workbook

    with _isolated_ctx(monkeypatch) as (w, make_client, ids):
        admin_c = make_client(ids['admin_id'])
        fin_c = make_client(ids['fin_id'])

        # 1) 关闭价格（默认 '0'）：金额单元格必须留空 None，不能写成 0
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '0')
            w.db.session.commit()
        resp_off = admin_c.get(f"{endpoint}?warehouse_id={ids['wh_id']}")
        assert resp_off.status_code == 200
        wb_off = load_workbook(io.BytesIO(resp_off.data))
        in_off = {r[0]: r for r in list(wb_off['入库统计'].iter_rows(values_only=True))[1:]}
        out_off = {r[0]: r for r in list(wb_off['领料统计'].iter_rows(values_only=True))[1:]}
        assert in_off['IN-ZERO-01'][7] == 5 and in_off['IN-ZERO-01'][8] is None
        assert in_off['IN-PAID-01'][7] == 3 and in_off['IN-PAID-01'][8] is None
        assert out_off['OUT-ZERO-01'][7] == 2 and out_off['OUT-ZERO-01'][8] is None
        assert out_off['OUT-PAID-01'][7] == 1 and out_off['OUT-PAID-01'][8] is None

        # finance 只读角色仍可导出，且同样遵守价格开关
        resp_fin = fin_c.get(f"{endpoint}?warehouse_id={ids['wh_id']}")
        assert resp_fin.status_code == 200
        wb_fin = load_workbook(io.BytesIO(resp_fin.data))
        in_fin = {r[0]: r for r in list(wb_fin['入库统计'].iter_rows(values_only=True))[1:]}
        assert in_fin['IN-PAID-01'][8] is None

        # 2) 开启价格（'1'）：真实 0 元保留 0，非零金额保留原值
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '1')
            w.db.session.commit()
        resp_on = admin_c.get(f"{endpoint}?warehouse_id={ids['wh_id']}")
        assert resp_on.status_code == 200
        wb_on = load_workbook(io.BytesIO(resp_on.data))
        in_on = {r[0]: r for r in list(wb_on['入库统计'].iter_rows(values_only=True))[1:]}
        out_on = {r[0]: r for r in list(wb_on['领料统计'].iter_rows(values_only=True))[1:]}
        assert in_on['IN-ZERO-01'][8] == 0
        assert in_on['IN-PAID-01'][8] == pytest.approx(123.45)
        assert out_on['OUT-ZERO-01'][8] == 0
        assert out_on['OUT-PAID-01'][8] == pytest.approx(88.5)
