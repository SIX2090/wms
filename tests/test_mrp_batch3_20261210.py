# -*- coding: utf-8 -*-
"""生产工单管理 + 轻 MRP（LRP）批 3 回归测试（BUG-2026-12-10-001）。

覆盖范围：
- Part A1（A9 独立单测）：`mrp_engine.py` 全部公开纯函数（`compute_mrp_low_level_codes`、
  `run_mrp_calculation`、`validate_mrp_push_items`、`compute_mrp_run_status`）——
  逐阶低层码净需求递推、半成品现存抵扣不展开、损耗率、负库存缺口、在途/安全库存/占用开关、
  BOM 环路/超深拦截、停用料跳过、提前期倒排与需求溯源、下推防超推/防错推。
- Part A2（离线契约）：`MrpRun`/`MrpRunItem` 导出与 `MATERIAL_MERGE_REF_TABLES` 覆盖、
  `base.html` 菜单顺序与 `/mrp` 入口、CSP Hash 不变性、模板零裸 fetch、
  `routes/mrp.py` RBAC/Pydantic 契约、`schema_upgrade.py` 对旧版库的升级幂等校验。
- Part B（_IS_LINUX_ISOLATED）：隔离内存库端到端集成测试（多仓/多级 BOM/销售+在途→算料→
  一键下推 PR/WO/SC 草稿→三账零变动→超推/错推/删已推拦截→Excel导出→只读拦截）。
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.mrp_engine import (  # noqa: E402
    compute_mrp_low_level_codes,
    compute_mrp_run_status,
    run_mrp_calculation,
    validate_mrp_push_items,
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
        url_for=lambda ep, **kw: '/' + ep + (f"/{kw['id']}" if 'id' in kw else ''),
        csrf_token=lambda: 'test-csrf-token',
        config={'STATIC_VERSION': 'test-v1'},
        request=SimpleNamespace(args={}, path='/mrp', endpoint='mrp_workbench', full_path='/mrp'),
        current_user=SimpleNamespace(is_authenticated=True, role='admin', username='admin', id=1),
        price_dimension_enabled=True,
        location_management_enabled=False,
        inventory_alert_enabled=True,
        inline_shell_actions=False,
        runtime_external_paused=False,
        print_alert_unread_count=0,
        ai_llm_active=False,
        ai_menu_capabilities={'replenishment_smart': True, 'inventory_health': True},
        h5_app=False,
        ui_asset_url=lambda x: f'/static/{x}',
    )
    env.filters['quantity'] = lambda v: f'{float(v or 0):g}'
    env.filters['currency_cn'] = lambda v: f'{float(v or 0):.2f}'
    return env


def _sample_bom_fixture():
    # 结构：
    # FG1 (id=1) = 1 * SA1 (id=2) + 2 * RM1 (id=3)
    # FG2 (id=4) = 1 * RM1 (id=3) + 1 * SUB1 (id=5)
    # SA1 (id=2) = 2 * RM1 (id=3, scrap=0.1) + 1 * RM2 (id=6)
    # SUB1 (id=5) = 1 * RM2 (id=6)
    bom_nodes = {
        10: {
            'id': 10, 'bom_no': 'BOM-FG1', 'product_code': 'FG1',
            'items': [
                {'material_id': 2, 'material_code': 'SA1', 'quantity': 1.0, 'scrap_rate': 0.0, 'child_bom_id': 20},
                {'material_id': 3, 'material_code': 'RM1', 'quantity': 2.0, 'scrap_rate': 0.0, 'child_bom_id': None},
            ],
        },
        20: {
            'id': 20, 'bom_no': 'BOM-SA1', 'product_code': 'SA1',
            'items': [
                {'material_id': 3, 'material_code': 'RM1', 'quantity': 2.0, 'scrap_rate': 0.1, 'child_bom_id': None},
                {'material_id': 6, 'material_code': 'RM2', 'quantity': 1.0, 'scrap_rate': 0.0, 'child_bom_id': None},
            ],
        },
        30: {
            'id': 30, 'bom_no': 'BOM-FG2', 'product_code': 'FG2',
            'items': [
                {'material_id': 3, 'material_code': 'RM1', 'quantity': 1.0, 'scrap_rate': 0.0, 'child_bom_id': None},
                {'material_id': 5, 'material_code': 'SUB1', 'quantity': 1.0, 'scrap_rate': 0.0, 'child_bom_id': 40},
            ],
        },
        40: {
            'id': 40, 'bom_no': 'BOM-SUB1', 'product_code': 'SUB1',
            'items': [
                {'material_id': 6, 'material_code': 'RM2', 'quantity': 1.0, 'scrap_rate': 0.0, 'child_bom_id': None},
            ],
        },
    }
    profiles = {
        1: {'id': 1, 'code': 'FG1', 'name': '成品1', 'unit_id': 1, 'unit': '台', 'status': 'active', 'supply_type': 'manufacture', 'lead_time_days': 3, 'safety_stock': 0, 'price': 100},
        2: {'id': 2, 'code': 'SA1', 'name': '自制半成品', 'unit_id': 1, 'unit': '套', 'status': 'active', 'supply_type': 'manufacture', 'lead_time_days': 2, 'safety_stock': 0, 'price': 40},
        3: {'id': 3, 'code': 'RM1', 'name': '共用外购件', 'unit_id': 1, 'unit': '个', 'status': 'active', 'supply_type': 'purchase', 'lead_time_days': 5, 'safety_stock': 10, 'price': 5},
        4: {'id': 4, 'code': 'FG2', 'name': '成品2', 'unit_id': 1, 'unit': '台', 'status': 'active', 'supply_type': 'manufacture', 'lead_time_days': 2, 'safety_stock': 0, 'price': 80},
        5: {'id': 5, 'code': 'SUB1', 'name': '委外半成品', 'unit_id': 1, 'unit': '套', 'status': 'active', 'supply_type': 'subcontract', 'lead_time_days': 4, 'safety_stock': 0, 'price': 30},
        6: {'id': 6, 'code': 'RM2', 'name': '专用原料2', 'unit_id': 1, 'unit': '个', 'status': 'active', 'supply_type': None, 'lead_time_days': 7, 'safety_stock': 0, 'price': 2},
    }
    return bom_nodes, profiles


# ==============================================================================
# Part A1: A9 独立纯函数单元测试
# ==============================================================================

def test_compute_mrp_low_level_codes():
    bom_nodes, profiles = _sample_bom_fixture()
    demands = [
        {'material_id': 1, 'quantity': 10},
        {'material_id': 4, 'quantity': 5},
    ]
    levels, cycle = compute_mrp_low_level_codes(demands, bom_nodes, material_profiles=profiles)
    assert cycle is False
    # RM1 同时在 FG1/FG2 直接子件(L1) 与 SA1 子件(L2) 出现，低层码必须取最大深度 2
    assert levels == {1: 0, 4: 0, 2: 1, 5: 1, 3: 2, 6: 2}

    # BOM 环路拦截
    cyclic_nodes = {
        1: {'id': 1, 'product_code': 'A', 'items': [{'material_id': 2, 'material_code': 'B', 'quantity': 1, 'child_bom_id': 2}]},
        2: {'id': 2, 'product_code': 'B', 'items': [{'material_id': 1, 'material_code': 'A', 'quantity': 1, 'child_bom_id': 1}]},
    }
    cyclic_prof = {
        1: {'code': 'A', 'status': 'active', 'default_bom_id': 1},
        2: {'code': 'B', 'status': 'active', 'default_bom_id': 2},
    }
    _, has_cycle = compute_mrp_low_level_codes([{'material_id': 1, 'quantity': 5}], cyclic_nodes, material_profiles=cyclic_prof)
    assert has_cycle is True


def test_run_mrp_calculation():
    bom_nodes, profiles = _sample_bom_fixture()
    ref_day = date(2026, 12, 10)
    demands = [
        {'material_id': 1, 'quantity': 10, 'required_date': date(2026, 12, 20), 'source_type': 'sales_order', 'source_id': 1, 'source_no': 'SO-1'},
        {'material_id': 4, 'quantity': 4, 'required_date': date(2026, 12, 22), 'source_type': 'sales_order', 'source_id': 2, 'source_no': 'SO-2'},
    ]
    # 现存抵扣测试：FG1 现存 2 -> 净缺口 8；SA1 现存 3 -> 净缺口 8-3=5；SUB1 现存 4 -> 净缺口 4-4=0（不再向下展开 RM2！）
    # RM1 负库存 -2，在途 6，安全库存 10，占用 1：
    # 毛需求 = FG1(8*2=16) + FG2(4*1=4) + SA1(5*2*1.1=11) = 31
    stock_map = {1: 2, 2: 3, 5: 4, 3: -2, 6: 0}
    in_transit_map = {3: 6}
    alloc_map = {3: 1}

    res = run_mrp_calculation(
        demands, bom_nodes, profiles, stock_map,
        in_transit_map=in_transit_map,
        allocation_map=alloc_map,
        include_in_transit=True,
        include_safety_stock=True,
        include_allocations=True,
        today=ref_day,
    )
    assert res['cycle_warning'] is False
    by_code = {it['material_code']: it for it in res['items']}

    assert by_code['FG1']['net_requirement'] == 8.0
    assert by_code['FG1']['suggested_order_date'] == date(2026, 12, 17)

    assert by_code['SA1']['gross_requirement'] == 8.0
    assert by_code['SA1']['net_requirement'] == 5.0
    assert by_code['SA1']['required_date'] == date(2026, 12, 17)
    assert by_code['SA1']['suggested_order_date'] == date(2026, 12, 15)

    # SUB1 现存 4 抵扣毛需求 4，净缺口 0 -> 不会向 RM2 产生来自 SUB1 的毛需求
    assert by_code['SUB1']['net_requirement'] == 0.0
    assert by_code['RM2']['gross_requirement'] == 5.0  # 仅来自 SA1(净缺口 5 * 1)
    assert by_code['RM2']['required_date'] == date(2026, 12, 15)
    assert by_code['RM2']['suggested_order_date'] == date(2026, 12, 8)
    assert by_code['RM2']['is_urgent'] is True

    # RM1: gross(31) + alloc(1) + safety(10) - on_hand(-2) - transit(6) = 38
    rm1 = by_code['RM1']
    assert rm1['bom_level'] == 2
    assert rm1['gross_requirement'] == 31.0
    assert rm1['net_requirement'] == 38.0
    assert rm1['suggested_order_date'] == date(2026, 12, 10)  # min(FG1:17, SA1:15, FG2:20) - 5 = Dec 10
    assert '负库存' in rm1['remark']
    assert len(rm1['source_breakdown']) == 3

    # 停用物料自动跳过且关闭在途/安全库存/占用时净缺口变化正确
    profiles[3]['status'] = 'inactive'
    res2 = run_mrp_calculation(
        demands, bom_nodes, profiles, stock_map,
        in_transit_map=in_transit_map, allocation_map=alloc_map,
        include_in_transit=False, include_safety_stock=False, include_allocations=False,
        today=ref_day,
    )
    assert 'RM1' not in {it['material_code'] for it in res2['items']}
    assert 'RM1' in res2['summary']['skipped_inactive']


def test_validate_mrp_push_items():
    items = {
        1: {'item_id': 1, 'material_id': 10, 'material_code': 'RM1', 'material_status': 'active', 'supply_type': 'purchase', 'suggested_qty': 10.0, 'pushed_qty': 4.0},
        2: {'item_id': 2, 'material_id': 11, 'material_code': 'SA1', 'material_status': 'active', 'supply_type': 'manufacture', 'suggested_qty': 5.0, 'pushed_qty': 0.0},
        3: {'item_id': 3, 'material_id': 12, 'material_code': 'RM-STOP', 'material_status': 'inactive', 'supply_type': 'purchase', 'suggested_qty': 8.0, 'pushed_qty': 0.0},
    }
    # 正常下推（合并同 item_id，累计 6 <= 剩余 6）
    ok, rows, msg = validate_mrp_push_items(items, [{'item_id': 1, 'quantity': 2.5}, {'item_id': 1, 'quantity': 3.5}], 'purchase_request')
    assert ok is True and msg == '' and rows[0]['quantity'] == 6.0

    ok, rows, msg = validate_mrp_push_items(items, [{'item_id': 1, 'quantity': 1.005}], 'purchase_request')
    assert ok and rows[0]['quantity'] == 1.01
    assert not validate_mrp_push_items(items, [{'item_id': 1, 'quantity': .004}], 'purchase_request')[0]
    legacy = {1: dict(items[1], suggested_qty=1.235, pushed_qty=1.23)}
    ok, rows, msg = validate_mrp_push_items(legacy, [{'item_id': 1, 'quantity': .005}], 'purchase_request')
    assert ok and rows[0]['quantity'] == .005
    assert not validate_mrp_push_items(legacy, [{'item_id': 1, 'quantity': .006}], 'purchase_request')[0]
    device = {1: dict(items[1], whole_unit=True)}
    assert not validate_mrp_push_items(device, [{'item_id': 1, 'quantity': 1.004}], 'purchase_request')[0]
    # 超推拦截
    ok2, _, msg2 = validate_mrp_push_items(items, [{'item_id': 1, 'quantity': 6.5}], 'purchase_request')
    assert ok2 is False and '超过剩余可下推数量' in msg2

    # 错推供应属性拦截
    ok3, _, msg3 = validate_mrp_push_items(items, [{'item_id': 2, 'quantity': 2.0}], 'purchase_request')
    assert ok3 is False and '自制' in msg3

    # 停用料拦截
    ok4, _, msg4 = validate_mrp_push_items(items, [{'item_id': 3, 'quantity': 1.0}], 'purchase_request')
    assert ok4 is False and '停用' in msg4


def test_compute_mrp_run_status():
    assert compute_mrp_run_status([{'suggested_qty': 10, 'pushed_qty': 0}, {'suggested_qty': 0, 'pushed_qty': 0}]) == 'computed'
    assert compute_mrp_run_status([{'suggested_qty': 10, 'pushed_qty': 4}, {'suggested_qty': 5, 'pushed_qty': 0}]) == 'partial_pushed'
    assert compute_mrp_run_status([{'suggested_qty': 10, 'pushed_qty': 10}, {'suggested_qty': 0, 'pushed_qty': 0}]) == 'pushed'


# ==============================================================================
# Part A2: 离线结构、菜单、CSP Hash 与 Schema 升级幂等契约
# ==============================================================================

def test_a2_mrp_menu_models_routes_and_schema_upgrade():
    # 1. 模型导出与物料合并覆盖检查
    from models import MrpRun, MrpRunItem
    assert MrpRun.__tablename__ == 'mrp_run'
    assert MrpRunItem.__tablename__ == 'mrp_run_item'
    app_src = _read_text('app/app.py')
    merge_preview_src = _read_text('app/services/material_merge_preview.py')
    assert "'mrp_run_item'" in merge_preview_src
    assert '_assemble_route_setup(' in app_src
    assert 'from assembly.orders import mount_sales, mount_operations' in _read_text('app/assembly/entry_catalog.py')
    assert 'mount_operations' in app_src
    assert 'mount_operations(\n        app,' in _read_text('app/assembly/route_setup.py')
    assert 'register_mrp_routes(app)' in _read_text('app/assembly/orders.py')
    numbering_src = _read_text('app/services/order_numbering.py')
    assert "'MRP': ((MrpRun, 'run_no'),)" in numbering_src

    # 2. base.html 菜单顺序与 /mrp 入口及 CSP Hash 严格不变性
    env = _jinja_env()
    for role in ('admin', 'warehouse', 'production', 'finance'):
        html = env.get_template('base.html').render(
            current_user=SimpleNamespace(is_authenticated=True, role=role, username='u', id=1),
        )
        soup = BeautifulSoup(html, 'html.parser')
        modules = {
            m.select_one('.module-title').get_text(strip=True): [a.get('href') for a in m.select('a.flyout-link[href]')]
            for m in soup.select('li.nav-item.module-menu')
            if m.select_one('.module-title')
        }
        module_titles = [
            m.select_one('.module-title').get_text(strip=True)
            for m in soup.select('li.nav-item.module-menu')
            if m.select_one('.module-title')
        ]
        if role in ('admin', 'warehouse'):
            assert [
                t for t in module_titles if t in ('销售管理', '采购管理', '库存管理', '生产管理')
            ] == ['销售管理', '采购管理', '库存管理', '生产管理']
        if role in ('admin', 'warehouse', 'production'):
            assert '/mrp' in modules['生产管理']
        if role == 'finance':
            assert '/mrp' in modules['报表与查询']

    from services.material_form_policy import SHARED_SCRIPT_HASHES
    rendered = env.get_template('base.html').render(price_dimension_enabled=False)
    actual_hashes = [
        base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        for attrs, body in re.findall(r'<script\b([^>]*)>([\s\S]*?)</script>', rendered)
        if not re.search(r'\bsrc\s*=', attrs) and 'application/json' not in attrs and body.strip()
    ]
    assert actual_hashes == list(SHARED_SCRIPT_HASHES)

    # 3. mrp_workbench.html / mrp_detail.html 模板语法、零裸 fetch 与 RBAC 契约
    for tpl in ('mrp_workbench.html', 'mrp_detail.html'):
        src = _read_text(f'app/templates/{tpl}')
        assert 'fetch(' not in src
        assert 'WMS.api.postRaw' in src
        env.parse(src)

    mrp_routes = _read_text('app/routes/mrp.py')
    assert not mrp_routes.lstrip().startswith('"""')
    for fn in ('mrp_workbench', 'mrp_run_create', 'mrp_detail',
               'mrp_push_purchase_request', 'mrp_push_work_order',
               'mrp_push_subcontract', 'mrp_export', 'mrp_delete'):
        assert f'def {fn}(' in mrp_routes

    # 4. schema_upgrade.py 对缺 mrp_run/mrp_run_item 表的库零阻塞升级并幂等
    from sqlalchemy import create_engine
    from db import db
    import models  # noqa: F401
    from schema_upgrade import apply_schema_upgrade, plan_schema_upgrade
    engine = create_engine('sqlite:///:memory:')
    db.metadata.create_all(engine)
    raw_holder = engine.raw_connection()
    try:
        conn = raw_holder.driver_connection
        conn.execute('DROP TABLE mrp_run_item')
        conn.execute('DROP TABLE mrp_run')
        conn.commit()
        p1 = plan_schema_upgrade(conn, db.metadata)
        assert p1['blocked'] == []
        assert any('CREATE TABLE mrp_run' in s for s in p1['statements'])
        assert any('CREATE TABLE mrp_run_item' in s for s in p1['statements'])
        cnt = apply_schema_upgrade(conn, db.metadata)
        assert cnt >= 2
        p2 = plan_schema_upgrade(conn, db.metadata)
        assert p2 == {'statements': [], 'blocked': []}
    finally:
        raw_holder.close()
        engine.dispose()


# ==============================================================================
# Part B: 隔离内存库端到端全闭环测试（仅 Linux CI 执行）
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
def test_part_b_mrp_end_to_end_calculation_push_and_isolation():
    from werkzeug.security import generate_password_hash
    w = _import_isolated_app()

    try:
        with w.app.app_context():
            w.db.drop_all()
            w.db.create_all()
            pwd = generate_password_hash('Pass123!')
            for uname, role in (('admin', 'admin'), ('prod1', 'production'), ('fin1', 'finance')):
                w.db.session.add(w.User(username=uname, password_hash=pwd, role=role, must_change_password=False))
            wh1 = w.Warehouse(code='WH1', name='主仓', status='active', is_default=True)
            wh2 = w.Warehouse(code='WH2', name='备仓', status='active')
            unit = w.Unit(code='PCS', name='个')
            cust = w.Customer(code='C-1', name='大客户甲')
            sup = w.Supplier(code='S-1', name='核心供应商')
            w.db.session.add_all([wh1, wh2, unit, cust, sup])
            w.db.session.flush()

            # 成品 FG-1 -> 自制 SA-1(x1) + 外购 RM-1(x2) + 委外 SUB-1(x1)
            # SA-1 -> RM-1(x2)
            # 主仓现存：FG-1=2, SA-1=1, RM-1=5, SUB-1=0；备仓现存：RM-1=100（验证多仓隔离）
            fg = w.Material(code='FG-1', name='整机A', unit_id=unit.id, stock=2, price=500, supply_type='manufacture', lead_time_days=2, status='active')
            sa = w.Material(code='SA-1', name='机芯组件', unit_id=unit.id, stock=1, price=150, supply_type='manufacture', lead_time_days=3, status='active')
            sub = w.Material(code='SUB-1', name='表面氧化壳', unit_id=unit.id, stock=0, price=60, supply_type='subcontract', lead_time_days=5, supplier_id=sup.id, status='active')
            rm = w.Material(code='RM-1', name='标准螺钉', unit_id=unit.id, stock=105, price=2, supply_type='purchase', lead_time_days=4, supplier_id=sup.id, status='active')
            w.db.session.add_all([fg, sa, sub, rm])
            w.db.session.flush()

            for mat_obj, wh_obj, q in ((fg, wh1, 2), (sa, wh1, 1), (rm, wh1, 5), (rm, wh2, 100)):
                w.db.session.add(w.StockTransaction(
                    material_id=mat_obj.id, warehouse_id=wh_obj.id, location=wh_obj.name,
                    quantity=q, transaction_type='opening', reference_type='opening_stock', reference_id=1,
                ))

            bom_fg = w.BOM(bom_no='BOM-FG1', product_code='FG-1', product_name='整机A', version='1.0', status='active')
            bom_sa = w.BOM(bom_no='BOM-SA1', product_code='SA-1', product_name='机芯组件', version='1.0', status='active')
            w.db.session.add_all([bom_fg, bom_sa])
            w.db.session.flush()
            w.db.session.add_all([
                w.BOMItem(bom_id=bom_fg.id, material_id=sa.id, quantity=1, unit_id=unit.id),
                w.BOMItem(bom_id=bom_fg.id, material_id=sub.id, quantity=1, unit_id=unit.id),
                w.BOMItem(bom_id=bom_fg.id, material_id=rm.id, quantity=2, unit_id=unit.id),
                w.BOMItem(bom_id=bom_sa.id, material_id=rm.id, quantity=2, unit_id=unit.id),
            ])

            # 销售订单 SO-MRP-1：订购 FG-1 10 台（仓库 wh1），交期 15 天后
            so = w.SalesOrder(
                order_no='SO-MRP-1', customer_id=cust.id, warehouse=wh1.name, warehouse_id=wh1.id,
                delivery_date=date.today() + timedelta(days=15), status='confirmed', shipment_status='pending',
            )
            w.db.session.add(so)
            w.db.session.flush()
            w.db.session.add(w.SalesOrderItem(sales_order_id=so.id, material_id=fg.id, quantity=10, shipped_quantity=0, price=500))

            # 在途 PO：RM-1 在途 3 个
            po = w.PurchaseOrder(order_no='PO-MRP-1', supplier_id=sup.id, status='pending')
            w.db.session.add(po)
            w.db.session.flush()
            w.db.session.add(w.PurchaseOrderItem(purchase_order_id=po.id, material_id=rm.id, quantity=3, received_quantity=0, price=2))
            w.db.session.commit()
            ids = {'wh1': wh1.id, 'wh2': wh2.id, 'sup': sup.id, 'so': so.id, 'po': po.id,
                   'fg': fg.id, 'sa': sa.id, 'sub': sub.id, 'rm': rm.id}

        prod_c = _login(w, 'prod1', 'Pass123!')
        fin_c = _login(w, 'fin1', 'Pass123!')

        # finance 只读访问工作台可 200，但发起算料被 403 拦截
        assert fin_c.get('/mrp').status_code == 200
        assert fin_c.post('/mrp/run', json={'scope_type': 'sales_order', 'sales_order_ids': [ids['so']]}).status_code == 403

        # 1. 按主仓 (wh1) 运行轻 MRP 算料（备仓 100 个 RM-1 与无仓库归属的 PO 在途均不得串入单仓！）
        # 预期（单仓 wh1）：
        # FG-1: gross 10, stock 2 -> net 8
        # SA-1: gross 8, stock 1 -> net 7
        # SUB-1: gross 8, stock 0 -> net 8
        # RM-1: gross 8*2(from FG-1) + 7*2(from SA-1) = 30, stock 5, transit 0 -> net 25
        run_r = prod_c.post('/mrp/run', json={
            'scope_type': 'sales_order',
            'sales_order_ids': [ids['so']],
            'warehouse_id': ids['wh1'],
            'include_in_transit': True,
            'include_safety_stock': False,
            'include_allocations': True,
        })
        assert run_r.status_code == 200, run_r.get_json()
        run_id = run_r.get_json()['id']

        assert prod_c.get(f'/mrp/{run_id}').status_code == 200
        assert prod_c.get(f'/mrp/{run_id}/export').status_code == 200
        assert prod_c.get(f'/mrp/{run_id}/export?only_shortage=1&supply_type=purchase&search=RM-1').status_code == 200

        with w.app.app_context():
            run = w.db.session.get(w.MrpRun, run_id)
            by_mid = {it.material_id: it for it in run.items}
            assert by_mid[ids['fg']].net_requirement == 8.0
            assert by_mid[ids['sa']].net_requirement == 7.0
            assert by_mid[ids['sub']].net_requirement == 8.0
            assert by_mid[ids['rm']].gross_requirement == 30.0
            assert by_mid[ids['rm']].on_hand_qty == 5.0
            assert by_mid[ids['rm']].in_transit_qty == 0.0
            assert by_mid[ids['rm']].net_requirement == 25.0
            item_ids = {
                'fg': by_mid[ids['fg']].id,
                'sa': by_mid[ids['sa']].id,
                'sub': by_mid[ids['sub']].id,
                'rm': by_mid[ids['rm']].id,
            }

        # 全仓模式仍按两仓合计现存扣减，无确认仓库与交期的 PO 只供跟进参考。
        global_run_r = prod_c.post('/mrp/run', json={
            'scope_type': 'sales_order',
            'sales_order_ids': [ids['so']],
            'warehouse_id': None,
            'include_in_transit': True,
            'include_safety_stock': False,
            'include_allocations': True,
        })
        assert global_run_r.status_code == 200, global_run_r.get_json()
        g_run_id = global_run_r.get_json()['id']
        with w.app.app_context():
            g_run = w.db.session.get(w.MrpRun, g_run_id)
            g_by_mid = {it.material_id: it for it in g_run.items}
            assert g_by_mid[ids['rm']].on_hand_qty == 105.0
            assert g_by_mid[ids['rm']].in_transit_qty == 0.0
        assert prod_c.post(f'/mrp/{g_run_id}/delete', json={}).status_code == 200

        # 只有明确承诺按时到主仓的 3 个，才参与主仓需求抵扣。
        with w.app.app_context():
            po_line = w.PurchaseOrderItem.query.filter_by(purchase_order_id=ids['po']).one()
            po_line.confirmed_warehouse_id = ids['wh1']
            po_line.confirmed_receipt_date = date.today() + timedelta(days=1)
            po_line.confirmed_receipt_quantity = 3
            po_line.confirmed_receipt_base_qty = 0
            w.db.session.commit()
        confirmed_run = prod_c.post('/mrp/run', json={
            'scope_type': 'sales_order', 'sales_order_ids': [ids['so']],
            'warehouse_id': ids['wh1'], 'include_in_transit': True,
        })
        assert confirmed_run.status_code == 200, confirmed_run.get_json()
        confirmed_run_id = confirmed_run.get_json()['id']
        with w.app.app_context():
            confirmed_material = w.MrpRunItem.query.filter_by(mrp_run_id=confirmed_run_id, material_id=ids['rm']).one()
            assert confirmed_material.in_transit_qty == 3.0
            assert confirmed_material.net_requirement == 22.0
        assert prod_c.post(f'/mrp/{confirmed_run_id}/delete', json={}).status_code == 200

        # 2. 错推拦截：把自制 SA-1 推给采购申请应返回 400
        assert prod_c.post(f'/mrp/{run_id}/push_purchase_request', json={
            'items': [{'item_id': item_ids['sa'], 'quantity': 2}],
        }).status_code == 400

        # 3. 分别下推 PR（先推 10 个 RM-1 -> partial_pushed -> 再推 15 个 RM-1）、WO（SA-1=7）、SC（SUB-1=8）
        pr1 = prod_c.post(f'/mrp/{run_id}/push_purchase_request', json={
            'items': [{'item_id': item_ids['rm'], 'quantity': 10}],
        })
        assert pr1.status_code == 200
        with w.app.app_context():
            assert w.db.session.get(w.MrpRun, run_id).status == 'partial_pushed'

        # 超推 16（剩 15）应返回 400
        assert prod_c.post(f'/mrp/{run_id}/push_purchase_request', json={
            'items': [{'item_id': item_ids['rm'], 'quantity': 16}],
        }).status_code == 400
        assert prod_c.post(f'/mrp/{run_id}/push_purchase_request', json={
            'items': [{'item_id': item_ids['rm'], 'quantity': 15}],
        }).status_code == 200

        wo_r = prod_c.post(f'/mrp/{run_id}/push_work_order', json={
            'issue_warehouse_id': ids['wh1'],
            'receipt_warehouse_id': ids['wh1'],
            'items': [{'item_id': item_ids['sa'], 'quantity': 7}],
        })
        assert wo_r.status_code == 200
        created_wo_id = wo_r.get_json()['created'][0]['id']

        sc_r = prod_c.post(f'/mrp/{run_id}/push_subcontract', json={
            'supplier_id': ids['sup'],
            'warehouse_id': ids['wh1'],
            'items': [{'item_id': item_ids['sub'], 'quantity': 8}],
        })
        assert sc_r.status_code == 200
        created_sc_id = sc_r.get_json()['order_id']

        # 4. 校验下推后单据均为草稿/待审且三账零改动，且已下推批次禁止删除
        with w.app.app_context():
            assert w.db.session.get(w.WorkOrder, created_wo_id).status == 'draft'
            assert w.db.session.get(w.SubcontractOrder, created_sc_id).status == 'pending'
            assert w.db.session.get(w.Material, ids['rm']).stock == 105.0
            assert w.db.session.get(w.Material, ids['fg']).stock == 2.0
        assert prod_c.post(f'/mrp/{run_id}/delete', json={}).status_code == 400

        # 5. 新跑一次手工试算未下推批次并删除，校验可正常删除
        m_run = prod_c.post('/mrp/run', json={
            'scope_type': 'manual',
            'manual_items': [{'material_id': ids['fg'], 'quantity': 3}],
        })
        assert m_run.status_code == 200
        m_id = m_run.get_json()['id']
        assert prod_c.post(f'/mrp/{m_id}/delete', json={}).status_code == 200
    finally:
        with w.app.app_context():
            w.db.session.remove()
            w.db.drop_all()



def test_mrp_preserves_two_bom_recipes_and_consumes_supply_once():
    earlier, later = date(2026, 12, 11), date(2026, 12, 12)
    demands = [
        {'material_id': 1, 'quantity': 5, 'bom_id': 10, 'required_date': earlier, 'source_no': 'WO-A'},
        {'material_id': 1, 'quantity': 5, 'bom_id': 20, 'required_date': later, 'source_no': 'WO-B'},
    ]
    boms = {
        10: {'product_code': 'FG', 'items': [{'material_id': 2, 'quantity': 1, 'scrap_rate': 0.1}]},
        20: {'product_code': 'FG', 'items': [{'material_id': 3, 'quantity': 1}]},
    }
    profiles = {1: {'code': 'FG', 'supply_type': 'manufacture'}, 2: {'code': 'A'}, 3: {'code': 'B'}}

    def calculate(stock, plans=None):
        return {row['material_id']: row for row in run_mrp_calculation(
            demands, boms, profiles, stock, today=date(2026, 12, 10), confirmed_purchase_plans=plans,
        )['items']}

    result = calculate({})
    assert (result[2]['gross_requirement'], result[3]['gross_requirement']) == (5.5, 5)
    assert result[2]['source_breakdown'][0]['parent_bom_id'] == 10
    assert result[3]['source_breakdown'][0]['parent_bom_id'] == 20
    result = calculate({1: 2}, [{'item_id': 1, 'material_id': 1, 'receipt_date': later, 'quantity': 1}])
    assert (result[2]['gross_requirement'], result[3]['gross_requirement']) == (3.3, 4)
    assert result[1]['in_transit_qty'] == 1
    assert [(row['bom_id'], row['net_qty']) for row in result[1]['source_breakdown']] == [(10, 3), (20, 4)]



def test_allocate_mrp_work_order_push():
    import json

    from services.mrp_engine import allocate_mrp_work_order_push

    sources = json.dumps([
        {'bom_id': 20, 'net_qty': 5, 'required_date': '2026-12-12'},
        {'bom_id': 10, 'net_qty': 5, 'required_date': '2026-12-11'},
    ])
    assert allocate_mrp_work_order_push(sources, 0, 3, 90) == [(10, 3)]
    assert allocate_mrp_work_order_push(sources, 3, 6, 90) == [(10, 2), (20, 4)]
    assert allocate_mrp_work_order_push(sources, 9, 1, 90) == [(20, 1)]
    assert allocate_mrp_work_order_push('[]', 2, 3, 90) == [(90, 3)]
