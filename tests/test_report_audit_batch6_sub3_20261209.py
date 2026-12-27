# -*- coding: utf-8 -*-
"""全系统报表“去重收敛 + 缺失补齐”专项子批 3 回归测试（BUG-2026-12-09-010）。

覆盖范围：
- Part A1：A9 纯函数独立单测（覆盖 `app/services/operations_reports.py` 全部 7 个公开函数）：
  `aggregate_sales_actual_shipment`、`subcontract_fee_columns`、`summarize_subcontract_fee_rows`、
  `expand_bom_requirements`、`requisition_variance_columns`、`compute_requisition_variance`、
  `summarize_stocktake_rows`（正常值、零/负/非法输入、跨单位分项、跨币别分项、多级 BOM 防环与深度限制、
  超领/节料/计划外判定、盘点盈亏闭环及 `include_prices=False` 脱敏）。
- Part A2：离线源码、权限隔离（RBAC）、打印与模板脱敏、菜单入口及筛选契约。
- Part B（_IS_LINUX_ISOLATED）：隔离内存库端到端集成测试，覆盖：
  1. 销售实发净额视图（无源直接销售出库 + 退货入库 + 导出 + 打印 + 价格开关）；
  2. 委外加工报表（计划/损耗/退料/加工费 + 多仓隔离）与《委外加工费对账单》（全仓/单仓 + 反提交冲减 + 三端一致）；
  3. 工单领料增强（工单号/领料人/精确生产退料/净领用）与《工单领退料与BOM超领分析》；
  4. 盘点报表闭环增强（PC 盘点 + 独立手机扫码 `InventoryCheckScan` 排除 `void` 与已挂钩批次 + 关联 `AdjustmentOrder` 过账闭环）。
"""
from __future__ import annotations

import ast
import io
import os
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.operations_reports import (  # noqa: E402
    COST_BASIS_NOTE,
    DEFAULT_CURRENCY,
    aggregate_sales_actual_shipment,
    compute_requisition_variance,
    expand_bom_requirements,
    requisition_variance_columns,
    subcontract_fee_columns,
    summarize_stocktake_rows,
    summarize_subcontract_fee_rows,
)

_IS_LINUX_ISOLATED = (
    sys.platform != 'win32'
    and os.environ.get('DATABASE_URL', '').startswith('sqlite:///:memory:')
)


# ==============================================================================
# Part A1: A9 纯函数独立单测（全覆盖 7 个公开函数与所有边界场景）
# ==============================================================================

def test_aggregate_sales_actual_shipment():
    out_rows = [
        {
            'order_no': 'OUT-1',
            'date': '2026-12-01',
            'customer_key': 'C1',
            'customer_name': '宏远工程',
            'material_key': 'M1',
            'material_code': 'M-001',
            'material_name': '伺服电机',
            'spec': '400W',
            'unit': '台',
            'currency': 'CNY',
            'quantity': 10,
            'amount': 2000.0,
            'ref_cost_price': 120.0,
            'is_direct': False,
        },
        {
            'order_no': 'OUT-DIRECT-2',
            'date': '2026-12-02',
            'customer_key': 'C1',
            'customer_name': '宏远工程',
            'material_key': 'M1',
            'material_code': 'M-001',
            'material_name': '伺服电机',
            'spec': '400W',
            'unit': '台',
            'currency': '',
            'quantity': 5,
            'amount': 1000.0,
            'ref_cost_price': 120.0,
            'is_direct': True,
        },
    ]
    ret_rows = [
        {
            'order_no': 'SRET-1',
            'date': '2026-12-05',
            'customer_key': 'C1',
            'customer_name': '宏远工程',
            'material_key': 'M1',
            'material_code': 'M-001',
            'material_name': '伺服电机',
            'spec': '400W',
            'unit': '台',
            'currency': 'CNY',
            'quantity': 3,
            'amount': 600.0,
            'ref_cost_price': 120.0,
        },
    ]
    res = aggregate_sales_actual_shipment(out_rows, ret_rows, include_prices=True)
    totals = res['totals']
    assert totals['out_qty'] == 15.0
    assert totals['return_qty'] == 3.0
    assert totals['net_qty'] == 12.0
    assert totals['out_amount'] == 3000.0
    assert totals['return_amount'] == 600.0
    assert totals['net_amount'] == 2400.0
    assert totals['estimated_cost'] == 1440.0
    assert totals['estimated_gross_profit'] == 960.0
    assert totals['out_order_count'] == 2
    assert totals['return_order_count'] == 1
    assert totals['direct_out_count'] == 1
    assert totals['cost_basis_note'] == COST_BASIS_NOTE
    assert res['by_customer'][0]['net_amount'] == 2400.0
    assert res['by_month'][0]['month'] == '2026-12'


def test_aggregate_sales_actual_shipment_cross_unit_cross_currency_and_mask():
    out_rows = [
        {
            'order_no': 'O1', 'date': '2026-12-01', 'customer_key': 'C1', 'customer_name': '客户A',
            'material_key': 'M1', 'material_code': 'M1', 'material_name': 'A', 'unit': '个',
            'currency': 'cny', 'quantity': 10, 'amount': 100, 'ref_cost_price': 6,
        },
        {
            'order_no': 'O2', 'date': '2026-12-02', 'customer_key': 'C1', 'customer_name': '客户A',
            'material_key': 'M2', 'material_code': 'M2', 'material_name': 'B', 'unit': '箱',
            'currency': 'USD', 'quantity': 2, 'amount': 50, 'ref_cost_price': 15,
        },
        # 异常输入容错（零、负、NaN、inf、bool）
        {
            'order_no': 'O3', 'date': None, 'customer_key': 'C2', 'customer_name': '客户B',
            'material_key': 'M3', 'material_code': 'M3', 'material_name': 'C', 'unit': '',
            'currency': '', 'quantity': float('nan'), 'amount': float('inf'), 'ref_cost_price': True,
        },
    ]
    res = aggregate_sales_actual_shipment(out_rows, [], include_prices=True)
    t = res['totals']
    assert t['mixed_units'] is True
    assert t['net_qty'] is None
    assert '10 个' in t['net_qty_text'] and '2 箱' in t['net_qty_text']
    assert t['mixed_currencies'] is True
    assert t['currencies'] == [DEFAULT_CURRENCY, 'USD']
    assert t['net_amount'] is None
    assert t['amount_by_currency']['CNY']['net_amount'] == 100.0
    assert t['amount_by_currency']['USD']['net_amount'] == 50.0

    masked = aggregate_sales_actual_shipment(out_rows, [], include_prices=False)
    mt = masked['totals']
    assert mt['net_amount'] is None
    assert mt['estimated_cost'] is None
    assert mt['estimated_gross_profit'] is None
    assert mt['cost_basis_note'] == ''
    assert all(row['net_amount'] is None and row['estimated_cost'] is None for row in masked['by_customer'])


def test_subcontract_fee_columns():
    cols = subcontract_fee_columns()
    assert [c['field'] for c in cols if c.get('type') == 'money'] == ['price', 'amount']
    assert cols[0]['field'] == 'date' and cols[1]['field'] == 'receive_no'


def test_summarize_subcontract_fee_rows():
    rows = [
        {'unit': '个', 'quantity': 10, 'scrap_quantity': 1, 'amount': 55.5},
        {'unit': '套', 'quantity': 2, 'scrap_quantity': 0, 'amount': 40.0},
    ]
    s_on = summarize_subcontract_fee_rows(rows, include_prices=True)
    assert s_on['count'] == 2
    assert s_on['mixed_units'] is True
    assert s_on['quantity'] is None
    assert '10 个' in s_on['quantity_text'] and '2 套' in s_on['quantity_text']
    assert s_on['amount'] == 95.5
    assert '加工费 ¥95.50' in s_on['breakdown_text']

    s_off = summarize_subcontract_fee_rows(rows, include_prices=False)
    assert 'amount' not in s_off
    assert '已隐藏单价与加工费' in s_off['breakdown_text']

    assert summarize_subcontract_fee_rows([], include_prices=True)['count'] == 0


def test_expand_bom_requirements():
    bom_nodes = {
        1: {
            'bom_no': 'BOM-TOP',
            'product_code': 'FG-1',
            'items': [
                {'material_id': 10, 'material_code': 'SEMI-1', 'material_name': '半成品', 'unit': '套', 'quantity': 2},
                {'material_id': 11, 'material_code': 'RAW-A', 'material_name': '螺丝', 'unit': '个', 'quantity': 4},
            ],
        },
        2: {
            'bom_no': 'BOM-SEMI',
            'product_code': 'SEMI-1',  # 通过编码自动下钻二级 BOM
            'items': [
                {'material_id': 11, 'material_code': 'RAW-A', 'material_name': '螺丝', 'unit': '个', 'quantity': 3},
                {'material_id': 12, 'material_code': 'RAW-B', 'material_name': '铜线', 'unit': '米', 'quantity': 5},
            ],
        },
        3: {
            'bom_no': 'BOM-CYC-A',
            'product_code': 'CYC-A',
            'items': [
                {'material_id': 20, 'material_code': 'CYC-B', 'unit': '个', 'quantity': 1, 'child_bom_id': 4},
            ],
        },
        4: {
            'bom_no': 'BOM-CYC-B',
            'product_code': 'CYC-B',
            'items': [
                {'material_id': 21, 'material_code': 'CYC-A', 'unit': '个', 'quantity': 1, 'child_bom_id': 3},
            ],
        },
    }
    res = expand_bom_requirements(1, bom_nodes, sets=3.0)
    assert res['cycle_detected'] is False
    # RAW-A: (4 + 2*3) * 3 = 30; RAW-B: (2*5) * 3 = 30
    assert res['items'][11]['planned_qty'] == 30.0
    assert res['items'][12]['planned_qty'] == 30.0

    cyc = expand_bom_requirements(3, bom_nodes, sets=1.0)
    assert cyc['cycle_detected'] is True

    depth_hit = expand_bom_requirements(1, bom_nodes, sets=1.0, max_depth=1)
    assert depth_hit['max_depth_reached'] is True

    empty = expand_bom_requirements(1, bom_nodes, sets=0)
    assert empty['items'] == {}


def test_requisition_variance_columns():
    cols = requisition_variance_columns()
    assert {'material_code', 'planned_qty', 'issued_qty', 'returned_qty', 'net_issued_qty', 'variance_qty', 'variance_status'} <= {
        c['field'] for c in cols
    }


def test_compute_requisition_variance():
    planned = {
        1: {'material_code': 'M1', 'material_name': '电机', 'spec': '400W', 'unit': '台', 'planned_qty': 10},
        2: {'material_code': 'M2', 'material_name': '电线', 'spec': '2mm', 'unit': '米', 'planned_qty': 20},
        3: {'material_code': 'M3', 'material_name': '螺母', 'spec': 'M8', 'unit': '个', 'planned_qty': 50},
    }
    issued = {
        1: {'material_code': 'M1', 'material_name': '电机', 'unit': '台', 'issued_qty': 14},
        2: {'material_code': 'M2', 'material_name': '电线', 'unit': '米', 'issued_qty': 18},
        3: {'material_code': 'M3', 'material_name': '螺母', 'unit': '个', 'issued_qty': 50},
        4: {'material_code': 'M4', 'material_name': '临时胶带', 'unit': '卷', 'issued_qty': 3},
    }
    returned = {
        1: {'material_code': 'M1', 'returned_qty': 2},  # 净领 12，超领 +2 (20%)
        2: {'material_code': 'M2', 'returned_qty': 3},  # 净领 15，节料 -5 (-25%)
    }
    rows, summary = compute_requisition_variance(planned, issued, returned)
    by_code = {r['material_code']: r for r in rows}
    assert by_code['M1']['net_issued_qty'] == 12.0 and by_code['M1']['variance_qty'] == 2.0
    assert by_code['M1']['variance_status'] == '超领' and by_code['M1']['variance_rate_pct'] == 20.0
    assert by_code['M2']['variance_status'] == '节料' and by_code['M2']['variance_rate_pct'] == -25.0
    assert by_code['M3']['variance_status'] == '持平' and by_code['M3']['variance_rate_pct'] == 0.0
    assert by_code['M4']['variance_status'] == '计划外领料' and by_code['M4']['variance_rate_pct'] is None
    assert summary['over_count'] == 1 and summary['saving_count'] == 1 and summary['unplanned_count'] == 1 and summary['matched_count'] == 1
    assert summary['mixed_units'] is True
    assert '超领 1 项' in summary['breakdown_text']


def test_summarize_stocktake_rows():
    rows = [
        {'source_type': 'check', 'unit': '个', 'difference': 5, 'diff_amount': 50.0, 'adjustment_status': '已过账'},
        {'source_type': 'check_scan', 'unit': '箱', 'difference': -2, 'diff_amount': -40.0, 'adjustment_status': '草稿待过账'},
        {'source_type': 'check_scan', 'unit': '个', 'difference': 1, 'diff_amount': 10.0, 'adjustment_status': '待生成调整单'},
        {'source_type': 'check', 'unit': '个', 'difference': None, 'diff_amount': None, 'adjustment_status': ''},
    ]
    res_on = summarize_stocktake_rows(rows, include_prices=True)
    assert res_on['pc_count'] == 2 and res_on['scan_count'] == 2
    assert res_on['surplus_count'] == 2 and res_on['loss_count'] == 1
    assert res_on['adjusted_posted_count'] == 1
    assert res_on['adjusted_pending_count'] == 1
    assert res_on['unadjusted_diff_count'] == 1
    assert res_on['surplus_amount'] == 60.0 and res_on['loss_amount'] == 40.0 and res_on['net_diff_amount'] == 20.0
    assert '参考净盈亏 ¥20.00' in res_on['breakdown_text']

    res_off = summarize_stocktake_rows(rows, include_prices=False)
    assert 'surplus_amount' not in res_off
    assert 'loss_amount' not in res_off
    assert 'net_diff_amount' not in res_off
    assert '参考净盈亏' not in res_off['breakdown_text']


# ==============================================================================
# Part A2: 离线源码、权限隔离、打印与模板契约
# ==============================================================================

def _func_source(path: Path, func_name: str) -> str:
    src = path.read_text(encoding='utf-8')
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return ast.get_source_segment(src, node) or ''
    raise AssertionError(f'{func_name} not found in {path}')


def test_sub3_source_wiring_rbac_print_and_template_contracts():
    from services.report_access import _RESTRICTED_REPORT_ROLES
    from tests.report_bindings import report_builders
    full, _ = report_builders()
    report_src = (ROOT / 'app/routes/report.py').read_text(encoding='utf-8')
    doc_print_src = (ROOT / 'app/doc_print_excel.py').read_text(encoding='utf-8')
    preview_src = (ROOT / 'app/services/report_print_preview.py').read_text(encoding='utf-8')
    base_html = (ROOT / 'app/templates/base.html').read_text(encoding='utf-8')
    report_html = (ROOT / 'app/templates/report.html').read_text(encoding='utf-8')
    view_html = (ROOT / 'app/templates/report_view.html').read_text(encoding='utf-8')
    sales_html = (ROOT / 'app/templates/sales_report.html').read_text(encoding='utf-8')

    # 路由使用共享角色表，按真实定义核对两张报表，不依赖路由中碰巧出现的字符串。
    assert any(isinstance(node, ast.ImportFrom) and node.module == 'services.report_access'
               and any(item.name == '_RESTRICTED_REPORT_ROLES' for item in node.names)
               for node in ast.parse(report_src).body)
    assert '_RESTRICTED_REPORT_ROLES.get(report_type)' in report_src
    for rtype in ('subcontract_fee_reconciliation', 'requisition_variance'):
        assert full[rtype] == f'_build_{rtype}_report'
        assert rtype in _RESTRICTED_REPORT_ROLES
        assert rtype in doc_print_src
        assert f'/report/view/{rtype}' in base_html
        assert rtype in report_html
        assert rtype in view_html

    assert 'subcontract_fee_reconciliation' in preview_src
    assert 'v4_price' in doc_print_src and 'v4_quantity' in doc_print_src
    assert 'id="production_order"' in view_html
    assert "basis='shipment'" in sales_html and '按实发净额' in sales_html

    # 校验新增两张报表角色限制（production 不可看委外加工费对账单，purchase 不可看 BOM 超领分析）
    helper_src = _func_source(ROOT / 'app/routes/report.py', '_deny_restricted_report_access')
    user = type('U', (), {'role': 'production'})()
    ns = {
        '_RESTRICTED_REPORT_ROLES': {
            'subcontract_fee_reconciliation': {'admin', 'warehouse', 'finance', 'purchase'},
            'requisition_variance': {'admin', 'warehouse', 'finance', 'production'},
        },
        'current_user': user,
        'jsonify': lambda p: p,
        'flash': lambda *a, **k: None,
        'redirect': lambda target: ('redirect', target),
        'url_for': lambda ep: f'/{ep}',
    }
    for key, expected in ns['_RESTRICTED_REPORT_ROLES'].items():
        assert _RESTRICTED_REPORT_ROLES[key] == expected
    ns['_RESTRICTED_REPORT_ROLES'] = _RESTRICTED_REPORT_ROLES
    exec(compile(helper_src, 'report.py', 'exec'), ns)
    deny = ns['_deny_restricted_report_access']
    assert deny('subcontract_fee_reconciliation', as_json=True)[1] == 403
    assert deny('requisition_variance', as_json=True) is None
    user.role = 'purchase'
    assert deny('requisition_variance', as_json=True)[1] == 403
    assert deny('subcontract_fee_reconciliation', as_json=True) is None


# ==============================================================================
# Part B: 隔离内存库端到端集成测试（仅 Linux CI 执行）
# ==============================================================================

def _import_isolated_app():
    if str(APP_DIR) not in sys.path:
        sys.path.insert(0, str(APP_DIR))
    import app as w
    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
    w.app.config['TESTING'] = True
    w.app.config['WTF_CSRF_ENABLED'] = False
    return w


def _login_as(app_module, username, password):
    client = app_module.app.test_client()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return client


def _excel_rows(resp, sheet_index=0):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(resp.data))
    ws = wb.worksheets[sheet_index]
    return [[cell for cell in row] for row in ws.iter_rows(values_only=True)]


def _seed_sub3_dataset(w):
    from werkzeug.security import generate_password_hash
    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        pwd = generate_password_hash('Pass123!')
        u_wh = w.User(username='u3_wh', password_hash=pwd, role='warehouse', must_change_password=False)
        u_fin = w.User(username='u3_fin', password_hash=pwd, role='finance', must_change_password=False)
        u_pur = w.User(username='u3_pur', password_hash=pwd, role='purchase', must_change_password=False)
        u_prod = w.User(username='u3_prod', password_hash=pwd, role='production', must_change_password=False)
        u_sal = w.User(username='u3_sal', password_hash=pwd, role='sales', must_change_password=False)
        wh1 = w.Warehouse(name='主仓', code='WH-M', status='active', is_default=True)
        wh2 = w.Warehouse(name='分仓', code='WH-B', status='active', is_default=False)
        unit_ge = w.Unit(code='GE', name='个')
        sup = w.Supplier(code='SUP-S3', name='精工外协')
        cust = w.Customer(code='CUS-S3', name='华南建工')
        w.db.session.add_all([u_wh, u_fin, u_pur, u_prod, u_sal, wh1, wh2, unit_ge, sup, cust])
        w.db.session.flush()

        m_motor = w.Material(code='S3-M1', name='电机', spec='400W', stock=100, price=50.0, unit_id=unit_ge.id, status='active')
        m_bolt = w.Material(code='S3-M2', name='螺栓', spec='M8', stock=200, price=2.0, unit_id=unit_ge.id, status='active')
        m_semi = w.Material(code='S3-SEMI', name='机芯总成', spec='V1', stock=50, price=80.0, unit_id=unit_ge.id, status='active')
        m_extra = w.Material(code='S3-EXT', name='辅材胶垫', spec='标准', stock=60, price=5.0, unit_id=unit_ge.id, status='active')
        w.db.session.add_all([m_motor, m_bolt, m_semi, m_extra])
        w.db.session.flush()

        # 1. 行级来源出库和退货，按原价复算净额与参考成本。
        w.set_system_setting('price_dimension_enabled', '1')
        out_direct = w.OutOrder(
            order_no='OUT-DIR-S3', date=date(2026, 12, 2), warehouse=wh1.name,
            customer=cust.name, business_type='销售出库',
            status='completed', operator_id=u_wh.id, total_amount=1000.0,
        )
        in_sret = w.InOrder(
            order_no='IN-RET-S3', date=date(2026, 12, 4), warehouse=wh1.name,
            customer_id=cust.id, business_type='销售退货入库',
            status='completed', operator_id=u_wh.id, total_amount=200.0,
        )
        w.db.session.add_all([out_direct, in_sret])
        w.db.session.flush()
        w.db.session.add_all([
            w.OutOrderItem(out_order_id=out_direct.id, material_id=m_motor.id, quantity=10.0, price=100.0, amount=1000.0),
            w.InOrderItem(in_order_id=in_sret.id, material_id=m_motor.id, quantity=2.0, price=100.0, amount=200.0),
        ])

        sale = w.SalesOrder(order_no='SO-S3', date=date(2026, 12, 1), customer_id=cust.id, currency='CNY',
                            warehouse=wh1.name, warehouse_id=wh1.id, status='confirmed')
        line = w.SalesOrderItem(sales_order=sale, material_id=m_motor.id, quantity=10, shipped_quantity=10,
                               price=100, amount=1000)
        w.db.session.add(line)
        from tests.synthetic_sales_return import associate_return

        associate_return(w, in_sret, out_direct, actor_id=u_wh.id, sale_line=line)

        # 2. 委外加工数据：主仓订单 SC-S3-1（计划 20，发料 18，已完成收货 12 + 报废 2 + 加工费 120，反提交 pending 收货不计入）+ 余料退回 3；分仓订单 SC-S3-2
        sc1 = w.SubcontractOrder(order_no='SC-S3-1', date=date(2026, 12, 3), supplier_id=sup.id, warehouse=wh1.name, status='processing', operator_id=u_wh.id)
        sc2 = w.SubcontractOrder(order_no='SC-S3-2', date=date(2026, 12, 3), supplier_id=sup.id, warehouse=wh2.name, status='completed', operator_id=u_wh.id)
        w.db.session.add_all([sc1, sc2])
        w.db.session.flush()
        w.db.session.add_all([
            w.SubcontractItem(subcontract_order_id=sc1.id, material_id=m_semi.id, quantity=20.0, returned_quantity=1.0, loss=0.5),
            w.SubcontractItem(subcontract_order_id=sc2.id, material_id=m_semi.id, quantity=5.0),
        ])
        sci1 = w.SubcontractIssue(issue_no='SCI-S3-1', subcontract_order_id=sc1.id, date=date(2026, 12, 3), warehouse=wh1.name, status='completed', operator_id=u_wh.id)
        scr1 = w.SubcontractReceive(receive_no='SCR-S3-1', subcontract_order_id=sc1.id, supplier_id=sup.id, date=date(2026, 12, 5), warehouse=wh1.name, status='completed', operator_id=u_wh.id)
        scr_rev = w.SubcontractReceive(receive_no='SCR-S3-REV', subcontract_order_id=sc1.id, supplier_id=sup.id, date=date(2026, 12, 6), warehouse=wh1.name, status='pending', operator_id=u_wh.id)
        scr2 = w.SubcontractReceive(receive_no='SCR-S3-2', subcontract_order_id=sc2.id, supplier_id=sup.id, date=date(2026, 12, 5), warehouse=wh2.name, status='completed', operator_id=u_wh.id)
        w.db.session.add_all([sci1, scr1, scr_rev, scr2])
        w.db.session.flush()
        w.db.session.add_all([
            w.SubcontractIssueItem(issue_id=sci1.id, material_id=m_bolt.id, quantity=18.0),
            w.SubcontractReceiveItem(receive_id=scr1.id, material_id=m_semi.id, quantity=12.0, scrap_quantity=2.0, price=10.0, amount=120.0),
            w.SubcontractReceiveItem(receive_id=scr_rev.id, material_id=m_semi.id, quantity=8.0, scrap_quantity=0.0, price=10.0, amount=80.0),
            w.SubcontractReceiveItem(receive_id=scr2.id, material_id=m_semi.id, quantity=5.0, scrap_quantity=0.0, price=12.0, amount=60.0),
        ])
        sc_ret_in = w.InOrder(
            order_no='IN-SCRET-1', date=date(2026, 12, 6), warehouse=wh1.name,
            business_type='其他入库', purpose='委外余料退回：原委外单 SC-S3-1', status='completed', operator_id=u_wh.id,
        )
        sc_ret_other = w.InOrder(
            order_no='IN-SCRET-10', date=date(2026, 12, 6), warehouse=wh1.name,
            business_type='其他入库', purpose='委外余料退回：原委外单 SC-S3-10', status='completed', operator_id=u_wh.id,
        )
        w.db.session.add_all([sc_ret_in, sc_ret_other])
        w.db.session.flush()
        w.db.session.add_all([
            w.InOrderItem(in_order_id=sc_ret_in.id, material_id=m_bolt.id, quantity=3.0, price=0.0, amount=0.0),
            w.InOrderItem(in_order_id=sc_ret_other.id, material_id=m_bolt.id, quantity=99.0, price=0.0, amount=0.0),
        ])

        # 3. 工单领料 + 多级 BOM 超领与精确生产退料（防 REQ-1 误吞 REQ-10）
        bom_semi = w.BOM(bom_no='BOM-SEMI-S3', product_code='S3-SEMI', product_name='机芯总成', status='active')
        bom_top = w.BOM(bom_no='BOM-TOP-S3', product_code='FG-S3', product_name='整机', status='active')
        w.db.session.add_all([bom_semi, bom_top])
        w.db.session.flush()
        bom_semi.parent_bom_id = bom_top.id
        w.db.session.add_all([
            w.BOMItem(bom_id=bom_top.id, material_id=m_semi.id, unit_id=unit_ge.id, quantity=1.0),   # 自动展开二级 BOM-SEMI-S3 -> m_motor 2 个
            w.BOMItem(bom_id=bom_top.id, material_id=m_bolt.id, unit_id=unit_ge.id, quantity=10.0),
            w.BOMItem(bom_id=bom_semi.id, material_id=m_motor.id, unit_id=unit_ge.id, quantity=2.0),
        ])
        req1 = w.ProductionRequisition(
            req_no='REQ-S3-1', date=date(2026, 12, 3), warehouse=wh1.name, bom_id=bom_top.id,
            production_order='WO-2026-01', picker='张三', status='completed', operator_id=u_wh.id,
        )
        req10 = w.ProductionRequisition(
            req_no='REQ-S3-10', date=date(2026, 12, 3), warehouse=wh1.name, bom_id=bom_top.id,
            production_order='WO-2026-02', picker='李四', status='completed', operator_id=u_wh.id,
        )
        w.db.session.add_all([req1, req10])
        w.db.session.flush()
        w.db.session.add_all([
            w.ProductionRequisitionItem(requisition_id=req1.id, material_id=m_motor.id, quantity=5.0),  # 退 1 -> 净 4 vs 计划 2 => 超领 +2
            w.ProductionRequisitionItem(requisition_id=req1.id, material_id=m_bolt.id, quantity=8.0),   # 净 8 vs 计划 10 => 节料 -2
            w.ProductionRequisitionItem(requisition_id=req1.id, material_id=m_extra.id, quantity=2.0),  # 计划外领料 +2
            w.ProductionRequisitionItem(requisition_id=req10.id, material_id=m_bolt.id, quantity=10.0),
        ])
        ret_req1 = w.InOrder(
            order_no='IN-PREQ-1', date=date(2026, 12, 4), warehouse=wh1.name,
            business_type='其他入库', purpose='生产退料：原领料单 REQ-S3-1', status='completed', operator_id=u_wh.id,
        )
        ret_req10 = w.InOrder(
            order_no='IN-PREQ-10', date=date(2026, 12, 4), warehouse=wh1.name,
            business_type='其他入库', purpose='生产退料：原领料单 REQ-S3-10', status='completed', operator_id=u_wh.id,
        )
        w.db.session.add_all([ret_req1, ret_req10])
        w.db.session.flush()
        w.db.session.add_all([
            w.InOrderItem(in_order_id=ret_req1.id, material_id=m_motor.id, quantity=1.0, price=0.0, amount=0.0),
            w.InOrderItem(in_order_id=ret_req10.id, material_id=m_bolt.id, quantity=9.0, price=0.0, amount=0.0),
        ])

        # 4. 盘点闭环：PC 盘点（已生成已过账调整单）+ 独立手机扫码盘点（草稿待过账）+ 已挂钩批次扫码（不应重复列示）+ void 作废扫码（排除）
        chk = w.InventoryCheck(check_no='CHK-PC-1', date=date(2026, 12, 5), warehouse=wh1.name, status='completed', operator_id=u_wh.id)
        w.db.session.add(chk)
        w.db.session.flush()
        w.db.session.add(
            w.InventoryCheckItem(
                inventory_check_id=chk.id, material_id=m_motor.id, area='A1',
                system_stock=100.0, actual_stock=102.0, counted_by=u_wh.id, difference=2.0, reason='PC初盘盈',
            )
        )
        scan_ind = w.InventoryCheckScan(
            check_no='SCN-IND-1', date=date(2026, 12, 6), warehouse=wh1.name,
            status='completed', check_id=None, operator_id=u_wh.id, remark='独立手机复盘',
        )
        scan_linked = w.InventoryCheckScan(
            check_no='SCN-LINK-1', date=date(2026, 12, 6), warehouse=wh1.name,
            status='completed', check_id=chk.id, operator_id=u_wh.id, remark='已挂批次不重复',
        )
        scan_void = w.InventoryCheckScan(
            check_no='SCN-VOID-1', date=date(2026, 12, 6), warehouse=wh1.name,
            status='void', check_id=None, operator_id=u_wh.id, remark='作废扫码单',
        )
        w.db.session.add_all([scan_ind, scan_linked, scan_void])
        w.db.session.flush()
        w.db.session.add_all([
            w.InventoryCheckScanItem(check_scan_id=scan_ind.id, material_id=m_bolt.id, area='B1', system_stock=200.0, actual_stock=195.0, difference=-5.0),
            w.InventoryCheckScanItem(check_scan_id=scan_linked.id, material_id=m_motor.id, area='A1', system_stock=100.0, actual_stock=102.0, difference=2.0),
            w.InventoryCheckScanItem(check_scan_id=scan_void.id, material_id=m_bolt.id, area='B1', system_stock=200.0, actual_stock=0.0, difference=-200.0),
        ])
        w.db.session.add_all([
            w.AdjustmentOrder(
                adjustment_no='ADJ-PC-1', date=date(2026, 12, 5), adjustment_type='surplus',
                warehouse=wh1.name, source_type='check', source_id=chk.id, status='completed', operator_id=u_wh.id,
            ),
            w.AdjustmentOrder(
                adjustment_no='ADJ-SCN-1', date=date(2026, 12, 6), adjustment_type='loss',
                warehouse=wh1.name, source_type='check_scan', source_id=scan_ind.id, status='pending', operator_id=u_wh.id,
            ),
        ])
        w.db.session.commit()
        return {'wh1_id': wh1.id, 'wh2_id': wh2.id, 'm_extra_price_before': m_extra.price, 'scr_rev_id': scr_rev.id}


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 执行')
def test_e2e_sub3_rbac_and_sales_shipment_basis():
    w = _import_isolated_app()
    ids = _seed_sub3_dataset(w)
    wh1_id = ids['wh1_id']
    prod = _login_as(w, 'u3_prod', 'Pass123!')
    pur = _login_as(w, 'u3_pur', 'Pass123!')
    sal = _login_as(w, 'u3_sal', 'Pass123!')
    fin = _login_as(w, 'u3_fin', 'Pass123!')

    # RBAC：生产只能访问 BOM 超领，不能看委外加工费；采购只能看委外加工费，不能看 BOM 超领；财务均可
    assert prod.get(f'/report/api/requisition_variance?warehouse_id={wh1_id}').status_code == 200
    assert prod.get(f'/report/api/subcontract_fee_reconciliation?warehouse_id={wh1_id}').status_code == 403
    assert pur.get(f'/report/api/subcontract_fee_reconciliation?warehouse_id={wh1_id}').status_code == 200
    assert pur.get(f'/report/api/requisition_variance?warehouse_id={wh1_id}').status_code == 403
    assert fin.get('/report/api/subcontract_fee_reconciliation?warehouse_id=0').status_code == 200
    assert fin.get('/report/api/requisition_variance?warehouse_id=0').status_code == 200

    # 销售实发净额视图（行级关联出库 10 件 1000 - 退货 2 件 200 = 净发 8 件 800；参考成本 400 / 毛利 400）
    page = sal.get(f'/sales/report?basis=shipment&warehouse_id={wh1_id}&date_start=2026-12-01&date_end=2026-12-31')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert '实际发货净额' in html and COST_BASIS_NOTE in html and '800.00' in html
    xl = sal.get(f'/sales/report/export?basis=shipment&warehouse_id={wh1_id}&date_start=2026-12-01&date_end=2026-12-31')
    assert xl.status_code == 200
    rows_sheet0 = _excel_rows(xl, 0)
    assert any('华南建工' in [str(c) for c in r if c is not None] and 800.0 in r for r in rows_sheet0)
    assert sal.get(f'/sales/summary/print_preview?scope=customer&basis=shipment&warehouse_id={wh1_id}&date_start=2026-12-01&date_end=2026-12-31').status_code == 200
    assert sal.get(f'/sales/summary/print_excel?scope=customer&basis=shipment&warehouse_id={wh1_id}&date_start=2026-12-01&date_end=2026-12-31').status_code == 200

    # 关闭价格开关后隐藏金额与成本
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    xl_masked = _excel_rows(sal.get(f'/sales/report/export?basis=shipment&warehouse_id={wh1_id}&date_start=2026-12-01&date_end=2026-12-31'), 0)
    assert not any(800.0 in r for r in xl_masked[1:])


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 执行')
def test_e2e_sub3_subcontract_enhanced_and_fee_statement():
    w = _import_isolated_app()
    ids = _seed_sub3_dataset(w)
    wh1_id = ids['wh1_id']
    wh = _login_as(w, 'u3_wh', 'Pass123!')

    # 1. 委外加工报表（主仓隔离：SC-S3-1 计划 20 / 发 18 / 收 12 / 报废 2.5 / 余料退回 1+3=4 [不含 SC-S3-10 的 99] / 加工费 120）
    sc_body = wh.get(f'/report/api/subcontract?warehouse_id={wh1_id}').get_json()
    assert sc_body['total'] == 1
    row = sc_body['data'][0]
    assert row['order_no'] == 'SC-S3-1'
    assert row['plan_qty'] == 20.0
    assert row['issue_qty'] == 18.0
    assert row['receive_qty'] == 12.0
    assert row['scrap_qty'] == 2.5
    assert row['returned_qty'] == 4.0
    assert row['fee_amount'] == 120.0
    assert wh.get(f'/report/subcontract/print_preview?warehouse_id={wh1_id}').status_code == 200
    assert wh.get(f'/report/subcontract/print_excel?warehouse_id={wh1_id}').status_code == 200

    # 2. 《委外加工费对账单》全仓 vs 单仓（全仓含 SC-S3-1 120 + SC-S3-2 60 = 180；反提交状态的 SCR-S3-REV 已排除）
    fee_all = wh.get('/report/api/subcontract_fee_reconciliation?warehouse_id=0&start_date=2026-12-01&end_date=2026-12-31').get_json()
    assert len(fee_all['data']) == 2
    assert fee_all['summary']['amount'] == 180.0
    fee_wh1 = wh.get(f'/report/api/subcontract_fee_reconciliation?warehouse_id={wh1_id}').get_json()
    assert len(fee_wh1['data']) == 1 and fee_wh1['summary']['amount'] == 120.0
    xl_fee = _excel_rows(wh.get('/report/api/subcontract_fee_reconciliation?warehouse_id=0&export=excel'))
    assert len(xl_fee) == 3
    assert wh.get('/report/subcontract_fee_reconciliation/print_preview?warehouse_id=0').status_code == 200
    assert wh.get('/report/subcontract_fee_reconciliation/print_excel?warehouse_id=0').status_code == 200

    # 关闭价格维度后：委外报表与委外加工费对账单均隐藏金额列并可正常打印
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    sc_masked = wh.get(f'/report/api/subcontract?warehouse_id={wh1_id}').get_json()
    assert 'fee_amount' not in sc_masked['data'][0]
    fee_masked = wh.get('/report/api/subcontract_fee_reconciliation?warehouse_id=0').get_json()
    assert 'amount' not in fee_masked['summary'] and not any(c.get('type') == 'money' for c in fee_masked['columns'])
    assert wh.get(f'/report/subcontract/print_excel?warehouse_id={wh1_id}').status_code == 200
    assert wh.get('/report/subcontract_fee_reconciliation/print_excel?warehouse_id=0').status_code == 200


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 执行')
def test_e2e_sub3_requisition_enhanced_and_variance():
    w = _import_isolated_app()
    ids = _seed_sub3_dataset(w)
    wh1_id = ids['wh1_id']
    prod = _login_as(w, 'u3_prod', 'Pass123!')

    # 1. 工单领料报表增强（精确退料，不串单）
    req_body = prod.get(f'/report/api/requisition?warehouse_id={wh1_id}&production_order=WO-2026-01').get_json()
    assert req_body['total'] == 1
    r1 = req_body['data'][0]
    assert r1['req_no'] == 'REQ-S3-1'
    assert r1['production_order'] == 'WO-2026-01' and r1['picker'] == '张三'
    assert r1['quantity'] == 15.0 and r1['return_quantity'] == 1.0 and r1['net_quantity'] == 14.0
    assert prod.get(f'/report/requisition/print_preview?warehouse_id={wh1_id}').status_code == 200
    assert prod.get(f'/report/requisition/print_excel?warehouse_id={wh1_id}').status_code == 200

    # 2. 《工单领退料与BOM超领分析》按 WO-2026-01：多级 BOM 展开计划（电机 2，螺栓 10）vs 净领用（电机 4，螺栓 8，辅材 2）
    var_body = prod.get(f'/report/api/requisition_variance?warehouse_id={wh1_id}&production_order=WO-2026-01').get_json()
    by_code = {row['material_code']: row for row in var_body['data']}
    assert by_code['S3-M1']['planned_qty'] == 2.0 and by_code['S3-M1']['net_issued_qty'] == 4.0
    assert by_code['S3-M1']['variance_status'] == '超领'
    assert by_code['S3-M2']['planned_qty'] == 10.0 and by_code['S3-M2']['net_issued_qty'] == 8.0
    assert by_code['S3-M2']['variance_status'] == '节料'
    assert by_code['S3-EXT']['variance_status'] == '计划外领料'
    assert var_body['summary']['over_count'] == 1 and var_body['summary']['saving_count'] == 1
    xl_var = _excel_rows(prod.get(f'/report/api/requisition_variance?warehouse_id={wh1_id}&production_order=WO-2026-01&export=excel'))
    assert len(xl_var) == len(var_body['data']) + 1
    assert prod.get(f'/report/requisition_variance/print_preview?warehouse_id={wh1_id}&production_order=WO-2026-01').status_code == 200
    assert prod.get(f'/report/requisition_variance/print_excel?warehouse_id={wh1_id}&production_order=WO-2026-01').status_code == 200

    # 绝不改写物料成本
    with w.app.app_context():
        mat = w.Material.query.filter_by(code='S3-EXT').first()
        assert mat.price == ids['m_extra_price_before']


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 执行')
def test_e2e_sub3_check_scan_and_adjustment_closure():
    w = _import_isolated_app()
    ids = _seed_sub3_dataset(w)
    wh1_id = ids['wh1_id']
    wh = _login_as(w, 'u3_wh', 'Pass123!')

    # 含 1 行 PC 盘点（+2，ADJ-PC-1 已过账，+100 元） + 1 行独立手机扫码（-5，ADJ-SCN-1 草稿待过账，-10 元）
    # 已挂钩批次 SCN-LINK-1 与作废 SCN-VOID-1 均不得出现
    body = wh.get(f'/report/api/check?warehouse_id={wh1_id}').get_json()
    nos = {r['check_no'] for r in body['data']}
    assert nos == {'CHK-PC-1', 'SCN-IND-1'}
    pc_row = next(r for r in body['data'] if r['check_no'] == 'CHK-PC-1')
    scn_row = next(r for r in body['data'] if r['check_no'] == 'SCN-IND-1')
    assert pc_row['adjustment_no'] == 'ADJ-PC-1' and pc_row['adjustment_status'] == '已过账' and pc_row['diff_amount'] == 100.0
    assert scn_row['source_label'] == '手机扫码盘点' and scn_row['adjustment_no'] == 'ADJ-SCN-1' and scn_row['adjustment_status'] == '草稿待过账' and scn_row['diff_amount'] == -10.0
    assert body['summary']['pc_count'] == 1 and body['summary']['scan_count'] == 1
    assert body['summary']['adjusted_posted_count'] == 1 and body['summary']['adjusted_pending_count'] == 1
    assert body['summary']['net_diff_amount'] == 90.0

    xl_chk = _excel_rows(wh.get(f'/report/api/check?warehouse_id={wh1_id}&export=excel'))
    assert len(xl_chk) == 3
    assert wh.get(f'/report/check/print_preview?warehouse_id={wh1_id}').status_code == 200
    assert wh.get(f'/report/check/print_excel?warehouse_id={wh1_id}').status_code == 200

    # 关闭价格维度后 diff_amount 隐藏且动态打印不 500
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    masked = wh.get(f'/report/api/check?warehouse_id={wh1_id}').get_json()
    assert 'diff_amount' not in masked['data'][0]
    assert 'net_diff_amount' not in masked['summary']
    assert wh.get(f'/report/check/print_excel?warehouse_id={wh1_id}').status_code == 200
