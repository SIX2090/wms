# -*- coding: utf-8 -*-
"""生产工单管理（MO）批 1 回归测试（BUG-2026-12-09-013）。

覆盖范围：
- Part A1（A9 独立纯函数单测）：`app/services/work_order_service.py` 全 7 个公开函数。
- Part A2（离线契约）：RBAC/Pydantic 契约、菜单入口与 `base.html` CSP Hash 不变性、
  `scripts/upgrade_schema.py` 对合成存量库建新表加可空列的预览/执行/幂等性。
- Part B（_IS_LINUX_ISOLATED）：隔离内存库端到端集成测试，覆盖手工建单/修改/下达冻结/
  反下达/短缺结案/反结案、销售订单一键下推及防超推、Excel 导出与多角色 RBAC。
"""
from __future__ import annotations

import ast
import base64
import hashlib
import io
import os
import re
import sqlite3
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest
from bs4 import BeautifulSoup
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.work_order_service import (  # noqa: E402
    WORK_ORDER_SOURCE_LABELS,
    WORK_ORDER_STATUS_LABELS,
    build_work_order_material_snapshot,
    can_transition_work_order,
    compute_sales_order_pushable_wo_lines,
    compute_work_order_progress,
    infer_material_supply_type,
    validate_work_order_draft_input,
    work_order_status_label,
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
    env.globals.update(
        url_for=lambda endpoint, **kw: ('/static/' + kw['filename']) if endpoint == 'static' else f'/{endpoint}',
        csrf_token=lambda: 'test-csrf',
        config={'STATIC_VERSION': 'test'},
        STATIC_VERSION='test',
        request=SimpleNamespace(args={}, path='/work_order', endpoint='work_order_list'),
        current_user=SimpleNamespace(is_authenticated=True, role='admin', username='admin', id=1, get_id=lambda: '1'),
        price_dimension_enabled=True,
        location_management_enabled=False,
        inventory_alert_enabled=True,
        runtime_external_paused=False,
        ai_menu_capabilities={'replenishment_planning': True, 'replenishment_smart': True, 'inventory_health': True},
        inline_shell_actions=False,
    )
    return env


# ==============================================================================
# Part A1: A9 纯函数独立单元测试
# ==============================================================================

@pytest.mark.parametrize(('boms', 'existing', 'selected'), (
    ([], False, []),
    ([1, 2], False, []),
    ([1, 2], True, ['2']),
    ([1], True, []),
))
def test_work_order_bom_select_new_and_existing(boms, existing, selected):
    env = _jinja_env()
    template = env.get_template('work_order_add.html')
    values = {'boms': [SimpleNamespace(id=i, bom_no=f'BOM-{i}', product_code='P',
              product_name='Sample', version='1.0') for i in boms], 'warehouses': [],
              'departments': [], 'can_manage_wo': True}
    if existing:
        values['order'] = SimpleNamespace(status='draft', bom_id=2, material=None)
    # Build the real template block, with the same template globals as the route.
    context = template.new_context(values)
    list(template.root_render_func(context))
    result = BeautifulSoup(''.join(template.blocks['work_order_form'](context)), 'html.parser')
    assert [opt['value'] for opt in result.select('#woBomSelect option')] == ['', *map(str, boms)]
    assert [opt['value'] for opt in result.select('#woBomSelect option[selected]')] == selected


def test_work_order_status_label():
    assert WORK_ORDER_STATUS_LABELS['released'] == '已下达'
    assert WORK_ORDER_SOURCE_LABELS['sales_order'] == '销售订单下推'
    assert work_order_status_label('in_progress') == '生产中'
    assert work_order_status_label('unknown') == 'unknown'


def test_infer_material_supply_type():
    assert infer_material_supply_type('subcontract', True) == 'subcontract'
    assert infer_material_supply_type('purchase', True) == 'purchase'
    assert infer_material_supply_type('', True) == 'manufacture'
    assert infer_material_supply_type(None, False) == 'purchase'


def test_validate_work_order_draft_input():
    assert validate_work_order_draft_input('active', 10, True, True) == (True, '')
    ok1, msg1 = validate_work_order_draft_input('inactive', 10, True, True)
    assert not ok1 and '停用' in msg1
    ok2, _ = validate_work_order_draft_input('active', 0, True, True)
    ok3, _ = validate_work_order_draft_input('active', -5, True, True)
    assert not ok2 and not ok3
    ok4, _ = validate_work_order_draft_input('active', 5, False, True)
    ok5, _ = validate_work_order_draft_input('active', 5, True, False)
    assert not ok4 and not ok5
    ok6, msg6 = validate_work_order_draft_input(
        'active', 5, True, True,
        planned_start_date=date(2026, 12, 10),
        planned_end_date=date(2026, 12, 9),
    )
    assert not ok6 and '早于' in msg6


def test_can_transition_work_order():
    assert can_transition_work_order('draft', 'release') == (True, 'released', '')
    assert can_transition_work_order('released', 'release')[0] is False
    assert can_transition_work_order('released', 'unrelease', has_linked_docs=False) == (True, 'draft', '')
    assert can_transition_work_order('released', 'unrelease', has_linked_docs=True)[0] is False

    # 短缺结案必须填原因；足额结案可无原因
    assert can_transition_work_order('in_progress', 'close', completed_qty=4, planned_qty=10, close_reason='')[0] is False
    assert can_transition_work_order('in_progress', 'close', completed_qty=4, planned_qty=10, close_reason='客户砍单') == (True, 'closed', '')
    assert can_transition_work_order('completed', 'close', completed_qty=10, planned_qty=10, close_reason='') == (True, 'closed', '')

    # 反结案按进度恢复
    assert can_transition_work_order('closed', 'reopen', completed_qty=10, planned_qty=10) == (True, 'completed', '')
    assert can_transition_work_order('closed', 'reopen', has_linked_docs=True, completed_qty=2, planned_qty=10) == (True, 'in_progress', '')
    assert can_transition_work_order('closed', 'reopen', has_linked_docs=False, completed_qty=0, planned_qty=10) == (True, 'released', '')

    # 删单仅草稿且无关联单据
    assert can_transition_work_order('draft', 'delete', has_linked_docs=False)[0] is True
    assert can_transition_work_order('released', 'delete', has_linked_docs=False)[0] is False
    assert can_transition_work_order('draft', 'delete', has_linked_docs=True)[0] is False


def test_build_work_order_material_snapshot():
    bom_nodes = {
        1: {
            'product_code': 'FG-1',
            'items': [
                {'material_id': 10, 'material_code': 'SUB-1', 'material_name': '半成品组件', 'unit_id': 1, 'unit': '套', 'quantity': 2, 'scrap_rate': 0.0, 'child_bom_id': 2},
                {'material_id': 20, 'material_code': 'RM-SCREW', 'material_name': '螺丝', 'unit_id': 1, 'unit': '个', 'quantity': 4, 'scrap_rate': 0.1},
            ],
        },
        2: {
            'product_code': 'SUB-1',
            'items': [
                {'material_id': 20, 'material_code': 'RM-SCREW', 'material_name': '螺丝', 'unit_id': 1, 'unit': '个', 'quantity': 3, 'scrap_rate': 0.0},
                {'material_id': 30, 'material_code': 'RM-PLATE', 'material_name': '底板', 'unit_id': 1, 'unit': '片', 'quantity': 1, 'scrap_rate': 0.05},
            ],
        },
    }
    snap = build_work_order_material_snapshot(1, bom_nodes, 10)
    assert not snap['cycle_detected'] and not snap['max_depth_reached']
    by_code = {r['material_code']: r for r in snap['lines']}
    # 螺丝 = (2*3 + 4*(1+0.1)) * 10 = (6 + 4.4)*10 = 104
    assert by_code['RM-SCREW']['planned_qty'] == 104.0
    # 底板 = 2*1*(1+0.05)*10 = 21
    assert by_code['RM-PLATE']['planned_qty'] == 21.0

    # 环路 BOM 检测
    cycle_nodes = {
        1: {'product_code': 'A', 'items': [{'material_id': 2, 'material_code': 'B', 'quantity': 1, 'child_bom_id': 2}]},
        2: {'product_code': 'B', 'items': [{'material_id': 1, 'material_code': 'A', 'quantity': 1, 'child_bom_id': 1}]},
    }
    cycle_snap = build_work_order_material_snapshot(1, cycle_nodes, 5)
    assert cycle_snap['cycle_detected'] is True


def test_work_order_material_plan_two_places():
    from services.work_order_service import build_work_order_material_snapshot, compute_subcontract_bom_issue_plan

    nodes = {1: {'product_code': 'A', 'items': [
        {'material_id': 1, 'quantity': 1.15},
        {'material_id': 2, 'quantity': 0.05},
        {'material_id': 2, 'quantity': 0.05},
        {'material_id': 3, 'quantity': 0.05, 'scrap_rate': 0.1},
    ]}}
    lines = build_work_order_material_snapshot(1, nodes, 1.10)['lines']
    assert [r['planned_qty'] for r in lines] == [1.27, 0.11, 0.06]
    by_ten = build_work_order_material_snapshot(1, nodes, 10)['lines']
    assert by_ten[2]['per_unit_qty'] == 0.06
    assert by_ten[2]['planned_qty'] == 0.55
    products = [{'bom_id': 1, 'quantity': 1.1}, {'bom_id': 1, 'quantity': 1.1}]
    plan = compute_subcontract_bom_issue_plan(products, nodes)
    assert {line['material_id']: line['planned_qty'] for line in plan['items']} == {1: 2.53, 2: 0.22, 3: 0.12}


def test_compute_work_order_progress():
    prog = compute_work_order_progress(
        10, 4,
        [
            {'material_id': 1, 'planned_qty': 20, 'issued_qty': 25, 'returned_qty': 2},  # 净领 23，超领 3
            {'material_id': 2, 'planned_qty': 10, 'issued_qty': 5, 'returned_qty': 0},   # 待领 5
        ],
        planned_end_date=date(2026, 12, 1),
        today=date(2026, 12, 9),
        status='in_progress',
    )
    assert prog['remaining_quantity'] == 6.0
    assert prog['completion_rate'] == 40.0
    assert prog['material_issue_rate'] == 83.3  # (20 + 5) / 30
    assert prog['over_issue_count'] == 1
    assert prog['is_overdue'] is True
    assert prog['lines'][0]['over_issued_qty'] == 3.0
    assert prog['lines'][1]['remaining_to_issue'] == 5.0


def test_compute_sales_order_pushable_wo_lines():
    pushable = compute_sales_order_pushable_wo_lines(
        [{'id': 101, 'material_id': 5, 'material_code': 'FG-1', 'material_name': '成品1', 'quantity': 20, 'shipped_quantity': 4}],
        {101: 6},
        {'FG-1': {'id': 9, 'bom_no': 'BOM-1'}},
    )
    assert pushable[0]['unshipped_quantity'] == 16.0
    assert pushable[0]['pushable_quantity'] == 10.0
    assert pushable[0]['default_bom_id'] == 9


# ==============================================================================
# Part A2: 离线契约、菜单 CSP Hash 与 Schema 升级校验
# ==============================================================================

def test_a2_menu_contracts_csp_and_schema_upgrade():
    app_src = _read_text('app/app.py')
    assert '_assemble_route_setup(' in app_src
    assert 'from assembly.orders import mount_sales, mount_operations' in _read_text('app/assembly/entry_catalog.py')
    assert 'mount_operations' in app_src
    assert 'mount_operations(\n        app,' in _read_text('app/assembly/route_setup.py')
    assert 'register_work_order_routes(app)' in _read_text('app/assembly/orders.py')
    assert "'WO': ((WorkOrder, 'work_order_no'),)" in _read_text('app/services/order_numbering.py')
    merge_preview_src = _read_text('app/services/material_merge_preview.py')
    assert "'work_order'" in merge_preview_src and "'work_order_material'" in merge_preview_src

    env = _jinja_env()
    for role in ('admin', 'warehouse', 'production', 'finance'):
        html = env.get_template('base.html').render(
            current_user=SimpleNamespace(is_authenticated=True, role=role, username='u', id=1),
        )
        soup = BeautifulSoup(html, 'html.parser')
        hrefs = [a.get('href') for a in soup.select('a[href]')]
        assert '/work_order' in hrefs, f'{role} 菜单缺少 /work_order'

    # base.html CSP Hash 不变性
    from services.material_form_policy import SHARED_SCRIPT_HASHES
    rendered = env.get_template('base.html').render(price_dimension_enabled=False)
    actual_hashes = [
        base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        for attrs, body in re.findall(r'<script\b([^>]*)>([\s\S]*?)</script>', rendered)
        if not re.search(r'\bsrc\s*=', attrs) and 'application/json' not in attrs and body.strip()
    ]
    assert actual_hashes == list(SHARED_SCRIPT_HASHES)

    # 校验 sales_order_detail.html 下推按钮权限约束
    so_tpl = _read_text('app/templates/sales_order_detail.html')
    assert "current_user.role in ['admin', 'warehouse', 'production', 'sales']" in so_tpl
    assert 'createWorkOrders()' in so_tpl

    # 校验 models 门面显式导出（防止遗漏 __all__ 导致 Linux/CI import app 报错）
    from models import WorkOrder, WorkOrderMaterial
    assert WorkOrder.__tablename__ == 'work_order'
    assert WorkOrderMaterial.__tablename__ == 'work_order_material'

    # 校验 upgrade_schema.py 对含存量行旧库的兼容性（零阻塞、一次升级、二次幂等）
    from db import db
    import models  # noqa: F401
    from schema_upgrade import plan_schema_upgrade, apply_schema_upgrade

    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE material (id INTEGER PRIMARY KEY, code VARCHAR(50) NOT NULL UNIQUE, name VARCHAR(100) NOT NULL)')
    conn.execute('CREATE TABLE bom_item (id INTEGER PRIMARY KEY, bom_id INTEGER NOT NULL, material_id INTEGER NOT NULL, quantity FLOAT NOT NULL, unit_id INTEGER NOT NULL)')
    conn.execute('CREATE TABLE production_requisition (id INTEGER PRIMARY KEY, req_no VARCHAR(50) NOT NULL UNIQUE, warehouse VARCHAR(100) NOT NULL, location VARCHAR(100) NOT NULL)')
    conn.execute('CREATE TABLE in_order (id INTEGER PRIMARY KEY, order_no VARCHAR(50) NOT NULL UNIQUE, warehouse VARCHAR(100) NOT NULL, location VARCHAR(100) NOT NULL)')
    conn.execute("INSERT INTO material (id, code, name) VALUES (1, 'M1', '存量成品')")
    conn.commit()

    plan1 = plan_schema_upgrade(conn, db.metadata)
    assert plan1['blocked'] == []
    assert any('CREATE TABLE work_order' in s for s in plan1['statements'])
    assert any('CREATE TABLE work_order_material' in s for s in plan1['statements'])
    applied = apply_schema_upgrade(conn, db.metadata)
    assert applied > 0
    plan2 = plan_schema_upgrade(conn, db.metadata)
    assert plan2['statements'] == [] and plan2['blocked'] == []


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


def _login(w, username, password):
    c = w.app.test_client()
    assert c.post('/login', data={'username': username, 'password': password}).status_code in (200, 302)
    return c


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_work_order_lifecycle_sales_push_and_rbac():
    from werkzeug.security import generate_password_hash
    w = _import_isolated_app()

    try:
        with w.app.app_context():
            w.db.drop_all()
            w.db.create_all()
            pwd = generate_password_hash('Pass123!')
            for uname, role in (
                ('admin', 'admin'),
                ('prod1', 'production'),
                ('fin1', 'finance'),
                ('sal1', 'sales'),
                ('view1', 'viewer'),
            ):
                w.db.session.add(w.User(username=uname, password_hash=pwd, role=role, must_change_password=False))
            wh1 = w.Warehouse(code='WH1', name='主仓', status='active', is_default=True)
            wh_off = w.Warehouse(code='WHOFF', name='停用仓', status='inactive', is_default=False)
            unit = w.Unit(code='PCS', name='个')
            cust = w.Customer(code='C01', name='华南机械')
            dept = w.Department(code='D01', name='装配车间', status='active')
            w.db.session.add_all([wh1, wh_off, unit, cust, dept])
            w.db.session.flush()

            fg = w.Material(code='FG-100', name='减速机总成', unit_id=unit.id, stock=0, status='active')
            rm = w.Material(code='RM-200', name='轴承6204', unit_id=unit.id, stock=50, status='active')
            dead_mat = w.Material(code='FG-DEAD', name='停用成品', unit_id=unit.id, stock=0, status='inactive')
            w.db.session.add_all([fg, rm, dead_mat])
            w.db.session.flush()

            bom = w.BOM(bom_no='BOM-100', product_code='FG-100', product_name='减速机总成', version='1.0', status='active')
            w.db.session.add(bom)
            w.db.session.flush()
            w.db.session.add(w.BOMItem(bom_id=bom.id, material_id=rm.id, quantity=2, unit_id=unit.id, scrap_rate=0.1))

            so = w.SalesOrder(
                order_no='SO-TEST-001',
                customer_id=cust.id,
                warehouse=wh1.name,
                warehouse_id=wh1.id,
                delivery_date=date(2026, 12, 20),
                status='confirmed',
                shipment_status='pending',
            )
            w.db.session.add(so)
            w.db.session.flush()
            w.db.session.add(w.SalesOrderItem(sales_order_id=so.id, material_id=fg.id, quantity=10, price=100, amount=1000, shipped_quantity=2))
            w.db.session.commit()

            ids = {
                'wh1': wh1.id, 'wh_off': wh_off.id, 'fg': fg.id, 'dead': dead_mat.id,
                'bom': bom.id, 'dept': dept.id, 'so': so.id,
            }

        prod_c = _login(w, 'prod1', 'Pass123!')
        wh_c = _login(w, 'admin', 'Pass123!')
        fin_c = _login(w, 'fin1', 'Pass123!')
        sal_c = _login(w, 'sal1', 'Pass123!')
        view_c = _login(w, 'view1', 'Pass123!')

        # 1. RBAC 校验
        assert view_c.get('/work_order').status_code == 302
        assert fin_c.get('/work_order').status_code == 200
        assert fin_c.post('/work_order/add', json={
            'material_id': ids['fg'], 'planned_quantity': 5,
            'issue_warehouse_id': ids['wh1'], 'receipt_warehouse_id': ids['wh1'],
        }).status_code == 403

        # 2. 负例拦截（停用物料、停用仓库）
        assert prod_c.post('/work_order/add', json={
            'material_id': ids['dead'], 'planned_quantity': 5,
            'issue_warehouse_id': ids['wh1'], 'receipt_warehouse_id': ids['wh1'],
        }).status_code == 400
        assert prod_c.post('/work_order/add', json={
            'material_id': ids['fg'], 'planned_quantity': 5,
            'issue_warehouse_id': ids['wh_off'], 'receipt_warehouse_id': ids['wh1'],
        }).status_code == 400

        # 3. 手工新建 → 编辑 → 下达冻结 BOM 快照（2*(1+0.1)*5=11）→ 反下达 → 再下达 → 短缺结案 → 反结案
        create_r = prod_c.post('/work_order/add', json={
            'material_id': ids['fg'], 'bom_id': ids['bom'], 'planned_quantity': 4,
            'issue_warehouse_id': ids['wh1'], 'receipt_warehouse_id': ids['wh1'],
            'department_id': ids['dept'], 'planned_end_date': '2026-12-25',
        })
        assert create_r.status_code == 200
        wo_id = create_r.get_json()['id']

        from tests.test_document_edit_conflicts import revision
        edit_token = revision(prod_c, f'/work_order/{wo_id}')
        assert edit_token
        assert prod_c.post(f'/work_order/{wo_id}/update', headers={'X-WMS-Document-Revision': edit_token}, json={
            'planned_quantity': 5, 'bom_id': ids['bom'],
            'issue_warehouse_id': ids['wh1'], 'receipt_warehouse_id': ids['wh1'],
        }).status_code == 200

        assert prod_c.post(f'/work_order/{wo_id}/release', json={}).status_code == 200
        detail_html = prod_c.get(f'/work_order/{wo_id}').get_data(as_text=True)
        assert '已下达' in detail_html and 'RM-200' in detail_html and '11' in detail_html

        # 非草稿禁删
        assert prod_c.post(f'/work_order/{wo_id}/delete', json={}).status_code == 400

        # 反下达 → 再下达 → 结案校验
        assert prod_c.post(f'/work_order/{wo_id}/unrelease', json={}).status_code == 200
        assert prod_c.post(f'/work_order/{wo_id}/release', json={}).status_code == 200
        assert prod_c.post(f'/work_order/{wo_id}/close', json={'reason': ''}).status_code == 400
        assert prod_c.post(f'/work_order/{wo_id}/close', json={'reason': '调整排产'}).status_code == 200
        assert prod_c.post(f'/work_order/{wo_id}/reopen', json={}).status_code == 403  # 仅 admin/warehouse 可反结案
        assert wh_c.post(f'/work_order/{wo_id}/reopen', json={}).status_code == 200

        # 4. 销售订单一键下推生产工单（订单 10 已发 2 → 可下推 8）与防超推
        so_soup = BeautifulSoup(sal_c.get(f"/sales/{ids['so']}").get_data(as_text=True), 'html.parser')
        sal_push_btn = so_soup.select_one('button[onclick="createWorkOrders()"]')
        assert sal_push_btn is not None and '下推生产工单' in sal_push_btn.get_text()

        fin_so_soup = BeautifulSoup(fin_c.get(f"/sales/{ids['so']}").get_data(as_text=True), 'html.parser')
        assert fin_so_soup.select_one('button[onclick="createWorkOrders()"]') is None
        assert fin_c.post(f"/sales/{ids['so']}/create_work_order", json={}).status_code == 403

        push_r = sal_c.post(f"/sales/{ids['so']}/create_work_order", json={})
        assert push_r.status_code == 200
        pushed_list = push_r.get_json()['work_orders']
        assert len(pushed_list) == 1 and pushed_list[0]['quantity'] == 8.0
        # 再次下推（剩余可推 0）被 400 拦截
        assert sal_c.post(f"/sales/{ids['so']}/create_work_order", json={}).status_code == 400

        # 5. Excel 导出校验
        exp_r = fin_c.get('/work_order/export')
        assert exp_r.status_code == 200
        wb = load_workbook(io.BytesIO(exp_r.data))
        rows = list(wb.active.iter_rows(values_only=True))
        assert rows[0][0] == '工单号' and len(rows) >= 3
    finally:
        with w.app.app_context():
            w.db.session.remove()
