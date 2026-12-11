# -*- coding: utf-8 -*-
"""批次 4（BUG-2026-12-09-005）销售全系 9 类报表、对账与工作台统一重构回归测试。

Part A：纯函数 A9 单测 + 模板/路由/菜单静态契约（Windows 离线直接运行，零 Flask/DB 依赖）。
Part B：Linux 隔离内存 SQLite 真实 Flask 端到端集成回归（遵循 app_context 建数 commit -> 外部 POST /login 黄金法则）。
"""
from __future__ import annotations

from datetime import date, timedelta
import io
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.sales_report_analytics import (  # noqa: E402
    allocate_merged_outbound_inventory,
    compute_cumulative_shortage_items,
    compute_sales_execution_metrics,
    compute_sales_price_analysis_rows,
    compute_sales_return_metrics,
    compute_sales_trend_growth,
    evaluate_reconciliation_inventory_check,
    filter_sales_items_by_material_keyword,
)


# ==================== Part A：A9 纯逻辑单测 + 离线契约 ====================

def test_compute_sales_return_metrics():
    ret = compute_sales_return_metrics(10, 10, 3, 1000, 1000, 300)
    assert ret['returned_quantity'] == 3.0
    assert ret['net_shipped_quantity'] == 7.0
    assert ret['net_order_amount'] == 700.0
    assert ret['net_shipped_amount'] == 700.0
    # 边界/失败输入：None / NaN / 退货大于发货时不出现负净发量
    edge = compute_sales_return_metrics(None, 2, 5, float('nan'), 200, -10)
    assert edge['net_shipped_quantity'] == 0.0
    assert edge['returned_amount'] == 0.0


def test_compute_sales_execution_metrics():
    # closed 结案订单：即便有尾差，待发货数量与待发货金额必须清零
    closed_m = compute_sales_execution_metrics('closed', 10, 8, 1000, 800, returned_qty=1, returned_amount=100)
    assert closed_m['remaining_quantity'] == 0.0
    assert closed_m['remaining_amount'] == 0.0
    assert closed_m['returned_quantity'] == 1.0
    assert closed_m['net_shipped_quantity'] == 7.0
    assert closed_m['net_shipped_amount'] == 700.0

    # 零价免费样品单：金额为 0 但按数量发完，执行率应为 100% 而非 0%
    zero_m = compute_sales_execution_metrics('confirmed', 5, 5, 0, 0)
    assert zero_m['execution_rate'] == 100.0
    assert zero_m['quantity_execution_rate'] == 100.0
    assert zero_m['remaining_quantity'] == 0.0
    # 边界输入：零数量零金额执行率为 0
    empty_m = compute_sales_execution_metrics('confirmed', 0, 0, 0, 0)
    assert empty_m['execution_rate'] == 0.0


def test_compute_sales_price_analysis_rows():
    records = [
        # 物料 A：100 件 @ ¥10 = ¥1000；1 件 @ ¥1000 = ¥1000；外加 5 件 @ ¥0 赠品
        # 加权均价 = (1000 + 1000) / (100 + 1) = 19.80（而非算术均价 505 或含 0 价拉低 min_price=0）
        {'material_id': 1, 'code': 'M-A', 'name': '轴承A', 'spec': 'S1', 'unit': '件', 'currency': 'CNY', 'tax_rate': 0.13, 'quantity': 100, 'price': 10, 'amount': 1000, 'customer_id': 1},
        {'material_id': 1, 'code': 'M-A', 'name': '轴承A', 'spec': 'S1', 'unit': '件', 'currency': 'CNY', 'tax_rate': 0.13, 'quantity': 1, 'price': 1000, 'amount': 1000, 'customer_id': 2},
        {'material_id': 1, 'code': 'M-A', 'name': '轴承A', 'spec': 'S1', 'unit': '件', 'currency': 'CNY', 'tax_rate': 0.13, 'quantity': 5, 'price': 0, 'amount': 0, 'customer_id': 1},
        # 物料 B：USD 币别 + 不同单位
        {'material_id': 2, 'code': 'M-B', 'name': '螺母B', 'spec': 'S2', 'unit': '箱', 'currency': 'USD', 'tax_rate': 0.0, 'quantity': 2, 'price': 50, 'amount': 100, 'customer_id': 3},
    ]
    res = compute_sales_price_analysis_rows(records)
    assert res['mixed_units'] is True
    assert res['mixed_currencies'] is True
    by_key = {(r['code'], r['currency']): r for r in res['rows']}
    row_a = by_key[('M-A', 'CNY')]
    assert row_a['avg_price'] == 19.8
    assert row_a['min_price'] == 10.0
    assert row_a['max_price'] == 1000.0
    assert row_a['zero_price_lines'] == 1
    assert row_a['customers'] == 2
    assert row_a['unit'] == '件'
    # 边界输入：空列表返回空结构且不报错
    assert compute_sales_price_analysis_rows([])['rows'] == []


def test_compute_sales_trend_growth():
    rows = compute_sales_trend_growth([
        {'month': '2026-01', 'amount': 100},
        {'month': '2026-03', 'amount': 200},  # 跳过 2 月，不可算 100% 环比
        {'month': '2026-04', 'amount': 250},  # 连续自然月：+25%
        {'month': '2026-12', 'amount': 100},
        {'month': '2027-01', 'amount': 150},  # 跨年连续自然月：+50%
        {'month': 'bad-ym', 'amount': 300},   # 非法月份格式不崩且置 None
    ])
    assert rows[0]['growth'] is None
    assert rows[1]['growth'] is None
    assert rows[2]['growth'] == 25.0
    assert rows[3]['growth'] is None
    assert rows[4]['growth'] == 50.0
    assert rows[5]['growth'] is None


def test_compute_cumulative_shortage_items():
    # 同仓同料现存 100：单 1 待发 60（够），单 2 待发 60（单行看 60<=100 够，但叠加需求 120 > 100 缺 20！）
    shortages = compute_cumulative_shortage_items([
        {'warehouse_key': 1, 'material_id': 9, 'remaining': 60, 'stock': 100, 'delivery_date': date(2026, 12, 10), 'order_id': 1, 'line_id': 1, 'payload': 'SO-1'},
        {'warehouse_key': 1, 'material_id': 9, 'remaining': 60, 'stock': 100, 'delivery_date': date(2026, 12, 11), 'order_id': 2, 'line_id': 2, 'payload': 'SO-2'},
        {'warehouse_key': None, 'material_id': 9, 'remaining': 10, 'stock': 0, 'delivery_date': None, 'order_id': 3, 'line_id': 3, 'payload': 'INVALID'},
    ])
    assert len(shortages) == 1
    assert shortages[0]['payload'] == 'SO-2'
    assert shortages[0]['is_cumulative_shortage'] is True
    assert shortages[0]['cumulative_demand'] == 120.0
    assert shortages[0]['shortage_qty'] == 20.0


def test_allocate_merged_outbound_inventory():
    # 两张订单各 10 件合并出库（整单 20 件），但库存流水只落了 10 件：绝不可两单各自认领 10 件！
    alloc = allocate_merged_outbound_inventory({101: 10.0, 102: 10.0}, net_out_qty=10.0, doc_mat_total=20.0)
    assert sum(alloc.values()) == pytest.approx(10.0)
    assert alloc[101] == pytest.approx(5.0)
    assert alloc[102] == pytest.approx(5.0)

    # 流水与整单明细平齐（20 == 20）时，各单如实认领 10 件
    alloc_ok = allocate_merged_outbound_inventory({101: 10.0, 102: 10.0}, net_out_qty=20.0, doc_mat_total=20.0)
    assert alloc_ok == {101: 10.0, 102: 10.0}
    # 边界输入：空认领返回空字典
    assert allocate_merged_outbound_inventory({}, net_out_qty=10.0, doc_mat_total=10.0) == {}


def test_evaluate_reconciliation_inventory_check():
    diff_fail, ok_fail = evaluate_reconciliation_inventory_check(10.0, 5.0, enforce_inventory_check=True)
    assert diff_fail == pytest.approx(5.0) and ok_fail is False
    _, ok_pass = evaluate_reconciliation_inventory_check(10.0, 10.0, enforce_inventory_check=True)
    assert ok_pass is True
    # 边界/异常输入：None / NaN 在强制校验下必判 False
    assert evaluate_reconciliation_inventory_check(None, 5.0, enforce_inventory_check=True) == (None, False)
    assert evaluate_reconciliation_inventory_check(float('nan'), 5.0, enforce_inventory_check=True) == (None, False)


def test_filter_sales_items_by_material_keyword():
    class _Mat:
        def __init__(self, code, name):
            self.code, self.name = code, name

    class _Item:
        def __init__(self, code, name):
            self.material = _Mat(code, name) if code is not None else None

    items = [_Item('M-001', '深沟球轴承'), _Item('M-002', '六角螺母'), _Item(None, None)]
    matched = filter_sales_items_by_material_keyword(items, 'm-001')
    assert [i.material.code for i in matched] == ['M-001']
    matched_name = filter_sales_items_by_material_keyword(items, '螺母')
    assert [i.material.code for i in matched_name] == ['M-002']
    assert filter_sales_items_by_material_keyword(items, 'NO-SUCH-MAT') == []


def test_contract_sales_templates_price_switch_menu_and_export_reuse():
    # 1. 侧边栏销售管理菜单补挂销售趋势分析
    base_html = (APP_DIR / 'templates' / 'base.html').read_text(encoding='utf-8')
    assert 'href="/sales/trend_report"' in base_html

    # 2. 6 张销售报表模板全部移除误导性的「全部仓库」选项，并响应价格维度开关
    for tpl_name in (
        'sales_report.html',
        'sales_outflow_report.html',
        'sales_trend_report.html',
        'sales_execution_report.html',
        'sales_price_analysis.html',
        'sales_reconciliation_report.html',
    ):
        html = (APP_DIR / 'templates' / tpl_name).read_text(encoding='utf-8')
        assert '>全部仓库</option>' not in html, f'{tpl_name} 仍含虚假「全部仓库」选项'
        assert '默认仓库（必选仓库）' in html, f'{tpl_name} 缺少必选仓库选项文案'

    recon_html = (APP_DIR / 'templates' / 'sales_reconciliation_report.html').read_text(encoding='utf-8')
    assert '库存流水' in recon_html and '流水差异' in recon_html
    assert '不一致（库存流水差异）' in recon_html
    assert 'price_dimension_enabled' in recon_html

    for tpl_name in ('sales_report.html', 'sales_outflow_report.html', 'sales_trend_report.html', 'sales_execution_report.html'):
        html = (APP_DIR / 'templates' / tpl_name).read_text(encoding='utf-8')
        assert 'price_dimension_enabled' in html, f'{tpl_name} 未接入 price_dimension_enabled'

    # 3. 导出路由统一复用 context，消灭网页/导出双轨分裂
    sales_py = (APP_DIR / 'routes' / 'sales.py').read_text(encoding='utf-8')
    for fn_name, ctx_name in (
        ('export_sales_reconciliation_report', 'sales_reconciliation_context'),
        ('export_sales_trend_report', 'sales_trend_context'),
        ('export_sales_execution_report', 'sales_execution_context'),
        ('export_sales_price_analysis', 'sales_price_context'),
    ):
        idx = sales_py.index(f'def {fn_name}(')
        next_idx = sales_py.find('\n    @app.route(', idx + 1)
        body = sales_py[idx:next_idx if next_idx > 0 else len(sales_py)]
        assert ctx_name in body, f'{fn_name} 未复用 {ctx_name}'


# ==================== Part B：隔离 Flask + 内存 SQLite 端到端回归 ====================

_IS_LINUX_ISOLATED = (
    os.name != 'nt'
    and os.environ.get('DATABASE_URL') == 'sqlite:///:memory:'
    and os.environ.get('WMS_DATABASE_URI') == 'sqlite:///:memory:'
)


def _import_isolated_app():
    from scripts.verify_db_guard import require_isolated_test_runtime
    require_isolated_test_runtime()
    import app as w
    w.app.config['TESTING'] = True
    w.app.config['WTF_CSRF_ENABLED'] = False
    with w.app.app_context():
        assert str(w.db.engine.url) == 'sqlite:///:memory:'
    return w


def _login_client(w, username='b4-admin', password='TestPassword!123'):
    client = w.app.test_client()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code == 302, resp.get_data(as_text=True)[:300]
    return client


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 端到端集成测试仅在 Linux 隔离内存库 CI 中执行')
class TestBatch4SalesReportsEndToEnd:

    def _seed_base(self, w):
        from werkzeug.security import generate_password_hash
        with w.app.app_context():
            w.db.session.remove()
            w.db.drop_all()
            w.db.create_all()
            u = w.User(
                username='b4-admin', role='admin',
                password_hash=generate_password_hash('TestPassword!123', method='pbkdf2:sha256:1000'),
                must_change_password=False,
            )
            wh = w.Warehouse(code='B4-W1', name='销售主仓', status='active', is_default=True)
            unit = w.Unit(code='PCS', name='件')
            unit2 = w.Unit(code='BOX', name='箱')
            cat = w.MaterialCategory(code='B4-C1', name='成品')
            cust = w.Customer(code='B4-CU1', name='大客户甲')
            emp = w.Employee(code='B4-E1', name='业务员张')
            w.db.session.add_all([u, wh, unit, unit2, cat, cust, emp])
            w.db.session.flush()
            m1 = w.Material(code='B4-M1', name='精密轴承', spec='6204', unit_id=unit.id, category_id=cat.id, stock=100, price=100)
            m2 = w.Material(code='B4-M2', name='包装箱', spec='XL', unit_id=unit2.id, category_id=cat.id, stock=50, price=20)
            w.db.session.add_all([m1, m2])
            w.db.session.flush()
            w.db.session.add_all([
                w.StockTransaction(material_id=m1.id, warehouse_id=wh.id, location=wh.name, quantity=100, transaction_type='opening', reference_type='opening_stock', reference_id=1),
                w.StockTransaction(material_id=m2.id, warehouse_id=wh.id, location=wh.name, quantity=50, transaction_type='opening', reference_type='opening_stock', reference_id=2),
            ])
            w.set_system_setting('price_dimension_enabled', '1')
            w.set_system_setting('location_management_enabled', '0')
            w.db.session.commit()
            return dict(u=u.id, wh=wh.id, wh_name=wh.name, wh_code=wh.code, cust=cust.id, cust_name=cust.name, emp=emp.id, m1=m1.id, m2=m2.id)

    def test_e2e_dashboard_and_exceptions_exclude_draft_closed_and_detect_cumulative_shortage(self):
        w = _import_isolated_app()
        ids = self._seed_base(w)
        today = date.today()
        past = today - timedelta(days=5)
        with w.app.app_context():
            # 1. 草稿单（交期已过）：绝不可计入本月订单、逾期或待发
            so_draft = w.SalesOrder(
                order_no='B4-SO-DRAFT', date=today, delivery_date=past, customer_id=ids['cust'],
                warehouse_id=ids['wh'], warehouse=ids['wh_name'], status='draft', shipment_status='pending',
                total_amount=9999, untaxed_amount=9999, tax_amount=0, shipped_amount=0, remaining_amount=9999,
                operator_id=ids['u'],
            )
            # 2. 已结案尾差单（交期已过，shipment_status='partial'）：绝不可计入逾期或待发
            so_closed = w.SalesOrder(
                order_no='B4-SO-CLOSED', date=today, delivery_date=past, customer_id=ids['cust'],
                warehouse_id=ids['wh'], warehouse=ids['wh_name'], status='closed', shipment_status='partial',
                total_amount=500, untaxed_amount=500, tax_amount=0, shipped_amount=400, remaining_amount=100,
                operator_id=ids['u'],
            )
            # 3. 两张已确认未发完单：单1 待发 60（原 100 已发 40，余额 6000 非整单 10000），单2 待发 60（余额 6000）
            # 本仓现存 100 -> 单1 够，单2 叠加需求 120 > 100 必报叠加缺货！
            so1 = w.SalesOrder(
                order_no='B4-SO-OPEN1', date=today, delivery_date=today + timedelta(days=1), customer_id=ids['cust'],
                warehouse_id=ids['wh'], warehouse=ids['wh_name'], status='confirmed', shipment_status='partial',
                total_amount=10000, untaxed_amount=10000, tax_amount=0, shipped_amount=4000, remaining_amount=6000,
                operator_id=ids['u'],
            )
            so2 = w.SalesOrder(
                order_no='B4-SO-OPEN2', date=today, delivery_date=today + timedelta(days=2), customer_id=ids['cust'],
                warehouse_id=ids['wh'], warehouse=ids['wh_name'], status='confirmed', shipment_status='pending',
                total_amount=6000, untaxed_amount=6000, tax_amount=0, shipped_amount=0, remaining_amount=6000,
                operator_id=ids['u'],
            )
            w.db.session.add_all([so_draft, so_closed, so1, so2])
            w.db.session.flush()
            w.db.session.add_all([
                w.SalesOrderItem(sales_order_id=so_draft.id, material_id=ids['m1'], quantity=99, shipped_quantity=0, price=100, amount=9900),
                w.SalesOrderItem(sales_order_id=so_closed.id, material_id=ids['m1'], quantity=5, shipped_quantity=4, price=100, amount=500),
                w.SalesOrderItem(sales_order_id=so1.id, material_id=ids['m1'], quantity=100, shipped_quantity=40, price=100, amount=10000),
                w.SalesOrderItem(sales_order_id=so2.id, material_id=ids['m1'], quantity=60, shipped_quantity=0, price=100, amount=6000),
            ])
            # 4. 本月销售退货入库 ¥500
            ret = w.InOrder(
                order_no='B4-SR-1', date=today, business_type='销售退货入库', warehouse=ids['wh_name'],
                customer_id=ids['cust'], status='completed', total_amount=500, operator_id=ids['u'],
            )
            w.db.session.add(ret)
            w.db.session.flush()
            w.db.session.add(w.InOrderItem(in_order_id=ret.id, material_id=ids['m1'], quantity=5, price=100, amount=500))
            shipment = w.OutOrder(order_no='B4-SR-SOURCE', date=today, business_type='销售出库',
                                  warehouse=ids['wh_name'], source_sales_order_id=so1.id, status='completed')
            w.db.session.add(shipment)
            w.db.session.flush()
            w.db.session.add(w.OutOrderItem(out_order_id=shipment.id, material_id=ids['m1'],
                                            quantity=40, price=100, amount=4000))
            from tests.synthetic_sales_return import associate_return

            associate_return(w, ret, shipment, actor_id=ids['u'], sale_line=so1.items[0])
            w.db.session.commit()

        client = _login_client(w)
        dash = client.get('/sales/dashboard').get_data(as_text=True)
        # 逾期订单必为 0（草稿与结案均被排除）
        assert '待发余额 ¥12000.00' in dash  # 6000 + 6000，而非整单 16000
        assert '本月已完成退货 ¥500.00' in dash
        assert '叠加缺货 累计120.0' in dash
        assert 'B4-SO-OPEN2' in dash

        exc = client.get('/sales/exceptions').get_data(as_text=True)
        assert 'B4-SO-DRAFT' not in exc
        assert 'B4-SO-CLOSED' not in exc
        assert '多单累计待发 120' in exc

    def test_e2e_reconciliation_enforces_inventory_txn_and_merged_allocation(self):
        from openpyxl import load_workbook
        w = _import_isolated_app()
        ids = self._seed_base(w)
        today = date.today()
        with w.app.app_context():
            so1 = w.SalesOrder(
                order_no='B4-REC-1', date=today, customer_id=ids['cust'], warehouse_id=ids['wh'],
                warehouse=ids['wh_name'], status='confirmed', shipment_status='shipped',
                total_amount=1000, untaxed_amount=1000, tax_amount=0, shipped_amount=1000, operator_id=ids['u'],
            )
            so2 = w.SalesOrder(
                order_no='B4-REC-2', date=today, customer_id=ids['cust'], warehouse_id=ids['wh'],
                warehouse=ids['wh_name'], status='confirmed', shipment_status='shipped',
                total_amount=1000, untaxed_amount=1000, tax_amount=0, shipped_amount=1000, operator_id=ids['u'],
            )
            w.db.session.add_all([so1, so2])
            w.db.session.flush()
            si1 = w.SalesOrderItem(sales_order_id=so1.id, material_id=ids['m1'], quantity=10, shipped_quantity=10, price=100, amount=1000)
            si2 = w.SalesOrderItem(sales_order_id=so2.id, material_id=ids['m1'], quantity=10, shipped_quantity=10, price=100, amount=1000)
            w.db.session.add_all([si1, si2])
            w.db.session.flush()
            oo = w.OutOrder(
                order_no='B4-MERGED-OUT', date=today, business_type='销售出库', warehouse=ids['wh_name'],
                customer=ids['cust_name'], status='completed', total_amount=2000, operator_id=ids['u'],
            )
            w.db.session.add(oo)
            w.db.session.flush()
            w.db.session.add_all([
                w.OutOrderItem(out_order_id=oo.id, material_id=ids['m1'], source_sales_order_item_id=si1.id, quantity=10, price=100, amount=1000),
                w.OutOrderItem(out_order_id=oo.id, material_id=ids['m1'], source_sales_order_item_id=si2.id, quantity=10, price=100, amount=1000),
                # 故意只落 10 件流水（少记 10 件）！旧代码两单各认领 10 件双双亮绿灯！
                w.StockTransaction(material_id=ids['m1'], warehouse_id=ids['wh'], location=ids['wh_name'], quantity=-10, transaction_type='out', reference_type='out_order', reference_id=oo.id),
            ])
            w.db.session.commit()
            oo_id = oo.id

        client = _login_client(w)
        # 流水不足：页面、导出、打印预览全部必须判定不一致（库存流水差异）
        page_html = client.get(f"/sales/reconciliation?warehouse_id={ids['wh']}").get_data(as_text=True)
        assert '不一致（库存流水差异）' in page_html

        exp = client.get(f"/sales/reconciliation/export?warehouse_id={ids['wh']}")
        wb = load_workbook(io.BytesIO(exp.data), data_only=True)
        rows = {r[0]: r for r in list(wb.active.iter_rows(values_only=True))[1:]}
        assert rows['B4-REC-1'][5] == '不一致（库存流水差异）'
        assert rows['B4-REC-2'][5] == '不一致（库存流水差异）'

        prev_html = client.get(f"/sales/reconciliation/print_preview?warehouse_id={ids['wh']}").get_data(as_text=True)
        assert '不一致（库存流水差异）' in prev_html

        # 补齐另外 10 件流水后，三端全部恢复通过
        with w.app.app_context():
            w.db.session.add(w.StockTransaction(
                material_id=ids['m1'], warehouse_id=ids['wh'], location=ids['wh_name'],
                quantity=-10, transaction_type='out', reference_type='out_order', reference_id=oo_id,
            ))
            w.db.session.commit()

        exp_ok = client.get(f"/sales/reconciliation/export?warehouse_id={ids['wh']}")
        wb_ok = load_workbook(io.BytesIO(exp_ok.data), data_only=True)
        rows_ok = {r[0]: r for r in list(wb_ok.active.iter_rows(values_only=True))[1:]}
        assert rows_ok['B4-REC-1'][5] == '通过'
        assert rows_ok['B4-REC-2'][5] == '通过'

    def test_e2e_execution_and_price_analysis_material_filter_and_parity(self):
        from openpyxl import load_workbook
        w = _import_isolated_app()
        ids = self._seed_base(w)
        today = date.today()
        with w.app.app_context():
            # 同单含物料1（10件@¥100=1000）+ 物料2（50件@¥20=1000）+ 物料1零价赠品行（5件@¥0）
            so1 = w.SalesOrder(
                order_no='B4-EX-1', date=today, customer_id=ids['cust'], warehouse_id=ids['wh'],
                warehouse=ids['wh_name'], status='confirmed', shipment_status='partial',
                total_amount=2000, untaxed_amount=2000, tax_amount=0, shipped_amount=500, operator_id=ids['u'],
            )
            # 单2：物料1 1件@¥1000（用于拉出加权均价 vs 算术均价差异）
            so2 = w.SalesOrder(
                order_no='B4-EX-2', date=today, customer_id=ids['cust'], warehouse_id=ids['wh'],
                warehouse=ids['wh_name'], status='closed', shipment_status='partial',
                total_amount=1000, untaxed_amount=1000, tax_amount=0, shipped_amount=0, operator_id=ids['u'],
            )
            # 单3：零价样品单已发完
            so3 = w.SalesOrder(
                order_no='B4-EX-ZERO', date=today, customer_id=ids['cust'], warehouse_id=ids['wh'],
                warehouse=ids['wh_name'], status='confirmed', shipment_status='shipped',
                total_amount=0, untaxed_amount=0, tax_amount=0, shipped_amount=0, operator_id=ids['u'],
            )
            w.db.session.add_all([so1, so2, so3])
            w.db.session.flush()
            w.db.session.add_all([
                w.SalesOrderItem(sales_order_id=so1.id, material_id=ids['m1'], quantity=10, shipped_quantity=5, price=100, amount=1000, tax_included_amount=1000, tax_rate=0),
                w.SalesOrderItem(sales_order_id=so1.id, material_id=ids['m1'], quantity=5, shipped_quantity=0, price=0, amount=0, tax_included_amount=0, tax_rate=0),
                w.SalesOrderItem(sales_order_id=so1.id, material_id=ids['m2'], quantity=50, shipped_quantity=0, price=20, amount=1000, tax_included_amount=1000, tax_rate=0),
                w.SalesOrderItem(sales_order_id=so2.id, material_id=ids['m1'], quantity=1, shipped_quantity=0, price=1000, amount=1000, tax_included_amount=1000, tax_rate=0),
                w.SalesOrderItem(sales_order_id=so3.id, material_id=ids['m2'], quantity=4, shipped_quantity=4, price=0, amount=0, tax_included_amount=0, tax_rate=0),
            ])
            w.db.session.commit()

        client = _login_client(w)
        # 1. 销售执行报表按 B4-M1 筛选：B4-EX-1 仅统计物料1的 15 件 / ¥1000，绝不带入物料2 的 50 件 / ¥1000
        exp_ex = client.get(f"/sales/execution_report/export?warehouse_id={ids['wh']}&material_code=B4-M1")
        wb_ex = load_workbook(io.BytesIO(exp_ex.data), data_only=True)
        ex_rows = {r[0]: r for r in list(wb_ex.active.iter_rows(values_only=True))[1:]}
        assert ex_rows['B4-EX-1'][6] == 15  # 10 + 5，不含 M2 的 50
        assert ex_rows['B4-EX-1'][9] == 1000  # 不含 M2 的 1000
        assert ex_rows['B4-EX-2'][8] == 0 and ex_rows['B4-EX-2'][11] == 0  # closed 结案单待发数量/金额清零

        # 零价样品单执行率必为 100%
        exp_zero = client.get(f"/sales/execution_report/export?warehouse_id={ids['wh']}&material_code=B4-M2")
        wb_zero = load_workbook(io.BytesIO(exp_zero.data), data_only=True)
        z_rows = {r[0]: r for r in list(wb_zero.active.iter_rows(values_only=True))[1:]}
        assert z_rows['B4-EX-ZERO'][12] == 100

        # 2. 销售价格分析按 B4-M1 筛选：不带入 B4-M2，网页与导出均价一致为加权均价 2000/11=181.82，最低价为 100（非 0）
        exp_pa = client.get(f"/sales/price_analysis/export?warehouse_id={ids['wh']}&material_code=B4-M1")
        wb_pa = load_workbook(io.BytesIO(exp_pa.data), data_only=True)
        pa_rows = list(wb_pa.active.iter_rows(values_only=True))[1:]
        assert len(pa_rows) == 1
        assert pa_rows[0][0] == 'B4-M1'
        assert pa_rows[0][6] == 181.82  # 加权均价 2000 / 11
        assert pa_rows[0][7] == 100     # 排除 0 价赠品
        assert pa_rows[0][8] == 1000

    def test_e2e_outflow_trend_export_parity_and_price_switch_masking(self):
        from openpyxl import load_workbook
        w = _import_isolated_app()
        ids = self._seed_base(w)
        today = date.today()
        # 构造当前月与 2 个月前（中间空 1 个月）+ 未来 1 个月日期
        m0 = today.replace(day=1)
        m_prev2_y = m0.year if m0.month > 2 else m0.year - 1
        m_prev2_m = m0.month - 2 if m0.month > 2 else m0.month + 10
        two_months_ago = date(m_prev2_y, m_prev2_m, 15)
        future_day = today + timedelta(days=40)

        with w.app.app_context():
            so_curr = w.SalesOrder(
                order_no='B4-TR-CURR', date=today, customer_id=ids['cust'], warehouse_id=ids['wh'],
                warehouse=ids['wh_name'], contract_no='HT-888', project_name='华南冷库',
                status='confirmed', shipment_status='shipped',
                total_amount=500, untaxed_amount=500, tax_amount=0, shipped_amount=500, operator_id=ids['u'],
            )
            so_old = w.SalesOrder(
                order_no='B4-TR-OLD', date=two_months_ago, customer_id=ids['cust'], warehouse_id=ids['wh'],
                warehouse=ids['wh_name'], status='confirmed', shipment_status='shipped',
                total_amount=200, untaxed_amount=200, tax_amount=0, shipped_amount=200, operator_id=ids['u'],
            )
            so_draft = w.SalesOrder(
                order_no='B4-TR-DRAFT', date=today, customer_id=ids['cust'], warehouse_id=ids['wh'],
                warehouse=ids['wh_name'], status='draft', shipment_status='pending',
                total_amount=8888, untaxed_amount=8888, tax_amount=0, shipped_amount=0, operator_id=ids['u'],
            )
            so_future = w.SalesOrder(
                order_no='B4-TR-FUTURE', date=future_day, customer_id=ids['cust'], warehouse_id=ids['wh'],
                warehouse=ids['wh_name'], status='confirmed', shipment_status='pending',
                total_amount=7777, untaxed_amount=7777, tax_amount=0, shipped_amount=0, operator_id=ids['u'],
            )
            w.db.session.add_all([so_curr, so_old, so_draft, so_future])
            w.db.session.flush()
            si_curr = w.SalesOrderItem(sales_order_id=so_curr.id, material_id=ids['m1'], quantity=5, shipped_quantity=5, price=100, amount=500, tax_rate=0)
            w.db.session.add(si_curr)
            w.db.session.flush()
            # 跨单行级关联已完成销售出库（无单头 source_sales_order_id，且税率 0%）+ 一张草稿销售出库
            oo_done = w.OutOrder(
                order_no='B4-OUT-DONE', date=today, business_type='销售出库', warehouse=ids['wh_code'],
                customer=ids['cust_name'], status='completed', total_amount=500, operator_id=ids['u'],
            )
            oo_draft = w.OutOrder(
                order_no='B4-OUT-DRAFT', date=today, business_type='销售出库', warehouse=ids['wh_name'],
                customer=ids['cust_name'], status='pending', total_amount=999, operator_id=ids['u'],
            )
            w.db.session.add_all([oo_done, oo_draft])
            w.db.session.flush()
            w.db.session.add_all([
                w.OutOrderItem(out_order_id=oo_done.id, material_id=ids['m1'], source_sales_order_item_id=si_curr.id, quantity=5, price=100, amount=500),
                w.OutOrderItem(out_order_id=oo_draft.id, material_id=ids['m1'], quantity=9, price=111, amount=999),
            ])
            # 同期销售退货入库 ¥100
            ret = w.InOrder(
                order_no='B4-TR-RET', date=today, business_type='销售退货入库', warehouse=ids['wh_name'],
                customer_id=ids['cust'], status='completed', total_amount=100, operator_id=ids['u'],
            )
            w.db.session.add(ret)
            w.db.session.flush()
            w.db.session.add(w.InOrderItem(in_order_id=ret.id, material_id=ids['m1'], quantity=1, price=100, amount=100))
            from tests.synthetic_sales_return import associate_return

            associate_return(w, ret, oo_done, actor_id=ids['u'], sale_line=si_curr, contract='HT-888', project='华南冷库')
            w.db.session.commit()

        client = _login_client(w)
        # 1. 销售出库明细导出：默认排除草稿 B4-OUT-DRAFT，匹配历史仓库编码 B4-W1，保留行级 0% 税率与合同/工程字段
        exp_of = client.get(f"/sales/outflow_report/export?warehouse_id={ids['wh']}")
        wb_of = load_workbook(io.BytesIO(exp_of.data), data_only=True)
        of_rows = list(wb_of.active.iter_rows(values_only=True))[1:]
        assert len(of_rows) == 1
        assert of_rows[0][1] == 'B4-OUT-DONE'
        assert of_rows[0][3] == 'HT-888' and of_rows[0][4] == '华南冷库'
        assert of_rows[0][12] == 0 and of_rows[0][13] == 500 and of_rows[0][14] == 0

        # 2. 销售趋势导出：排除草稿 8888 与未来单 7777；跳空月环比为空（非 +150%）；带出退货 100 与净额 400
        exp_tr = client.get(f"/sales/trend_report/export?warehouse_id={ids['wh']}&months=6")
        wb_tr = load_workbook(io.BytesIO(exp_tr.data), data_only=True)
        tr_rows = {r[0]: r for r in list(wb_tr.active.iter_rows(values_only=True))[1:]}
        curr_ym = today.strftime('%Y-%m')
        assert len(tr_rows) == 2
        assert tr_rows[curr_ym][6] == 500
        assert tr_rows[curr_ym][8] in ('', None)  # 空月中断不可误算环比
        assert tr_rows[curr_ym][9] == 100  # 退货金额
        assert tr_rows[curr_ym][10] == 400  # 净销售额

        # 3. 关闭价格维度开关后，销售 5 张 HTML 报表与对账导出全部不泄露金额
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '0')
            w.db.session.commit()

        for url in (
            f"/sales/report?warehouse_id={ids['wh']}",
            f"/sales/outflow_report?warehouse_id={ids['wh']}",
            f"/sales/trend_report?warehouse_id={ids['wh']}&months=6",
            f"/sales/execution_report?warehouse_id={ids['wh']}",
            f"/sales/reconciliation?warehouse_id={ids['wh']}",
        ):
            html = client.get(url).get_data(as_text=True)
            assert '500.00' not in html, f'price_dimension_enabled=0 泄露于 {url}'

        # 模板打印 Excel 在关闭价格维度时也不泄露金额
        exp_rec_print = client.get(f"/sales/reconciliation/print_excel?warehouse_id={ids['wh']}")
        assert exp_rec_print.status_code == 200
        wb_rm = load_workbook(io.BytesIO(exp_rec_print.data), data_only=True)
        flat = ' '.join(str(v) for row in wb_rm.active.iter_rows(values_only=True) for v in row if v is not None)
        assert '金额差异' not in flat
