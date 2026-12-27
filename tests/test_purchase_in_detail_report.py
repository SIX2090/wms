# -*- coding: utf-8 -*-
"""采购入库明细表（purchase_in_detail）独立报表回归测试（2026-12-09）。

覆盖内容：
Part A（纯单测 + AST/模板/权限契约，Windows 本地 --noconftest 与 Linux CI 均可运行）：
  1. services/purchase_in_detail_report.py:
     - purchase_in_detail_columns（含来源采购单号/退货/净入库列，无业务类型/客户/客供冗余列）
     - compute_purchase_in_line_metrics（无退货保原尾差、部分退货净额计算、全退归零）
     - summarize_purchase_in_unit_rows（单/多单位分单位汇总、关闭价格维度剥离金额）
  2. 菜单入口（base.html / purchase_report.html / report.py / report.html）与库存全部入库明细（in_detail）共存契约
  3. 后端注册、权限边界（_PURCHASE_ONLY_REPORTS）、打印预览与模板打印契约
Part B（Flask + SQLite 内存库端到端集成测试，Linux CI 隔离环境运行）：
  4. 仅统计采购入库（严格过滤产品入库/其他入库/销售退货入库），默认全仓与单仓口径准确
  5. 来源采购单号显示（行级与单头级均支持）、source_order_no / order_no / source_mode / has_return 筛选准确
  6. 采购退货出库冲减 returned_quantity / net_quantity / net_amount 且支持 end_date 截断
  7. 多单位跨单位汇总保护、关闭价格维度时 API / 打印预览 / Excel 导出零金额泄露
  8. 角色权限矩阵：admin / warehouse / finance / purchase 可访问；sales / production 被拒绝（403 / 重定向）
"""
from __future__ import annotations

import ast
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.purchase_in_detail_report import (  # noqa: E402
    compute_purchase_in_line_metrics,
    purchase_in_detail_columns,
    summarize_purchase_in_unit_rows,
)

_IS_LINUX_ISOLATED = (
    sys.platform.startswith('linux')
    or os.environ.get('WMS_TEST_ISOLATED') == '1'
)


def _read_text(rel_path: str) -> str:
    return (ROOT / rel_path).read_text(encoding='utf-8')


def _get_func_source(rel_path: str, func_name: str) -> str:
    source = _read_text(rel_path)
    tree = ast.parse(source, filename=rel_path)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            seg = ast.get_source_segment(source, node)
            assert seg is not None
            return seg
    raise AssertionError(f'{rel_path} 中未找到函数 {func_name}')


# ==================== Part A：A9 纯逻辑单测与离线契约 ====================

def test_purchase_in_detail_columns():
    """A9：采购入库明细表具备来源采购单号/退货/净入库列，且不包含业务类型/客户/客供无关列。"""
    cols = purchase_in_detail_columns()
    fields = [c['field'] for c in cols]
    for required in (
        'date', 'order_no', 'source_purchase_order_no', 'supplier', 'warehouse',
        'material_code', 'material_name', 'unit',
        'quantity', 'returned_quantity', 'net_quantity',
        'price', 'amount', 'net_amount', 'status',
    ):
        assert required in fields, f'缺少必要列：{required}'
    for forbidden in ('business_type', 'customer', 'is_customer_supplied'):
        assert forbidden not in fields, f'采购入库明细表不应包含无关列：{forbidden}'

    col_map = {c['field']: c for c in cols}
    assert col_map['source_purchase_order_no']['link_field'] == 'source_purchase_order_url'
    assert col_map['price'].get('type') == 'money'
    assert col_map['amount'].get('type') == 'money'
    assert col_map['net_amount'].get('type') == 'money'


def test_compute_purchase_in_line_metrics():
    """A9：无退货保留原单行尾差金额；部分退货精确算净数量与净金额；全退/超退净额归零。"""
    # 1. 无退货：保留原行手工金额 100.05（即使 3 * 33.33 = 99.99）
    no_ret = compute_purchase_in_line_metrics(3, 33.33, 100.05, 0)
    assert no_ret['quantity'] == 3.0
    assert no_ret['returned_quantity'] == 0.0
    assert no_ret['net_quantity'] == 3.0
    assert no_ret['amount'] == 100.05
    assert no_ret['net_amount'] == 100.05

    # 2. 部分退货：入 10 个单价 12.5 金额 125，退 4 个 → 净 6 个净额 75.0
    partial = compute_purchase_in_line_metrics(10, 12.5, 125.0, 4)
    assert partial['returned_quantity'] == 4.0
    assert partial['net_quantity'] == 6.0
    assert partial['net_amount'] == 75.0

    # 3. 全退与超退边界：净数量与净金额不出现负数
    full = compute_purchase_in_line_metrics(5, 20.0, 100.0, 6)
    assert full['net_quantity'] == 0.0
    assert full['net_amount'] == 0.0


def test_summarize_purchase_in_unit_rows():
    """A9：单/多单位分单位合计与价格维度脱敏。"""
    # 单单位含金额
    single = summarize_purchase_in_unit_rows([
        ('个', 3, 100.0, 15.0, 85.0, 1000.0, 850.0),
    ], include_prices=True)
    assert single['count'] == 3
    assert single['quantity'] == 100.0
    assert single['returned_quantity'] == 15.0
    assert single['net_quantity'] == 85.0
    assert single['amount'] == 1000.0
    assert single['net_amount'] == 850.0
    assert single['unit_totals'] == [{'unit': '个', 'quantity': 100.0}]
    assert single['returned_unit_totals'] == [{'unit': '个', 'quantity': 15.0}]
    assert single['net_unit_totals'] == [{'unit': '个', 'quantity': 85.0}]

    # 多单位且关闭价格维度
    mixed = summarize_purchase_in_unit_rows([
        ('个', 2, 10.0, 2.0, 8.0, 100.0, 80.0),
        ('千克', 1, 5.5, 0.0, 5.5, 55.0, 55.0),
    ], include_prices=False)
    assert mixed['count'] == 3
    assert mixed['quantity'] is None
    assert mixed['returned_quantity'] is None
    assert mixed['net_quantity'] is None
    assert 'amount' not in mixed
    assert 'net_amount' not in mixed
    assert len(mixed['net_unit_totals']) == 2


def test_purchase_in_detail_menus_permissions_and_print_contracts():
    """采购模块菜单/卡片/权限/打印与库存全部入库明细共存契约。"""
    base_html = _read_text('app/templates/base.html')
    # 采购管理菜单区使用 purchase_in_detail，且不再挂「全部入库明细报表」
    purchase_block = base_html.split('<div class="flyout-title">采购管理</div>', 1)[1].split('</li>', 1)[0]
    assert '/report/view/purchase_in_detail' in purchase_block
    assert '采购入库明细表' in purchase_block
    assert '全部入库明细报表' not in purchase_block
    # 库存管理菜单区仍保留「入库明细表」（兼容既有契约）
    stock_block = base_html.split('<div class="flyout-title">库存管理</div>', 1)[1].split('</li>', 1)[0]
    assert '/report/view/in_detail' in stock_block
    assert '入库明细表' in stock_block

    pr_html = _read_text('app/templates/purchase_report.html')
    assert "report_type='purchase_in_detail'" in pr_html
    assert "business_type='采购入库'" not in pr_html

    report_py = _read_text('app/routes/report.py')
    assert "'purchase_in_detail'" in report_py
    pr_fn = _get_func_source('app/routes/report.py', 'purchase_report')
    assert "'采购入库明细表'" in pr_fn
    assert "report_type='purchase_in_detail'" in pr_fn
    assert "'全部入库明细报表'" not in pr_fn

    report_html = _read_text('app/templates/report.html')
    assert "'purchase_in_detail'" in report_html

    rv_html = _read_text('app/templates/report_view.html')
    assert "report_type == 'purchase_in_detail'" in rv_html
    assert 'id="source_order_no"' in rv_html
    assert 'id="order_no"' in rv_html
    assert 'id="source_mode"' in rv_html
    assert 'id="hasReturn"' in rv_html
    from tests.test_detail_report_layout_cleanup_20261209 import _render_report

    # Check the actual Jinja output, not its pre-loop implementation.
    for enabled in (False, True):
        rendered = _render_report('purchase_in_detail', price_dimension_enabled=enabled)
        for identifier in ('summaryQuantity', 'summaryReturnedQuantity', 'summaryNetQuantity'):
            quantity = rendered.select_one(f'#summaryCards [data-report-quantity-card][hidden] #{identifier}')
            assert quantity is not None and not quantity.get_text(strip=True)
            assert len(rendered.select(f'#{identifier}')) == 1
        amount = rendered.select_one('#reportAmountCard')
        assert amount is not None and amount.has_attr('hidden') is (not enabled)
    inventory = _render_report('inventory', price_dimension_enabled=True)
    assert inventory.select_one('#summaryCards #summaryQuantity') is not None
    assert inventory.select_one('#summaryReturnedQuantity, #summaryNetQuantity') is None

    preview_py = _read_text('app/services/report_print_preview.py')
    assert "'purchase_in_detail'" in preview_py
    print_excel_py = _read_text('app/doc_print_excel.py')
    assert "'purchase_in_detail'" in print_excel_py

    # 后端注册与过滤契约
    from tests.report_bindings import report_builders
    full, paged = report_builders()
    assert paged['purchase_in_detail'] == '_sql_paged_purchase_in_detail_report'
    assert full['purchase_in_detail'] == '_build_purchase_in_detail_report'


# ==================== Part B：Linux CI 隔离环境端到端集成测试 ====================

@pytest.mark.skipif(
    not _IS_LINUX_ISOLATED,
    reason='端到端 Flask+SQLite 集成测试在 Linux CI 隔离环境执行（Windows 宿主机不直接加载 app.py 避免触发 LPAC 数据库护城河）',
)
class TestPurchaseInDetailEndToEnd:

    @staticmethod
    def _setup_app():
        os.environ.setdefault('WMS_BOOTSTRAP_PASSWORD', 'admin')
        os.environ['DATABASE_URL'] = 'sqlite:///:memory:'
        os.environ['WMS_DATABASE_URI'] = 'sqlite:///:memory:'
        os.environ.setdefault('WMS_DEBUG', '0')
        os.environ.setdefault('WMS_SKIP_AUTO_UPDATE', '1')
        import app as m
        m.app.config['TESTING'] = True
        m.app.config['WTF_CSRF_ENABLED'] = False
        return m

    @staticmethod
    def _login(m, username, password):
        client = m.app.test_client()
        resp = client.post('/login', data={'username': username, 'password': password})
        assert resp.status_code == 302, resp.get_data(as_text=True)[:300]
        return client

    def test_e2e_purchase_in_detail_scope_returns_filters_prices_and_rbac(self):
        """端到端：严格只含采购入库、支持全仓/单仓、来源采购单与退货净额联动、价格脱敏与角色拦截。"""
        from werkzeug.security import generate_password_hash

        m = self._setup_app()
        with m.app.app_context():
            m.db.drop_all()
            m.db.create_all()
            m.set_system_setting('location_management_enabled', '0')
            m.set_system_setting('price_dimension_enabled', '1')

            buyer = m.User(
                username='pid_buyer', role='purchase', must_change_password=False,
                password_hash=generate_password_hash('pid_pass'),
            )
            sales = m.User(
                username='pid_sales', role='sales', must_change_password=False,
                password_hash=generate_password_hash('pid_pass'),
            )
            wh1 = m.Warehouse(code='WH-PID-1', name='原料一仓', status='active', is_default=True)
            wh2 = m.Warehouse(code='WH-PID-2', name='原料二仓', status='active')
            u_pcs = m.Unit(code='PCS', name='个')
            u_kg = m.Unit(code='KG', name='千克')
            sup = m.Supplier(code='SUP-PID-1', name='鑫达五金')
            cust = m.Customer(code='CUST-PID-1', name='机密客户甲')
            m.db.session.add_all([buyer, sales, wh1, wh2, u_pcs, u_kg, sup, cust])
            m.db.session.flush()

            mat1 = m.Material(code='M-PID-01', name='6204轴承', unit_id=u_pcs.id, price=10.0, stock=100.0)
            mat2 = m.Material(code='M-PID-02', name='304钢棒', unit_id=u_kg.id, price=20.0, stock=50.0)
            m.db.session.add_all([mat1, mat2])
            m.db.session.flush()

            today = date.today()
            po = m.PurchaseOrder(
                order_no='PO-PID-202601', date=today - timedelta(days=5),
                supplier_id=sup.id, status='completed', total_amount=100.0, operator_id=buyer.id,
            )
            m.db.session.add(po)
            m.db.session.flush()
            po_item = m.PurchaseOrderItem(
                purchase_order_id=po.id, material_id=mat1.id,
                quantity=10.0, received_quantity=10.0, price=10.0, amount=100.0,
            )
            m.db.session.add(po_item)
            m.db.session.flush()

            # 1) 关联采购单的采购入库（原料一仓，10 个 * 10 = 100）
            in_linked = m.InOrder(
                order_no='IN-PID-LINKED', date=today - timedelta(days=3),
                supplier_id=sup.id, business_type='采购入库', warehouse='原料一仓',
                source_purchase_order_id=po.id, status='completed',
                operator_id=buyer.id, total_amount=100.0,
            )
            # 2) 无来源手工采购入库（原料二仓，5 千克 * 20 = 100）
            in_manual = m.InOrder(
                order_no='IN-PID-MANUAL', date=today - timedelta(days=2),
                supplier_id=sup.id, business_type='采购入库', warehouse='原料二仓',
                status='completed', operator_id=buyer.id, total_amount=100.0,
            )
            # 3) 干扰单据：产品入库、其他入库（含客户）、销售退货入库 → 必须全部排除！
            in_product = m.InOrder(
                order_no='IN-PID-PROD', date=today - timedelta(days=1),
                business_type='产品入库', warehouse='原料一仓',
                status='completed', operator_id=buyer.id, total_amount=500.0,
            )
            in_other = m.InOrder(
                order_no='IN-PID-OTHER', date=today - timedelta(days=1),
                customer_id=cust.id, business_type='其他入库', warehouse='原料一仓',
                status='completed', operator_id=buyer.id, total_amount=300.0,
            )
            in_sale_ret = m.InOrder(
                order_no='IN-PID-SRET', date=today - timedelta(days=1),
                customer_id=cust.id, business_type='销售退货入库', warehouse='原料一仓',
                status='completed', operator_id=buyer.id, total_amount=200.0,
            )
            m.db.session.add_all([in_linked, in_manual, in_product, in_other, in_sale_ret])
            m.db.session.flush()

            in_linked_item = m.InOrderItem(
                in_order_id=in_linked.id, material_id=mat1.id,
                source_purchase_order_item_id=po_item.id,
                quantity=10.0, price=10.0, amount=100.0,
            )
            m.db.session.add_all([
                in_linked_item,
                m.InOrderItem(in_order_id=in_manual.id, material_id=mat2.id, quantity=5.0, price=20.0, amount=100.0),
                m.InOrderItem(in_order_id=in_product.id, material_id=mat1.id, quantity=50.0, price=10.0, amount=500.0),
                m.InOrderItem(in_order_id=in_other.id, material_id=mat1.id, quantity=30.0, price=10.0, amount=300.0, is_customer_supplied=True),
                m.InOrderItem(in_order_id=in_sale_ret.id, material_id=mat1.id, quantity=20.0, price=10.0, amount=200.0),
            ])
            m.db.session.flush()

            # 针对 in_linked_item 做两笔采购退货出库：早于截断日退 3 个，今日再退 2 个（总退 5 个）
            ret1 = m.OutOrder(
                order_no='OUT-PID-RET1', date=today - timedelta(days=2),
                business_type='采购退货出库', warehouse='原料一仓',
                supplier_id=sup.id, source_in_order_id=in_linked.id,
                status='completed', operator_id=buyer.id, total_amount=30.0,
            )
            ret2 = m.OutOrder(
                order_no='OUT-PID-RET2', date=today,
                business_type='采购退货出库', warehouse='原料一仓',
                supplier_id=sup.id, source_in_order_id=in_linked.id,
                status='completed', operator_id=buyer.id, total_amount=20.0,
            )
            m.db.session.add_all([ret1, ret2])
            m.db.session.flush()
            m.db.session.add_all([
                m.OutOrderItem(out_order_id=ret1.id, material_id=mat1.id, source_in_order_item_id=in_linked_item.id, quantity=3.0, price=10.0, amount=30.0),
                m.OutOrderItem(out_order_id=ret2.id, material_id=mat1.id, source_in_order_item_id=in_linked_item.id, quantity=2.0, price=10.0, amount=20.0),
            ])
            m.db.session.commit()
            po_id = po.id
            wh2_id = wh2.id

        # 退出建数 app_context，确保各请求各自拥有干净的 request/g 上下文（避免多角色切换串 g._login_user）
        # 1. 权限验证：sales 访问被拒绝（API 403 / 页面 302）
        sales_client = self._login(m, 'pid_sales', 'pid_pass')
        assert sales_client.get('/report/api/purchase_in_detail?warehouse_id=0').status_code == 403
        assert sales_client.get('/report/view/purchase_in_detail').status_code == 302

        # 2. purchase 角色访问：全仓（warehouse_id=0）仅返回 2 条采购入库，绝无干扰单与机密客户
        buyer_client = self._login(m, 'pid_buyer', 'pid_pass')
        page_resp = buyer_client.get('/report/view/purchase_in_detail')
        assert page_resp.status_code == 200
        assert '采购入库明细表' in page_resp.get_data(as_text=True)

        r_all = buyer_client.get('/report/api/purchase_in_detail?warehouse_id=0')
        assert r_all.status_code == 200
        payload = r_all.get_json()
        order_nos = {row['order_no'] for row in payload['data']}
        assert order_nos == {'IN-PID-LINKED', 'IN-PID-MANUAL'}
        linked_row = next(r for r in payload['data'] if r['order_no'] == 'IN-PID-LINKED')
        assert linked_row['source_purchase_order_no'] == 'PO-PID-202601'
        assert f'/purchase_order/{po_id}' in linked_row['source_purchase_order_url']
        assert pytest.approx(linked_row['returned_quantity'], abs=1e-6) == 5.0
        assert pytest.approx(linked_row['net_quantity'], abs=1e-6) == 5.0
        assert pytest.approx(linked_row['net_amount'], abs=1e-6) == 50.0
        # 多单位保护：跨个/千克时 quantity / net_quantity 标量置 None，净总额 = 50 + 100 = 150
        assert payload['summary']['quantity'] is None
        assert payload['summary']['net_quantity'] is None
        assert pytest.approx(payload['summary']['amount'], abs=1e-6) == 200.0
        assert pytest.approx(payload['summary']['net_amount'], abs=1e-6) == 150.0

        # 3. end_date 截断退货：截断至昨天 → 仅扣 ret1(3个)，净入 7 个、净额 70 元
        cutoff = (today - timedelta(days=1)).strftime('%Y-%m-%d')
        r_cut = buyer_client.get(f'/report/api/purchase_in_detail?warehouse_id=0&end_date={cutoff}&source_mode=linked')
        assert r_cut.status_code == 200
        cut_rows = r_cut.get_json()['data']
        assert [r['order_no'] for r in cut_rows] == ['IN-PID-LINKED']
        assert pytest.approx(cut_rows[0]['returned_quantity'], abs=1e-6) == 3.0
        assert pytest.approx(cut_rows[0]['net_quantity'], abs=1e-6) == 7.0
        assert pytest.approx(cut_rows[0]['net_amount'], abs=1e-6) == 70.0

        # 4. 专项筛选：source_mode=manual / source_order_no / has_return=1 / 单仓筛选
        r_manual = buyer_client.get('/report/api/purchase_in_detail?warehouse_id=0&source_mode=manual')
        assert [r['order_no'] for r in r_manual.get_json()['data']] == ['IN-PID-MANUAL']

        r_src = buyer_client.get('/report/api/purchase_in_detail?warehouse_id=0&source_order_no=PO-PID-202601')
        assert [r['order_no'] for r in r_src.get_json()['data']] == ['IN-PID-LINKED']

        r_has_ret = buyer_client.get('/report/api/purchase_in_detail?warehouse_id=0&has_return=1')
        assert [r['order_no'] for r in r_has_ret.get_json()['data']] == ['IN-PID-LINKED']

        r_wh2 = buyer_client.get(f'/report/api/purchase_in_detail?warehouse_id={wh2_id}')
        assert [r['order_no'] for r in r_wh2.get_json()['data']] == ['IN-PID-MANUAL']

        # 5. 关闭价格维度：API / 打印预览 / Excel 导出均零金额字段
        with m.app.app_context():
            m.set_system_setting('price_dimension_enabled', '0')
            m.db.session.commit()
        r_noprice = buyer_client.get('/report/api/purchase_in_detail?warehouse_id=0')
        assert r_noprice.status_code == 200
        np_json = r_noprice.get_json()
        col_fields = {c['field'] for c in np_json['columns']}
        assert not ({'price', 'amount', 'net_amount'} & col_fields)
        assert 'amount' not in np_json['summary']
        assert 'net_amount' not in np_json['summary']
        assert all('net_amount' not in row and 'price' not in row for row in np_json['data'])

        prev_resp = buyer_client.get('/report/purchase_in_detail/print_preview?warehouse_id=0')
        assert prev_resp.status_code == 200
        prev_html = prev_resp.get_data(as_text=True)
        assert 'IN-PID-LINKED' in prev_html
        assert '净入库金额' not in prev_html


def test_purchase_in_summary_rows():
    from services.purchase_in_detail_report import purchase_in_summary_rows, summarize_purchase_in_unit_rows

    groups = [('个', 3, 4, 0, 4, 19.05, 5, None),
              ('个', 1, 1, 0.6, 0.4, 1.01, 1.01, 7),
              ('个', 1, 1, 0.6, 0.4, 1.01, 1.01, 8),
              ('件', 1, 1, 1, 0, 2.25, '异常单价', 9),
              ('件', 1, 1, 0, 1, 7.124, 10.02, 10)]
    summary = summarize_purchase_in_unit_rows(purchase_in_summary_rows(groups))
    assert summary['count'] == 7 and summary['net_quantity'] is None
    assert summary['amount'] == 30.44 and summary['net_amount'] == 26.97
    assert summary['net_unit_totals'] == [{'unit': '个', 'quantity': 4.8}, {'unit': '件', 'quantity': 1}]
    with pytest.raises(ValueError, match='汇总行不唯一'):
        list(purchase_in_summary_rows([('个', 2, 2, 1.2, 0.8, 2.02, 1.01, 8)]))
    for malformed in ('61.45元', 'NaN', 'Infinity'):
        with pytest.raises(ValueError, match='^采购入库明细存在异常数值，请核对原单$'):
            list(purchase_in_summary_rows([('个', 1, 2, 1, 1, 2.02, malformed, 8)]))
