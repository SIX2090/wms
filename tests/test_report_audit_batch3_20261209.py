# -*- coding: utf-8 -*-
"""全系统报表审计整改批次 3 回归测试（2026-12-09）。

覆盖内容：
Part A（纯单测 + AST/模板契约，Windows 本地 --noconftest 与 Linux CI 均可运行）：
  1. services/report_detail_summary.py: summarize_detail_by_business_type / sync_purchase_orders_for_return_out_order
  2. 采购退货闭环（来源 PO 状态重算、在途/待办扣除退货、退货出库三处入口同步、end_date 截断）
  3. 采购 4 表逻辑修正（closed 未入库清零、逾期天数真 SQL 排序、价格分析正价/订单去重/单位列、列契约保护）
  4. 委外进度页与委外报表（排除 cancelled、真实加工费口径、价格维度脱敏、end_date 截断）
  5. 入/出库明细按业务类型分项小计与净额、report_view.html 副标题/状态下拉/金额卡控制
Part B（Flask + SQLite 内存库端到端集成测试，Linux CI 隔离环境运行）：
  6. 采购全收后退货完成/反提交自动联动来源 PO 状态、在途与执行表
  7. closed 采购单未入库清零、执行表逾期天数真 SQL 降序、价格分析同单去重与 0 价剔除
  8. 委外进度页与委外报表排除 cancelled、真实加工费与价格脱敏、end_date 截断
  9. 入/出库明细业务类型拆解与脱敏、工单领料 status=completed / status=all 筛选
"""
from __future__ import annotations

import ast
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.report_detail_summary import (  # noqa: E402
    DEFAULT_RETURN_BUSINESS_TYPES,
    summarize_detail_by_business_type,
    sync_purchase_orders_for_return_out_order,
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


# ==================== Part A：纯逻辑单测与离线契约 ====================

def test_summarize_detail_by_business_type():
    """A9：按业务类型拆分入/出库明细，显式标出退货并准确计算单/多单位净数量与净金额。"""
    # 1. 含销售退货入库（同单位）：采购入库 100(1000元) + 销售退货入库 20(200元) → 净 80(800元)
    in_rows = [
        ('采购入库', '个', 2, 100.0, 1000.0),
        ('销售退货入库', '个', 1, 20.0, 200.0),
    ]
    res = summarize_detail_by_business_type(in_rows)
    assert res['has_returns'] is True
    assert res['net_quantity'] == 80.0
    assert res['net_amount'] == 800.0
    assert res['net_unit_totals'] == [{'unit': '个', 'quantity': 80.0}]
    by_bt = {b['business_type']: b for b in res['by_business_type']}
    assert by_bt['采购入库']['is_return'] is False
    assert by_bt['采购入库']['amount'] == 1000.0
    assert by_bt['销售退货入库']['is_return'] is True
    assert by_bt['销售退货入库']['quantity'] == 20.0
    assert by_bt['销售退货入库']['amount'] == 200.0

    # 2. 含采购退货出库且跨单位：销售出库 10台(500元) + 采购退货出库 2箱(100元) → net_quantity 为 None
    out_rows = [
        ('销售出库', '台', 1, 10.0, 500.0),
        ('采购退货出库', '箱', 1, 2.0, 100.0),
    ]
    res_mixed = summarize_detail_by_business_type(out_rows)
    assert res_mixed['has_returns'] is True
    assert res_mixed['net_quantity'] is None
    assert res_mixed['net_amount'] == 400.0
    assert res_mixed['net_unit_totals'] == [
        {'unit': '台', 'quantity': 10.0},
        {'unit': '箱', 'quantity': -2.0},
    ]

    # 3. 无退货与空输入
    no_ret = summarize_detail_by_business_type([('产品入库', '套', 3, 15.0, 300.0)])
    assert no_ret['has_returns'] is False
    assert no_ret['net_quantity'] == 15.0
    assert no_ret['net_amount'] == 300.0

    empty = summarize_detail_by_business_type([])
    assert empty == {
        'by_business_type': [],
        'has_returns': False,
        'net_amount': 0.0,
        'net_unit_totals': [],
        'net_quantity': 0,
    }
    assert '销售退货入库' in DEFAULT_RETURN_BUSINESS_TYPES
    assert '采购退货出库' in DEFAULT_RETURN_BUSINESS_TYPES


def test_sync_purchase_orders_for_return_out_order():
    """A9：非采购退货出库单快速返回空列表；采购退货出库单通过入库明细/头反查来源 PO 并刷新状态。"""
    assert sync_purchase_orders_for_return_out_order(None) == []
    assert sync_purchase_orders_for_return_out_order(SimpleNamespace(business_type='销售出库')) == []
    assert sync_purchase_orders_for_return_out_order(SimpleNamespace(business_type='领料单')) == []

    fn_src = _get_func_source('app/services/report_detail_summary.py', 'sync_purchase_orders_for_return_out_order')
    assert "business_type', None) != '采购退货出库'" in fn_src
    assert 'source_in_order_item_id' in fn_src
    assert 'source_in_order_id' in fn_src
    assert 'update_purchase_order_status' in fn_src

    # 验证 out_order.py 的完成、反提交、批量完成三处均接入
    for fn_name in ('complete_out_order', 'revert_out_order', 'batch_complete_out_order'):
        body = _get_func_source('app/routes/out_order.py', fn_name)
        if fn_name == 'complete_out_order':
            assert '_finish_out_order(' in body
            finish = _get_func_source('app/routes/out_order.py', '_finish_out_order')
            assert finish.index('post_out_order_in_transaction(') < finish.index('db.session.commit()')
            body = _get_func_source('app/services/out_order_completion.py', 'post_out_order_in_transaction')
        assert 'sync_purchase_orders_for_return_out_order' in body, f'{fn_name} 未调用来源采购单状态同步'


def test_batch3_purchase_reports_backend_contracts():
    """批次 3 采购全系后端契约：退货闭环、closed 清零、逾期真 SQL、价格分析与既有列锁保护。"""
    # 1. update_purchase_order_status 扣除采购退货并刷新状态
    po_status_src = _get_func_source('app/services/purchase_fulfillment.py', 'update_purchase_order_status')
    assert "'采购退货出库'" in po_status_src
    assert 'source_in_order_item_id' in po_status_src

    # 2. 在途与待办统一 deduct_returns=True
    for fn_name in (
        'get_purchase_in_transit',
        'get_purchase_in_transit_by_material',
        'build_purchase_order_todo_summary',
    ):
        owner = ('app/app.py' if fn_name == 'get_purchase_in_transit_by_material'
                 else 'app/services/purchase_monitor.py')
        body = _get_func_source(owner, fn_name)
        assert 'deduct_returns=True' in body, f'{fn_name} 必须扣除采购退货'

    # 3. _purchase_completed_receipts_subquery 支持 end_date 截断退货子查询
    receipts_src = _get_func_source('app/services/purchase_execution.py', '_purchase_completed_receipts_subquery')
    assert "OutOrder.date <= filters['end_date']" in receipts_src

    # 4. closed 采购单未入库清零（内存行 + 3 个 SQL 路径）
    exec_row_src = _get_func_source('app/services/purchase_order_execution_report.py', '_purchase_execution_row')
    assert "order.status == 'closed'" in exec_row_src
    exec_sql_body = _get_func_source('app/services/purchase_order_execution_report.py', '_sql_paged_purchase_execution_report')
    assert "PurchaseOrder.status != 'closed'" in exec_sql_body
    for source, fn_name in (
        ('app/services/supplier_purchase_report.py', '_sql_paged_supplier_purchase_report'),
        ('app/services/material_purchase_report.py', '_sql_paged_material_purchase_report'),
    ):
        body = _get_func_source(source, fn_name)
        assert "sub.c.order_status != 'closed'" in body, f'{fn_name} 缺少 closed 清零处理'

    # 5. 执行表逾期天数真 SQL 排序表达式
    exec_sql_src = _get_func_source('app/services/purchase_order_execution_report.py', '_sql_paged_purchase_execution_report')
    assert 'overdue_days_expr' in exec_sql_src
    assert 'overdue_days=overdue_days_expr' in exec_sql_src

    # 6. 列定义契约：仅执行表含 returned_quantity，供应商/物料汇总列定义不破坏既有测试契约
    exec_cols_src = _get_func_source('app/services/report_columns.py', '_purchase_order_execution_columns')
    sup_cols_src = _get_func_source('app/services/report_columns.py', '_supplier_purchase_summary_columns')
    mat_cols_src = _get_func_source('app/services/report_columns.py', '_material_purchase_summary_columns')
    assert "'returned_quantity'" in exec_cols_src
    assert "'returned_quantity'" not in sup_cols_src
    assert "'returned_quantity'" not in mat_cols_src

    # 7. 采购价格分析表：单位列 + 跨单位保护 + 订单去重次数 + 仅正价参与极值/均价
    price_cols_src = _get_func_source('app/services/report_columns.py', '_purchase_price_analysis_columns')
    assert "'field': 'unit'" in price_cols_src
    price_mem_src = _get_func_source('app/services/purchase_order_execution_report.py', '_build_purchase_price_analysis_report')
    assert "'unit'" in price_mem_src
    assert 'order_keys' in price_mem_src
    assert 'priced_quantity' in price_mem_src
    price_sql_src = _get_func_source('app/services/purchase_price_analysis_report.py', '_sql_paged_purchase_price_analysis_report')
    assert '_apply_mixed_unit_summary' in price_sql_src
    assert 'distinct(sub.c.order_id)' in price_sql_src
    assert 'positive_price_expr' in price_sql_src


def test_batch3_subcontract_requisition_and_detail_contracts():
    """批次 3 委外、领料与入出库明细后端及模板契约。"""
    # 1. 委外进度页路由与模板
    sub_route_src = _get_func_source('app/routes/subcontract.py', 'subcontract_progress_page')
    assert "SubcontractOrder.status != 'cancelled'" in sub_route_src
    assert 'completed_receive_fee' in sub_route_src
    assert 'include_prices' in sub_route_src

    sub_tpl = _read_text('app/templates/subcontract_progress.html')
    assert '总发料金额' not in sub_tpl
    assert '已完成加工费合计' in sub_tpl
    assert 'include_prices' in sub_tpl

    # 2. 委外报表 SQL 分页默认排除 cancelled 且支持 end_date 截断
    sub_sql_src = _get_func_source('app/services/subcontract_report.py', '_sql_paged_subcontract_report')
    assert "SubcontractOrder.status != 'cancelled'" in sub_sql_src
    assert "SubcontractIssue.date <= filters['end_date']" in sub_sql_src
    assert "SubcontractReceive.date <= filters['end_date']" in sub_sql_src

    # 3. 入/出库明细按业务类型分项汇总与价格脱敏
    for source_path, fn_name in (
        ('app/services/in_detail_report.py', '_sql_paged_in_detail_report'),
        ('app/services/out_detail_report.py', '_sql_paged_out_detail_report'),
    ):
        body = _get_func_source(source_path, fn_name)
        assert 'summarize_detail_by_business_type' in body
        assert "summary.pop('net_amount', None)" in body
        assert "bt_row.pop('amount', None)" in body

    # 4. _build_report_filters 兼容 requisition status=all
    filters_src = _get_func_source('app/services/report_request.py', '_build_report_filters')
    assert "report_type == 'requisition' and status == 'all'" in filters_src

    # 5. report_view.html 模板契约
    rv_html = _read_text('app/templates/report_view.html')
    assert "report_type == 'requisition'" in rv_html
    assert '按工单领料单日期查询，默认仅统计已完成工单' in rv_html
    assert "'in_detail', 'out_detail', 'requisition_detail', 'other_out_detail', 'summary', 'requisition'" in rv_html
    assert "report_type == 'subcontract'" in rv_html and 'value="cancelled"' in rv_html
    assert "report_type == 'purchase_order_execution'" in rv_html
    assert "report_type in ('supplier_purchase_summary', 'material_purchase_summary', 'purchase_price_analysis')" in rv_html
    for rtype in ('requisition', 'inventory', 'inventory_analysis', 'summary'):
        assert f"'{rtype}'" in rv_html


# ==================== Part B：Linux CI 隔离环境端到端集成测试 ====================

@pytest.mark.skipif(
    not _IS_LINUX_ISOLATED,
    reason='端到端 Flask+SQLite 集成测试在 Linux CI 隔离环境执行（Windows 宿主机不直接加载 app.py 避免触发 LPAC 数据库护城河）',
)
class TestBatch3EndToEnd:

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
    def _create_admin(m, username='b3_admin', password='b3_pass'):
        from werkzeug.security import generate_password_hash
        admin = m.User(
            username=username, role='admin', must_change_password=False,
            password_hash=generate_password_hash(password),
        )
        m.db.session.add(admin)
        m.db.session.flush()
        return admin

    @staticmethod
    def _login_client(m, username='b3_admin', password='b3_pass'):
        client = m.app.test_client()
        resp = client.post('/login', data={'username': username, 'password': password})
        assert resp.status_code == 302, resp.get_data(as_text=True)[:300]
        return client

    def test_e2e_purchase_return_reopens_po_and_syncs_in_transit(self):
        """端到端：采购全收后完成退货出库，来源 PO 自动回落 partial 且在途/待办/执行表一致；反提交后恢复 completed。"""
        m = self._setup_app()
        with m.app.app_context():
            m.db.drop_all()
            m.db.create_all()
            m.set_system_setting('location_management_enabled', '0')
            m.set_system_setting('price_dimension_enabled', '1')

            admin = self._create_admin(m, 'b3_admin1', 'b3_pass1')
            wh = m.Warehouse(code='WH-B3-1', name='主仓', status='active')
            unit = m.Unit(code='PCS', name='个')
            sup = m.Supplier(code='SUP-B3-1', name='测试供应商A')
            m.db.session.add_all([wh, unit, sup])
            m.db.session.flush()

            mat = m.Material(
                code='MAT-B3-01', name='轴承6204', unit_id=unit.id,
                price=10.0, stock=0.0, status='active',
            )
            m.db.session.add(mat)
            m.db.session.flush()

            today = date.today()
            po = m.PurchaseOrder(
                order_no='PO-B3-001', date=today - timedelta(days=10),
                expected_date=today - timedelta(days=3),
                supplier_id=sup.id, status='completed', total_amount=100.0,
                operator_id=admin.id,
            )
            m.db.session.add(po)
            m.db.session.flush()

            po_item = m.PurchaseOrderItem(
                purchase_order_id=po.id, material_id=mat.id,
                quantity=10.0, received_quantity=10.0, price=10.0, amount=100.0,
            )
            m.db.session.add(po_item)
            m.db.session.flush()

            # 已完成的采购入库单（收满 10 个，并写入对应库存与流水）
            in_order = m.InOrder(
                order_no='IN-B3-001', date=today - timedelta(days=5),
                supplier_id=sup.id, business_type='采购入库',
                warehouse='主仓', source_purchase_order_id=po.id,
                status='completed', operator_id=admin.id, total_amount=100.0,
            )
            m.db.session.add(in_order)
            m.db.session.flush()
            in_item = m.InOrderItem(
                in_order_id=in_order.id, material_id=mat.id,
                source_purchase_order_item_id=po_item.id,
                quantity=10.0, price=10.0, amount=100.0,
            )
            m.db.session.add(in_item)
            from services.warehouse_stock_service import apply_stock_delta
            ok, err = apply_stock_delta(
                mat, 10.0, transaction_type='in',
                reference_type='in_order', reference_id=in_order.id,
                warehouse='主仓', operator_id=admin.id,
            )
            assert ok, err

            # 待提交的采购退货出库单（退 4 个）
            ret_out = m.OutOrder(
                order_no='OUT-B3-RET1', date=today,
                business_type='采购退货出库', warehouse='主仓',
                supplier_id=sup.id,
                source_in_order_id=in_order.id, source_in_order_no=in_order.order_no,
                status='pending', operator_id=admin.id, total_amount=40.0,
            )
            m.db.session.add(ret_out)
            m.db.session.flush()
            ret_item = m.OutOrderItem(
                out_order_id=ret_out.id, material_id=mat.id,
                source_in_order_item_id=in_item.id,
                quantity=4.0, price=10.0, amount=40.0,
            )
            m.db.session.add(ret_item)
            m.db.session.commit()
            po_id, mat_id, wh_id, ret_out_id = po.id, mat.id, wh.id, ret_out.id

        client = self._login_client(m, 'b3_admin1', 'b3_pass1')

        # 1. 完成采购退货出库单
        resp = client.post(f'/out_order/{ret_out_id}/complete?force=1')
        assert resp.status_code == 200
        body = resp.get_json()
        assert body and body.get('status') == 'success', body

        with m.app.app_context():
            m.db.session.expire_all()
            po_refreshed = m.db.session.get(m.PurchaseOrder, po_id)
            assert po_refreshed.status == 'partial'
            assert pytest.approx(m.get_purchase_in_transit(mat_id), abs=1e-6) == 4.0
            assert pytest.approx(m.get_purchase_in_transit_by_material([mat_id]).get(mat_id, 0), abs=1e-6) == 4.0
            todo = m.build_purchase_order_todo_summary()
            assert pytest.approx(todo['pending_receipt_qty'], abs=1e-6) == 4.0

        # 采购执行表：已入库=6，已退货=4，未入库=4，逾期=3
        rep_resp = client.get(f'/report/api/purchase_order_execution?warehouse_id={wh_id}')
        assert rep_resp.status_code == 200
        rep = rep_resp.get_json()
        assert len(rep['data']) == 1
        row = rep['data'][0]
        assert pytest.approx(row['received_quantity'], abs=1e-6) == 6.0
        assert pytest.approx(row['returned_quantity'], abs=1e-6) == 4.0
        assert pytest.approx(row['remaining_quantity'], abs=1e-6) == 4.0
        assert row['overdue_days'] == 3

        # 2. 反提交采购退货出库单 → PO 自动恢复 completed，在途清零
        rev_resp = client.post(f'/out_order/{ret_out_id}/revert')
        assert rev_resp.status_code == 200
        rev_body = rev_resp.get_json()
        assert rev_body and rev_body.get('status') == 'success', rev_body

        with m.app.app_context():
            m.db.session.expire_all()
            po_after_rev = m.db.session.get(m.PurchaseOrder, po_id)
            assert po_after_rev.status == 'completed'
            assert pytest.approx(m.get_purchase_in_transit(mat_id), abs=1e-6) == 0.0

    def test_e2e_purchase_closed_zero_remaining_overdue_sort_and_price_analysis(self):
        """端到端：closed 采购单三表未入库清零、逾期降序真 SQL 排序、价格分析按单去重且忽略 0 价行。"""
        m = self._setup_app()
        with m.app.app_context():
            m.db.drop_all()
            m.db.create_all()
            m.set_system_setting('location_management_enabled', '0')
            m.set_system_setting('price_dimension_enabled', '1')

            admin = self._create_admin(m, 'b3_admin2', 'b3_pass2')
            wh = m.Warehouse(code='WH-B3-2', name='原料仓', status='active')
            unit = m.Unit(code='KG', name='千克')
            sup = m.Supplier(code='SUP-B3-2', name='测试供应商B')
            m.db.session.add_all([wh, unit, sup])
            m.db.session.flush()

            mat = m.Material(
                code='MAT-B3-02', name='不锈钢板', unit_id=unit.id,
                price=20.0, stock=0.0, status='active',
            )
            m.db.session.add(mat)
            m.db.session.flush()

            today = date.today()
            # PO1: closed 已关闭单（订 20，收 0 → 未入库必须清零且逾期 0）
            po_closed = m.PurchaseOrder(
                order_no='PO-B3-CLOSED', date=today - timedelta(days=30),
                expected_date=today - timedelta(days=20),
                supplier_id=sup.id, status='closed', total_amount=400.0,
                operator_id=admin.id,
            )
            # PO2: 逾期 12 天
            po_late = m.PurchaseOrder(
                order_no='PO-B3-LATE', date=today - timedelta(days=15),
                expected_date=today - timedelta(days=12),
                supplier_id=sup.id, status='pending', total_amount=220.0,
                operator_id=admin.id,
            )
            # PO3: 逾期 2 天，同单含 2 条正常行 + 1 条 0 价赠品行
            po_recent = m.PurchaseOrder(
                order_no='PO-B3-RECENT', date=today - timedelta(days=5),
                expected_date=today - timedelta(days=2),
                supplier_id=sup.id, status='pending', total_amount=240.0,
                operator_id=admin.id,
            )
            m.db.session.add_all([po_closed, po_late, po_recent])
            m.db.session.flush()

            m.db.session.add_all([
                m.PurchaseOrderItem(
                    purchase_order_id=po_closed.id, material_id=mat.id,
                    quantity=20.0, received_quantity=0.0, price=20.0, amount=400.0,
                ),
                m.PurchaseOrderItem(
                    purchase_order_id=po_late.id, material_id=mat.id,
                    quantity=10.0, received_quantity=0.0, price=22.0, amount=220.0,
                ),
                m.PurchaseOrderItem(
                    purchase_order_id=po_recent.id, material_id=mat.id,
                    quantity=5.0, received_quantity=0.0, price=24.0, amount=120.0,
                ),
                m.PurchaseOrderItem(
                    purchase_order_id=po_recent.id, material_id=mat.id,
                    quantity=5.0, received_quantity=0.0, price=24.0, amount=120.0,
                ),
                m.PurchaseOrderItem(
                    purchase_order_id=po_recent.id, material_id=mat.id,
                    quantity=2.0, received_quantity=0.0, price=0.0, amount=0.0,
                ),
            ])
            m.db.session.commit()
            client = self._login_client(m, 'b3_admin2', 'b3_pass2')

            # 1. 执行表按 overdue_days desc 排序（warehouse_id=0 全仓）：逾期 12 天必须排第一，closed 未入库=0
            r_exec = client.get(
                '/report/api/purchase_order_execution?warehouse_id=0'
                '&sort_field=overdue_days&sort_order=desc'
            )
            assert r_exec.status_code == 200
            exec_rows = r_exec.get_json()['data']
            assert exec_rows[0]['order_no'] == 'PO-B3-LATE'
            assert exec_rows[0]['overdue_days'] == 12
            closed_row = next(r for r in exec_rows if r['order_no'] == 'PO-B3-CLOSED')
            assert pytest.approx(closed_row['remaining_quantity'], abs=1e-6) == 0.0
            assert pytest.approx(closed_row['remaining_amount'], abs=1e-6) == 0.0
            assert closed_row['overdue_days'] == 0

            # 2. 供应商汇总 / 物料汇总：closed 的 20 个 / 400 元不计入 remaining_quantity / remaining_amount
            # 总剩余量 = 10 + 5 + 5 + 2 = 22，总剩余金额 = 220 + 120 + 120 + 0 = 460
            for rtype in ('supplier_purchase_summary', 'material_purchase_summary'):
                resp = client.get(f'/report/api/{rtype}?warehouse_id=0')
                assert resp.status_code == 200
                rows = resp.get_json()['data']
                assert len(rows) == 1
                assert pytest.approx(rows[0]['remaining_quantity'], abs=1e-6) == 22.0
                assert pytest.approx(rows[0]['remaining_amount'], abs=1e-6) == 460.0

            # 3. 采购价格分析表：3 张 PO（共 5 行，含 1 条 0 价赠品）
            # purchase_times 必须按 PO 去重为 3；min_price=20（绝不被 0 价拉成 0），max_price=24；avg_price=(400+220+240)/(20+10+5+5)=860/40=21.5；含 unit='千克'
            r_price = client.get('/report/api/purchase_price_analysis?warehouse_id=0')
            assert r_price.status_code == 200
            p_rows = r_price.get_json()['data']
            assert len(p_rows) == 1
            pr = p_rows[0]
            assert pr['unit'] == '千克'
            assert pr['purchase_times'] == 3
            assert pytest.approx(pr['min_price'], abs=1e-6) == 20.0
            assert pytest.approx(pr['max_price'], abs=1e-6) == 24.0
            assert pytest.approx(pr['avg_price'], abs=1e-6) == 21.5

    def test_e2e_subcontract_progress_and_report_exclude_cancelled_and_hide_prices(self):
        """端到端：委外进度页与委外报表排除 cancelled、进度页展示真实加工费并在关闭价格维度时脱敏、报表支持 end_date 截断。"""
        m = self._setup_app()
        with m.app.app_context():
            m.db.drop_all()
            m.db.create_all()
            m.set_system_setting('location_management_enabled', '0')
            m.set_system_setting('price_dimension_enabled', '1')

            admin = self._create_admin(m, 'b3_admin3', 'b3_pass3')
            wh = m.Warehouse(code='WH-B3-3', name='委外仓', status='active')
            unit = m.Unit(code='SET', name='套')
            sup = m.Supplier(code='SUP-B3-3', name='加工厂C')
            m.db.session.add_all([wh, unit, sup])
            m.db.session.flush()

            mat = m.Material(
                code='MAT-B3-03', name='机加工件', unit_id=unit.id,
                price=50.0, stock=100.0, status='active',
            )
            m.db.session.add(mat)
            m.db.session.flush()

            today = date.today()
            sc_active = m.SubcontractOrder(
                order_no='SC-B3-ACTIVE', date=today - timedelta(days=5),
                supplier_id=sup.id, status='processing',
                total_amount=5000.0, warehouse='委外仓', operator_id=admin.id,
            )
            sc_cancelled = m.SubcontractOrder(
                order_no='SC-B3-CANCEL', date=today - timedelta(days=5),
                supplier_id=sup.id, status='cancelled',
                total_amount=9999.0, warehouse='委外仓', operator_id=admin.id,
            )
            m.db.session.add_all([sc_active, sc_cancelled])
            m.db.session.flush()

            m.db.session.add(m.SubcontractItem(
                subcontract_order_id=sc_active.id, material_id=mat.id,
                quantity=20.0, unit_id=unit.id,
            ))
            # 发料 2 笔：早于截断日 10 套、晚于截断日 5 套
            iss1 = m.SubcontractIssue(
                issue_no='SI-B3-01', date=today - timedelta(days=4),
                subcontract_order_id=sc_active.id, supplier_id=sup.id,
                status='completed', warehouse='委外仓', operator_id=admin.id,
            )
            iss2 = m.SubcontractIssue(
                issue_no='SI-B3-02', date=today,
                subcontract_order_id=sc_active.id, supplier_id=sup.id,
                status='completed', warehouse='委外仓', operator_id=admin.id,
            )
            m.db.session.add_all([iss1, iss2])
            m.db.session.flush()
            m.db.session.add_all([
                m.SubcontractIssueItem(issue_id=iss1.id, material_id=mat.id, quantity=10.0, unit_id=unit.id),
                m.SubcontractIssueItem(issue_id=iss2.id, material_id=mat.id, quantity=5.0, unit_id=unit.id),
            ])
            # 收货 1 笔（已完成加工费 123.45 元，而非计划参考货值 5000 元）
            rec1 = m.SubcontractReceive(
                receive_no='SR-B3-01', date=today - timedelta(days=2),
                subcontract_order_id=sc_active.id, supplier_id=sup.id,
                status='completed', warehouse='委外仓', total_quantity=8.0,
                operator_id=admin.id,
            )
            m.db.session.add(rec1)
            m.db.session.flush()
            m.db.session.add(m.SubcontractReceiveItem(
                receive_id=rec1.id, material_id=mat.id,
                quantity=8.0, scrap_quantity=0.0, unit_id=unit.id,
                price=15.43125, amount=123.45,
            ))
            m.db.session.commit()
            wh_id = wh.id

        client = self._login_client(m, 'b3_admin3', 'b3_pass3')

        # 1. 委外进度页（开启价格维度）：不含 cancelled、展示真实加工费 123.45、不现「总发料金额」
        resp_prog = client.get('/subcontract/progress')
        assert resp_prog.status_code == 200
        html_on = resp_prog.get_data(as_text=True)
        assert 'SC-B3-ACTIVE' in html_on
        assert 'SC-B3-CANCEL' not in html_on
        assert '总发料金额' not in html_on
        assert '已完成加工费合计' in html_on
        assert '123.45' in html_on

        # 2. 委外进度页（关闭价格维度）：隐藏加工费金额
        with m.app.app_context():
            m.set_system_setting('price_dimension_enabled', '0')
            m.db.session.commit()
        resp_prog_off = client.get('/subcontract/progress')
        assert resp_prog_off.status_code == 200
        html_off = resp_prog_off.get_data(as_text=True)
        assert 'SC-B3-ACTIVE' in html_off
        assert '123.45' not in html_off
        assert '已完成加工费合计' not in html_off

        # 3. 委外报表默认排除 cancelled；传 end_date 截断晚于截断日的 SI-B3-02
        cutoff = (today - timedelta(days=1)).strftime('%Y-%m-%d')
        resp_rep = client.get(f'/report/api/subcontract?warehouse_id={wh_id}&end_date={cutoff}')
        assert resp_rep.status_code == 200
        rep_data = resp_rep.get_json()['data']
        assert [r['order_no'] for r in rep_data] == ['SC-B3-ACTIVE']
        assert pytest.approx(rep_data[0]['issue_qty'], abs=1e-6) == 10.0
        assert pytest.approx(rep_data[0]['receive_qty'], abs=1e-6) == 8.0

        # 显式筛选 cancelled 时可见
        resp_cancel = client.get(f'/report/api/subcontract?warehouse_id={wh_id}&status=cancelled')
        assert resp_cancel.status_code == 200
        assert [r['order_no'] for r in resp_cancel.get_json()['data']] == ['SC-B3-CANCEL']

    def test_e2e_in_out_detail_business_type_breakdown_and_requisition_filter(self):
        """端到端：入/出库明细按业务类型拆解与价格脱敏，工单领料 status=completed / status=all 筛选一致。"""
        m = self._setup_app()
        with m.app.app_context():
            m.db.drop_all()
            m.db.create_all()
            m.set_system_setting('location_management_enabled', '0')
            m.set_system_setting('price_dimension_enabled', '1')

            admin = self._create_admin(m, 'b3_admin4', 'b3_pass4')
            wh = m.Warehouse(code='WH-B3-4', name='成品仓', status='active')
            unit = m.Unit(code='PCS', name='个')
            sup = m.Supplier(code='SUP-B3-4', name='供应商D')
            m.db.session.add_all([wh, unit, sup])
            m.db.session.flush()

            mat = m.Material(
                code='MAT-B3-04', name='控制盒', unit_id=unit.id,
                price=50.0, stock=200.0, status='active',
            )
            m.db.session.add(mat)
            m.db.session.flush()

            today = date.today()
            # 入库：采购入库 10 个(500元) + 销售退货入库 2 个(100元) → 净入 8 个(400元)
            in1 = m.InOrder(
                order_no='IN-B3-D1', date=today, supplier_id=sup.id,
                business_type='采购入库', warehouse='成品仓',
                status='completed', operator_id=admin.id, total_amount=500.0,
            )
            in2 = m.InOrder(
                order_no='IN-B3-D2', date=today,
                business_type='销售退货入库', warehouse='成品仓',
                status='completed', operator_id=admin.id, total_amount=100.0,
            )
            # 出库：销售出库 6 个(300元) + 采购退货出库 1 个(50元) → 净出 5 个(250元)
            out1 = m.OutOrder(
                order_no='OUT-B3-D1', date=today,
                business_type='销售出库', warehouse='成品仓',
                status='completed', operator_id=admin.id, total_amount=300.0,
            )
            out2 = m.OutOrder(
                order_no='OUT-B3-D2', date=today,
                business_type='采购退货出库', warehouse='成品仓',
                status='completed', operator_id=admin.id, total_amount=50.0,
            )
            # 工单领料：1 张 completed + 1 张 pending
            req_done = m.ProductionRequisition(
                req_no='PRQ-B3-DONE', date=today, production_order='WO-01',
                warehouse='成品仓', status='completed', operator_id=admin.id,
            )
            req_draft = m.ProductionRequisition(
                req_no='PRQ-B3-DRAFT', date=today, production_order='WO-02',
                warehouse='成品仓', status='pending', operator_id=admin.id,
            )
            m.db.session.add_all([in1, in2, out1, out2, req_done, req_draft])
            m.db.session.flush()

            m.db.session.add_all([
                m.InOrderItem(in_order_id=in1.id, material_id=mat.id, quantity=10.0, price=50.0, amount=500.0),
                m.InOrderItem(in_order_id=in2.id, material_id=mat.id, quantity=2.0, price=50.0, amount=100.0),
                m.OutOrderItem(out_order_id=out1.id, material_id=mat.id, quantity=6.0, price=50.0, amount=300.0),
                m.OutOrderItem(out_order_id=out2.id, material_id=mat.id, quantity=1.0, price=50.0, amount=50.0),
                m.ProductionRequisitionItem(
                    requisition_id=req_done.id, material_id=mat.id,
                    quantity=5.0, issued_quantity=5.0, unit_id=unit.id,
                ),
                m.ProductionRequisitionItem(
                    requisition_id=req_draft.id, material_id=mat.id,
                    quantity=3.0, issued_quantity=0.0, unit_id=unit.id,
                ),
            ])
            m.db.session.commit()
            wh_id = wh.id

        client = self._login_client(m, 'b3_admin4', 'b3_pass4')

        # 1. 入库明细（开价格）：包含分业务类型汇总与净额
        r_in = client.get(f'/report/api/in_detail?warehouse_id={wh_id}&status=completed')
        assert r_in.status_code == 200
        in_sum = r_in.get_json()['summary']
        assert in_sum['has_returns'] is True
        assert pytest.approx(in_sum['net_quantity'], abs=1e-6) == 8.0
        assert pytest.approx(in_sum['net_amount'], abs=1e-6) == 400.0
        assert len(in_sum['by_business_type']) == 2

        # 2. 出库明细（关价格，显式 business_type=all 包含销售出库与采购退货出库）：同步脱敏 net_amount 与 by_business_type[*]['amount']
        with m.app.app_context():
            m.set_system_setting('price_dimension_enabled', '0')
            m.db.session.commit()
        r_out = client.get(f'/report/api/out_detail?warehouse_id={wh_id}&status=completed&business_type=all')
        assert r_out.status_code == 200
        out_sum = r_out.get_json()['summary']
        assert out_sum['has_returns'] is True
        assert pytest.approx(out_sum['net_quantity'], abs=1e-6) == 5.0
        assert 'net_amount' not in out_sum
        assert all('amount' not in b for b in out_sum['by_business_type'])

        # 3. 工单领料报表：status=completed 仅返已完成；status=all 归一为空返回全部 2 条
        r_req_done = client.get(f'/report/api/requisition?warehouse_id={wh_id}&status=completed')
        assert r_req_done.status_code == 200
        assert [r['req_no'] for r in r_req_done.get_json()['data']] == ['PRQ-B3-DONE']

        r_req_all = client.get(f'/report/api/requisition?warehouse_id={wh_id}&status=all')
        assert r_req_all.status_code == 200
        assert {r['req_no'] for r in r_req_all.get_json()['data']} == {'PRQ-B3-DONE', 'PRQ-B3-DRAFT'}
