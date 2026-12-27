# -*- coding: utf-8 -*-
"""生产模块 v2026.12.168 现场试跑卡点专项修复 — 离线契约与隔离端到端回归测试。

Part A：零应用导入的纯函数逻辑、模板/JS 静态契约、Jinja2 语法校验（Windows/Linux 均跑）。
Part B：_IS_LINUX_ISOLATED 内存库端到端 HTTP 闭环验证（仅 Linux CI 执行，严禁在 Windows 宿主机 import app）。
"""
from __future__ import annotations

import ast
import io
import os
import re
import sys
from datetime import date
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
TESTS_DIR = ROOT / 'tests'
for _p in (str(APP_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_IS_LINUX_ISOLATED = (
    sys.platform.startswith('linux')
    and os.environ.get('DATABASE_URL', '').strip() == 'sqlite:///:memory:'
)


# ==============================================================================
# Part A: 纯函数单元测试与模板/前端静态契约校验
# ==============================================================================

def test_allocate_work_order_returns_to_requisitions():
    """A9 单元测试：工单直推生产退料分摊扣减逻辑覆盖单单、多单倒序、超退守恒与草稿隔离。"""
    from services.operations_reports import allocate_work_order_returns_to_requisitions

    assert allocate_work_order_returns_to_requisitions([]) == {}
    assert allocate_work_order_returns_to_requisitions(None, None, None) == {}

    # 场景 1：同一工单存在 2 笔已完成领料（标准 21 + 较晚超领 4），叠加直推退料 3 与单据退料 1
    entries = [
        {'id': 10, 'req_no': 'REQ26120001', 'work_order_id': 100, 'status': 'completed',
         'date': date(2026, 12, 9), 'quantity': 21.0},
        {'id': 12, 'req_no': 'REQ26120003', 'work_order_id': 100, 'status': 'completed',
         'date': date(2026, 12, 10), 'quantity': 4.0},
        # pending 草稿领料单不参与工单直推退料分摊
        {'id': 13, 'req_no': 'REQ26120004', 'work_order_id': 100, 'status': 'pending',
         'date': date(2026, 12, 10), 'quantity': 5.0},
        # 无关普通领料单仅保留自身直接退料
        {'id': 14, 'req_no': 'REQ26120005', 'work_order_id': None, 'status': 'completed',
         'date': date(2026, 12, 10), 'quantity': 8.0},
    ]
    res = allocate_work_order_returns_to_requisitions(
        entries,
        direct_return_by_req_no={'REQ26120001': 1.0, 'REQ26120005': 2.0},
        wo_return_by_wo_id={100: 6.0},
    )
    # REQ26120003 较晚优先扣满可退额度 4.0；剩余 2.0 落到 REQ26120001（原有直接退料 1.0 -> 合计 3.0）
    assert res['REQ26120003'] == 4.0
    assert res['REQ26120001'] == 3.0
    assert res['REQ26120004'] == 0.0
    assert res['REQ26120005'] == 2.0
    assert round(sum(res.values()), 4) == 9.0  # REQ26120001直接1 + 工单直推6 + REQ26120005直接2

    # 场景 2：历史超退余量（工单退料大于已完成总领量）归并至最新一笔已完成领料保持总退料守恒
    over_ret = allocate_work_order_returns_to_requisitions(
        [
            {'id': 1, 'req_no': 'REQ-A', 'work_order_id': 200, 'status': 'completed', 'date': '2026-12-09', 'quantity': 2.0},
            {'id': 2, 'req_no': 'REQ-B', 'work_order_id': 200, 'status': 'completed', 'date': '2026-12-10', 'quantity': 3.0},
        ],
        direct_return_by_req_no={},
        wo_return_by_wo_id={200: 7.5},
    )
    assert over_ret['REQ-A'] == 2.0
    assert over_ret['REQ-B'] == 5.5
    assert round(over_ret['REQ-A'] + over_ret['REQ-B'], 4) == 7.5


def test_part_a_document_table_form_over_issue_reason_contract():
    """缺陷 1 契约：关联工单领料表展示 over_issue_reason，且仅在存在控件时收集，兼容历史沙箱契约。"""
    doc_form = (APP_DIR / 'templates/document_table_form.html').read_text(encoding='utf-8')
    forms_py = (APP_DIR / 'services/document_forms.py').read_text(encoding='utf-8')
    req_py = (APP_DIR / 'routes/requisition.py').read_text(encoding='utf-8')

    # 模板条件显示与只读控制
    assert 'header.work_order_id or header.over_issue_reason or header.requisition_kind == \'supplement\'' in doc_form
    assert 'name="over_issue_reason"' in doc_form
    assert 'maxlength="200"' in doc_form

    # collectHeader 仅当控件存在于 DOM 时才写入 payload
    collect_block = doc_form.split('function collectHeader()')[1].split('function normalizeDocumentRow')[0]
    assert "document.querySelector('[name=\"over_issue_reason\"]')" in collect_block
    assert "res.over_issue_reason = get('over_issue_reason')" in collect_block

    # 后端 _render_requisition_form 透传关联字段；save_requisition_table 读取 header.over_issue_reason
    render = next(node for node in ast.parse(forms_py).body
                  if isinstance(node, ast.FunctionDef) and node.name == '_render_requisition_form')
    render_block = ast.get_source_segment(forms_py, render)
    assert "'work_order_id':" in render_block
    assert "'requisition_kind':" in render_block
    assert "'over_issue_reason':" in render_block
    assert "requisition.over_issue_reason = (str(raw_over_reason or '').strip()[:200]) or None" in req_py


def test_part_a_mrp_workbench_and_work_order_async_button_resilience():
    """缺陷 2 契约：轻 MRP 按钮非锁死 + 选料浮层挂载 body + 同类异步报错补齐 .catch + 模板 Jinja2 校验。"""
    mrp_wb = (APP_DIR / 'templates/mrp_workbench.html').read_text(encoding='utf-8')
    mrp_dt = (APP_DIR / 'templates/mrp_detail.html').read_text(encoding='utf-8')
    wo_add = (APP_DIR / 'templates/work_order_add.html').read_text(encoding='utf-8')
    wo_dt = (APP_DIR / 'templates/work_order_detail.html').read_text(encoding='utf-8')
    sys_tpl = (APP_DIR / 'templates/system_settings.html').read_text(encoding='utf-8')

    # 手工选料浮层挂载 body + fixed 定位 + 删除行清理
    assert 'mrp-floating-dropdown' in mrp_wb
    assert 'document.body.appendChild(dropdown)' in mrp_wb
    assert 'position:fixed;z-index:2050;' in mrp_wb
    assert 'dropdown.remove()' in mrp_wb

    # submitMrpRun 前置校验与按钮异常解锁
    run_block = mrp_wb.split('function submitMrpRun()')[1].split('function deleteMrpRun')[0]
    assert 'if (btn && btn.disabled) return;' in run_block
    assert '请先从下拉列表选择至少一项有效物料并填写大于 0 的数量' in run_block
    assert '.catch(function(err)' in run_block
    assert '.finally(function()' in run_block
    assert 'btn.disabled = false;' in run_block

    del_block = mrp_wb.split('function deleteMrpRun(id, runNo)')[1].split('</script>')[0]
    assert '.catch(function(err)' in del_block

    # 同类页面 WMS.api.postRaw 均有 .catch() 兜底
    for name, src in (
        ('mrp_detail.html', mrp_dt),
        ('work_order_add.html', wo_add),
        ('work_order_detail.html', wo_dt),
    ):
        post_count = src.count('WMS.api.postRaw(')
        assert post_count >= 1
        assert src.count('.catch(') >= post_count, f'{name} 存在未接 .catch() 的 WMS.api.postRaw 调用'

    # 确认 Jinja2 可无报错解析全部涉及模板，且本轮改动模板不含任何裸 fetch() 调用
    env = Environment(loader=FileSystemLoader(str(APP_DIR / 'templates')))
    for tpl_name in (
        'document_table_form.html',
        'mrp_workbench.html',
        'mrp_detail.html',
        'work_order_add.html',
        'work_order_detail.html',
        'system_settings.html',
    ):
        source = (APP_DIR / 'templates' / tpl_name).read_text(encoding='utf-8')
        env.parse(source)
        assert re.search(r'\bfetch\s*\(', source) is None, f'{tpl_name} 不应直接调用裸 fetch()'
    env.parse((APP_DIR / 'templates/report_view.html').read_text(encoding='utf-8'))


def test_part_a_system_settings_price_dimension_and_shell_tab_contract():
    """缺陷 3/4 契约：SYSTEM_SETTING_GROUPS 开放 price_dimension_enabled，app.js 委托壳层打开子标签。"""
    app_py = (APP_DIR / 'app.py').read_text(encoding='utf-8')
    app_js = (APP_DIR / 'static/js/app.js').read_text(encoding='utf-8')
    mrp_dt = (APP_DIR / 'templates/mrp_detail.html').read_text(encoding='utf-8')
    ops_py = (APP_DIR / 'services/operations_reports.py').read_text(encoding='utf-8')

    # AST 核查 SYSTEM_SETTING_GROUPS 中含 price_dimension_enabled，默认 '0'
    tree = ast.parse(app_py)
    # BUG-2026-12-27-044: follow the actual entry assignment and ordered return.
    stage = '_assemble_policy_setup'
    assert any(isinstance(n, ast.ImportFrom) and n.module == 'assembly.policy_setup'
               and any(a.name == stage and not a.asname for a in n.names) for n in tree.body)
    mounted, = [n for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                and ast.unparse(n.value.func) == stage]
    policy = ast.parse((APP_DIR / 'assembly/policy_setup.py').read_bytes())
    assert any(isinstance(n, ast.ImportFrom) and n.module == 'core.setting_catalog'
               and any(a.name == 'build_setting_groups' and not a.asname for a in n.names) for n in policy.body)
    factory, = [n for n in policy.body if isinstance(n, ast.FunctionDef) and n.name == stage]
    assert isinstance(factory.body[-1], ast.Return)
    assert ast.unparse(factory.body[-1].value) == ast.unparse(mounted.targets[0])
    assert 'SYSTEM_SETTING_GROUPS' in [ast.unparse(v) for v in mounted.targets[0].elts]
    builder = next(n.value for n in factory.body if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == 'SYSTEM_SETTING_GROUPS' for t in n.targets))
    assert isinstance(builder, ast.Call) and builder.func.id == 'build_setting_groups'
    catalog = ast.parse((APP_DIR / 'core/setting_catalog.py').read_text(encoding='utf-8'))
    factory = next(n for n in catalog.body if isinstance(n, ast.FunctionDef) and n.name == builder.func.id)
    groups_node = next(n.value for n in factory.body if isinstance(n, ast.Return))
    assert isinstance(groups_node, ast.List)
    pdef_node = None
    for n in ast.walk(groups_node):
        if isinstance(n, ast.Dict):
            kv = {
                k.value: v
                for k, v in zip(n.keys, n.values)
                if isinstance(k, ast.Constant)
            }
            if isinstance(kv.get('key'), ast.Constant) and kv['key'].value == 'price_dimension_enabled':
                pdef_node = n
                break
    assert pdef_node is not None, 'SYSTEM_SETTING_GROUPS 中缺少 price_dimension_enabled'
    pdef = ast.literal_eval(pdef_node)
    assert pdef['type'] == 'bool'
    assert pdef['default'] == '0'
    assert pdef['label'] == '启用价格与金额维度'

    # 报表分摊接入与 SQL/内存一致性
    report_py = (APP_DIR / 'services/requisition_report.py').read_text(encoding='utf-8')
    assert 'def _work_order_return_totals_by_wo_id(' in report_py
    assert 'allocate_work_order_returns_to_requisitions' in ops_py
    sql_block = report_py.split('def _sql_paged_requisition_report(filters):')[1]
    mem_block = report_py.split('def _build_requisition_report(filters):')[1].split('def _work_order_return_totals_by_wo_id(')[0]
    assert 'allocate_work_order_returns_to_requisitions' in sql_block
    assert '_sql_paged_requisition_report' in mem_block

    # MRP 详情页保留 target="_blank" rel="noopener" 契约，且单号列不折行 + 透传 embedded=1；document-share-and-visits.js 接管壳层跳转；report_view.html 同步刷新金额卡片显隐
    assert 'target="_blank" rel="noopener"' in mrp_dt
    assert 'class="d-inline-block text-nowrap fw-semibold"' in mrp_dt
    assert 'name="embedded" value="1"' in mrp_dt
    mrp_wb = (APP_DIR / 'templates/mrp_workbench.html').read_text(encoding='utf-8')
    assert 'withEmbeddedParam(res.detail_url)' in mrp_wb
    report_html = (APP_DIR / 'templates/report_view.html').read_text(encoding='utf-8')
    assert "['requisition', 'inventory', 'inventory_analysis', 'summary'].includes(reportType)" in report_html
    assert 'if (amountCard) amountCard.hidden = !(Object.hasOwn(result.summary || {}, \'amount\')' in report_html
    share_js = (APP_DIR / 'static/js/document-share-and-visits.js').read_text(encoding='utf-8')
    assert len(app_js.splitlines()) <= 4200, f'app.js 行数 {len(app_js.splitlines())} 不得超过 4200 行预算'
    assert 'target="_blank" rel="noopener"' in mrp_dt
    assert 'isWmsEmbeddedPage()' in share_js
    assert 'parentTabs.open(parsed.pathname + parsed.search + parsed.hash, title)' in share_js
    assert "pathLower.includes('/export')" in share_js
    assert "pathLower.includes('/print')" in share_js
    assert "pathLower.includes('/download')" in share_js
    assert "parsed.searchParams.get('export') === 'excel'" in share_js


# ==============================================================================
# Part B: 隔离内存库端到端 HTTP 验证（仅 Linux CI 执行）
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


def _login(w, username, password):
    c = w.app.test_client()
    c.environ_base['HTTP_X_REQUESTED_WITH'] = 'XMLHttpRequest'
    res = c.post('/login', data={'username': username, 'password': password})
    assert res.status_code in (200, 302), res.get_data(as_text=True)
    return c


def _seed_trial_env(w):
    from werkzeug.security import generate_password_hash
    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        pwd = generate_password_hash('Pass123!')
        for uname, role in (('admin', 'admin'), ('wh1', 'warehouse'), ('prod1', 'production')):
            w.db.session.add(w.User(username=uname, password_hash=pwd, role=role, must_change_password=False))
        wh = w.Warehouse(code='WH-MAIN', name='主仓', status='active', is_default=True)
        unit = w.Unit(code='PCS', name='个')
        w.db.session.add_all([wh, unit])
        w.db.session.flush()

        fg = w.Material(code='FG-T', name='试跑成品', unit_id=unit.id, stock=0, price=120, status='active', supply_type='manufacture')
        rm = w.Material(code='RM-T', name='试跑原料', unit_id=unit.id, stock=100, price=15, status='active', supply_type='purchase')
        w.db.session.add_all([fg, rm])
        w.db.session.flush()
        w.db.session.add(w.StockTransaction(
            material_id=rm.id, warehouse_id=wh.id, location=wh.name,
            quantity=100.0, transaction_type='opening', reference_type='opening_stock', reference_id=1,
        ))

        bom = w.BOM(bom_no='BOM-T1', product_code='FG-T', product_name='试跑成品', version='V1', status='active')
        w.db.session.add(bom)
        w.db.session.flush()
        w.db.session.add(w.BOMItem(bom_id=bom.id, material_id=rm.id, unit_id=unit.id, quantity=2.0, scrap_rate=0.0))
        w.db.session.commit()
        return {'wh': wh.id, 'unit': unit.id, 'fg': fg.id, 'rm': rm.id, 'bom': bom.id}


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_requisition_edit_page_over_issue_reason_http():
    """缺陷 1 端到端：工单下推领料单表单渲染超领原因框，就地补充后可正常超领保存并过账。"""
    from bs4 import BeautifulSoup
    from document_revision_client import document_post
    w = _import_isolated_app()
    try:
        ids = _seed_trial_env(w)
        prod_c, wh_c = _login(w, 'prod1', 'Pass123!'), _login(w, 'wh1', 'Pass123!')

        # 普通手工新增领料页面不含 over_issue_reason 表单控件（避免误匹配脚本中的选择器字符串）
        plain_html = wh_c.get('/requisition/add').get_data(as_text=True)
        assert BeautifulSoup(plain_html, 'html.parser').select_one('input[name="over_issue_reason"]') is None

        # 建工单（计划 2 FG -> 计划用料 4 RM）并下达
        r_wo = prod_c.post('/work_order/add', json={
            'material_id': ids['fg'], 'bom_id': ids['bom'], 'planned_quantity': 2,
            'issue_warehouse_id': ids['wh'], 'receipt_warehouse_id': ids['wh'],
        })
        assert r_wo.status_code == 200, r_wo.get_data(as_text=True)
        wo_id = r_wo.get_json()['id']
        assert wh_c.post(f'/work_order/{wo_id}/release', json={}).status_code == 200

        # 下推标准领料草稿 3 RM
        r_push = wh_c.post(f'/work_order/{wo_id}/create_requisition', json={
            'requisition_kind': 'standard', 'items': [{'material_id': ids['rm'], 'quantity': 3}],
        })
        assert r_push.status_code == 200, r_push.get_data(as_text=True)
        req_id = r_push.get_json()['id']

        # 打开领料编辑页必须渲染 input[name="over_issue_reason"]
        edit_html = wh_c.get(f'/requisition/{req_id}').get_data(as_text=True)
        assert BeautifulSoup(edit_html, 'html.parser').select_one('input[name="over_issue_reason"]') is not None

        # 改大到 10 超领而不填原因 -> 400
        bad_res = document_post(wh_c, '/requisition/save_table', json={
            'order_id': req_id, 'header': {'warehouse_id': ids['wh']},
            'items': [{'material_id': ids['rm'], 'code': 'RM-T', 'quantity': 10, 'unit_id': ids['unit']}],
        })
        assert bad_res.status_code == 400, bad_res.get_data(as_text=True)

        # 页面填妥 over_issue_reason 后保存 -> 200 并回显
        ok_res = document_post(wh_c, '/requisition/save_table', json={
            'order_id': req_id,
            'header': {'warehouse_id': ids['wh'], 'over_issue_reason': '来料损耗现场补领'},
            'items': [{'material_id': ids['rm'], 'code': 'RM-T', 'quantity': 10, 'unit_id': ids['unit']}],
        })
        assert ok_res.status_code == 200, ok_res.get_data(as_text=True)
        reloaded = wh_c.get(f'/requisition/{req_id}').get_data(as_text=True)
        assert '来料损耗现场补领' in reloaded

        comp_res = wh_c.post(f'/requisition/{req_id}/complete', json={})
        assert comp_res.status_code == 200, comp_res.get_data(as_text=True)
        with w.app.app_context():
            assert w.db.session.get(w.Material, ids['rm']).stock == 90.0
    finally:
        with w.app.app_context():
            w.db.session.remove()
            w.db.drop_all()


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_requisition_report_work_order_return_alignment_http():
    """缺陷 3 端到端：工单多笔领料 + 工单直推生产退料时，领退料明细表网页/导出/内存与工单用料分析表净领完全一致。"""
    from openpyxl import load_workbook
    w = _import_isolated_app()
    try:
        ids = _seed_trial_env(w)
        prod_c, wh_c = _login(w, 'prod1', 'Pass123!'), _login(w, 'wh1', 'Pass123!')
        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '1')
            w.db.session.commit()

        # 建工单：计划 10.5 FG -> BOM 计划 21 RM
        r_wo = prod_c.post('/work_order/add', json={
            'material_id': ids['fg'], 'bom_id': ids['bom'], 'planned_quantity': 10.5,
            'issue_warehouse_id': ids['wh'], 'receipt_warehouse_id': ids['wh'],
        })
        assert r_wo.status_code == 200, r_wo.get_data(as_text=True)
        wo_id = r_wo.get_json()['id']
        assert wh_c.post(f'/work_order/{wo_id}/release', json={}).status_code == 200

        # 领料 1：标准 21 -> 过账
        r1 = wh_c.post(f'/work_order/{wo_id}/create_requisition', json={
            'requisition_kind': 'standard', 'items': [{'material_id': ids['rm'], 'quantity': 21}],
        })
        assert r1.status_code == 200, r1.get_data(as_text=True)
        req1_id, req1_no = r1.get_json()['id'], r1.get_json()['req_no']
        assert wh_c.post(f'/requisition/{req1_id}/complete', json={}).status_code == 200

        # 领料 2：超领补料 4 -> 过账
        r2 = wh_c.post(f'/work_order/{wo_id}/create_requisition', json={
            'requisition_kind': 'supplement', 'over_issue_reason': '工序损耗补领',
            'items': [{'material_id': ids['rm'], 'quantity': 4}],
        })
        assert r2.status_code == 200, r2.get_data(as_text=True)
        req2_id, req2_no = r2.get_json()['id'], r2.get_json()['req_no']
        assert wh_c.post(f'/requisition/{req2_id}/complete', json={}).status_code == 200

        # 工单直推生产退料 3 -> 过账（应归集优先扣减最近一笔 REQ2）
        ret_res = wh_c.post(f'/work_order/{wo_id}/create_return_in', json={'items': [{'material_id': ids['rm'], 'quantity': 3}]})
        assert ret_res.status_code == 200, ret_res.get_data(as_text=True)
        ret_in_id = ret_res.get_json()['id']
        assert wh_c.post(f'/in_order/{ret_in_id}/complete', json={}).status_code == 200

        # 1) /report/api/requisition（SQL 路径）
        api_req = wh_c.get(f"/report/api/requisition?warehouse_id={ids['wh']}")
        assert api_req.status_code == 200, api_req.get_data(as_text=True)
        payload = api_req.get_json()
        assert payload['summary']['quantity'] == 25.0
        assert payload['summary']['return_quantity'] == 3.0
        assert payload['summary']['net_quantity'] == 22.0
        rows_by_no = {r['req_no']: r for r in payload['data']}
        assert rows_by_no[req1_no]['return_quantity'] == 0.0 and rows_by_no[req1_no]['net_quantity'] == 21.0
        assert rows_by_no[req2_no]['return_quantity'] == 3.0 and rows_by_no[req2_no]['net_quantity'] == 1.0

        # 2) Excel 导出三端数值一致
        exp_req = wh_c.get(f"/report/api/requisition?warehouse_id={ids['wh']}&export=excel")
        assert exp_req.status_code == 200
        wb = load_workbook(io.BytesIO(exp_req.data))
        ws = wb.active
        headers = [c for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
        ret_idx = headers.index('生产退料量')
        net_idx = headers.index('净领用量')
        data_rows = list(ws.iter_rows(min_row=2, values_only=True))
        assert round(sum(float(r[ret_idx] or 0) for r in data_rows if r[0] and r[0] != '合计'), 4) == 3.0
        assert round(sum(float(r[net_idx] or 0) for r in data_rows if r[0] and r[0] != '合计'), 4) == 22.0

        # 3) 内存路径 _build_requisition_report 一致
        with w.app.app_context():
            filters = {
                'warehouse_id': ids['wh'],
                'warehouse_ids': [ids['wh']],
                'all_warehouses': False,
                'include_prices': True,
            }
            _, mem_rows, mem_sum = w._build_requisition_report(filters)
            assert mem_sum['return_quantity'] == 3.0 and mem_sum['net_quantity'] == 22.0
            mem_by_no = {r['req_no']: r for r in mem_rows}
            assert mem_by_no[req2_no]['return_quantity'] == 3.0 and mem_by_no[req2_no]['net_quantity'] == 1.0

        # 4) 与 /report/api/requisition_variance 净领口径完全对齐
        api_var = wh_c.get(f"/report/api/requisition_variance?warehouse_id={ids['wh']}")
        assert api_var.status_code == 200, api_var.get_data(as_text=True)
        var_rows = api_var.get_json()['data']
        assert len(var_rows) == 1
        assert var_rows[0]['net_issued_qty'] == 22.0
    finally:
        with w.app.app_context():
            w.db.session.remove()
            w.db.drop_all()


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_system_settings_price_dimension_toggle_http():
    """缺陷 4 端到端：仅 admin 可在 /system_settings/save 开关 price_dimension_enabled，实时控制全报表价格显隐。"""
    from bs4 import BeautifulSoup
    w = _import_isolated_app()
    try:
        ids = _seed_trial_env(w)
        admin_c = _login(w, 'admin', 'Pass123!')
        wh_c = _login(w, 'wh1', 'Pass123!')
        prod_c = _login(w, 'prod1', 'Pass123!')

        # 非 admin 无权访问设置保存 -> 403
        assert wh_c.post('/system_settings/save', data={'price_dimension_enabled': '1'}).status_code == 403
        assert prod_c.post('/system_settings/save', data={'price_dimension_enabled': '1'}).status_code == 403

        # admin 页面可看到 price_dimension_enabled 开关
        settings_html = admin_c.get('/system_settings').get_data(as_text=True)
        assert 'name="price_dimension_enabled"' in settings_html

        # admin 开启 price_dimension_enabled=1
        save_on = admin_c.post('/system_settings/save', data={'price_dimension_enabled': '1'}, content_type='application/x-www-form-urlencoded')
        assert save_on.status_code == 200, save_on.get_data(as_text=True)

        api_on = admin_c.get(f"/report/api/requisition?warehouse_id={ids['wh']}").get_json()
        assert 'amount' in [c['field'] for c in api_on['columns']]
        view_on = admin_c.get(f"/report/view/requisition?warehouse_id={ids['wh']}").get_data(as_text=True)
        card_on = BeautifulSoup(view_on, 'html.parser').select_one('#reportAmountCard')
        assert card_on is not None and not card_on.has_attr('hidden')

        # admin 关闭（不勾选传空 -> '0'）
        save_off = admin_c.post('/system_settings/save', data={}, content_type='application/x-www-form-urlencoded')
        assert save_off.status_code == 200, save_off.get_data(as_text=True)

        api_off = admin_c.get(f"/report/api/requisition?warehouse_id={ids['wh']}").get_json()
        assert 'amount' not in [c['field'] for c in api_off['columns']]
        view_off = admin_c.get(f"/report/view/requisition?warehouse_id={ids['wh']}").get_data(as_text=True)
        card_off = BeautifulSoup(view_off, 'html.parser').select_one('#reportAmountCard')
        assert card_off is not None and card_off.has_attr('hidden')
    finally:
        with w.app.app_context():
            w.db.session.remove()
            w.db.drop_all()
