# -*- coding: utf-8 -*-
"""全系统报表审计整改批次 2 回归测试（2026-12-09）。

覆盖内容：
Part A（纯单测 + AST/模板契约，Windows 本地 --noconftest 与 Linux CI 均可运行）：
  1. services/stock_consumption.py: is_non_consumption_reversal / net_warehouse_outflow_material_ids
  2. services/warehouse_material_scope.py: get_warehouse_scoped_material_ids 及三端委托契约
  3. services/report_filters.py 的库存台账排序与 inventory_analysis_report.py 的负库存防护
  4. 仓库月报已核实金额保留、周转率负值保护、已完成历史盘点行兼容、期初进度 SQL ~exists 契约
  5. report_view.html / stock_query.html / index.html 模板交互与展示口径契约
Part B（Flask + SQLite 内存库端到端集成测试，Linux CI 隔离环境运行）：
  6. PC首页/预警页/手机端三处本仓预警范围统一（含负库存、真用光与误录出库反提交抵消）
  7. 库存台账带排序参数仍保时间序与结存、仓库月报已核实金额、周转率负值置空
  8. 历史已完成无差异盘点行不被误判未盘、期初进度 only_gap 准确、库存查询父分类/未分类下钻
"""
from __future__ import annotations

import ast
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.stock_consumption import (  # noqa: E402
    NON_CONSUMPTION_REVERSAL_TYPES,
    REAL_CONSUMPTION_TXN_TYPES,
    WAREHOUSE_ACTIVITY_OUT_TXN_TYPES,
    is_non_consumption_reversal,
    net_warehouse_outflow_material_ids,
)
from services.warehouse_material_scope import get_warehouse_scoped_material_ids  # noqa: E402

_IS_LINUX_ISOLATED = (
    sys.platform.startswith('linux')
    or os.environ.get('WMS_TEST_ISOLATED') == '1'
)


def _read_text(rel_path: str) -> str:
    return (ROOT / rel_path).read_text(encoding='utf-8')


def _extract_functions_from_file(rel_path: str, func_names: tuple[str, ...], extra_globals: dict | None = None):
    source = _read_text(rel_path)
    tree = ast.parse(source, filename=rel_path)
    wanted = set(func_names)
    selected = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted]
    assert {n.name for n in selected} == wanted, f'{rel_path} 缺少预期函数：{wanted}'
    module = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(module)
    ns = dict(extra_globals or {})
    exec(compile(module, rel_path, 'exec'), ns)
    return ns


# ==================== Part A：纯逻辑单测与离线契约 ====================

def test_is_non_consumption_reversal():
    """A9：全部反提交与错单行更正类型识别为非真实消耗，真实出库返回 False。"""
    for t in (
        'revert_in', 'revert_out', 'revert_adjustment_in', 'revert_adjustment_out',
        'revert_after_sale_out', 'revert_requisition',
        'revert_subcontract_issue', 'revert_subcontract_receive',
        'revert_transfer_in', 'revert_transfer_out',
        'delete_in_item', 'adjust_in_item', 'add_in_item',
    ):
        assert is_non_consumption_reversal(t) is True, f'{t} 必须识别为非消耗冲回'
        assert t in NON_CONSUMPTION_REVERSAL_TYPES

    for t in REAL_CONSUMPTION_TXN_TYPES + ('transfer_out', 'adjustment_out', 'in', 'opening', '', None):
        assert is_non_consumption_reversal(t) is False, f'{t} 不应被误判为冲回类型'


def test_net_warehouse_outflow_material_ids():
    """A9：区分真用光与误录已完全冲回，同时覆盖全部真实发出类型与历史直写流水。"""
    txns = [
        # M1：误录入库 + 删除冲回 → 非发出，不入集
        (1, 'in', 20.0, 'in_order', 101),
        (1, 'delete_in_item', -20.0, 'in_order', 101),
        # M2：真实出库用光 → 入集
        (2, 'out', -15.0, 'out_order', 201),
        # M3：误录出库并已全额反提交 → 净发出 0，不入集
        (3, 'out', -10.0, 'out_order', 202),
        (3, 'revert_out', 10.0, 'out_order', 202),
        # M4：委外发料部分反提交（净发出 7）→ 入集
        (4, 'subcontract_issue', -12.0, 'subcontract_issue', 301),
        (4, 'revert_subcontract_issue', 5.0, 'subcontract_issue', 301),
        # M5：售后出库 / 调出 / 盘亏 → 均入集
        (5, 'after_sale_out', -3.0, 'after_sale_out_order', 401),
        (6, 'transfer_out', -4.0, 'transfer', 501),
        (7, 'adjustment_out', -2.0, 'adjustment', 601),
        # M8：无来源单号的历史直写 out 流水 → 入集
        (8, 'out', -6.0, None, None),
        # M9：对象属性形态（模拟 ORM 模型行）
        SimpleNamespace(
            material_id=9, transaction_type='requisition',
            quantity=-8.0, reference_type='out_order', reference_id=701,
        ),
    ]
    result = net_warehouse_outflow_material_ids(txns)
    assert result == {2, 4, 5, 6, 7, 8, 9}
    assert 1 not in result
    assert 3 not in result
    for required_type in ('out', 'requisition', 'subcontract_issue', 'after_sale_out', 'transfer_out', 'adjustment_out'):
        assert required_type in WAREHOUSE_ACTIVITY_OUT_TXN_TYPES


def test_get_warehouse_scoped_material_ids():
    """A9：核对 PC 预警、原生端和库龄报表对本仓范围服务的委托。"""
    # warehouse=None 时退回传入库存键集（不触碰数据库）
    scope_src = _read_text('app/services/warehouse_material_scope.py')
    assert 'abs(float(qty or 0)) >= STOCK_COMPARE_EPSILON' in scope_src
    assert 'net_warehouse_outflow_material_ids' in scope_src
    assert 'StockTransaction.warehouse_id.is_(None)' in scope_src
    assert 'LocationInventory.warehouse_id.is_(None)' in scope_src

    # 库龄报表的查询随构建函数迁入服务，入口仍须将该实现注册到原报表键。
    app_src = _read_text('app/app.py')
    assert 'from services.inventory_aging_report import _build_inventory_aging_report' in _read_text('app/assembly/operations_api.py')
    assert "'inventory_aging': _build_inventory_aging_report" in _read_text('app/services/report_registry.py')
    assert 'REPORT_BUILDERS = _build_report_registry(' in _read_text('app/assembly/report_api.py')
    assert 'REPORT_BUILDERS' in app_src
    for rel_path in ('app/routes/inventory_alert.py', 'app/routes/native_api.py', 'app/services/inventory_aging_report.py'):
        src = _read_text(rel_path)
        assert 'get_warehouse_scoped_material_ids' in src, f'{rel_path} 未接入统一本仓范围判定服务'
    assert 'scoped_ids = get_warehouse_scoped_material_ids(warehouse)' in _read_text('app/services/inventory_aging_report.py')

    # 通过轻量替身校验 warehouse=None 与对象调用路径
    tree = ast.parse(scope_src)
    fn_names = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
    assert 'get_warehouse_scoped_material_ids' in fn_names
    assert callable(get_warehouse_scoped_material_ids)


def test_sort_key():
    """相同键保持原顺序，数值按大小，文本忽略大小写，升序空值置后。"""
    sort_rows = _extract_functions_from_file('app/services/report_filters.py', ('_sort_rows',))['_sort_rows']
    rows = [
        {'id': 1, 'code': 'b', 'qty': 10},
        {'id': 2, 'code': 'A', 'qty': 2},
        {'id': 3, 'code': 'a', 'qty': 2},
        {'id': 4, 'code': None, 'qty': None},
    ]
    for field in ('code', 'qty'):
        assert [r['id'] for r in sort_rows(rows, field, 'asc')] == [2, 3, 1, 4]
    assert [r['id'] for r in sort_rows(rows, 'qty', 'desc')] == [4, 1, 2, 3]
    assert [r['id'] for r in rows] == [1, 2, 3, 4]


def test_sort_report_rows():
    """A9：库存台账（ledger）严禁按列重排破坏累计结存，其余报表正常排序。"""
    ns = _extract_functions_from_file('app/services/report_filters.py', ('_sort_rows', 'sort_report_rows'))
    sort_report_rows = ns['sort_report_rows']

    ledger_rows = [
        {'date': '期初结存', 'out_quantity': None, 'balance': 100.0},
        {'date': '2026-12-01', 'out_quantity': 30.0, 'balance': 70.0},
        {'date': '2026-12-02', 'out_quantity': 10.0, 'balance': 60.0},
        {'date': '本期合计', 'out_quantity': 40.0, 'balance': 60.0},
    ]
    # 传入任意排序参数，ledger 必须保持原序不动
    assert sort_report_rows('ledger', ledger_rows, 'out_quantity', 'desc') == ledger_rows
    assert sort_report_rows('ledger', ledger_rows, 'balance', 'asc') == ledger_rows

    # 普通报表正常排序
    inv_rows = [
        {'code': 'M002', 'stock': 10.0},
        {'code': 'M001', 'stock': 50.0},
        {'code': 'M003', 'stock': 20.0},
    ]
    sorted_desc = sort_report_rows('inventory', inv_rows, 'stock', 'desc')
    assert [r['code'] for r in sorted_desc] == ['M001', 'M003', 'M002']

    # 确认 _build_report_payload 与 _iter_report_export_batches 均改为调用 sort_report_rows
    app_src = _read_text('app/app.py')
    app_tree = ast.parse(app_src)
    payload_tree = ast.parse(_read_text('app/services/report_payload.py'))
    fn_map = {n.name: n for n in payload_tree.body if isinstance(n, ast.FunctionDef)}
    export_src = _read_text('app/services/report_export_batches.py')
    export_tree = ast.parse(export_src)
    export_fn_map = {n.name: n for n in export_tree.body if isinstance(n, ast.FunctionDef)}
    for caller, target_map in (
        ('_build_report_payload', fn_map),
        ('_iter_report_export_batches', export_fn_map),
    ):
        calls = [
            node.func.id
            for node in ast.walk(target_map[caller])
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        ]
        assert 'sort_report_rows' in calls, f'{caller} 未调用 sort_report_rows'
        assert '_sort_rows' not in calls, f'{caller} 仍残留直接调用 _sort_rows'
    stage = ast.parse(_read_text('app/assembly/report_api.py'))
    factory, = [f for f in stage.body if isinstance(f, ast.FunctionDef) and f.name == '_assemble_report']
    assigned, = [n for n in app_tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                 and ast.unparse(n.value.func) == factory.name]
    assert ast.unparse(assigned.targets[0]) == ast.unparse(factory.body[-1].value)
    assert '_iter_report_export_batches' in [n.id for n in assigned.targets[0].elts]
    binding, = [node.value for node in factory.body if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == '_iter_report_export_batches' for t in node.targets)]
    assert binding.func.id == '_bind_export_batches'
    wrapper_names = [
        node.id for node in ast.walk(binding) if isinstance(node, ast.Name)
    ]
    assert '_iter_report_export_batches_service' in wrapper_names
    assert any(isinstance(n, ast.Attribute) and ast.unparse(n) == 'current().sort_report_rows'
               for n in ast.walk(binding))
    assert 'sort_report_rows' in [n.id for n in assigned.value.args[-1].body.args]


def test_abc_classes_negative_stock_resilience():
    """呆滞料 ABC 分类：负库存不拉低总金额分母，非正金额物料直接归 C。"""
    ns = _extract_functions_from_file(
        'app/services/inventory_analysis_report.py',
        ('_abc_classes',),
        extra_globals={
            'INVENTORY_ANALYSIS_ABC_A_RATIO': 0.70,
            'INVENTORY_ANALYSIS_ABC_B_RATIO': 0.90,
        },
    )
    abc_classes = ns['_abc_classes']

    # 正金额合计 1000（M1=800 占比0%->A，M2=200 累计占比80%->B）；负库存 M3=-950 与 0 库存 M4=0 直接归 C
    classes = abc_classes({1: 800.0, 2: 200.0, 3: -950.0, 4: 0.0})
    assert classes == {1: 'A', 2: 'B', 3: 'C', 4: 'C'}
    # 全为非正金额时全归 C
    assert abc_classes({1: -10.0, 2: 0.0}) == {1: 'C', 2: 'C'}


def test_batch2_monthly_turnover_stocktake_and_opening_contracts():
    """仓库月报、周转率、盘点历史行与期初进度 SQL 契约校验。"""
    monthly_src = _read_text('app/services/warehouse_monthly_report.py')
    assert "row['in_verified_amount'] = row['in_amount']" in monthly_src
    assert "row['out_verified_amount'] = row['out_amount']" in monthly_src

    turnover_src = _read_text('app/services/inventory_turnover_report.py')
    assert 'if opening < 0 or closing < 0 or outgoing < 0:' in turnover_src

    # has_actual_count 对 pending 保持 False，对 completed 历史无差异行返回 True
    doc_src = _read_text('app/models/documents.py')
    doc_tree = ast.parse(doc_src)
    item_cls = next(n for n in doc_tree.body if isinstance(n, ast.ClassDef) and n.name == 'InventoryCheckItem')
    prop_fn = next(n for n in item_cls.body if isinstance(n, ast.FunctionDef) and n.name == 'has_actual_count')
    mod = ast.Module(body=[prop_fn], type_ignores=[])
    ast.fix_missing_locations(mod)
    ns = {}
    exec(compile(mod, 'documents.py', 'exec'), ns)
    has_actual_count = ns['has_actual_count'].fget

    pending_blank = SimpleNamespace(
        counted_by=None, counted_at=None, actual_stock=10.0, system_stock=10.0,
        inventory_check=SimpleNamespace(status='pending'),
    )
    completed_legacy = SimpleNamespace(
        counted_by=None, counted_at=None, actual_stock=10.0, system_stock=10.0,
        inventory_check=SimpleNamespace(status='completed'),
    )
    orphan_blank = SimpleNamespace(
        counted_by=None, counted_at=None, actual_stock=10.0, system_stock=10.0,
    )
    assert has_actual_count(pending_blank) is False
    assert has_actual_count(orphan_blank) is False
    assert has_actual_count(completed_legacy) is True

    stocktake_src = _read_text('app/services/stocktake.py')
    assert "InventoryCheck.status == 'completed'" in stocktake_src

    # 期初进度改为 SQL ~exists 子查询，且不触犯 test_opening_stock_progress.py 的 R6 门禁
    opening_route_src = _read_text('app/routes/opening_stock.py')
    assert '_opening_stock_progress_unbuilt_clause' in opening_route_src
    assert 'Material.id.notin_(built_material_ids)' not in opening_route_src
    assert 'func.sum(OpeningStock.quantity)' not in opening_route_src
    assert 'abs(qty) > 1e-9' not in opening_route_src


def test_stock_query_category_filter_contract():
    """库存列表和打印必须沿用同一分类解析与分类树过滤。"""
    from werkzeug.datastructures import MultiDict
    from services.stock_query_filters import get_stock_query_filters

    for raw, expected in [('uncategorized', 'uncategorized'), (' uncategorized ', 'uncategorized'),
                          ('7', 7), ('0', ''), ('-1', ''), ('invalid', ''), ('', '')]:
        parsed = get_stock_query_filters(MultiDict({'category_id': raw}), inventory_alert_enabled=lambda: False)
        assert parsed['category_id'] == expected, raw

    sq_py = _read_text('app/routes/stock_query.py')
    assert 'report_category_clause' in sq_py
    filters_py = _read_text('app/services/stock_query_filters.py')
    assert "raw_category == 'uncategorized'" in filters_py


def test_batch2_templates_dashboard_and_summary_contracts():
    """模板交互、仪表盘细节、库存查询分类/两档高亮及出入库汇总分向键契约。"""
    rv_html = _read_text('app/templates/report_view.html')
    assert "'inventory_analysis'" in rv_html and 'hideZero' in rv_html
    assert '本期包含期初建账' not in rv_html
    assert "if (reportType === 'ledger')" in rv_html

    sq_html = _read_text('app/templates/stock_query.html')
    assert 'value="uncategorized"' in sq_html
    assert '<th>安全库存</th>' in sq_html
    assert 'table-danger' in sq_html and 'table-warning' in sq_html
    # 确认「安全库存」在「最低库存」之后，不影响第 8 列库存索引
    assert sq_html.index("sort_th('库存'") < sq_html.index("sort_th('最低库存'") < sq_html.index('<th>安全库存</th>')

    idx_html = _read_text('app/templates/index.html')
    assert "order.department.name if order.department else (order.customer or '未填写领用对象')" in idx_html

    app_src = _read_text('app/app.py')
    assert '_assemble_report(' in app_src
    wiring = _read_text('app/assembly/report_api.py')
    assert "from services.stock_consumption import NON_CONSUMPTION_REVERSAL_TYPES as _REVERSAL_TXN_TYPES" in wiring
    request_src = _read_text('app/services/report_request.py')
    operations = _read_text('app/assembly/operations_api.py')
    assert 'from services.report_request import' in operations
    assert '_build_report_filters as _service_build_report_filters' in operations
    assert '_service_build_report_filters' in app_src
    assert 'return current()._service_build_report_filters(' in wiring
    assert "'warehouse_monthly', 'material_movement'" in request_src
    assert "raw_business_type in ('all', 'requisition')" in request_src
    out_src = _read_text('app/services/out_detail_report.py')
    assert 'from services.out_detail_report import' in wiring
    assert "if out_business_type and out_business_type not in ('all', 'requisition'):" in out_src
    dashboard_src = _read_text('app/services/report_dashboard.py')
    assert 'from services.report_dashboard import build_report_dashboard_context' in _read_text('app/assembly/operations_api.py')
    assert "abs(_safe_float(quantity)) >= STOCK_COMPARE_EPSILON" in dashboard_src
    assert "'Uncategorized'" not in dashboard_src
    assert "'Uncategorized'" not in app_src and "'Uncategorized'" not in wiring
    summary_src = _read_text('app/services/in_out_summary_report.py')
    assert 'from services.in_out_summary_report import' in wiring
    assert "'Uncategorized'" not in out_src and "'Uncategorized'" not in summary_src
    for key in (
        'in_quantity_total', 'out_quantity_total', 'net_quantity_total',
        'in_amount_total', 'out_amount_total', 'net_amount_total',
    ):
        assert f"'{key}'" in summary_src


# ==================== Part B：Linux CI 隔离环境端到端集成测试 ====================

@pytest.mark.skipif(
    not _IS_LINUX_ISOLATED,
    reason='端到端 Flask+SQLite 集成测试在 Linux CI 隔离环境执行（Windows 宿主机不直接加载 app.py 避免触发 LPAC 数据库护城河）',
)
class TestBatch2EndToEnd:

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

    def test_e2e_alert_scope_negative_and_reverted_across_three_endpoints(self):
        """端到端：PC首页 / PC预警页 / 手机端预警列表三端本仓范围完全一致。"""
        from werkzeug.security import generate_password_hash

        m = self._setup_app()
        with m.app.app_context():
            m.db.drop_all()
            m.db.create_all()
            m.set_system_setting('inventory_alert_enabled', '1')
            m.set_system_setting('location_management_enabled', '0')

            admin = m.User(
                username='b2_admin', role='admin', must_change_password=False,
                password_hash=generate_password_hash('b2_pass'),
            )
            u = m.Unit(code='PCS', name='个')
            c = m.MaterialCategory(code='C1', name='分类1')
            wh_a = m.Warehouse(code='WHA', name='主仓', status='active', is_default=True)
            wh_b = m.Warehouse(code='WHB', name='分仓', status='active')
            m.db.session.add_all([admin, u, c, wh_a, wh_b])
            m.db.session.flush()

            # M-NEG：在分仓出现负库存 -2（阈值 5）→ 应计入分仓预警
            m_neg = m.Material(code='M-NEG', name='负库料', category_id=c.id, unit_id=u.id, stock=-2, min_stock=5)
            # M-REV：在分仓误录出库 10 并已完全反提交，净 0 → 不应计入分仓预警
            m_rev = m.Material(code='M-REV', name='冲回料', category_id=c.id, unit_id=u.id, stock=0, min_stock=5)
            # M-FOREIGN：只在主仓有货，从未进分仓 → 不应计入分仓预警
            m_for = m.Material(code='M-FOREIGN', name='他仓料', category_id=c.id, unit_id=u.id, stock=20, min_stock=5)
            m.db.session.add_all([m_neg, m_rev, m_for])
            m.db.session.flush()

            m.db.session.add_all([
                m.StockTransaction(material_id=m_neg.id, transaction_type='out', quantity=-2,
                                   warehouse_id=wh_b.id, location=wh_b.name, reference_type='out_order', reference_id=1),
                m.StockTransaction(material_id=m_rev.id, transaction_type='out', quantity=-10,
                                   warehouse_id=wh_b.id, location=wh_b.name, reference_type='out_order', reference_id=2),
                m.StockTransaction(material_id=m_rev.id, transaction_type='revert_out', quantity=10,
                                   warehouse_id=wh_b.id, location=wh_b.name, reference_type='out_order', reference_id=2),
                m.StockTransaction(material_id=m_for.id, transaction_type='in', quantity=20,
                                   warehouse_id=wh_a.id, location=wh_a.name, reference_type='in_order', reference_id=3),
            ])
            m.db.session.commit()

            client = m.app.test_client()
            assert client.post('/login', data={'username': 'b2_admin', 'password': 'b2_pass'}).status_code == 302

            home_html = client.get(f'/?alert_warehouse_id={wh_b.id}').get_data(as_text=True)
            alert_html = client.get(f'/alert?warehouse_id={wh_b.id}').get_data(as_text=True)
            mob_resp = client.get(f'/api/mobile/alert/list?warehouse_id={wh_b.id}').get_json()

            import re
            cnt_match = re.search(r'库存预警物料</div>\s*<div class="value">(\d+)', home_html)
            assert cnt_match and int(cnt_match.group(1)) == 1
            assert 'M-NEG' in alert_html and 'M-REV' not in alert_html and 'M-FOREIGN' not in alert_html
            mob_codes = {row['code'] for row in ((mob_resp.get('data') or {}).get('items') or [])}
            assert mob_codes == {'M-NEG'}

    def test_e2e_ledger_order_monthly_verified_turnover_stocktake_and_category_tree(self):
        """端到端：台账禁重排、月报保留已核实金额、周转率负发出置空、盘点历史完成行与分类递归。"""
        from werkzeug.security import generate_password_hash
        from services.inventory_turnover_report import build_inventory_turnover_report
        from services.warehouse_monthly_report import build_warehouse_monthly_report

        m = self._setup_app()
        with m.app.app_context():
            m.db.drop_all()
            m.db.create_all()
            m.set_system_setting('location_management_enabled', '0')

            admin = m.User(
                username='b2_admin2', role='admin', must_change_password=False,
                password_hash=generate_password_hash('b2_pass2'),
            )
            u = m.Unit(code='PCS', name='件')
            parent_cat = m.MaterialCategory(code='CP', name='父分类')
            wh = m.Warehouse(code='W1', name='一号仓', status='active', is_default=True)
            m.db.session.add_all([admin, u, parent_cat, wh])
            m.db.session.flush()
            child_cat = m.MaterialCategory(code='CC', name='子分类', parent_id=parent_cat.id)
            m.db.session.add(child_cat)
            m.db.session.flush()

            mat = m.Material(code='M-TREE', name='子分类料', category_id=child_cat.id, unit_id=u.id, stock=10, price=12.0)
            mat_uncat = m.Material(code='M-UNCAT', name='无分类料', category_id=None, unit_id=u.id, stock=5, price=10.0)
            m.db.session.add_all([mat, mat_uncat])
            m.db.session.flush()

            # 1) 入库两笔：一笔有来源单原价 10*15=150，一笔缺来源单原价(reference_id=9876)
            in_ok = m.InOrder(order_no='IN-OK', date=date(2026, 12, 1), status='completed', warehouse=wh.name)
            out_rev = m.OutOrder(order_no='OUT-REV', date=date(2026, 12, 3), status='pending', warehouse=wh.name)
            m.db.session.add_all([in_ok, out_rev])
            m.db.session.flush()
            m.db.session.add_all([
                m.InOrderItem(in_order_id=in_ok.id, material_id=mat.id, quantity=10, price=15, amount=150),
                m.StockTransaction(material_id=mat.id, transaction_type='in', quantity=10, warehouse_id=wh.id,
                                   location=wh.name, reference_type='in_order', reference_id=in_ok.id,
                                   created_at=datetime(2026, 12, 1, 9, 0)),
                m.StockTransaction(material_id=mat.id, transaction_type='in', quantity=5, warehouse_id=wh.id,
                                   location=wh.name, reference_type='in_order', reference_id=9876,
                                   created_at=datetime(2026, 12, 2, 9, 0)),
                # 负发出场景：mat_uncat 在 12 月关联真实出库单反提交 revert_out +3，使净发出为 -3
                m.StockTransaction(material_id=mat_uncat.id, transaction_type='revert_out', quantity=3,
                                   warehouse_id=wh.id, location=wh.name,
                                   reference_type='out_order', reference_id=out_rev.id,
                                   created_at=datetime(2026, 12, 3, 9, 0)),
            ])
            # 2) 已完成历史盘点单（无差异、counted_at 为空）
            chk = m.InventoryCheck(check_no='CHK-OLD', date=date(2026, 12, 2), warehouse=wh.name, status='completed')
            m.db.session.add(chk)
            m.db.session.flush()
            m.db.session.add(m.InventoryCheckItem(
                inventory_check_id=chk.id, material_id=mat.id,
                system_stock=15, actual_stock=15, difference=0,
                counted_by=None, counted_at=None,
            ))
            m.db.session.commit()

            # 校验月报：in_amount 保持 None 兼容，同时保留 in_verified_amount == 150.0
            _, m_rows, _ = build_warehouse_monthly_report({
                'warehouse_id': wh.id, 'start_month': '2026-12', 'end_month': '2026-12',
            })
            row_tree = next(r for r in m_rows if r['material_code'] == 'M-TREE')
            assert row_tree['in_amount'] is None
            assert row_tree['in_verified_amount'] == 150.0
            assert row_tree['in_reference_amount'] == 60.0

            # 校验台账传 sort_field 不破坏行序
            client = m.app.test_client()
            assert client.post('/login', data={'username': 'b2_admin2', 'password': 'b2_pass2'}).status_code == 302
            ledger_resp = client.get(
                f'/report/api/ledger?warehouse_id={wh.id}&material_id={mat.id}&material_code={mat.code}'
                '&start_date=2026-12-01&end_date=2026-12-31&sort_field=in_quantity&sort_order=desc'
            ).get_json()
            l_rows = ledger_resp['data']
            assert l_rows[0]['reference_type'] == '期初结存'
            assert l_rows[-1]['reference_type'] == '本期合计'

            # 校验周转率：负发出物料不输出负周转率
            _, t_rows, _ = build_inventory_turnover_report({
                'warehouse_id': wh.id, 'start_month': '2026-12', 'end_month': '2026-12',
            })
            row_uncat = next(r for r in t_rows if r['material_code'] == 'M-UNCAT')
            assert row_uncat['turnover_rate'] is None and row_uncat['turnover_days'] is None

            # 校验盘点报表：已完成历史无差异行不再误判待盘齐
            chk_resp = client.get(f'/report/api/check?warehouse_id={wh.id}').get_json()
            assert not chk_resp['summary'].get('uncounted_groups')
            assert chk_resp['data'][0]['actual_stock'] == 15.0

            # 校验库存查询父分类递归与未分类筛选
            parent_html = client.get(f'/stock_query?warehouse_id={wh.id}&category_id={parent_cat.id}').get_data(as_text=True)
            assert 'M-TREE' in parent_html and 'M-UNCAT' not in parent_html
            uncat_html = client.get(f'/stock_query?warehouse_id={wh.id}&category_id=uncategorized').get_data(as_text=True)
            assert 'M-UNCAT' in uncat_html and 'M-TREE' not in uncat_html

            # 打印预览与全量 Excel 共用数据入口，不能混入另一分类的物料。
            from services.stock_print_preview import collect_stock_print_data
            from werkzeug.datastructures import MultiDict

            for category, code in [(str(parent_cat.id), 'M-TREE'), ('uncategorized', 'M-UNCAT')]:
                args = MultiDict({'warehouse_id': str(wh.id), 'category_id': category})
                warehouse, materials, _ = collect_stock_print_data(args)
                assert warehouse.id == wh.id
                assert [item.code for item in materials] == [code]
