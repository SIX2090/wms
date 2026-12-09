# -*- coding: utf-8 -*-
"""全系统报表深度审计批次 1 回归测试（2026-12-09）。

覆盖范围：
- B1-1：角色权限补齐（销售 18 报表/导出/打印路由、/subcontract/progress、/export/after_sale_out）
- B1-2：价格维度关闭时模板打印/预览/销售打印/仪表盘脱敏，消除自定义模板含金额占位符触发 PrintFieldError 500 崩溃
- B1-3：report_print_preview 补齐 requisition_detail/other_out_detail 分单位合计、report_print_excel 补齐 check 状态中文翻译、
        销售 outflow 打印状态中文翻译、/report/inout/print 裸调用不混入非领料单、/report/stock/print 废除改名 Sheet 0 行分支、
        report.html 卡片导出修复（台账禁用直导、采购 4 表对齐公司全口径 warehouse_id=0）。
"""
from __future__ import annotations

import ast
import io
import os
import sys
from datetime import date
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
_IS_LINUX_ISOLATED = sys.platform.startswith('linux') or os.environ.get('WMS_TEST_ISOLATED') == '1'


def _parse_func_node(path: Path, func_name: str):
    src = path.read_text(encoding='utf-8')
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return src, node
    raise AssertionError(f'{path} 未找到函数 {func_name}')


def _decorator_names(node: ast.FunctionDef) -> list[str]:
    names = []
    for dec in node.decorator_list:
        if isinstance(dec, ast.Name):
            names.append(dec.id)
        elif isinstance(dec, ast.Call):
            if isinstance(dec.func, ast.Name):
                names.append(dec.func.id)
            elif isinstance(dec.func, ast.Attribute):
                names.append(dec.func.attr)
    return names


# ==================== A9 公共函数单测 + Part A 离线契约 ====================

def test_strip_price_placeholders_from_sheet():
    """A9 精准单测：strip_price_placeholders_from_sheet 剥离全部价格/税额占位符并保留非价格字段。"""
    if str(APP_DIR) not in sys.path:
        sys.path.insert(0, str(APP_DIR))
    from services.report_print_preview import strip_price_placeholders_from_sheet

    wb = Workbook()
    ws = wb.active
    ws['A1'] = '{item.code}'
    ws['B1'] = '{item.quantity}'
    ws['C1'] = '{item.price}'
    ws['D1'] = '{item.stock_value}'
    ws['E1'] = '{item.received_amount}'
    ws['F1'] = '{item.tax_amount}'
    ws['G1'] = '合计：{total_amount}'
    ws['H1'] = '{order.total_amount}'
    ws['I1'] = '打印日期：{print_date}'

    strip_price_placeholders_from_sheet(ws)

    assert ws['A1'].value == '{item.code}'
    assert ws['B1'].value == '{item.quantity}'
    assert ws['C1'].value == ''
    assert ws['D1'].value == ''
    assert ws['E1'].value == ''
    assert ws['F1'].value == ''
    assert ws['G1'].value == '合计：'
    assert ws['H1'].value == ''
    assert ws['I1'].value == '打印日期：{print_date}'


def test_batch1_rbac_decorators_contract_ast():
    """Part A：验证销售 18 报表/导出/打印路由、/subcontract/progress、/export/after_sale_out 均挂载 @require_role。"""
    sales_path = APP_DIR / 'routes' / 'sales.py'
    sales_funcs = (
        'export_sales_outbound', 'sales_dashboard', 'sales_exceptions', 'export_sales_orders',
        'sales_report_template_preview', 'sales_report_template_excel', 'export_sales_report',
        'sales_reconciliation_report', 'export_sales_reconciliation_report', 'sales_report',
        'sales_outflow_report', 'export_sales_outflow_report', 'sales_trend_report',
        'export_sales_trend_report', 'sales_execution_report', 'export_sales_execution_report',
        'sales_price_analysis', 'export_sales_price_analysis',
    )
    for fn in sales_funcs:
        _, node = _parse_func_node(sales_path, fn)
        assert 'require_role' in _decorator_names(node), f'sales.py:{fn} 缺少 @require_role'

    _, sub_node = _parse_func_node(APP_DIR / 'routes' / 'subcontract.py', 'subcontract_progress_page')
    assert 'require_role' in _decorator_names(sub_node)

    _, aso_node = _parse_func_node(APP_DIR / 'routes' / 'export.py', 'export_after_sale_out')
    assert 'require_role' in _decorator_names(aso_node)


def test_batch1_print_and_legacy_routes_contract_ast():
    """Part A：验证打印安全兜底、状态翻译、分单位合计与遗留路由收口契约。"""
    report_path = APP_DIR / 'routes' / 'report.py'

    src, px_node = _parse_func_node(report_path, 'report_print_excel')
    px_body = ast.get_source_segment(src, px_node) or ''
    assert 'PrintFieldError' in px_body
    assert 'include_prices=include_prices' in px_body
    assert "col.get('type') == 'status'" in px_body

    src, io_node = _parse_func_node(report_path, 'report_inout_print')
    io_body = ast.get_source_segment(src, io_node) or ''
    assert "elif kind == 'out_order':" in io_body
    assert 'OutOrder.requisition_filter()' in io_body

    src, sp_node = _parse_func_node(report_path, 'report_stock_print')
    sp_body = ast.get_source_segment(src, sp_node) or ''
    imported_names = {
        alias.name for n in ast.walk(sp_node) if isinstance(n, ast.ImportFrom) for alias in n.names
    }
    called_names = {
        n.func.id for n in ast.walk(sp_node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert 'render_table_excel_print' not in imported_names
    assert 'render_table_excel_print' not in called_names
    assert "request.args.get('template_mode') == '1' or template is not None" in sp_body

    preview_src = (APP_DIR / 'services' / 'report_print_preview.py').read_text(encoding='utf-8')
    assert "('in_detail', 'out_detail', 'requisition_detail', 'other_out_detail')" in preview_src

    report_html = (APP_DIR / 'templates' / 'report.html').read_text(encoding='utf-8')
    assert "card.report_type == 'ledger'" in report_html
    assert 'is_purchase_card' in report_html

    dashboard_html = (APP_DIR / 'templates' / 'report_dashboard.html').read_text(encoding='utf-8')
    assert 'if (amountChartEl)' in dashboard_html
    assert "chart_data.monthly_amount if price_dimension_enabled else" in dashboard_html


# ==================== Part B：隔离 Flask+SQLite 端到端回归 ====================

def _require_isolated():
    from scripts.verify_db_guard import require_isolated_test_runtime
    require_isolated_test_runtime()


@pytest.fixture
def batch1_env(monkeypatch, tmp_path):
    if not _IS_LINUX_ISOLATED:
        pytest.skip('完整 Flask+SQLite 集成验证在隔离 Linux CI 运行')
    _require_isolated()
    if str(APP_DIR) not in sys.path:
        sys.path.insert(0, str(APP_DIR))
    import app as w
    from werkzeug.security import generate_password_hash

    monkeypatch.setitem(w.app.config, 'TESTING', True)
    monkeypatch.setitem(w.app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(w.app, 'static_folder', str(tmp_path))

    with w.app.app_context():
        w.db.session.remove()
        w.db.drop_all()
        w.db.create_all()

        roles = ('admin', 'warehouse', 'sales', 'purchase', 'production', 'finance', 'viewer', 'user')
        users = {}
        for role in roles:
            u = w.User(
                username=f'b1_{role}',
                password_hash=generate_password_hash('Pass@12345'),
                role=role,
                must_change_password=False,
            )
            w.db.session.add(u)
            w.db.session.flush()
            users[role] = u.id

        wh = w.Warehouse(code='WH1', name='主仓', status='active', is_default=True)
        u_pcs = w.Unit(code='PCS', name='个')
        u_m = w.Unit(code='M', name='米')
        sup = w.Supplier(code='SUP1', name='供应商一')
        cust = w.Customer(code='CUS1', name='客户一')
        dept = w.Department(code='DEP1', name='生产部')
        w.db.session.add_all([wh, u_pcs, u_m, sup, cust, dept])
        w.db.session.flush()

        m1 = w.Material(code='M-001', name='轴承', spec='6204', unit_id=u_pcs.id, price=88.5, stock=10, status='active')
        m2 = w.Material(code='M-002', name='电线', spec='2.5', unit_id=u_m.id, price=12.0, stock=5, status='active')
        w.db.session.add_all([m1, m2])
        w.db.session.flush()

        from services.warehouse_stock_service import apply_opening_balance
        apply_opening_balance(m1, 10.0, warehouse=wh, operator_id=users['admin'], remark='期初')
        apply_opening_balance(m2, 5.0, warehouse=wh, operator_id=users['admin'], remark='期初')

        so = w.SalesOrder(
            order_no='SO-B1-1', date=date.today(), warehouse_id=wh.id, warehouse=wh.name,
            customer_id=cust.id, status='confirmed', shipment_status='partial',
            total_amount=885.0, untaxed_amount=783.19, tax_amount=101.81,
            shipped_amount=177.0, remaining_amount=708.0, operator_id=users['admin'],
        )
        w.db.session.add(so)
        w.db.session.flush()
        soi = w.SalesOrderItem(
            sales_order_id=so.id, material_id=m1.id, quantity=10, shipped_quantity=2,
            price=88.5, amount=885.0, tax_included_amount=885.0,
            untaxed_amount=783.19, tax_amount=101.81, tax_rate=0.13,
        )
        w.db.session.add(soi)
        w.db.session.flush()

        out_sale = w.OutOrder(
            order_no='OUT-SALE-B1', date=date.today(), warehouse=wh.name, customer=cust.name,
            business_type='销售出库', status='completed', source_sales_order_id=so.id,
            total_amount=177.0, operator_id=users['admin'],
        )
        out_req = w.OutOrder(
            order_no='OUT-REQ-B1', date=date.today(), warehouse=wh.name, department_id=dept.id,
            business_type='领料单', status='completed', total_amount=100.5, operator_id=users['admin'],
        )
        out_other = w.OutOrder(
            order_no='OUT-OTH-B1', date=date.today(), warehouse=wh.name, customer='其他部门',
            business_type='其他出库', status='completed', total_amount=60.0, operator_id=users['admin'],
        )
        w.db.session.add_all([out_sale, out_req, out_other])
        w.db.session.flush()
        w.db.session.add_all([
            w.OutOrderItem(out_order_id=out_sale.id, material_id=m1.id, source_sales_order_item_id=soi.id, quantity=2, price=88.5, amount=177.0),
            w.OutOrderItem(out_order_id=out_req.id, material_id=m1.id, quantity=1, price=88.5, amount=88.5),
            w.OutOrderItem(out_order_id=out_req.id, material_id=m2.id, quantity=1, price=12.0, amount=12.0),
            w.OutOrderItem(out_order_id=out_other.id, material_id=m2.id, quantity=5, price=12.0, amount=60.0),
        ])

        chk = w.InventoryCheck(check_no='CHK-B1', date=date.today(), warehouse=wh.name, status='completed', operator_id=users['admin'])
        w.db.session.add(chk)
        w.db.session.flush()
        w.db.session.add(w.InventoryCheckItem(inventory_check_id=chk.id, material_id=m1.id, system_stock=10, actual_stock=9, difference=-1))

        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
        ids = {'wh': wh.id, 'users': users, 'root': tmp_path}

    def client_as(role='admin'):
        c = w.app.test_client()
        with c.session_transaction() as sess:
            sess['_user_id'] = str(ids['users'][role])
            sess['_fresh'] = True
        return c

    yield w, client_as, ids
    with w.app.app_context():
        w.db.session.remove()
        w.db.drop_all()


def test_b1_rbac_enforcement_across_sales_subcontract_and_after_sale_export(batch1_env):
    _, client_as, ids = batch1_env
    wh_id = ids['wh']
    xhr = {'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'}

    # 销售报表/对账/导出/打印：放行 admin/warehouse/sales/finance/viewer，拦截 purchase/production/user
    for role in ('purchase', 'production', 'user'):
        c = client_as(role)
        for url in (
            f'/sales/report?warehouse_id={wh_id}',
            f'/sales/reconciliation?warehouse_id={wh_id}',
            f'/sales/outflow_report?warehouse_id={wh_id}',
            f'/sales/dashboard',
            f'/sales/summary/print_excel?warehouse_id={wh_id}&scope=customer',
        ):
            assert c.get(url, headers=xhr).status_code == 403, (role, url)

    for role in ('admin', 'warehouse', 'sales', 'finance', 'viewer'):
        c = client_as(role)
        assert c.get(f'/sales/report?warehouse_id={wh_id}').status_code == 200, role

    # /subcontract/progress：拦截 sales/purchase/user，放行 warehouse/production/finance/viewer
    for role in ('sales', 'purchase', 'user'):
        assert client_as(role).get('/subcontract/progress', headers=xhr).status_code == 403, role
    for role in ('admin', 'warehouse', 'production', 'finance', 'viewer'):
        assert client_as(role).get('/subcontract/progress').status_code == 200, role

    # /export/after_sale_out：拦截 purchase/production/user/viewer，放行 admin/warehouse/sales/finance
    for role in ('purchase', 'production', 'user', 'viewer'):
        assert client_as(role).get('/export/after_sale_out', headers=xhr).status_code == 403, role
    for role in ('admin', 'warehouse', 'sales', 'finance'):
        assert client_as(role).get('/export/after_sale_out').status_code == 200, role


def test_b1_custom_template_price_off_no_500_and_no_leak(batch1_env):
    w, client_as, ids = batch1_env
    wh_id = ids['wh']
    root = ids['root']

    # 1) 库存报表自定义模板（含 {item.price}/{item.stock_value}/{total_amount}）
    wb_inv = Workbook()
    ws_inv = wb_inv.active
    ws_inv.title = '自定义库存页'
    ws_inv['A1'] = '定制库存表'
    ws_inv['A2'] = '{item.code}'
    ws_inv['B2'] = '{item.stock}'
    ws_inv['C2'] = '{item.price}'
    ws_inv['D2'] = '{item.stock_value}'
    ws_inv['A3'] = '{total_amount}'
    inv_path = root / 'custom_inv.xlsx'
    wb_inv.save(inv_path)

    # 2) 库存查询改名 Sheet 自定义模板（验证不再静默导出 0 行）
    wb_sq = Workbook()
    ws_sq = wb_sq.active
    ws_sq.title = '任意改名工作表'
    ws_sq['A1'] = '自定义库存查询'
    ws_sq['A2'] = '{item.code}'
    ws_sq['B2'] = '{item.stock}'
    ws_sq['C2'] = '{item.price}'
    ws_sq['D2'] = '{item.amount}'
    sq_path = root / 'custom_sq.xlsx'
    wb_sq.save(sq_path)

    with w.app.app_context():
        t_inv = w.ExcelPrintTemplate(
            name='定制库存模板', target_type='report', target_code='report_inventory',
            template_type='excel', excel_template_path='/static/custom_inv.xlsx', is_default=True,
        )
        t_sq = w.ExcelPrintTemplate(
            name='改名库存查询模板', target_type='list', target_code='stock_query',
            template_type='excel', excel_template_path='/static/custom_sq.xlsx', is_default=True,
        )
        w.db.session.add_all([t_inv, t_sq])
        w.db.session.commit()
        t_inv_id, t_sq_id = t_inv.id, t_sq.id

    c = client_as('admin')

    # 关闭价格维度：不报 500/400，且不泄露单价/金额
    r_px = c.get(f'/report/inventory/print_excel?warehouse_id={wh_id}&template_id={t_inv_id}')
    assert r_px.status_code == 200
    txt_px = str(list(load_workbook(io.BytesIO(r_px.data)).active.values))
    assert 'M-001' in txt_px and '88.5' not in txt_px and '885' not in txt_px and '{item.' not in txt_px

    r_prev = c.get(f'/report/inventory/print_preview?warehouse_id={wh_id}&template_id={t_inv_id}')
    assert r_prev.status_code == 200
    html_prev = r_prev.get_data(as_text=True)
    body_prev = BeautifulSoup(html_prev, 'html.parser').body.get_text()
    assert 'M-001' in body_prev and '88.5' not in body_prev and '885' not in body_prev

    # 销售模板打印预览 & Excel 在关闭价格维度时不泄露金额，且 outflow 状态为中文
    r_s_px = c.get(f'/sales/outflow/print_excel?warehouse_id={wh_id}')
    assert r_s_px.status_code == 200
    s_txt = str(list(load_workbook(io.BytesIO(r_s_px.data)).active.values))
    assert 'OUT-SALE-B1' in s_txt and '已完成' in s_txt and 'completed' not in s_txt
    assert '177' not in s_txt and '88.5' not in s_txt

    r_s_prev = c.get(f'/sales/outflow/print_preview?warehouse_id={wh_id}')
    assert r_s_prev.status_code == 200
    s_html = r_s_prev.get_data(as_text=True)
    s_body = BeautifulSoup(s_html, 'html.parser').body.get_text()
    assert '已完成' in s_body and 'completed' not in s_html and '177' not in s_body

    # /report/stock/print 改名工作表模板不再导出 0 行，且不泄露价格
    r_sq = c.get(f'/report/stock/print?warehouse_id={wh_id}&template_id={t_sq_id}')
    assert r_sq.status_code == 200
    sq_txt = str(list(load_workbook(io.BytesIO(r_sq.data)).active.values))
    assert 'M-001' in sq_txt and '88.5' not in sq_txt and '885' not in sq_txt and '{item.' not in sq_txt

    # /report/stock/print_preview 包含仓库查询范围
    r_sq_prev = c.get(f'/report/stock/print_preview?warehouse_id={wh_id}&template_id={t_sq_id}')
    assert r_sq_prev.status_code == 200
    assert '主仓' in r_sq_prev.get_data(as_text=True)


def test_b1_check_status_chinese_and_inout_print_excludes_non_requisition(batch1_env):
    _, client_as, ids = batch1_env
    wh_id = ids['wh']
    c = client_as('admin')

    # 盘点报表 print_excel 输出中文状态
    r_chk = c.get(f'/report/check/print_excel?warehouse_id={wh_id}')
    assert r_chk.status_code == 200
    chk_txt = str(list(load_workbook(io.BytesIO(r_chk.data)).active.values))
    assert 'CHK-B1' in chk_txt and '已完成' in chk_txt and 'completed' not in chk_txt

    # /report/inout/print 裸调用：「领料统计」只含领料单，不混入销售出库/其他出库
    r_io = c.get(f'/report/inout/print?warehouse_id={wh_id}')
    assert r_io.status_code == 200
    wb = load_workbook(io.BytesIO(r_io.data))
    out_nos = {r[0] for r in list(wb['领料统计'].values)[1:] if r and r[0]}
    assert 'OUT-REQ-B1' in out_nos
    assert 'OUT-SALE-B1' not in out_nos
    assert 'OUT-OTH-B1' not in out_nos

    # 仪表盘关闭价格维度时不展示金额与金额图表
    r_dash = c.get(f'/report/dashboard?warehouse_id={wh_id}')
    assert r_dash.status_code == 200
    dash_html = r_dash.get_data(as_text=True)
    assert '近 6 个月入库与领料金额' not in dash_html
    assert '100.50' not in dash_html
