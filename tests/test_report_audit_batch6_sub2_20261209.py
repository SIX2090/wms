# -*- coding: utf-8 -*-
"""全系统报表“去重收敛 + 缺失补齐”专项子批 2 回归测试（BUG-2026-12-09-007）。

覆盖范围：
- Part A1：A9 纯函数独立单测（覆盖 `app/services/reconciliation_reports.py` 全部 11 个公开函数）：
  `supplier_statement_columns`、`customer_statement_columns`、`all_outbound_detail_columns`、
  `actual_purchase_in_columns`、`signed_statement_line`、`split_tax_inclusive`、
  `classify_outbound_category`、`summarize_statement_rows`、`summarize_outbound_rows`、
  `aggregate_actual_purchase_in`、`summarize_actual_purchase_rows`。
- Part A2：离线源码、权限隔离、打印与模板脱敏契约。
- Part B（_IS_LINUX_ISOLATED）：隔离内存库端到端集成测试，覆盖 RBAC、多仓隔离、价格开关开/关、
  四套出库单据聚合以及网页查询=Excel 导出=打印预览三端数值一致。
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

from services.reconciliation_reports import (  # noqa: E402
    actual_purchase_in_columns,
    aggregate_actual_purchase_in,
    all_outbound_detail_columns,
    classify_outbound_category,
    customer_statement_columns,
    signed_statement_line,
    split_tax_inclusive,
    summarize_actual_purchase_rows,
    summarize_outbound_rows,
    summarize_statement_rows,
    supplier_statement_columns,
)

_IS_LINUX_ISOLATED = (
    sys.platform != 'win32'
    and os.environ.get('DATABASE_URL', '').startswith('sqlite:///:memory:')
)


# ==============================================================================
# Part A1: A9 纯函数独立单测（全覆盖 11 个公开函数）
# ==============================================================================

def test_supplier_statement_columns():
    cols = supplier_statement_columns()
    fields = [c['field'] for c in cols]
    assert {'date', 'type_label', 'order_no', 'source_order_no', 'party', 'quantity', 'price', 'amount'} <= set(fields)
    money_fields = {c['field'] for c in cols if c.get('type') == 'money'}
    assert money_fields == {'price', 'amount'}


def test_customer_statement_columns():
    cols = customer_statement_columns()
    fields = [c['field'] for c in cols]
    assert {'contract_no', 'project_name', 'tax_rate', 'untaxed_amount', 'tax_amount', 'amount', 'currency'} <= set(fields)
    money_fields = {c['field'] for c in cols if c.get('type') == 'money'}
    assert money_fields == {'price', 'untaxed_amount', 'tax_amount', 'amount'}


def test_all_outbound_detail_columns():
    cols = all_outbound_detail_columns()
    fields = [c['field'] for c in cols]
    assert fields[0:4] == ['date', 'category', 'order_no', 'party']
    assert {c['field'] for c in cols if c.get('type') == 'money'} == {'price', 'amount'}


def test_actual_purchase_in_columns():
    sup_cols = actual_purchase_in_columns('supplier')
    assert sup_cols[0]['field'] == 'supplier'
    mat_cols = actual_purchase_in_columns('material')
    assert [c['field'] for c in mat_cols[:3]] == ['material_code', 'material_name', 'spec']
    assert any(c['field'] == 'zero_price_quantity' for c in mat_cols)
    with pytest.raises(ValueError):
        actual_purchase_in_columns('warehouse')


def test_signed_statement_line():
    assert signed_statement_line('in', 10.5, 105.0) == (10.5, 105.0)
    assert signed_statement_line('return', 3.0, 30.0) == (-3.0, -30.0)
    # 退货即使传入负值也稳定输出红字负数
    assert signed_statement_line('return', -2.5, -25.0) == (-2.5, -25.0)
    assert signed_statement_line('in', 0, 0) == (0.0, 0.0)
    with pytest.raises(ValueError):
        signed_statement_line('unknown', 1, 1)


def test_split_tax_inclusive():
    # 小数税率 0.13
    s1 = split_tax_inclusive(113.0, 0.13)
    assert s1 == {'untaxed': 100.0, 'tax': 13.0, 'included': 113.0, 'rate_percent': 13.0}
    # 百分数税率 13 + 红字负数
    s2 = split_tax_inclusive(-113.0, 13)
    assert s2 == {'untaxed': -100.0, 'tax': -13.0, 'included': -113.0, 'rate_percent': 13.0}
    # 缺失/负税率不拆税，保持含税原额
    s3 = split_tax_inclusive(500.0, None)
    assert s3 == {'untaxed': 500.0, 'tax': 0.0, 'included': 500.0, 'rate_percent': None}
    s4 = split_tax_inclusive(0.0, -0.1)
    assert s4 == {'untaxed': 0.0, 'tax': 0.0, 'included': 0.0, 'rate_percent': None}


def test_classify_outbound_category():
    assert classify_outbound_category('production_requisition') == '工单领料'
    assert classify_outbound_category('after_sale_out') == '售后出库'
    assert classify_outbound_category('subcontract_issue') == '委外发料'
    assert classify_outbound_category('out_order', '销售出库') == '销售出库'
    assert classify_outbound_category('out_order', '其他出库') == '其他出库'
    assert classify_outbound_category('out_order', '采购退货出库') == '采购退货'
    assert classify_outbound_category('out_order', '') == '普通领料'
    with pytest.raises(ValueError):
        classify_outbound_category('transfer')


def test_summarize_statement_rows():
    # 1. 同单位同币别红字冲减
    rows = [
        {'line_kind': 'in', 'unit': '个', 'quantity': 10, 'amount': 100, 'currency': 'CNY'},
        {'line_kind': 'return', 'unit': '个', 'quantity': -3, 'amount': -30, 'currency': 'CNY'},
    ]
    s1 = summarize_statement_rows(rows, include_prices=True)
    assert s1['count'] == 2
    assert s1['quantity'] == 7.0
    assert s1['amount'] == 70.0
    assert s1['in_amount'] == 100.0
    assert s1['return_amount'] == 30.0

    # 2. 跨单位 + 跨币别（禁止物理相加）+ 关闭价格维度
    multi = [
        {'line_kind': 'in', 'unit': '个', 'quantity': 5, 'amount': 100, 'currency': 'CNY'},
        {'line_kind': 'in', 'unit': '米', 'quantity': 2, 'amount': 20, 'currency': 'USD'},
    ]
    s2 = summarize_statement_rows(multi, include_prices=True)
    assert s2['quantity'] is None
    assert '2 米' in s2['quantity_text'] and '5 个' in s2['quantity_text']
    assert s2['amount'] is None
    assert 'CNY' in s2['amount_text'] and 'USD' in s2['amount_text']
    s3 = summarize_statement_rows(multi, include_prices=False)
    assert 'amount' not in s3 and 'currency_totals' not in s3


def test_summarize_outbound_rows():
    rows = [
        {'category': '普通领料', 'unit': '个', 'quantity': 10, 'amount': 50.0},
        {'category': '工单领料', 'unit': '个', 'quantity': 4, 'amount': None},
        {'category': '委外发料', 'unit': '米', 'quantity': 8, 'amount': None},
    ]
    s1 = summarize_outbound_rows(rows, include_prices=True)
    assert s1['count'] == 3
    assert s1['quantity'] is None
    assert '14 个' in s1['quantity_text'] and '8 米' in s1['quantity_text']
    assert s1['amount'] == 50.0
    assert s1['unpriced_rows'] == 2
    assert [g['category'] for g in s1['by_category']] == ['普通领料', '工单领料', '委外发料']
    s2 = summarize_outbound_rows(rows, include_prices=False)
    assert 'amount' not in s2 and 'unpriced_rows' not in s2


def test_aggregate_actual_purchase_in():
    lines = [
        # 正常采购入库 10 件 * 10 元
        {'line_kind': 'in', 'supplier': '华兴五金', 'material_code': 'M1', 'material_name': '螺母', 'spec': 'M8',
         'unit': '个', 'quantity': 10, 'price': 10, 'amount': 100, 'order_no': 'IN1'},
        # 零价赠品 5 件：计入实收数量，不拉低均价/最低价
        {'line_kind': 'in', 'supplier': '华兴五金', 'material_code': 'M1', 'material_name': '螺母', 'spec': 'M8',
         'unit': '个', 'quantity': 5, 'price': 0, 'amount': 0, 'order_no': 'IN2'},
        # 红字退货 2 件 * 10 元
        {'line_kind': 'return', 'supplier': '华兴五金', 'material_code': 'M1', 'material_name': '螺母', 'spec': 'M8',
         'unit': '个', 'quantity': 2, 'price': 10, 'amount': 20, 'order_no': 'OUT1'},
        # 不同单位分桶不合并
        {'line_kind': 'in', 'supplier': '华兴五金', 'material_code': 'M1', 'material_name': '螺母', 'spec': 'M8',
         'unit': '箱', 'quantity': 1, 'price': 200, 'amount': 200, 'order_no': 'IN3'},
    ]
    by_sup = aggregate_actual_purchase_in(lines, 'supplier')
    assert len(by_sup) == 2
    ge = next(r for r in by_sup if r['unit'] == '个')
    assert ge['received_quantity'] == 15.0
    assert ge['returned_quantity'] == 2.0
    assert ge['net_quantity'] == 13.0
    assert ge['net_amount'] == 80.0
    assert ge['avg_price'] == 10.0
    assert ge['min_price'] == 10.0
    assert ge['zero_price_quantity'] == 5.0
    assert ge['receipt_count'] == 2
    by_mat = aggregate_actual_purchase_in(lines, 'material')
    assert len(by_mat) == 2
    with pytest.raises(ValueError):
        aggregate_actual_purchase_in(lines, 'invalid')


def test_summarize_actual_purchase_rows():
    rows = [
        {'unit': '个', 'received_quantity': 15, 'returned_quantity': 2, 'net_quantity': 13, 'net_amount': 80},
        {'unit': '箱', 'received_quantity': 1, 'returned_quantity': 0, 'net_quantity': 1, 'net_amount': 200},
    ]
    s1 = summarize_actual_purchase_rows(rows, include_prices=True)
    assert s1['count'] == 2
    assert s1['quantity'] is None
    assert '13 个' in s1['quantity_text'] and '1 箱' in s1['quantity_text']
    assert s1['amount'] == 280.0
    assert '实收' in s1['breakdown_text'] and '已退' in s1['breakdown_text']
    assert summarize_actual_purchase_rows([], include_prices=False) == {
        'count': 0, 'quantity': 0, 'unit_totals': [], 'breakdown_text': '实收 0；已退 0',
    }


# ==============================================================================
# Part A2: 离线注册、权限、打印与模板契约
# ==============================================================================

def _func_source(path: Path, name: str) -> str:
    src = path.read_text(encoding='utf-8')
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(src, node) or ''
    raise AssertionError(f'{path} 缺少函数 {name}')


def test_batch6_sub2_registration_rbac_print_and_template_contracts():
    from tests.report_bindings import report_builders
    full, _ = report_builders()
    report_src = (ROOT / 'app/routes/report.py').read_text(encoding='utf-8')
    doc_print_src = (ROOT / 'app/doc_print_excel.py').read_text(encoding='utf-8')
    preview_src = (ROOT / 'app/services/report_print_preview.py').read_text(encoding='utf-8')
    base_html = (ROOT / 'app/templates/base.html').read_text(encoding='utf-8')
    report_html = (ROOT / 'app/templates/report.html').read_text(encoding='utf-8')
    view_html = (ROOT / 'app/templates/report_view.html').read_text(encoding='utf-8')

    new_types = (
        'supplier_reconciliation',
        'customer_reconciliation',
        'all_outbound_detail',
        'actual_purchase_in_by_supplier',
        'actual_purchase_in_by_material',
    )
    menu_primary_types = (
        'supplier_reconciliation',
        'customer_reconciliation',
        'all_outbound_detail',
        'actual_purchase_in_by_supplier',
    )
    for rtype in new_types:
        assert full[rtype] == f'_build_{rtype}_report'
        assert rtype in doc_print_src
        assert rtype in report_html
        assert rtype in view_html
    for rtype in menu_primary_types:
        assert f'/report/view/{rtype}' in base_html
    assert "report_type='actual_purchase_in_by_material'" in view_html
    assert 'customer_reconciliation' in preview_src and 'all_outbound_detail' in preview_src
    assert '/sales/reconciliation' in base_html  # 保留原销售三单勾稽入口

    # 校验 _deny_restricted_report_access 行为与 4 个共用入口挂载
    for fn_name in ('report_view', 'report_api_query', 'report_print_excel', 'report_print_preview'):
        assert '_deny_restricted_report_access(' in _func_source(ROOT / 'app/routes/report.py', fn_name)
    helper_src = _func_source(ROOT / 'app/routes/report.py', '_deny_restricted_report_access')
    user = type('U', (), {'role': 'sales'})()
    ns = {
        '_RESTRICTED_REPORT_ROLES': {
            'supplier_reconciliation': {'admin', 'warehouse', 'finance', 'purchase'},
            'customer_reconciliation': {'admin', 'warehouse', 'finance', 'sales'},
            'all_outbound_detail': {'admin', 'warehouse', 'finance'},
        },
        'current_user': user,
        'jsonify': lambda p: p,
        'flash': lambda *a, **k: None,
        'redirect': lambda target: ('redirect', target),
        'url_for': lambda ep: f'/{ep}',
    }
    exec(compile(helper_src, 'report.py', 'exec'), ns)
    deny = ns['_deny_restricted_report_access']
    assert deny('supplier_reconciliation', as_json=True)[1] == 403
    assert deny('all_outbound_detail', as_json=False) == ('redirect', '/index')
    assert deny('customer_reconciliation', as_json=True) is None
    user.role = 'finance'
    assert deny('all_outbound_detail', as_json=True) is None
    assert 'id="summaryBreakdown"' in view_html and 'id="out_category"' in view_html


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


def _excel_rows(resp):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(resp.data))
    ws = wb.active
    return [[cell for cell in row] for row in ws.iter_rows(values_only=True)]


def _seed_sub2_dataset(w):
    from werkzeug.security import generate_password_hash
    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        pwd = generate_password_hash('Pass123!')
        users = [
            w.User(username='u_wh', password_hash=pwd, role='warehouse', must_change_password=False),
            w.User(username='u_fin', password_hash=pwd, role='finance', must_change_password=False),
            w.User(username='u_pur', password_hash=pwd, role='purchase', must_change_password=False),
            w.User(username='u_sal', password_hash=pwd, role='sales', must_change_password=False),
        ]
        wh1 = w.Warehouse(name='一仓', code='WH1', status='active', is_default=True)
        wh2 = w.Warehouse(name='二仓', code='WH2', status='active', is_default=False)
        u_ge = w.Unit(code='GE', name='个')
        u_m = w.Unit(code='M', name='米')
        sup = w.Supplier(code='SUP-S2', name='华兴供应')
        cust = w.Customer(code='CUS-S2', name='天辰工程')
        dept = w.Department(code='DEP-1', name='装配车间', status='active')
        bom = w.BOM(bom_no='BOM-S2', product_code='PROD-S2', product_name='控制柜')
        w.db.session.add_all([*users, wh1, wh2, u_ge, u_m, sup, cust, dept, bom])
        w.db.session.flush()

        m1 = w.Material(code='S2-M1', name='轴承', spec='6204', stock=100, price=10, unit_id=u_ge.id, status='active')
        m2 = w.Material(code='S2-M2', name='电缆', spec='3x2.5', stock=50, price=20, unit_id=u_m.id, status='active')
        w.db.session.add_all([m1, m2])
        w.db.session.flush()

        # 采购订单 + 关联采购入库 + 无 PO 手工采购入库（含 0 价赠品）+ 已完成采购退货 + 未完成草稿（不应计入）
        po = w.PurchaseOrder(order_no='PO-S2-1', date=date(2026, 12, 1), supplier_id=sup.id, status='completed', total_amount=100.0)
        w.db.session.add(po)
        w.db.session.flush()
        po_item = w.PurchaseOrderItem(purchase_order_id=po.id, material_id=m1.id, quantity=10, received_quantity=10, price=10.0, amount=100.0)
        w.db.session.add(po_item)
        w.db.session.flush()

        in_linked = w.InOrder(order_no='IN-S2-1', date=date(2026, 12, 2), supplier_id=sup.id, warehouse=wh1.name, business_type='采购入库', status='completed', source_purchase_order_id=po.id, total_amount=100.0)
        in_manual = w.InOrder(order_no='IN-S2-2', date=date(2026, 12, 3), supplier_id=sup.id, warehouse=wh2.name, business_type='采购入库', status='completed', total_amount=0.0)
        in_draft = w.InOrder(order_no='IN-S2-DRAFT', date=date(2026, 12, 4), supplier_id=sup.id, warehouse=wh1.name, business_type='采购入库', status='pending', total_amount=999.0)
        w.db.session.add_all([in_linked, in_manual, in_draft])
        w.db.session.flush()
        in_item1 = w.InOrderItem(in_order_id=in_linked.id, material_id=m1.id, source_purchase_order_item_id=po_item.id, quantity=10, price=10.0, amount=100.0)
        in_item2 = w.InOrderItem(in_order_id=in_manual.id, material_id=m1.id, quantity=5, price=0.0, amount=0.0)
        in_item_draft = w.InOrderItem(in_order_id=in_draft.id, material_id=m1.id, quantity=99, price=10.0, amount=990.0)
        w.db.session.add_all([in_item1, in_item2, in_item_draft])
        w.db.session.flush()

        pur_ret = w.OutOrder(order_no='OUT-PRET-1', date=date(2026, 12, 5), supplier_id=sup.id, customer=sup.name, warehouse=wh1.name, business_type='采购退货出库', status='completed', source_in_order_id=in_linked.id, total_amount=20.0)
        w.db.session.add(pur_ret)
        w.db.session.flush()
        w.db.session.add(w.OutOrderItem(out_order_id=pur_ret.id, material_id=m1.id, source_in_order_item_id=in_item1.id, quantity=2, price=10.0, amount=20.0))

        # 可信订单出库和退货用于正常 CNY 对账；无法核实币别的直接出库进入待核。
        so = w.SalesOrder(order_no='SO-S2-1', date=date(2026, 12, 2), customer_id=cust.id, warehouse=wh1.name, warehouse_id=wh1.id, status='confirmed', contract_no='HT-2026', project_name='一期工程', currency='CNY')
        w.db.session.add(so)
        w.db.session.flush()
        so_item = w.SalesOrderItem(sales_order_id=so.id, material_id=m1.id, quantity=10, shipped_quantity=10, price=11.3, tax_rate=0.13, amount=113.0)
        so_item_m = w.SalesOrderItem(sales_order_id=so.id, material_id=m2.id, quantity=2, shipped_quantity=2,
                                    price=25.0, tax_rate=0, amount=50.0)
        w.db.session.add_all([so_item, so_item_m])
        w.db.session.flush()

        out_so = w.OutOrder(order_no='OUT-SO-1', date=date(2026, 12, 3), customer=cust.name, warehouse=wh1.name, business_type='销售出库', status='completed', source_sales_order_id=so.id, total_amount=113.0)
        out_direct = w.OutOrder(order_no='OUT-SO-DIRECT', date=date(2026, 12, 4), customer=cust.name, warehouse=wh2.name, business_type='销售出库', status='completed', total_amount=50.0)
        in_sret = w.InOrder(order_no='IN-SRET-1', date=date(2026, 12, 6), customer_id=cust.id, warehouse=wh1.name, business_type='销售退货入库', status='completed', source_sales_order_id=so.id, total_amount=11.3)
        out_so_m = w.OutOrder(order_no='OUT-SO-METRES', date=date(2026, 12, 4), customer=cust.name,
                              warehouse=wh2.name, business_type='销售出库', status='completed',
                              source_sales_order_id=so.id, total_amount=50.0)
        w.db.session.add_all([out_so, out_so_m, out_direct, in_sret])
        w.db.session.flush()
        w.db.session.add_all([
            w.OutOrderItem(out_order_id=out_so.id, material_id=m1.id, source_sales_order_item_id=so_item.id, quantity=10, price=11.3, amount=113.0),
            w.OutOrderItem(out_order_id=out_direct.id, material_id=m2.id, quantity=2, price=25.0, amount=50.0),
            w.OutOrderItem(out_order_id=out_so_m.id, material_id=m2.id, source_sales_order_item_id=so_item_m.id,
                           quantity=2, price=25.0, amount=50.0),
            w.InOrderItem(in_order_id=in_sret.id, material_id=m1.id, source_sales_order_item_id=so_item.id, quantity=1, price=11.3, amount=11.3),
        ])
        from tests.synthetic_sales_return import associate_return

        associate_return(w, in_sret, out_so, actor_id=users[0].id, sale_line=so_item, contract='HT-2026', project='一期工程')

        # 四套出库单据（补齐普通领料、工单领料、售后出库、委外发料）
        out_req = w.OutOrder(order_no='OUT-LL-1', date=date(2026, 12, 5), department_id=dept.id, warehouse=wh1.name, business_type='领料单', status='completed', total_amount=30.0)
        prod_req = w.ProductionRequisition(req_no='REQ-S2-1', date=date(2026, 12, 5), bom_id=bom.id, picker='张工', warehouse=wh1.name, status='completed')
        aso = w.AfterSaleOutOrder(order_no='ASO-S2-1', date=date(2026, 12, 5), customer_id=cust.id, customer=cust.name, warehouse=wh1.name, status='completed', total_amount=40.0)
        sub_ord = w.SubcontractOrder(order_no='SUB-S2-1', date=date(2026, 12, 1), supplier_id=sup.id, warehouse=wh1.name, status='processing')
        w.db.session.add_all([out_req, prod_req, aso, sub_ord])
        w.db.session.flush()
        sub_iss = w.SubcontractIssue(issue_no='SI-S2-1', date=date(2026, 12, 5), subcontract_order_id=sub_ord.id, supplier_id=sup.id, warehouse=wh1.name, status='completed')
        w.db.session.add(sub_iss)
        w.db.session.flush()
        w.db.session.add_all([
            w.OutOrderItem(out_order_id=out_req.id, material_id=m1.id, quantity=3, price=10.0, amount=30.0),
            w.ProductionRequisitionItem(requisition_id=prod_req.id, material_id=m2.id, quantity=4, unit_id=u_m.id),
            w.AfterSaleOutOrderItem(after_sale_out_order_id=aso.id, material_id=m1.id, quantity=4, price=10.0, amount=40.0),
            w.SubcontractIssueItem(issue_id=sub_iss.id, material_id=m2.id, quantity=6, unit_id=u_m.id),
        ])

        w.set_system_setting('price_dimension_enabled', '1')
        w.db.session.commit()
        return {'wh1_id': wh1.id, 'wh2_id': wh2.id}


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 执行')
def test_e2e_batch6_sub2_rbac_isolation():
    w = _import_isolated_app()
    ids = _seed_sub2_dataset(w)
    wh1_id = ids['wh1_id']
    sales_client = _login_as(w, 'u_sal', 'Pass123!')
    pur_client = _login_as(w, 'u_pur', 'Pass123!')
    fin_client = _login_as(w, 'u_fin', 'Pass123!')

    # 销售仅能访问 customer_reconciliation，采购/全口径出库被拦截
    assert sales_client.get(f'/report/api/customer_reconciliation?warehouse_id={wh1_id}').status_code == 200
    for blocked in ('supplier_reconciliation', 'actual_purchase_in_by_supplier', 'actual_purchase_in_by_material', 'all_outbound_detail'):
        assert sales_client.get(f'/report/view/{blocked}').status_code == 302
        assert sales_client.get(f'/report/api/{blocked}?warehouse_id={wh1_id}').status_code == 403

    # 采购不可访问客户对账或全口径出库，可访问采购 3 张表
    assert pur_client.get(f'/report/api/supplier_reconciliation?warehouse_id={wh1_id}').status_code == 200
    assert pur_client.get(f'/report/api/actual_purchase_in_by_supplier?warehouse_id={wh1_id}').status_code == 200
    assert pur_client.get(f'/report/api/customer_reconciliation?warehouse_id={wh1_id}').status_code == 403
    assert pur_client.get(f'/report/api/all_outbound_detail?warehouse_id={wh1_id}').status_code == 403

    # 财务全数只读放行
    for rtype in ('supplier_reconciliation', 'customer_reconciliation', 'all_outbound_detail',
                  'actual_purchase_in_by_supplier', 'actual_purchase_in_by_material'):
        assert fin_client.get(f'/report/api/{rtype}?warehouse_id=0').status_code == 200


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 执行')
def test_e2e_supplier_statement_and_actual_purchase_three_ends():
    w = _import_isolated_app()
    ids = _seed_sub2_dataset(w)
    pur = _login_as(w, 'u_pur', 'Pass123!')

    # 1. 全部仓库（含一仓关联 10 件 + 二仓手工无 PO 5 件 - 一仓退货 2 件 = 净 13 件，草稿 99 件排除）
    api = pur.get('/report/api/supplier_reconciliation?warehouse_id=0&start_date=2026-12-01&end_date=2026-12-31')
    assert api.status_code == 200
    body = api.get_json()
    assert len(body['data']) == 3
    assert body['summary']['quantity'] == 13.0
    assert body['summary']['amount'] == 80.0
    assert any(row['order_no'] == 'IN-S2-2' and row['source_order_no'] == '' for row in body['data'])
    assert any(row['order_no'] == 'OUT-PRET-1' and row['quantity'] == -2.0 and row['amount'] == -20.0 for row in body['data'])

    # 2. 实际采购入库汇总（按供应商 / 按物料）：含无 PO 入库与 0 价赠品，均价保持 10.0
    sup_api = pur.get('/report/api/actual_purchase_in_by_supplier?warehouse_id=0').get_json()
    assert sup_api['data'][0]['received_quantity'] == 15.0
    assert sup_api['data'][0]['returned_quantity'] == 2.0
    assert sup_api['data'][0]['net_quantity'] == 13.0
    assert sup_api['data'][0]['net_amount'] == 80.0
    assert sup_api['data'][0]['avg_price'] == 10.0
    assert sup_api['data'][0]['zero_price_quantity'] == 5.0

    # 3. 多仓隔离（仅选一仓：排除二仓 IN-S2-2 的 5 件 -> 实收 10 退 2 净 8）
    wh1_api = pur.get(f"/report/api/actual_purchase_in_by_material?warehouse_id={ids['wh1_id']}").get_json()
    assert wh1_api['data'][0]['net_quantity'] == 8.0 and wh1_api['data'][0]['net_amount'] == 80.0

    # 4. Excel 导出与打印预览/内置 Excel 打印一致 + 关闭价格开关脱敏
    xl = _excel_rows(pur.get('/report/api/supplier_reconciliation?warehouse_id=0&export=excel'))
    assert len(xl) == 4  # 1 header + 3 rows
    assert pur.get('/report/supplier_reconciliation/print_preview?warehouse_id=0').status_code == 200
    assert pur.get('/report/supplier_reconciliation/print_excel?warehouse_id=0').status_code == 200

    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    masked = pur.get('/report/api/supplier_reconciliation?warehouse_id=0').get_json()
    assert 'amount' not in masked['summary']
    assert not any(col.get('type') == 'money' for col in masked['columns'])
    assert pur.get('/report/supplier_reconciliation/print_excel?warehouse_id=0').status_code == 200


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 执行')
def test_e2e_customer_statement_and_all_outbound_detail():
    w = _import_isolated_app()
    _seed_sub2_dataset(w)
    wh = _login_as(w, 'u_wh', 'Pass123!')

    # 1. 正常对账按可信来源计算 9 个及 2 米，币别无法核实的直接出库只列待核。
    cust_body = wh.get('/report/api/customer_reconciliation?warehouse_id=0&start_date=2026-12-01&end_date=2026-12-31').get_json()
    assert len(cust_body['data']) == 3
    assert cust_body['summary']['quantity'] is None
    assert '9 个' in cust_body['summary']['quantity_text'] and '2 米' in cust_body['summary']['quantity_text']
    assert cust_body['summary']['amount'] == 151.7
    so_row = next(r for r in cust_body['data'] if r['order_no'] == 'OUT-SO-1')
    assert so_row['contract_no'] == 'HT-2026' and so_row['untaxed_amount'] == 100.0 and so_row['tax_amount'] == 13.0
    ret_row = next(r for r in cust_body['data'] if r['order_no'] == 'IN-SRET-1')
    assert ret_row['quantity'] == -1.0 and ret_row['amount'] == -11.3
    pending = wh.get('/report/api/customer_reconciliation?warehouse_id=0&statement_review=1&start_date=2026-12-01&end_date=2026-12-31').get_json()
    row, = pending['data']
    assert row['order_no'] == 'OUT-SO-DIRECT' and row['quantity'] == 2 and row['review_reason'] == '币别待核'
    assert wh.get('/report/customer_reconciliation/print_preview?warehouse_id=0&start_date=2026-12-01&end_date=2026-12-31').status_code == 200
    assert wh.get('/report/customer_reconciliation/print_excel?warehouse_id=0&start_date=2026-12-01&end_date=2026-12-31').status_code == 200

    # 2. 全口径出库明细表：统一聚合 OutOrder(销售/领料/采购退货) + ProductionRequisition + AfterSaleOutOrder + SubcontractIssue
    out_all = wh.get('/report/api/all_outbound_detail?warehouse_id=0&start_date=2026-12-01&end_date=2026-12-31').get_json()
    categories = {row['category'] for row in out_all['data']}
    assert categories == {'销售出库', '采购退货', '普通领料', '工单领料', '售后出库', '委外发料'}
    assert out_all['summary']['unpriced_rows'] == 2  # 工单领料 + 委外发料

    # 按出库类别精准过滤
    only_req = wh.get('/report/api/all_outbound_detail?warehouse_id=0&start_date=2026-12-01&end_date=2026-12-31&out_category=工单领料').get_json()
    assert len(only_req['data']) == 1 and only_req['data'][0]['order_no'] == 'REQ-S2-1'
    xl_out = _excel_rows(wh.get('/report/api/all_outbound_detail?warehouse_id=0&start_date=2026-12-01&end_date=2026-12-31&export=excel'))
    assert len(xl_out) == len(out_all['data']) + 1
    assert wh.get('/report/all_outbound_detail/print_preview?warehouse_id=0&start_date=2026-12-01&end_date=2026-12-31').status_code == 200
    assert wh.get('/report/all_outbound_detail/print_excel?warehouse_id=0&start_date=2026-12-01&end_date=2026-12-31').status_code == 200
