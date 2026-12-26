# -*- coding: utf-8 -*-
"""全系统报表标准更名与重复入口收敛专项回归测试（BUG-2026-12-09-012）。

覆盖范围：
- Part A1：A9 纯函数/静态契约检查 `REPORT_DEFINITIONS`、`_REPORT_CENTER_CONSOLIDATED_HIDDEN` 与销售打印规格命名。
- Part A2：离线模板/菜单去重、`report_view.html` 3 组页内维度切换栏、`/purchase_report` 7 张标准卡片及 `base.html` CSP Hash 不变性。
- Part B（_IS_LINUX_ISOLATED）：隔离内存库端到端集成测试，验证 `/report` 卡片不重复、`/purchase_report` 7 卡渲染、
  以及被收敛的 5 个次级旧路由仍 100% 向后兼容返回 200。
"""
from __future__ import annotations

import ast
import base64
import hashlib
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

_IS_LINUX_ISOLATED = (
    sys.platform != 'win32'
    and os.environ.get('DATABASE_URL', '').startswith('sqlite:///:memory:')
    and os.environ.get('WMS_DATABASE_URI', '').startswith('sqlite:///:memory:')
)

EXPECTED_STANDARD_TITLES = {
    'in_detail': '入库明细表',
    'warehouse_monthly': '收发存汇总表',
    'all_outbound_detail': '出库明细表',
    'inventory_aging': '库龄分析表',
    'purchase_order_execution': '采购订单执行明细表',
    'actual_purchase_in_by_supplier': '采购汇总表',
    'actual_purchase_in_by_material': '采购汇总表（按物料）',
    'supplier_reconciliation': '供应商往来对账单',
    'customer_reconciliation': '客户往来对账单',
    'return_quality_analysis': '退货分析表',
    'requisition': '工单领退料明细表',
    'requisition_variance': '工单用料分析表',
    'subcontract': '委外加工执行表',
}

LEGACY_COINED_LABELS = (
    '全口径出库明细表',
    '实际采购入库汇总表',
    '供应商月度采购对账单',
    '客户月度销售对账单',
    '库存库龄分布表',
    '退货质量分析表',
)


def _read_text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding='utf-8')


def _extract_report_definitions() -> dict:
    src = _read_text('app/services/report_catalog.py')
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == 'REPORT_DEFINITIONS':
                    return ast.literal_eval(node.value)
    raise AssertionError('app/services/report_catalog.py 缺少 REPORT_DEFINITIONS')


def _func_source(rel: str, fn_name: str) -> str:
    src = _read_text(rel)
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == fn_name:
            return ast.get_source_segment(src, node) or ''
    raise AssertionError(f'{rel} 缺少函数 {fn_name}')


def _jinja_env() -> jinja2.Environment:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(APP_DIR / 'templates')),
        autoescape=True,
    )
    env.globals.update(
        url_for=lambda endpoint, **kw: ('/static/' + kw['filename']) if endpoint == 'static' else f'/{endpoint}',
        csrf_token=lambda: 'test-csrf',
        config={'STATIC_VERSION': 'test'},
        STATIC_VERSION='test',
        request=SimpleNamespace(args={}, path='/report', endpoint='report'),
        current_user=SimpleNamespace(is_authenticated=True, role='admin', username='admin', id=1, get_id=lambda: '1'),
        price_dimension_enabled=True,
        location_management_enabled=False,
        inventory_alert_enabled=True,
        runtime_external_paused=False,
        ai_menu_capabilities={'replenishment_planning': True, 'replenishment_smart': True, 'inventory_health': True},
        inline_shell_actions=False,
    )
    return env


def test_a1_standard_report_definitions_and_backend_consolidation():
    """A9：校验标准名称映射表、报表中心收敛集合与采购聚合页 7 卡。"""
    defs = _extract_report_definitions()
    for rtype, expected_title in EXPECTED_STANDARD_TITLES.items():
        assert rtype in defs, f'缺少报表定义 {rtype}'
        assert defs[rtype]['title'] == expected_title, (rtype, defs[rtype]['title'])

    # 既有测试锁定名称必须原样保持
    assert defs['inventory_analysis']['title'] == '呆滞料分析报表'
    assert defs['requisition_detail']['title'] == '领料明细报表'
    assert defs['other_out_detail']['title'] == '其他出库明细报表'
    assert defs['purchase_in_detail']['title'] == '采购入库明细表'

    report_py = _read_text('app/routes/report.py')
    assert '_REPORT_CENTER_CONSOLIDATED_HIDDEN' in report_py
    assert 'from services.report_access import' in report_py
    tree_rep = ast.parse(_read_text('app/services/report_access.py'))
    hidden_set = None
    for node in tree_rep.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == '_REPORT_CENTER_CONSOLIDATED_HIDDEN' for t in node.targets
        ):
            call = node.value
            if isinstance(call, ast.Call) and call.args:
                hidden_set = ast.literal_eval(call.args[0])
    assert hidden_set == {
        'summary',
        'out_detail',
        'supplier_purchase_summary',
        'material_purchase_summary',
        'actual_purchase_in_by_material',
    }

    pr_src = _func_source('app/routes/report.py', 'purchase_report')
    for expected_card in (
        '采购订单执行明细表',
        '采购入库明细表',
        '采购汇总表',
        '采购价格分析表',
        '供应商往来对账单',
        '委外加工费对账单',
        '退货分析表',
    ):
        assert f"'{expected_card}'" in pr_src, f'/purchase_report 缺少标准卡片 {expected_card}'

    doc_print_src = _read_text('app/doc_print_excel.py')
    assert "'reconciliation': ('销售三单对账表'" in doc_print_src


def test_a2_menu_dedup_report_view_switchers_and_csp_integrity():
    """校验菜单无重复入口/无生造词、页内三组切换栏、销售模板标题与 CSP Hash。"""
    env = _jinja_env()
    for role in ('admin', 'warehouse', 'finance'):
        html = env.get_template('base.html').render(
            current_user=SimpleNamespace(is_authenticated=True, role=role, username='u', id=1),
            price_dimension_enabled=True,
        )
        soup = BeautifulSoup(html, 'html.parser')
        hrefs = {a.get('href'): a.get_text(strip=True) for a in soup.select('a[href]')}
        # 无生造词
        for bad_label in LEGACY_COINED_LABELS:
            assert bad_label not in html, f'base.html({role}) 仍残留旧称谓: {bad_label}'
        # 唯一收发存汇总表 & 唯一出库明细表
        assert hrefs.get('/report/view/warehouse_monthly') == '收发存汇总表'
        assert hrefs.get('/report/view/all_outbound_detail') == '出库明细表'
        assert '/report/view/summary' not in hrefs
        assert '/report/view/out_detail' not in hrefs
        assert '/report/view/actual_purchase_in_by_material' not in hrefs
        assert '/report/view/supplier_purchase_summary' not in hrefs
        assert '/report/view/material_purchase_summary' not in hrefs
        if role in ('admin', 'warehouse'):
            assert hrefs.get('/report/view/purchase_order_execution') == '采购订单执行明细表'
            assert hrefs.get('/report/view/actual_purchase_in_by_supplier') == '采购汇总表'
            assert hrefs.get('/sales/report') == '销售汇总表'
            assert hrefs.get('/sales/execution_report') == '销售订单执行明细表'
            assert hrefs.get('/sales/price_analysis') == '销售价格分析表'
            assert hrefs.get('/sales/reconciliation') == '销售三单对账表'

    # CSP Hash 不变性验证
    from services.material_form_policy import SHARED_SCRIPT_HASHES

    rendered = env.get_template('base.html').render(price_dimension_enabled=False)
    actual_hashes = [
        base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        for attrs, body in re.findall(r'<script\b([^>]*)>([\s\S]*?)</script>', rendered)
        if not re.search(r'\bsrc\s*=', attrs) and 'application/json' not in attrs and body.strip()
    ]
    assert actual_hashes == list(SHARED_SCRIPT_HASHES)

    # report_view.html 页内三组切换栏
    rv_html = _read_text('app/templates/report_view.html')
    assert "report_type in ('warehouse_monthly', 'material_movement', 'summary')" in rv_html
    assert '按月汇总（含金额）' in rv_html
    assert '按任意日期（纯数量）' in rv_html
    assert '按日期汇总（普通出入库）' in rv_html
    assert "report_type in ('purchase_order_execution', 'supplier_purchase_summary', 'material_purchase_summary')" in rv_html
    assert "report_type in ('actual_purchase_in_by_supplier', 'actual_purchase_in_by_material')" in rv_html
    # 既有字面量锁保护
    assert "'purchase_order_execution', 'supplier_purchase_summary', 'material_purchase_summary', 'purchase_price_analysis'" in rv_html

    # 销售模板标准标题
    assert '{% block title %}销售汇总表{% endblock %}' in _read_text('app/templates/sales_report.html')
    assert '{% block title %}销售订单执行明细表{% endblock %}' in _read_text('app/templates/sales_execution_report.html')
    assert '{% block title %}销售价格分析表{% endblock %}' in _read_text('app/templates/sales_price_analysis.html')
    assert '{% block title %}销售三单对账表{% endblock %}' in _read_text('app/templates/sales_reconciliation_report.html')


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_consolidated_report_center_and_legacy_route_compat():
    """验证 /report 卡片不重复、/purchase_report 7 卡渲染、且旧路由 100% 向后兼容。"""
    import app as w
    from werkzeug.security import generate_password_hash

    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        w.set_system_setting('price_dimension_enabled', '1')
        wh = w.Warehouse(code='WH01', name='主仓', status='active', is_default=True)
        w.db.session.add(wh)
        w.db.session.add(w.User(
            username='admin',
            password_hash=generate_password_hash('Pass123!'),
            role='admin',
            must_change_password=False,
        ))
        w.db.session.commit()
        wh_id = wh.id

    w.app.config['TESTING'] = True
    w.app.config['WTF_CSRF_ENABLED'] = False
    client = w.app.test_client()
    assert client.post('/login', data={'username': 'admin', 'password': 'Pass123!'}).status_code in (200, 302)

    # 1. /report 报表中心呈现标准名且不出现已收口次级视图链接
    rep_html = client.get('/report').get_data(as_text=True)
    for title in ('收发存汇总表', '出库明细表', '采购汇总表', '供应商往来对账单', '客户往来对账单', '库龄分析表', '退货分析表'):
        assert title in rep_html, f'/report 缺少标准标题 {title}'
    for hidden in ('/report/view/summary', '/report/view/out_detail', '/report/view/supplier_purchase_summary',
                   '/report/view/material_purchase_summary', '/report/view/actual_purchase_in_by_material'):
        assert hidden not in rep_html, f'/report 不应重复展示已收口卡片 {hidden}'

    # 2. /purchase_report 包含 7 张标准卡片
    pr_html = client.get('/purchase_report').get_data(as_text=True)
    for card in ('采购订单执行明细表', '采购入库明细表', '采购汇总表', '采购价格分析表',
                 '供应商往来对账单', '委外加工费对账单', '退货分析表'):
        assert card in pr_html

    # 3. 已收敛的旧路由依然 100% 向后兼容返回 200
    for legacy_type in ('summary', 'out_detail', 'supplier_purchase_summary',
                        'material_purchase_summary', 'actual_purchase_in_by_material'):
        view_resp = client.get(f'/report/view/{legacy_type}')
        assert view_resp.status_code == 200, legacy_type
        q_wh = 0 if legacy_type in ('supplier_purchase_summary', 'material_purchase_summary', 'actual_purchase_in_by_material') else wh_id
        api_resp = client.get(f'/report/api/{legacy_type}?warehouse_id={q_wh}')
        assert api_resp.status_code == 200, (legacy_type, api_resp.get_data(as_text=True))
