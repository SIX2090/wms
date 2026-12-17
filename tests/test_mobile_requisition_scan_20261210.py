# -*- coding: utf-8 -*-
"""手机端工单领料扫码入口（BUG-2026-12-10-007）专项回归测试。

覆盖范围：
- A9 独立单元测试（Windows / Linux 离线均运行）：
  `test_parse_mobile_requisition_scan_code`
  `test_apply_mobile_scan_verify_hit`
  `test_validate_mobile_requisition_overrides`
  `test_complete_requisition_in_tx`
- Part A 离线契约与模板/JS 校验：
  1. `mobile_home.html` 开放「工单领料」卡片与 `admin`/`warehouse`/`production` 角色限制；
  2. `mobile_requisition.html` 真实 Jinja2 渲染（含 `static_asset_version` 标准参数、零内联 script、零单价金额）；
  3. `mobile-requisition.js` 零裸 `fetch(`、标准 `X-Idempotency-Key`、`X-WMS-Document-Revision`、`isSecureContext` 与 `pagehide` 释放；
  4. `requisition_print.html`、`document_print.html` 与 `work_order.py::work_order_print` 单号二维码角标；
  5. 守卫 `_mobile_app_nav.html`（5 格底栏）与 `mobile_scan.html`（5 Tab）不被改动破坏。
- Part B 隔离内存库端到端全闭环测试（仅 Linux 隔离 CI 运行 `_IS_LINUX_ISOLATED`）：
  RBAC 矩阵、Session + Bearer Token 双通道、R2 多仓隔离、扫单定位、扫码核料、未扫 409 二次确认、
  409 修订冲突检测、超领原因必填、库位门禁、三账守恒与工单同步、quick_pick 异常零残留草稿、
  X-Idempotency-Key 幂等防重、零单价零金额响应及打印页 `/api/qrcode/` 输出校验。
"""
from __future__ import annotations

import ast
import math
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.mobile_requisition_service import (  # noqa: E402
    apply_mobile_scan_verify_hit,
    parse_mobile_requisition_scan_code,
    validate_mobile_requisition_overrides,
)

_IS_LINUX_ISOLATED = (
    sys.platform != 'win32'
    and os.environ.get('DATABASE_URL', '').startswith('sqlite:///:memory:')
    and os.environ.get('WMS_DATABASE_URI', '').startswith('sqlite:///:memory:')
)


def _read_text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding='utf-8')


def _jinja_env() -> jinja2.Environment:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(APP_DIR / 'templates')),
        autoescape=True,
    )

    def _mock_url_for(ep, **kw):
        if ep == 'static':
            return '/static/' + str(kw.get('filename') or '').lstrip('/')
        if 'data' in kw:
            return '/' + ep + '/' + str(kw['data'])
        if 'id' in kw:
            return '/' + ep + '/' + str(kw['id'])
        return '/' + ep

    env.globals.update(
        url_for=_mock_url_for,
        csrf_token=lambda: 'test-csrf-token',
        config={'STATIC_VERSION': 'test-v1'},
        static_asset_version=lambda name: 'test-v1',
        request=SimpleNamespace(args={'mobile': '1'}, path='/mobile/requisition', endpoint='mobile_requisition_page', full_path='/mobile/requisition?mobile=1'),
        current_user=SimpleNamespace(is_authenticated=True, role='warehouse', username='wh1', id=1),
        price_dimension_enabled=True,
        location_management_enabled=False,
        inventory_alert_enabled=True,
        inline_shell_actions=False,
        runtime_external_paused=False,
        print_alert_unread_count=0,
        ai_llm_active=False,
        ai_menu_capabilities={'replenishment_smart': True, 'inventory_health': True},
        h5_app=True,
        ui_asset_url=lambda x: f'/static/{x}',
    )
    env.filters['quantity'] = lambda v: f'{float(v or 0):g}'
    env.filters['currency_cn'] = lambda v: f'{float(v or 0):.2f}'
    import runpy
    contracts = runpy.run_path(str(ROOT / 'app/services/document_contracts.py'))
    env.globals.update(document_terms=contracts['document_terms'], line_terms=contracts['line_terms'])
    return env


def _assert_no_price_keys(obj):
    forbidden = {'price', 'amount', 'unit_price', 'total_amount', 'cost', 'unit_cost'}
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert str(k).lower() not in forbidden, f'移动端工单领料响应违规暴露价格/金额字段: {k}'
            _assert_no_price_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_price_keys(item)


# ==============================================================================
# A9 独立单元测试（Windows / Linux 离线均执行）
# ==============================================================================

def test_parse_mobile_requisition_scan_code():
    assert parse_mobile_requisition_scan_code(None) == {'kind': 'empty', 'value': ''}
    assert parse_mobile_requisition_scan_code('   \r\n ') == {'kind': 'empty', 'value': ''}
    assert parse_mobile_requisition_scan_code(' req26120001 \r\n') == {
        'kind': 'requisition',
        'value': 'REQ26120001',
    }
    assert parse_mobile_requisition_scan_code('WO26120008') == {
        'kind': 'work_order',
        'value': 'WO26120008',
    }
    assert parse_mobile_requisition_scan_code('wo-2026-01') == {
        'kind': 'work_order',
        'value': 'WO-2026-01',
    }
    assert parse_mobile_requisition_scan_code(' 6901234567890 ') == {
        'kind': 'material',
        'value': '6901234567890',
    }
    assert parse_mobile_requisition_scan_code('Mat-Abc-01') == {
        'kind': 'material',
        'value': 'Mat-Abc-01',
    }


def test_apply_mobile_scan_verify_hit():
    base_lines = [
        {'id': 11, 'material_id': 101, 'quantity': 2.0, 'scanned_qty': 0.0},
        {'id': 12, 'material_id': 101, 'quantity': 3.0, 'scanned_qty': 0.0},
        {'id': 13, 'material_id': 102, 'quantity': 5.0, 'scanned_qty': 0.0},
    ]

    # 1. 首次命中同物料第 1 行累加 1
    r1 = apply_mobile_scan_verify_hit(base_lines, 101, step=1)
    assert r1['matched'] is True
    assert r1['in_order'] is True
    assert r1['hit_item_id'] == 11
    assert r1['new_scanned_qty'] == 1.0
    assert r1['over_planned'] is False
    assert r1['unscanned_count'] == 2
    # 纯函数不得就地修改调用方原 list/dict
    assert base_lines[0]['scanned_qty'] == 0.0

    # 2. 继续扫满第 1 行，再扫第 3 次应优先落到同物料未满的第 2 行
    r2 = apply_mobile_scan_verify_hit(r1['lines'], 101, step=1)
    assert r2['hit_item_id'] == 11
    assert r2['new_scanned_qty'] == 2.0
    r3 = apply_mobile_scan_verify_hit(r2['lines'], 101, step=1)
    assert r3['hit_item_id'] == 12
    assert r3['new_scanned_qty'] == 1.0

    # 3. 单步超量提示 over_planned=True（宽松辅助不拦截）
    r_over = apply_mobile_scan_verify_hit(r3['lines'], 102, step=6.5)
    assert r_over['matched'] is True
    assert r_over['over_planned'] is True
    assert r_over['unscanned_count'] == 0

    # 4. 非单内错料拦截
    r_miss = apply_mobile_scan_verify_hit(base_lines, 999, step=1)
    assert r_miss['matched'] is False
    assert r_miss['in_order'] is False
    assert '不在当前领料单明细' in r_miss['message']

    # 5. 非法 step <= 0 或无效 material_id 边界
    r_zero = apply_mobile_scan_verify_hit(base_lines, 101, step=0)
    assert r_zero['matched'] is False
    r_neg = apply_mobile_scan_verify_hit(base_lines, 101, step=-2)
    assert r_neg['matched'] is False
    r_bad_mid = apply_mobile_scan_verify_hit(base_lines, None, step=1)
    assert r_bad_mid['matched'] is False


def test_validate_mobile_requisition_overrides():
    item_map = {
        11: {'material_id': 101, 'quantity': 5.0},
        12: {'material_id': 102, 'quantity': 3.0},
    }

    # 1. 空明细单据拒绝对接
    ok_empty_doc, _, msg_empty_doc = validate_mobile_requisition_overrides([], {})
    assert ok_empty_doc is False and '没有任何明细' in msg_empty_doc

    # 2. 存在未扫码行且 confirm_unscanned=False 要求二次确认
    ok_confirm, data_confirm, _ = validate_mobile_requisition_overrides(
        None, item_map, unconfirmed_unscanned_count=1, confirm_unscanned=False,
    )
    assert ok_confirm is False
    assert data_confirm == {'requires_confirm': True, 'unscanned_count': 1}

    # 3. confirm_unscanned=True 且不传 items 表示按原数放行
    ok_pass, data_pass, err_pass = validate_mobile_requisition_overrides(
        None, item_map, unconfirmed_unscanned_count=1, confirm_unscanned=True,
    )
    assert ok_pass is True and err_pass == ''
    assert data_pass == {'updates': {}, 'changed': False}

    # 4. 正常覆盖实发数量
    ok_mod, data_mod, _ = validate_mobile_requisition_overrides(
        [{'item_id': 11, 'quantity': 6.25}],
        item_map,
        unconfirmed_unscanned_count=0,
    )
    assert ok_mod is True
    assert data_mod == {'updates': {11: 6.25}, 'changed': True}

    # 5. 异常输入拦截：越界 item_id / 重复 / 零 / 负 / NaN / 字符串
    for bad in (
        [{'item_id': 999, 'quantity': 1}],
        [{'item_id': 11, 'quantity': 1}, {'item_id': 11, 'quantity': 2}],
        [{'item_id': 11, 'quantity': 0}],
        [{'item_id': 11, 'quantity': -3}],
        [{'item_id': 11, 'quantity': math.nan}],
        [{'item_id': 11, 'quantity': 'abc'}],
        [{'item_id': 11, 'quantity': 0.001}],
    ):
        bad_ok, _, _ = validate_mobile_requisition_overrides(bad, item_map)
        assert bad_ok is False


def test_complete_requisition_in_tx():
    src = _read_text('app/services/requisition_completion.py')
    req_route_src = _read_text('app/routes/requisition.py')
    mr_route_src = _read_text('app/routes/mobile_requisition.py')
    assert 'def complete_requisition_in_tx(' in src
    assert '_acquire_order_write_lock' in src
    assert 'already_locked' in src
    assert 'verify_document_revision' in src
    assert 'apply_stock_delta' in src
    assert 'sync_work_order_execution_from_db' in src
    assert 'stage_stock_document_snapshot' in src
    assert 'if commit:' in src and 'db.session.flush()' in src
    assert 'complete_requisition_in_tx(id)' in req_route_src
    assert 'already_locked=True' in mr_route_src


# ==============================================================================
# Part A 离线契约与模板 / JS / RBAC 静态校验
# ==============================================================================

def test_part_a_mobile_home_card_and_nav_contracts():
    home_src = _read_text('app/templates/mobile_home.html')
    assert "url_for('mobile_requisition_page', mobile='1')" in home_src
    assert "'admin', 'warehouse', 'production'" in home_src
    assert '工单领料' in home_src
    # 守卫既有 10 张 .h5-function-card / <strong> 首页顺序与原生对齐契约不被破坏
    assert "class=\"h5-requisition-banner\"" in home_src
    assert '<strong>工单领料</strong>' not in home_src

    # 守卫底栏 5 格与扫码页 5 Tab 未被篡改（渲染 _mobile_app_nav.html 验证真实链接数量）
    nav_rendered = _jinja_env().get_template('_mobile_app_nav.html').render()
    assert nav_rendered.count('<a ') == 5
    scan_src = _read_text('app/templates/mobile_scan.html')
    assert scan_src.count('class="mobile-scan-tab ') == 5

    # 校验全部 /mobile/api POST 写端点显式加入 csrf.exempt
    mr_src = _read_text('app/routes/mobile_requisition.py')
    for ep in (
        'mobile_api_requisition_resolve_scan',
        'mobile_api_requisition_from_work_order',
        'mobile_api_requisition_complete',
        'mobile_api_requisition_quick_pick',
    ):
        assert ep in mr_src and 'csrf.exempt' in mr_src


def test_part_a_mobile_requisition_template_and_js_contracts():
    env = _jinja_env()
    tpl_src = _read_text('app/templates/mobile_requisition.html')
    inline_scripts = re.findall(r'<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>', tpl_src, re.S | re.I)
    assert not any(body.strip() for body in inline_scripts)

    html = env.get_template('mobile_requisition.html').render(
        location_enabled=True,
        active_warehouses=['主仓', '备仓'],
        initial_req_no='',
        initial_wo_no='',
        initial_req_id=0,
        initial_wo_id=0,
        initial_tab='pending',
    )
    assert 'mobileRequisitionShell' in html
    assert 'reqScanInput' in html
    assert 'detailCompleteBtn' in html
    assert '/static/js/mobile-requisition.js?v=test-v1' in html
    assert '/static/cdn/zxing-library-0.23.0.min.js' in html
    assert '单价' not in tpl_src and '金额' not in tpl_src

    js_src = _read_text('app/static/js/mobile-requisition.js')
    assert 'fetch(' not in js_src
    assert 'WMS.api.get' in js_src
    assert 'WMS.api.postRaw' in js_src
    assert 'X-Idempotency-Key' in js_src
    assert 'X-WMS-Document-Revision' in js_src
    assert 'isSecureContext' in js_src
    assert 'pagehide' in js_src


def test_part_a_print_qrcode_templates_and_route():
    env = _jinja_env()
    req_obj = SimpleNamespace(
        req_no='REQ26120001',
        date=date(2026, 12, 10),
        warehouse='主仓',
        location='A-01',
        production_order='WO26120001',
        picker='张三',
        purpose='工单领料',
        bom=SimpleNamespace(bom_no='BOM-001'),
        status='pending',
        operator=SimpleNamespace(username='wh1'),
        created_at=datetime(2026, 12, 10, 9, 30),
        items=[],
        remark='',
    )
    req_html = env.get_template('requisition_print.html').render(requisition=req_obj)
    assert '/api_qrcode_image' in req_html
    assert 'REQ26120001' in req_html

    doc_html = env.get_template('document_print.html').render(
        doc={
            'title': '生产工单 / 领料对照单',
            'subtitle': 'MANUFACTURING WORK ORDER',
            'number_label': '工单号',
            'number': 'WO26120001',
            'show_qrcode': True,
            'date': '2026-12-10',
            'status_label': '已下达',
            'info': [],
            'columns': [],
            'rows': [],
            'total_quantity': 0,
            'total_amount': None,
            'signatures': [],
            'print_time': datetime(2026, 12, 10, 9, 30),
        }
    )
    assert '/api_qrcode_image' in doc_html
    assert 'WO26120001' in doc_html

    wo_route_src = _read_text('app/routes/work_order.py')
    assert "'show_qrcode': True" in wo_route_src


def test_part_a_mobile_requisition_routes_rbac_and_wiring():
    src = _read_text('app/routes/mobile_requisition.py')
    mobile_src = _read_text('app/routes/mobile.py')
    assert 'register_mobile_requisition_routes(\n        app, _web_or_api_role_required=_web_or_api_role_required,' in mobile_src
    assert 'find_mobile_material=lambda code: find_mobile_material(code)' in mobile_src
    assert "if current_user.role not in ('admin', 'warehouse', 'production'):" in src
    assert 'abort(403)' in src

    tree = ast.parse(src)
    route_names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            decos = [ast.unparse(d) for d in node.decorator_list]
            if any('app.route' in d for d in decos):
                route_names.append(node.name)
                if node.name == 'mobile_requisition_page':
                    assert any("require_role('warehouse', 'production')" in d for d in decos)
                else:
                    assert any("_web_or_api_role_required('warehouse', 'production')" in d for d in decos)
    assert len(route_names) == 7


# ==============================================================================
# Part B 隔离内存库端到端全闭环测试（仅 Linux 隔离 CI 执行）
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
    assert c.post('/login', data={'username': username, 'password': password}).status_code in (200, 302)
    return c


def _setup_mobile_req_env(w):
    from werkzeug.security import generate_password_hash
    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        pwd = generate_password_hash('Pass123!')
        users = {}
        for uname, role in (
            ('admin', 'admin'),
            ('wh1', 'warehouse'),
            ('prod1', 'production'),
            ('fin1', 'finance'),
            ('view1', 'viewer'),
        ):
            u = w.User(username=uname, password_hash=pwd, role=role, must_change_password=False)
            w.db.session.add(u)
            users[uname] = u
        wh1 = w.Warehouse(code='WH1', name='主仓', status='active', is_default=True)
        wh2 = w.Warehouse(code='WH2', name='备仓', status='active')
        unit = w.Unit(code='PCS', name='个')
        w.db.session.add_all([wh1, wh2, unit])
        w.db.session.flush()

        fg = w.Material(code='FG-MOB-1', name='蓝牙音箱A', unit_id=unit.id, stock=0, price=300, supply_type='manufacture', status='active')
        rm1 = w.Material(code='RM-MOB-1', name='喇叭单元', unit_id=unit.id, stock=120, price=25, supply_type='purchase', status='active')
        rm2 = w.Material(code='RM-MOB-2', name='控制主板', unit_id=unit.id, stock=65, price=80, supply_type='purchase', status='active')
        rm_other = w.Material(code='RM-MOB-9', name='无关螺丝', unit_id=unit.id, stock=50, price=1, supply_type='purchase', status='active')
        w.db.session.add_all([fg, rm1, rm2, rm_other])
        w.db.session.flush()

        for mat_obj, wh_obj, qty in ((rm1, wh1, 20.0), (rm1, wh2, 100.0), (rm2, wh1, 15.0), (rm2, wh2, 50.0), (rm_other, wh1, 50.0)):
            w.db.session.add(w.StockTransaction(
                material_id=mat_obj.id, warehouse_id=wh_obj.id, location=wh_obj.name,
                quantity=qty, transaction_type='opening', reference_type='opening_stock', reference_id=1,
            ))

        bom = w.BOM(bom_no='BOM-MOB-1', product_code='FG-MOB-1', product_name='蓝牙音箱A', version='1.0', status='active')
        w.db.session.add(bom)
        w.db.session.flush()
        w.db.session.add_all([
            w.BOMItem(bom_id=bom.id, material_id=rm1.id, quantity=2, unit_id=unit.id),
            w.BOMItem(bom_id=bom.id, material_id=rm2.id, quantity=1, unit_id=unit.id),
        ])

        wo = w.WorkOrder(
            work_order_no='WO26129001',
            material_id=fg.id,
            bom_id=bom.id,
            issue_warehouse_id=wh1.id,
            receipt_warehouse_id=wh1.id,
            planned_quantity=5,
            completed_quantity=0,
            status='released',
            source_type='manual',
            operator_id=users['prod1'].id,
        )
        w.db.session.add(wo)
        w.db.session.flush()
        w.db.session.add_all([
            w.WorkOrderMaterial(work_order_id=wo.id, material_id=rm1.id, per_unit_qty=2, planned_qty=10, issued_qty=0, returned_qty=0, unit_id=unit.id),
            w.WorkOrderMaterial(work_order_id=wo.id, material_id=rm2.id, per_unit_qty=1, planned_qty=5, issued_qty=0, returned_qty=0, unit_id=unit.id),
        ])

        raw_token = 'tok-mobile-prod-20261210'
        w.db.session.add(w.ApiToken(
            user_id=users['prod1'].id,
            token=w.hash_access_token(raw_token),
            expires_at=datetime.now() + timedelta(days=1),
            revoked=False,
        ))
        w.db.session.commit()
        return {
            'wo': wo.id, 'wh1': wh1.id, 'wh2': wh2.id,
            'rm1': rm1.id, 'rm2': rm2.id, 'rm_other': rm_other.id,
            'prod1': users['prod1'].id, 'token': raw_token,
        }


def _teardown_mobile_req_env(w):
    with w.app.app_context():
        w.db.session.remove()
        w.db.drop_all()


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_mobile_requisition_rbac_and_page_entry():
    w = _import_isolated_app()
    try:
        _setup_mobile_req_env(w)
        anon_c = w.app.test_client()
        assert anon_c.get('/mobile/api/requisition/tasks').status_code == 401
        assert anon_c.get('/mobile/requisition?mobile=1').status_code in (302, 401)

        view_c = _login(w, 'view1', 'Pass123!')
        fin_c = _login(w, 'fin1', 'Pass123!')
        wh_c = _login(w, 'wh1', 'Pass123!')
        prod_c = _login(w, 'prod1', 'Pass123!')

        r_view = view_c.get('/mobile/requisition?mobile=1')
        assert r_view.status_code == 302, f'viewer HTML expected 302 redirect got {r_view.status_code}'
        r_view_json = view_c.get('/mobile/requisition?mobile=1', headers={'Accept': 'application/json'})
        assert r_view_json.status_code == 403, f'viewer JSON expected 403 got {r_view_json.status_code}'
        assert view_c.get('/mobile/api/requisition/tasks').status_code == 403
        r_fin_page = fin_c.get('/mobile/requisition?mobile=1')
        assert r_fin_page.status_code == 403, f'finance page expected 403 got {r_fin_page.status_code}'
        r_fin_api = fin_c.get('/mobile/api/requisition/tasks')
        assert r_fin_api.status_code == 403, f'finance api expected 403 got {r_fin_api.status_code}'
        r_fin_scan = fin_c.post('/mobile/api/requisition/resolve_scan', json={'code': 'WO26129001'})
        assert r_fin_scan.status_code == 403, f'finance scan expected 403 got {r_fin_scan.status_code}'

        home_html = prod_c.get('/mobile').get_data(as_text=True)
        assert '工单领料' in home_html
        redir = wh_c.get('/mobile/requisition')
        assert redir.status_code == 302 and 'mobile=1' in redir.headers['Location']
        page_html = wh_c.get('/mobile/requisition?mobile=1').get_data(as_text=True)
        assert 'mobileRequisitionShell' in page_html
    finally:
        _teardown_mobile_req_env(w)


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_mobile_requisition_bearer_scan_and_push_idempotent():
    w = _import_isolated_app()
    try:
        ids = _setup_mobile_req_env(w)
        anon_c = w.app.test_client()
        bearer_headers = {'Authorization': f'Bearer {ids["token"]}'}

        scan_wo = anon_c.post('/mobile/api/requisition/resolve_scan', json={'code': 'wo26129001'}, headers=bearer_headers)
        assert scan_wo.status_code == 200, scan_wo.get_data(as_text=True)
        scan_wo_json = scan_wo.get_json()
        assert scan_wo_json['kind'] == 'work_order', scan_wo_json
        _assert_no_price_keys(scan_wo_json)
        by_code = {ln['material_code']: ln for ln in scan_wo_json['data']['lines']}
        assert by_code['RM-MOB-1']['warehouse_stock'] == 20.0, by_code
        assert by_code['RM-MOB-2']['warehouse_stock'] == 15.0, by_code

        payload = {
            'requisition_kind': 'standard',
            'picker': '李四',
            'items': [
                {'material_id': ids['rm1'], 'quantity': 4},
                {'material_id': ids['rm2'], 'quantity': 2},
            ],
        }
        push_r = anon_c.post(
            f"/mobile/api/requisition/from_work_order/{ids['wo']}",
            json=payload,
            headers={**bearer_headers, 'X-Idempotency-Key': 'idem-push-1'},
        )
        assert push_r.status_code == 200, push_r.get_json()
        req1_id = push_r.get_json()['data']['id']

        push_retry = anon_c.post(
            f"/mobile/api/requisition/from_work_order/{ids['wo']}",
            json=payload,
            headers={**bearer_headers, 'X-Idempotency-Key': 'idem-push-1'},
        )
        assert push_retry.status_code == 200, push_retry.get_json()
        assert push_retry.get_json()['data']['id'] == req1_id
    finally:
        _teardown_mobile_req_env(w)


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_mobile_requisition_verify_conflicts_and_complete():
    w = _import_isolated_app()
    try:
        ids = _setup_mobile_req_env(w)
        anon_c = w.app.test_client()
        wh_c = _login(w, 'wh1', 'Pass123!')
        bearer_headers = {'Authorization': f'Bearer {ids["token"]}'}

        push_r = anon_c.post(
            f"/mobile/api/requisition/from_work_order/{ids['wo']}",
            json={
                'requisition_kind': 'standard',
                'items': [{'material_id': ids['rm1'], 'quantity': 4}, {'material_id': ids['rm2'], 'quantity': 2}],
            },
            headers=bearer_headers,
        )
        assert push_r.status_code == 200, push_r.get_json()
        req1_id = push_r.get_json()['data']['id']
        req1_no = push_r.get_json()['data']['req_no']

        scan_req = wh_c.post('/mobile/api/requisition/resolve_scan', json={'code': req1_no})
        assert scan_req.status_code == 200, scan_req.get_json()
        req_detail = scan_req.get_json()['data']
        _assert_no_price_keys(req_detail)
        rev_wh = req_detail['revision']
        item_map = {it['material_id']: it['id'] for it in req_detail['items']}
        assert {it['warehouse_stock'] for it in req_detail['items']} == {20.0, 15.0}

        hit_ok = wh_c.post('/mobile/api/requisition/resolve_scan', json={'code': 'RM-MOB-1', 'current_req_id': req1_id}).get_json()
        assert hit_ok['kind'] == 'material' and hit_ok['data']['in_order'] is True, hit_ok
        hit_wrong = wh_c.post('/mobile/api/requisition/resolve_scan', json={'code': 'RM-MOB-9', 'current_req_id': req1_id}).get_json()
        assert hit_wrong['kind'] == 'material' and hit_wrong['data']['in_order'] is False, hit_wrong

        unscan_r = wh_c.post(
            f'/mobile/api/requisition/{req1_id}/complete',
            json={
                'revision': rev_wh,
                'unscanned_count': 1,
                'confirm_unscanned': False,
                'items': [{'item_id': item_map[ids['rm1']], 'quantity': 4}, {'item_id': item_map[ids['rm2']], 'quantity': 2}],
            },
        )
        assert unscan_r.status_code == 409 and unscan_r.get_json().get('code') == 'UNSCANNED_CONFIRM_REQUIRED', unscan_r.get_json()

        stale_r = wh_c.post(
            f'/mobile/api/requisition/{req1_id}/complete',
            json={'revision': 'stale-rev-token', 'confirm_unscanned': True},
        )
        assert stale_r.status_code == 409 and stale_r.get_json().get('code') == 'DOCUMENT_EDIT_CONFLICT', stale_r.get_json()

        cross_r = anon_c.post(
            f'/mobile/api/requisition/{req1_id}/complete',
            json={'revision': rev_wh, 'confirm_unscanned': True},
            headers=bearer_headers,
        )
        assert cross_r.status_code == 409 and cross_r.get_json().get('code') == 'DOCUMENT_EDIT_CONFLICT', cross_r.get_json()

        bearer_detail = anon_c.get(f'/mobile/api/requisition/{req1_id}', headers=bearer_headers)
        assert bearer_detail.status_code == 200, bearer_detail.get_json()
        rev_bearer = bearer_detail.get_json()['data']['revision']

        comp_payload = {
            'revision': rev_bearer,
            'unscanned_count': 1,
            'confirm_unscanned': True,
            'items': [{'item_id': item_map[ids['rm1']], 'quantity': 4}, {'item_id': item_map[ids['rm2']], 'quantity': 2}],
        }
        comp_r = anon_c.post(
            f'/mobile/api/requisition/{req1_id}/complete',
            json=comp_payload,
            headers={**bearer_headers, 'X-Idempotency-Key': 'idem-comp-1'},
        )
        assert comp_r.status_code == 200, comp_r.get_json()
        comp_retry = anon_c.post(
            f'/mobile/api/requisition/{req1_id}/complete',
            json=comp_payload,
            headers={**bearer_headers, 'X-Idempotency-Key': 'idem-comp-1'},
        )
        assert comp_retry.status_code == 200 and comp_retry.get_json()['data']['req_no'] == req1_no, comp_retry.get_json()

        with w.app.app_context():
            assert w.db.session.get(w.Material, ids['rm1']).stock == 116.0
            assert w.db.session.get(w.Material, ids['rm2']).stock == 63.0
            wh1_stock = w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, ids['wh1']))
            wh2_stock = w.get_warehouse_stock_quantities(w.db.session.get(w.Warehouse, ids['wh2']))
            assert wh1_stock[ids['rm1']] == 16.0 and wh2_stock[ids['rm1']] == 100.0
            assert wh1_stock[ids['rm2']] == 13.0 and wh2_stock[ids['rm2']] == 50.0
            wo_obj = w.db.session.get(w.WorkOrder, ids['wo'])
            assert wo_obj.status == 'in_progress'
            by_mat = {ln.material_id: ln.issued_qty for ln in wo_obj.materials}
            assert by_mat[ids['rm1']] == 4.0 and by_mat[ids['rm2']] == 2.0
            txns = w.StockTransaction.query.filter_by(reference_type='requisition', reference_id=req1_id).all()
            assert len(txns) == 2 and all(t.operator_id == ids['prod1'] for t in txns)
    finally:
        _teardown_mobile_req_env(w)


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_mobile_requisition_quick_pick_over_issue_and_location():
    w = _import_isolated_app()
    try:
        ids = _setup_mobile_req_env(w)
        wh_c = _login(w, 'wh1', 'Pass123!')
        prod_c = _login(w, 'prod1', 'Pass123!')

        # 1. quick_pick 扣库存失败时绝不残留 pending 草稿
        fail_qp = wh_c.post('/mobile/api/requisition/quick_pick', json={
            'work_order_id': ids['wo'],
            'requisition_kind': 'supplement',
            'over_issue_reason': '测试超库存回滚',
            'auto_complete': True,
            'items': [{'material_id': ids['rm1'], 'quantity': 999}],
        })
        assert fail_qp.status_code == 400, fail_qp.get_json()
        with w.app.app_context():
            assert w.ProductionRequisition.query.filter_by(work_order_id=ids['wo'], status='pending').count() == 0

        # 2. 超额领料未填原因返回 400，填原因过账成功且自动切换 supplement
        no_reason_qp = wh_c.post('/mobile/api/requisition/quick_pick', json={
            'work_order_id': ids['wo'],
            'requisition_kind': 'standard',
            'auto_complete': True,
            'items': [{'material_id': ids['rm1'], 'quantity': 12}],
        })
        assert no_reason_qp.status_code == 400, no_reason_qp.get_json()

        ok_qp = wh_c.post('/mobile/api/requisition/quick_pick', json={
            'work_order_id': ids['wo'],
            'requisition_kind': 'supplement',
            'over_issue_reason': '损耗补领 2 只',
            'auto_complete': True,
            'items': [{'material_id': ids['rm1'], 'quantity': 12}],
        })
        assert ok_qp.status_code == 200, ok_qp.get_json()
        assert ok_qp.get_json()['data']['requisition_kind'] == 'supplement', ok_qp.get_json()

        # 3. 开启库位管理时拦截空库位、携带库位过账成功
        with w.app.app_context():
            w.set_system_setting('location_management_enabled', '1')
            w.db.session.add(w.LocationInventory(material_id=ids['rm2'], warehouse_id=ids['wh1'], location='A-01', quantity=15.0))
            w.db.session.commit()
        try:
            draft_r = prod_c.post(
                f"/mobile/api/requisition/from_work_order/{ids['wo']}",
                json={'items': [{'material_id': ids['rm2'], 'quantity': 2}]},
            )
            assert draft_r.status_code == 200, draft_r.get_json()
            req2_id = draft_r.get_json()['data']['id']
            miss_loc = wh_c.post(f'/mobile/api/requisition/{req2_id}/complete', json={'confirm_unscanned': True})
            assert miss_loc.status_code == 400 and '库位' in miss_loc.get_json()['msg'], miss_loc.get_json()
            ok_loc = wh_c.post(f'/mobile/api/requisition/{req2_id}/complete', json={'location': 'A-01', 'confirm_unscanned': True})
            assert ok_loc.status_code == 200, ok_loc.get_json()
        finally:
            with w.app.app_context():
                w.set_system_setting('location_management_enabled', '0')
                w.db.session.commit()
    finally:
        _teardown_mobile_req_env(w)


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_mobile_requisition_print_qrcode_endpoints():
    w = _import_isolated_app()
    try:
        ids = _setup_mobile_req_env(w)
        prod_c = _login(w, 'prod1', 'Pass123!')
        push_r = prod_c.post(
            f"/mobile/api/requisition/from_work_order/{ids['wo']}",
            json={'items': [{'material_id': ids['rm1'], 'quantity': 2}]},
        )
        assert push_r.status_code == 200, push_r.get_json()
        req_id = push_r.get_json()['data']['id']
        req_no = push_r.get_json()['data']['req_no']

        req_print = prod_c.get(f'/requisition/{req_id}/print')
        assert req_print.status_code == 200
        assert f'/api/qrcode/{req_no}' in req_print.get_data(as_text=True)

        wo_print = prod_c.get(f"/work_order/{ids['wo']}/print")
        assert wo_print.status_code == 200
        assert '/api/qrcode/WO26129001' in wo_print.get_data(as_text=True)
    finally:
        _teardown_mobile_req_env(w)
