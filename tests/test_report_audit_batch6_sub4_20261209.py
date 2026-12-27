# -*- coding: utf-8 -*-
"""全系统报表“去重收敛 + 缺失补齐”专项子批 4 回归测试（BUG-2026-12-09-011）。

覆盖范围：
- Part A1：A9 纯函数独立单测（精确覆盖 `app/services/aging_return_reports.py` 全部 7 个公开函数）：
  `inventory_aging_columns`、`compute_fifo_aging_buckets`、`summarize_inventory_aging_rows`、
  `return_quality_columns`、`aggregate_return_quality_rows`、`summarize_return_quality_rows`、
  `format_mobile_unit_totals`（正常值、边界值、零/负/异常输入、缺日期回退、跨单位禁止相加、含/不含价格脱敏、退货率分母为 0）。
- Part A2：离线源码、权限隔离（RBAC）、打印模板、`native_api.py` 7 接口修复及 Android 客户端源码契约。
- Part B（_IS_LINUX_ISOLATED）：隔离内存库端到端集成测试，覆盖：
  1. 《库存库龄分布表》FIFO 4 档库龄、负库存/反提交抵消、多仓隔离、价格开关开/关、三端一致与 RBAC；
  2. 《退货质量分析表》采/销退货方向过滤、退货率、高频退货原因、多仓隔离、价格开关开/关、三端一致与 RBAC；
  3. 移动端 7 个接口（dashboard 停用料过滤与分单位、stock/query 负库存与 brand/purpose 搜索、
     alert/list 停用料过滤与 low+缺口降序、daily_detail/stock_daily/in_out_detail/stock_ledger RBAC 门禁、
     价格脱敏、未来日期 400 与未来预录流水回推、reference_no 与精准反提交标签）。
"""
from __future__ import annotations

import ast
import io
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.aging_return_reports import (  # noqa: E402
    aggregate_return_quality_rows,
    compute_fifo_aging_buckets,
    format_mobile_unit_totals,
    inventory_aging_columns,
    return_quality_columns,
    summarize_inventory_aging_rows,
    summarize_return_quality_rows,
)

_IS_LINUX_ISOLATED = (
    sys.platform != 'win32'
    and os.environ.get('DATABASE_URL', '').startswith('sqlite:///:memory:')
)


def _func_source(file_path: Path, func_name: str) -> str:
    src = file_path.read_text(encoding='utf-8')
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return ast.get_source_segment(src, node) or ''
    raise AssertionError(f'{file_path} 中未找到函数 {func_name}')


# ==============================================================================
# Part A1: A9 纯函数独立单测（全覆盖 7 个公开函数与所有边界场景）
# ==============================================================================

def test_inventory_aging_columns():
    cols = inventory_aging_columns()
    fields = [c['field'] for c in cols]
    for expected in (
        'material_code', 'stock', 'age_0_30_qty', 'age_31_90_qty',
        'age_91_180_qty', 'age_180_plus_qty', 'oldest_age_days', 'aging_status',
        'price', 'stock_value', 'over_90_value_ratio_pct',
    ):
        assert expected in fields
    money_fields = {c['field'] for c in cols if c.get('type') == 'money'}
    assert {'price', 'stock_value', 'age_0_30_amount', 'age_180_plus_amount'} <= money_fields


def test_compute_fifo_aging_buckets():
    as_of = date(2026, 12, 9)
    lots = [
        {'date': '2026-12-01', 'quantity': 10},       # 8 天 -> 0-30
        {'date': '2026-10-15', 'quantity': 20},       # 55 天 -> 31-90
        {'date': '2026-07-01', 'quantity': 15},       # 161 天 -> 91-180
        {'date': '2026-01-01', 'quantity': 50},       # 342 天 -> 180+
        {'date': '2026-12-20', 'quantity': 99},       # 未来日期应忽略
        {'date': 'bad-date', 'quantity': 5},          # 非法日期应忽略
        'not-a-dict',                                 # 非法元素应忽略
    ]
    res = compute_fifo_aging_buckets(55, lots, as_of, idle_days=90)
    assert res['stock'] == 55.0
    assert res['age_0_30_qty'] == 10.0
    assert res['age_31_90_qty'] == 20.0
    assert res['age_91_180_qty'] == 15.0
    assert res['age_180_plus_qty'] == 10.0
    assert res['over_idle_qty'] == 25.0
    assert res['is_idle'] is True
    assert res['oldest_age_days'] == 342
    assert '部分超期' in res['aging_status']

    # 零库存与负库存边界
    zero = compute_fifo_aging_buckets(0, lots, as_of)
    assert zero['aging_status'] == '零库存' and zero['oldest_age_days'] is None
    neg = compute_fifo_aging_buckets(-3.5, lots, as_of)
    assert neg['aging_status'] == '负库存异常' and neg['age_0_30_qty'] == 0.0

    # 缺少早期批次余量：有 fallback_date 按建档日，无则按 180+ 计
    res_fb = compute_fifo_aging_buckets(12, [{'date': '2026-12-05', 'quantity': 5}], as_of, fallback_date='2026-10-20')
    assert res_fb['age_0_30_qty'] == 5.0 and res_fb['age_31_90_qty'] == 7.0
    assert res_fb['unmatched_residual_qty'] == 7.0
    res_nofb = compute_fifo_aging_buckets(12, [{'date': '2026-12-05', 'quantity': 5}], as_of)
    assert res_nofb['age_180_plus_qty'] == 7.0


def test_summarize_inventory_aging_rows():
    rows = [
        {
            'unit': '个', 'stock': 10, 'is_idle': False, 'aging_status': '正常(0-30天)',
            'age_0_30_qty': 10, 'age_31_90_qty': 0, 'age_91_180_qty': 0, 'age_180_plus_qty': 0,
            'stock_value': 100.0, 'age_0_30_amount': 100.0, 'age_31_90_amount': 0.0,
            'age_91_180_amount': 0.0, 'age_180_plus_amount': 0.0,
        },
        {
            'unit': '米', 'stock': 20, 'is_idle': True, 'aging_status': '呆滞预警(≥90天)',
            'age_0_30_qty': 0, 'age_31_90_qty': 0, 'age_91_180_qty': 5, 'age_180_plus_qty': 15,
            'stock_value': 300.0, 'age_0_30_amount': 0.0, 'age_31_90_amount': 0.0,
            'age_91_180_amount': 75.0, 'age_180_plus_amount': 225.0,
        },
        {
            'unit': '个', 'stock': -2, 'is_idle': False, 'aging_status': '负库存异常',
            'age_0_30_qty': 0, 'age_31_90_qty': 0, 'age_91_180_qty': 0, 'age_180_plus_qty': 0,
            'stock_value': 0.0,
        },
    ]
    with_price = summarize_inventory_aging_rows(rows, include_prices=True)
    # 跨单位不可相加：quantity 应为 None，unit_totals 分列
    assert with_price['quantity'] is None
    assert with_price['mixed_units'] is True
    assert with_price['idle_count'] == 1
    assert with_price['negative_count'] == 1
    assert with_price['amount'] == 400.0
    assert with_price['over_90_ratio_pct'] == 75.0

    masked = summarize_inventory_aging_rows(rows, include_prices=False)
    assert 'amount' not in masked
    assert '价格维度未启用' in masked['breakdown_text']


def test_return_quality_columns():
    cols = return_quality_columns()
    fields = [c['field'] for c in cols]
    for expected in ('direction_label', 'party', 'material_code', 'return_count', 'return_quantity', 'base_quantity', 'return_rate_pct', 'return_amount', 'reason_summary'):
        assert expected in fields
    assert any(c['field'] == 'return_amount' and c.get('type') == 'money' for c in cols)


def test_aggregate_return_quality_rows():
    lines = [
        {'direction': 'purchase', 'order_no': 'PR-1', 'party': '鑫达五金', 'material_id': 1, 'material_code': 'M1', 'material_name': '轴承', 'spec': '6204', 'unit': '个', 'quantity': 5, 'amount': 50.0, 'reason': '尺寸超差'},
        {'direction': 'purchase', 'order_no': 'PR-2', 'party': '鑫达五金', 'material_id': 1, 'material_code': 'M1', 'material_name': '轴承', 'spec': '6204', 'unit': '个', 'quantity': 5, 'amount': 50.0, 'reason': '尺寸超差'},
        {'direction': 'sales', 'order_no': 'SR-1', 'party': '华南建工', 'material_id': 2, 'material_code': 'M2', 'material_name': '电缆', 'spec': '4平方', 'unit': '米', 'quantity': 4, 'amount': 80.0, 'reason': ''},
        {'direction': 'invalid', 'order_no': 'X', 'party': 'P', 'material_id': 3, 'quantity': 1},
        {'direction': 'sales', 'order_no': 'SR-0', 'party': 'P', 'material_id': 3, 'quantity': 0},
    ]
    base_map = {('purchase', 1, '鑫达五金'): 100.0}  # sales M2 无同期基数 -> 退货率 None
    rows = aggregate_return_quality_rows(lines, base_map, include_prices=True)
    assert len(rows) == 2
    p_row = next(r for r in rows if r['direction'] == 'purchase')
    s_row = next(r for r in rows if r['direction'] == 'sales')
    assert p_row['return_count'] == 2 and p_row['return_quantity'] == 10.0
    assert p_row['return_rate_pct'] == 10.0 and p_row['reason_summary'] == '尺寸超差×2'
    assert s_row['return_rate_pct'] is None and s_row['reason_summary'] == '未注明原因×1'

    masked = aggregate_return_quality_rows(lines, base_map, include_prices=False)
    assert all(r['return_amount'] is None for r in masked)


def test_summarize_return_quality_rows():
    rows = [
        {'direction': 'purchase', 'direction_label': '采购退货', 'unit': '个', 'return_count': 2, 'return_quantity': 10, 'return_amount': 100.0, 'reason_summary': '尺寸超差×2'},
        {'direction': 'sales', 'direction_label': '销售退货', 'unit': '米', 'return_count': 1, 'return_quantity': 4, 'return_amount': 80.0, 'reason_summary': '未注明原因×1'},
    ]
    s_open = summarize_return_quality_rows(rows, include_prices=True)
    assert s_open['quantity'] is None and s_open['mixed_units'] is True
    assert s_open['purchase_return_count'] == 2 and s_open['sales_return_count'] == 1
    assert s_open['amount'] == 180.0 and s_open['purchase_return_amount'] == 100.0 and s_open['sales_return_amount'] == 80.0

    s_closed = summarize_return_quality_rows(rows, include_prices=False)
    assert 'amount' not in s_closed and '价格维度未启用' in s_closed['breakdown_text']

    s_purchase = summarize_return_quality_rows([rows[0]], include_prices=True, return_direction='purchase')
    assert '采购退货 2 次' in s_purchase['breakdown_text']
    assert '销售退货' not in s_purchase['breakdown_text']
    assert '采购退货 ¥100.00' in s_purchase['breakdown_text']

    s_sales = summarize_return_quality_rows([rows[1]], include_prices=True, return_direction='sales')
    assert '销售退货 1 次' in s_sales['breakdown_text']
    assert '采购退货' not in s_sales['breakdown_text']
    assert '销售退货 ¥80.00' in s_sales['breakdown_text']


def test_format_mobile_unit_totals():
    items_empty, text_empty, mixed_empty = format_mobile_unit_totals({})
    assert items_empty == [] and text_empty == '0' and mixed_empty is False

    items_single, text_single, mixed_single = format_mobile_unit_totals({'个': 12.5, '箱': 0.0})
    assert len(items_single) == 1 and text_single == '12.5 个' and mixed_single is False

    items_multi, text_multi, mixed_multi = format_mobile_unit_totals({'个': 5, '米': 3.25, '': 2})
    assert len(items_multi) == 3 and mixed_multi is True
    assert '5 个' in text_multi and '3.25 米' in text_multi and '2 未设单位' in text_multi


# ==============================================================================
# Part A2: 离线源码、RBAC、打印模板、移动端 API 与 Android 契约测试
# ==============================================================================

def test_sub4_source_wiring_rbac_print_and_android_contracts():
    app_src = (ROOT / 'app/app.py').read_text(encoding='utf-8')
    report_src = (ROOT / 'app/routes/report.py').read_text(encoding='utf-8')
    doc_print_src = (ROOT / 'app/doc_print_excel.py').read_text(encoding='utf-8')
    preview_src = (ROOT / 'app/services/report_print_preview.py').read_text(encoding='utf-8')
    native_src = (ROOT / 'app/routes/native_api.py').read_text(encoding='utf-8')
    base_html = (ROOT / 'app/templates/base.html').read_text(encoding='utf-8')
    report_html = (ROOT / 'app/templates/report.html').read_text(encoding='utf-8')
    view_html = (ROOT / 'app/templates/report_view.html').read_text(encoding='utf-8')

    for rtype in ('inventory_aging', 'return_quality_analysis'):
        assert 'REPORT_BUILDERS' in app_src and '_assemble_report(' in app_src
        registry = (ROOT / 'app/services/report_registry.py').read_text(encoding='utf-8')
        assert f"'{rtype}'" in registry
        assert rtype in report_src
        assert rtype in doc_print_src
        assert f'/report/view/{rtype}' in base_html
        assert rtype in view_html

    assert 'return_quality_analysis' in report_html
    assert 'stock_value' in preview_src and 'return_amount' in preview_src

    aging_src = (ROOT / 'app/services/inventory_aging_report.py').read_text(encoding='utf-8')
    catalog_src = (ROOT / 'app/services/report_catalog.py').read_text(encoding='utf-8')
    for txn_type in ('check_in', 'check_out', 'requisition', 'subcontract_issue', 'subcontract_receive', 'revert_subcontract_issue', 'revert_subcontract_receive'):
        assert f"'{txn_type}'" in catalog_src
        if txn_type in ('check_in', 'subcontract_receive', 'revert_subcontract_receive'):
            assert f"'{txn_type}'" in aging_src

    assert 'id="return_direction"' in view_html

    # 校验 _RESTRICTED_REPORT_ROLES 权限隔离
    helper_src = _func_source(ROOT / 'app/routes/report.py', '_deny_restricted_report_access')
    user = type('U', (), {'role': 'sales'})()
    ns = {
        '_RESTRICTED_REPORT_ROLES': {
            'inventory_aging': frozenset({'admin', 'warehouse', 'finance', 'purchase', 'production'}),
            'return_quality_analysis': frozenset({'admin', 'warehouse', 'finance', 'purchase', 'sales'}),
        },
        'current_user': user,
        'jsonify': lambda p: p,
        'flash': lambda *a, **k: None,
        'redirect': lambda target: ('redirect', target),
        'url_for': lambda ep: f'/{ep}',
    }
    exec(compile(helper_src, 'report.py', 'exec'), ns)
    deny = ns['_deny_restricted_report_access']
    assert deny('inventory_aging', as_json=True)[1] == 403
    assert deny('return_quality_analysis', as_json=True) is None
    user.role = 'production'
    assert deny('return_quality_analysis', as_json=True)[1] == 403
    assert deny('inventory_aging', as_json=True) is None

    # 校验移动端 4 个报表端点全部挂 @web_or_api_role_required
    for route in ('/api/mobile/report/daily_detail', '/api/mobile/report/stock_daily',
                  '/api/mobile/report/in_out_detail', '/api/mobile/report/stock_ledger'):
        idx = native_src.index(f"@app.route('{route}')")
        snippet = native_src[idx:idx + 220]
        assert "@web_or_api_role_required('warehouse', 'finance', 'purchase', 'sales', 'production')" in snippet

    # 校验移动端关键修复签名
    assert 'today_in_unit_totals' in native_src and 'Material.brand.like(like)' in native_src
    assert 'abs(qty) < STOCK_COMPARE_EPSILON' in native_src
    assert "0 if r[4] == 'low' else 1, -r[5]" in native_src
    assert 'OutOrder.requisition_filter()' in native_src
    assert 'verify_transfer_scope=verify_scope' in native_src and "'negative_materials': negative_count" in native_src
    assert "'reference_no': reference_no" in native_src

    # 校验 Android 关键修复源码
    android_root = ROOT / 'app/android-native-wms/app/src/main/java/com/factory/wms'
    ledger_model = (android_root / 'data/model/StockLedgerReportModels.kt').read_text(encoding='utf-8')
    ledger_screen = (android_root / 'ui/screens/StockLedgerReportScreen.kt').read_text(encoding='utf-8')
    daily_vm = (android_root / 'ui/viewmodel/report/StockDailyReportViewModel.kt').read_text(encoding='utf-8')
    inout_vm = (android_root / 'ui/viewmodel/report/InOutDetailReportViewModel.kt').read_text(encoding='utf-8')
    inout_screen = (android_root / 'ui/screens/InOutDetailReportScreen.kt').read_text(encoding='utf-8')
    rpt_models = (android_root / 'data/model/ReportModels.kt').read_text(encoding='utf-8')
    assert '@SerializedName("is_opening")' in ledger_model and '@SerializedName("opening_quantity")' in ledger_model
    assert 'remember { InOutDetailDateLogic.today() }' not in ledger_screen and '期初建账' in ledger_screen
    assert 'remember { InOutDetailDateLogic.today() }' not in inout_screen and '"无变动"' in inout_screen
    assert 'private var loaded: Boolean = false' in daily_vm and '!loaded || nextPage <= totalPages' in daily_vm
    assert 'private fun fmt() = SimpleDateFormat("yyyy-MM-dd", Locale.US)' in inout_vm
    assert 'price_dimension_enabled' in rpt_models and 'val amount: Double? = null' in rpt_models
    assert 'from services.stock_report_flow import is_inbound_transaction' not in app_src
    wiring = (ROOT / 'app/assembly/report_api.py').read_text(encoding='utf-8')
    assert 'from services.stock_report_flow import is_inbound_transaction' not in wiring
    assert 'REPORT_BUILDERS = _build_report_registry(' in wiring
    assert 'return_quality_analysis=_build_return_quality_analysis_report' in wiring
    assert 'from services.ledger_report import' in wiring
    assert '_collect_ledger_rows as _service_collect_ledger_rows' in wiring
    assert 'return current()._service_collect_ledger_rows(filters, row_limit=current().LEDGER_ROW_LIMIT)' in wiring
    ledger_src = _func_source(APP_DIR / 'services' / 'ledger_report.py', '_collect_ledger_rows')
    assert 'from services.stock_report_flow import is_inbound_transaction' not in ledger_src
    assert 'from services.stock_report_flow import is_opening_transaction, stock_report_flow' in ledger_src
    assert 'stock_report_flow(transaction, original_document_known=transaction.id in dates)' in ledger_src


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


def _bearer_headers(client, username, password):
    resp = client.post('/api/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return {'Authorization': f"Bearer {resp.get_json()['data']['token']}"}


def _excel_rows(resp, sheet_index=0):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(resp.data))
    ws = wb.worksheets[sheet_index]
    return [[cell for cell in row] for row in ws.iter_rows(values_only=True)]


def _seed_sub4_dataset(w):
    from datetime import datetime
    from werkzeug.security import generate_password_hash
    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        w.set_system_setting('price_dimension_enabled', '1')
        w.set_system_setting('stock_idle_days', '90')
        w.set_system_setting('inventory_alert_enabled', '1')

        pwd = generate_password_hash('Pass123!')
        u_wh = w.User(username='s4_wh', password_hash=pwd, role='warehouse', must_change_password=False)
        u_fin = w.User(username='s4_fin', password_hash=pwd, role='finance', must_change_password=False)
        u_pur = w.User(username='s4_pur', password_hash=pwd, role='purchase', must_change_password=False)
        u_prod = w.User(username='s4_prod', password_hash=pwd, role='production', must_change_password=False)
        u_sal = w.User(username='s4_sal', password_hash=pwd, role='sales', must_change_password=False)
        u_view = w.User(username='s4_view', password_hash=pwd, role='viewer', must_change_password=False)

        wh1 = w.Warehouse(name='主仓', code='WH-S4A', status='active', is_default=True)
        wh2 = w.Warehouse(name='分仓', code='WH-S4B', status='active', is_default=False)
        u_ge = w.Unit(code='U-GE', name='个')
        u_m = w.Unit(code='U-M', name='米')
        cat = w.MaterialCategory(code='CAT-S4', name='传动件')
        sup = w.Supplier(code='SUP-S4', name='华北精密')
        cust = w.Customer(code='CUS-S4', name='南方电网')
        w.db.session.add_all([u_wh, u_fin, u_pur, u_prod, u_sal, u_view, wh1, wh2, u_ge, u_m, cat, sup, cust])
        w.db.session.flush()

        today = date.today()
        d_old = today - timedelta(days=120)
        d_new = today - timedelta(days=10)
        d_future = today + timedelta(days=1)

        m_old = w.Material(
            code='S4-OLD', name='老电机', spec='V1', brand='松下', purpose='主线备件',
            stock=0, price=10.0, min_stock=5, reorder_point=30,
            unit_id=u_ge.id, category_id=cat.id, status='active', created_at=datetime.combine(d_old, datetime.min.time()),
        )
        m_mix = w.Material(
            code='S4-MIX', name='新电缆', spec='4平方', brand='远东', purpose='动力柜',
            stock=0, price=20.0, min_stock=10, reorder_point=50,
            unit_id=u_m.id, category_id=cat.id, status='active', created_at=datetime.combine(d_old, datetime.min.time()),
        )
        m_off = w.Material(
            code='S4-OFF', name='停用轴承', spec='6200', stock=0, price=5.0,
            min_stock=100, reorder_point=200, unit_id=u_ge.id, category_id=cat.id, status='inactive',
        )
        m_neg = w.Material(
            code='S4-NEG', name='负库存螺栓', spec='M10', stock=0, price=1.0,
            min_stock=20, reorder_point=40, unit_id=u_ge.id, category_id=cat.id, status='active',
        )
        m_d2 = w.Material(
            code='S4-D2', name='高缺口导轨', spec='L1', stock=0, price=1.0,
            min_stock=1, reorder_point=45, unit_id=u_ge.id, category_id=cat.id, status='active',
        )
        w.db.session.add_all([m_old, m_mix, m_off, m_neg, m_d2])
        w.db.session.flush()

        # 采购入库：m_old 10个(d_old, 今天还剩4个 -> 老库龄 120天); m_mix 15米(d_new) + 20米(d_old); 分仓独立入库 50 个
        in_old = w.InOrder(order_no='IN-S4-OLD', date=d_old, business_type='采购入库', warehouse=wh1.name, supplier_id=sup.id, status='completed', operator_id=u_wh.id)
        in_new = w.InOrder(order_no='IN-S4-NEW', date=d_new, business_type='采购入库', warehouse=wh1.name, supplier_id=sup.id, status='completed', operator_id=u_wh.id)
        in_today = w.InOrder(order_no='IN-S4-TODAY', date=today, business_type='采购入库', warehouse=wh1.name, supplier_id=sup.id, status='completed', operator_id=u_wh.id)
        in_wh2 = w.InOrder(order_no='IN-S4-WH2', date=d_new, business_type='采购入库', warehouse=wh2.name, supplier_id=sup.id, status='completed', operator_id=u_wh.id)
        in_sret = w.InOrder(order_no='IN-S4-SRET', date=today, business_type='销售退货入库', warehouse=wh1.name, customer_id=cust.id, purpose='表面划伤', status='completed', operator_id=u_wh.id)
        out_pret = w.OutOrder(order_no='OUT-S4-PRET', date=today, business_type='采购退货出库', warehouse=wh1.name, supplier_id=sup.id, purpose='规格不符', status='completed', operator_id=u_wh.id)
        out_sale = w.OutOrder(order_no='OUT-S4-SALE', date=today, business_type='销售出库', warehouse=wh1.name, customer=cust.name, status='completed', operator_id=u_wh.id)
        out_scan = w.OutOrder(order_no='OUT-S4-SCAN', date=today, business_type='Android扫码出库', warehouse=wh1.name, status='completed', operator_id=u_wh.id)
        in_future = w.InOrder(order_no='IN-S4-FUT', date=d_future, business_type='采购入库', warehouse=wh1.name, supplier_id=sup.id, status='completed', operator_id=u_wh.id)
        w.db.session.add_all([in_old, in_new, in_today, in_wh2, in_sret, out_pret, out_sale, out_scan, in_future])
        w.db.session.flush()

        w.db.session.add_all([
            w.InOrderItem(in_order_id=in_old.id, material_id=m_old.id, quantity=10, price=10.0, amount=100.0),
            w.InOrderItem(in_order_id=in_old.id, material_id=m_mix.id, quantity=20, price=20.0, amount=400.0),
            w.InOrderItem(in_order_id=in_new.id, material_id=m_mix.id, quantity=15, price=20.0, amount=300.0),
            w.InOrderItem(in_order_id=in_today.id, material_id=m_old.id, quantity=10, price=10.0, amount=100.0),
            w.InOrderItem(in_order_id=in_wh2.id, material_id=m_old.id, quantity=50, price=10.0, amount=500.0),
            w.InOrderItem(in_order_id=in_sret.id, material_id=m_mix.id, quantity=4, price=20.0, amount=80.0),
            w.OutOrderItem(out_order_id=out_pret.id, material_id=m_old.id, quantity=4, price=10.0, amount=40.0),
            w.OutOrderItem(out_order_id=out_sale.id, material_id=m_mix.id, quantity=20, price=20.0, amount=400.0),
            w.OutOrderItem(out_order_id=out_scan.id, material_id=m_old.id, quantity=2, price=10.0, amount=20.0),
            w.InOrderItem(in_order_id=in_future.id, material_id=m_old.id, quantity=100, price=10.0, amount=1000.0),
        ])
        w.db.session.flush()

        from tests.synthetic_sales_return import associate_return

        associate_return(w, in_sret, out_sale, actor_id=u_wh.id)

        # 写入真实仓库库存流水（主仓 m_old 现存 10+10-4-2 + 100(未来) = 114，今天结存应回推掉未来 100 变为 14；m_mix=20+15+4-20=19；m_neg=-3；m_off=1）
        # 另外写入 m_neg 的反提交流水用于测试 in_out_detail 反提交冲销标签
        txns = [
            w.StockTransaction(material_id=m_old.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='in', quantity=10, reference_type='in_order', reference_id=in_old.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_old.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='in', quantity=10, reference_type='in_order', reference_id=in_today.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_old.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='out', quantity=-4, reference_type='out_order', reference_id=out_pret.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_old.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='out', quantity=-2, reference_type='out_order', reference_id=out_scan.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_old.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='in', quantity=100, reference_type='in_order', reference_id=in_future.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_mix.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='in', quantity=20, reference_type='in_order', reference_id=in_old.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_mix.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='in', quantity=15, reference_type='in_order', reference_id=in_new.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_mix.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='in', quantity=4, reference_type='in_order', reference_id=in_sret.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_mix.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='out', quantity=-20, reference_type='out_order', reference_id=out_sale.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_neg.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='out', quantity=-3, reference_type='out_order', reference_id=out_sale.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_neg.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='revert_out', quantity=0, reference_type='out_order', reference_id=out_sale.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_off.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='in', quantity=1, reference_type='in_order', reference_id=in_today.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_d2.id, warehouse_id=wh1.id, location=wh1.name, transaction_type='in', quantity=5, reference_type='in_order', reference_id=in_today.id, operator_id=u_wh.id),
            w.StockTransaction(material_id=m_old.id, warehouse_id=wh2.id, location=wh2.name, transaction_type='in', quantity=50, reference_type='in_order', reference_id=in_wh2.id, operator_id=u_wh.id),
        ]
        w.db.session.add_all(txns)
        w.db.session.commit()
        return {'wh1_id': wh1.id, 'wh2_id': wh2.id, 'today': today.isoformat(), 'd_future': d_future.isoformat()}


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 执行')
def test_e2e_sub4_inventory_aging_and_return_quality():
    w = _import_isolated_app()
    ids = _seed_sub4_dataset(w)
    wh1_id, wh2_id = ids['wh1_id'], ids['wh2_id']
    wh = _login_as(w, 's4_wh', 'Pass123!')
    sal = _login_as(w, 's4_sal', 'Pass123!')
    prod = _login_as(w, 's4_prod', 'Pass123!')

    # 1. RBAC 校验：sales 不可看库龄，production 不可看退货质量
    assert sal.get(f'/report/api/inventory_aging?warehouse_id={wh1_id}').status_code == 403
    assert prod.get('/report/api/return_quality_analysis?warehouse_id=0').status_code == 403
    assert sal.get('/report/api/return_quality_analysis?warehouse_id=0').status_code == 200
    assert prod.get(f'/report/api/inventory_aging?warehouse_id={wh1_id}').status_code == 200

    # 2. 《库存库龄分布表》主仓三端一致 + 负库存标识 + 多仓隔离
    aging_res = wh.get(f'/report/api/inventory_aging?warehouse_id={wh1_id}&end_date={ids["today"]}')
    assert aging_res.status_code == 200
    aging_json = aging_res.get_json()
    by_code = {r['material_code']: r for r in aging_json['data']}
    assert by_code['S4-NEG']['aging_status'] == '负库存异常'
    # S4-MIX 主仓 19 米：最新 d_new(10天) 15 米 + d_sret(0天) 4 米 -> 全部落 0-30 天
    assert by_code['S4-MIX']['stock'] == 19.0 and by_code['S4-MIX']['age_0_30_qty'] == 19.0
    # S4-OLD 主仓截至今天为 14 个（排除未来 100）：今天 10 + 120天前 4 -> 0-30 天 10 个，91-180 天 4 个，超期预警
    assert by_code['S4-OLD']['stock'] == 14.0
    assert by_code['S4-OLD']['age_0_30_qty'] == 10.0 and by_code['S4-OLD']['age_91_180_qty'] == 4.0
    assert by_code['S4-OLD']['is_idle'] is True

    # 分仓隔离：分仓只看到 S4-OLD 50 个（10天前）
    wh2_aging = wh.get(f'/report/api/inventory_aging?warehouse_id={wh2_id}&end_date={ids["today"]}').get_json()
    assert len(wh2_aging['data']) == 1 and wh2_aging['data'][0]['stock'] == 50.0

    # 网页 + Excel + 打印预览 + Excel 模板打印
    assert wh.get(f'/report/view/inventory_aging?warehouse_id={wh1_id}&end_date={ids["today"]}').status_code == 200
    assert len(_excel_rows(wh.get(f'/report/api/inventory_aging?warehouse_id={wh1_id}&end_date={ids["today"]}&export=excel'))) >= 4
    assert wh.get(f'/report/inventory_aging/print_preview?warehouse_id={wh1_id}&end_date={ids["today"]}').status_code == 200
    assert wh.get(f'/report/inventory_aging/print_excel?warehouse_id={wh1_id}&end_date={ids["today"]}').status_code == 200

    # 3. 《退货质量分析表》全仓 + 方向筛选 + 退货率 + 原因分布
    ret_all = wh.get(f'/report/api/return_quality_analysis?warehouse_id=0&start_date={ids["today"]}&end_date={ids["today"]}').get_json()
    assert ret_all['summary']['purchase_return_count'] == 1 and ret_all['summary']['sales_return_count'] == 1
    p_row = next(r for r in ret_all['data'] if r['direction'] == 'purchase')
    s_row = next(r for r in ret_all['data'] if r['direction'] == 'sales')
    assert p_row['return_quantity'] == 4.0 and p_row['return_rate_pct'] == 40.0 and '规格不符' in p_row['reason_summary']
    assert s_row['return_quantity'] == 4.0 and s_row['return_rate_pct'] == 20.0 and '表面划伤' in s_row['reason_summary']
    ret_sal = wh.get(f'/report/api/return_quality_analysis?warehouse_id=0&return_direction=sales&start_date={ids["today"]}&end_date={ids["today"]}').get_json()
    assert len(ret_sal['data']) == 1 and ret_sal['data'][0]['direction'] == 'sales'
    assert '销售退货' in ret_sal['summary']['breakdown_text'] and '采购退货' not in ret_sal['summary']['breakdown_text']
    assert wh.get('/report/return_quality_analysis/print_excel?warehouse_id=0').status_code == 200

    # 4. 价格开关关闭后隐藏全部单价/金额并支持打印
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    aging_masked = wh.get(f'/report/api/inventory_aging?warehouse_id={wh1_id}&end_date={ids["today"]}').get_json()
    assert 'stock_value' not in aging_masked['data'][0]
    ret_masked = wh.get('/report/api/return_quality_analysis?warehouse_id=0').get_json()
    assert 'return_amount' not in ret_masked['data'][0]
    assert wh.get(f'/report/inventory_aging/print_excel?warehouse_id={wh1_id}&end_date={ids["today"]}').status_code == 200
    assert wh.get('/report/return_quality_analysis/print_excel?warehouse_id=0').status_code == 200


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 执行')
def test_e2e_sub4_mobile_7_apis_fixes():
    w = _import_isolated_app()
    ids = _seed_sub4_dataset(w)
    wh1_id = ids['wh1_id']
    client = w.app.test_client()
    wh_headers = _bearer_headers(client, 's4_wh', 'Pass123!')
    view_headers = _bearer_headers(client, 's4_view', 'Pass123!')

    # 1. /api/mobile/dashboard：过滤停用料告警（S4-OFF 不计）+ 分单位今日出入库统计
    dash = client.get(f'/api/mobile/dashboard?warehouse_id={wh1_id}', headers=wh_headers).get_json()['data']
    assert 'today_in_unit_totals' in dash and 'today_out_unit_totals' in dash
    assert dash['alert_count'] == 3  # S4-NEG(low), S4-D2(danger), S4-MIX(danger); 排除停用 S4-OFF 与 S4-OLD(总账114>30)

    # 2. /api/mobile/stock/query：负库存 S4-NEG 归入 nonzero（不归 zero）+ brand/purpose 搜索
    nz = client.get(f'/api/mobile/stock/query?warehouse_id={wh1_id}&stock_filter=nonzero&page_size=50', headers=wh_headers).get_json()['data']
    nz_codes = {it['code'] for it in nz['items']}
    assert 'S4-NEG' in nz_codes
    z = client.get(f'/api/mobile/stock/query?warehouse_id={wh1_id}&stock_filter=zero&page_size=50', headers=wh_headers).get_json()['data']
    assert 'S4-NEG' not in {it['code'] for it in z['items']}
    by_brand = client.get(f'/api/mobile/stock/query?warehouse_id={wh1_id}&keyword=远东', headers=wh_headers).get_json()['data']
    assert [it['code'] for it in by_brand['items']] == ['S4-MIX']
    by_purpose = client.get(f'/api/mobile/stock/query?warehouse_id={wh1_id}&keyword=主线备件', headers=wh_headers).get_json()['data']
    assert [it['code'] for it in by_purpose['items']] == ['S4-OLD']

    # 3. /api/mobile/alert/list：排除停用料 + low 优先于 danger 且按缺口降序
    alerts = client.get(f'/api/mobile/alert/list?warehouse_id={wh1_id}&page_size=50', headers=wh_headers).get_json()['data']['items']
    alert_codes = [it['code'] for it in alerts]
    assert 'S4-OFF' not in alert_codes
    assert alert_codes == ['S4-NEG', 'S4-D2', 'S4-MIX']  # low(-3, gap 43) -> danger(5, gap 40) -> danger(19, gap 31)
    assert alerts[0]['status'] == 'low' and alerts[0]['code'] == 'S4-NEG'

    # 4. 4 个移动端报表接口 RBAC 门禁（viewer 返回 403）
    for ep in (
        f'/api/mobile/report/daily_detail?warehouse_id={wh1_id}&type=requisition',
        f'/api/mobile/report/stock_daily?warehouse_id={wh1_id}',
        f'/api/mobile/report/in_out_detail?warehouse_id={wh1_id}',
        f'/api/mobile/report/stock_ledger?warehouse_id={wh1_id}&material_code=S4-OLD',
    ):
        assert client.get(ep, headers=view_headers).status_code == 403

    # 5. daily_detail：包含 Android扫码出库、分单位、未来日期 400、价格关闭脱敏
    assert client.get(f'/api/mobile/report/daily_detail?warehouse_id={wh1_id}&type=purchase_in&date={ids["d_future"]}', headers=wh_headers).status_code == 400
    dd = client.get(f'/api/mobile/report/daily_detail?warehouse_id={wh1_id}&type=requisition&date={ids["today"]}', headers=wh_headers).get_json()['data']
    assert dd['summary']['item_count'] == 1 and dd['price_dimension_enabled'] is True
    assert dd['summary']['unit_totals_text'] == '2 个'

    # 6. stock_daily：即使查今天也要回推预录未来单 IN-S4-FUT(100) + negative_materials=1 + unit_totals
    sd = client.get(f'/api/mobile/report/stock_daily?warehouse_id={wh1_id}&date={ids["today"]}&page_size=50', headers=wh_headers).get_json()['data']
    sd_map = {it['code']: it['stock'] for it in sd['items']}
    assert sd_map['S4-OLD'] == 14.0
    assert sd['summary']['negative_materials'] == 1
    assert sd['summary']['mixed_units'] is True

    # 7. in_out_detail：下发 reference_no + 精准反提交标签 + 分方向 unit_totals
    io_res = client.get(f'/api/mobile/report/in_out_detail?warehouse_id={wh1_id}&start_date={ids["today"]}&end_date={ids["today"]}&page_size=50', headers=wh_headers).get_json()['data']
    assert any(it.get('reference_no') for it in io_res['items'])
    rev_item = next(it for it in io_res['items'] if it['transaction_type'] == 'revert_out')
    assert '反提交冲销' in rev_item['transaction_type_label'] and rev_item['direction'] == 'zero'
    assert io_res['summary']['in_unit_totals_text'] and io_res['summary']['out_unit_totals_text']

    # 8. 价格开关关闭后 daily_detail 脱敏为 None
    with w.app.app_context():
        w.set_system_setting('price_dimension_enabled', '0')
        w.db.session.commit()
    dd_masked = client.get(f'/api/mobile/report/daily_detail?warehouse_id={wh1_id}&type=requisition&date={ids["today"]}', headers=wh_headers).get_json()['data']
    assert dd_masked['price_dimension_enabled'] is False
    assert dd_masked['summary']['amount'] is None
    assert dd_masked['items'][0]['price'] is None and dd_masked['items'][0]['amount'] is None
