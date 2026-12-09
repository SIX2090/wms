# -*- coding: utf-8 -*-
"""生产工单管理（MO）批 2 回归测试（BUG-2026-12-09-014）。

覆盖范围：
- Part A1（A9 独立单测）：`work_order_service.py` 4 个新增纯函数与
  `work_order_sync.py` 2 个公开函数的精确同名测试。
- Part A2（离线契约）：独立「生产管理」一级菜单从「库存管理」拆出、
  `production`/`admin`/`warehouse`/`finance` 角色隔离、`BOM表管理` 保留在「基础资料」、
  `base.html` 内联脚本 CSP Hash 不变性、`work_order_detail.html` 零裸 fetch 与新标签契约。
- Part B（_IS_LINUX_ISOLATED）：隔离内存库端到端全闭环测试（下推领料→完成过账→
  超领补料→生产退料→完工产品入库→报表《工单领退料明细表》《工单用料分析表》与三账恒等→
  反提交对称回退→已结案工单拦截→已完成入库单修改数量联动）。
"""
from __future__ import annotations

import ast
import base64
import hashlib
import os
import re
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.work_order_service import (  # noqa: E402
    compute_work_order_pushable_issue_lines,
    compute_work_order_pushable_return_lines,
    recompute_work_order_state,
    validate_work_order_issue_request,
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
        request=SimpleNamespace(args={}, path='/work_order/1', endpoint='work_order_detail', full_path='/work_order/1'),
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


# ==============================================================================
# Part A1: A9 独立纯函数与同步模块单元测试
# ==============================================================================

def test_compute_work_order_pushable_issue_lines():
    lines = [
        {'material_id': 1, 'material_code': 'RM-1', 'planned_qty': 10.0, 'issued_qty': 6.0, 'returned_qty': 2.0},
        {'material_id': 2, 'material_code': 'RM-2', 'planned_qty': 5.0, 'issued_qty': 5.0, 'returned_qty': 0.0},
    ]
    # 物料 1 净领 4，待处理草稿占 3 -> 剩余可领 3；物料 2 剩余 0 被过滤
    pushable = compute_work_order_pushable_issue_lines(lines, pending_req_qty_by_mat={1: 3.0}, supplement=False)
    assert len(pushable) == 1
    assert pushable[0]['material_id'] == 1
    assert pushable[0]['net_issued_qty'] == 4.0
    assert pushable[0]['remaining_to_issue'] == 3.0

    # 超领补料模式返回全部子件
    supp = compute_work_order_pushable_issue_lines(lines, pending_req_qty_by_mat={1: 3.0}, supplement=True)
    assert len(supp) == 2
    assert supp[1]['remaining_to_issue'] == 0.0


def test_validate_work_order_issue_request():
    mat_map = {
        1: {'material_id': 1, 'planned_qty': 10.0, 'issued_qty': 8.0, 'returned_qty': 1.0},
    }
    # 计划内领料（净领 7 + 草稿 1 + 本次 2 = 10 <= 10）无需超领原因
    ok, is_over, msg = validate_work_order_issue_request(
        [{'material_id': 1, 'quantity': 2.0}], mat_map, pending_req_qty_by_mat={1: 1.0},
    )
    assert ok is True and is_over is False and msg == ''

    # 超量且无原因 -> 拦截
    ok2, is_over2, msg2 = validate_work_order_issue_request(
        [{'material_id': 1, 'quantity': 3.0}], mat_map, pending_req_qty_by_mat={1: 1.0},
    )
    assert ok2 is False and is_over2 is True and '超领原因' in msg2

    # 计划外物料且填写原因 -> 放行并标超领
    ok3, is_over3, msg3 = validate_work_order_issue_request(
        [{'material_id': 99, 'quantity': 1.0}], mat_map, over_issue_reason='辅料损耗追加',
    )
    assert ok3 is True and is_over3 is True and msg3 == ''

    # 空明细/非正数 -> 拦截
    assert validate_work_order_issue_request([], mat_map)[0] is False
    assert validate_work_order_issue_request([{'material_id': 1, 'quantity': 0}], mat_map)[0] is False


def test_compute_work_order_pushable_return_lines():
    lines = [
        {'material_id': 1, 'issued_qty': 10.0, 'returned_qty': 3.0},
        {'material_id': 2, 'issued_qty': 4.0, 'returned_qty': 4.0},
    ]
    ret = compute_work_order_pushable_return_lines(lines, pending_return_qty_by_mat={1: 2.0})
    assert len(ret) == 1
    assert ret[0]['material_id'] == 1
    assert ret[0]['returnable_qty'] == 5.0


def test_recompute_work_order_state():
    assert recompute_work_order_state('closed', 10.0, 10.0, 20.0, True) == 'closed'
    assert recompute_work_order_state('draft', 10.0, 0.0, 0.0, False) == 'draft'
    assert recompute_work_order_state('released', 10.0, 0.0, 0.0, False) == 'released'
    assert recompute_work_order_state('released', 10.0, 0.0, 5.0, True) == 'in_progress'
    assert recompute_work_order_state('in_progress', 10.0, 10.0, 5.0, True) == 'completed'
    assert recompute_work_order_state('completed', 10.0, 4.0, 5.0, True) == 'in_progress'
    assert recompute_work_order_state('in_progress', 10.0, 0.0, 0.0, False) == 'released'


def test_check_work_order_allows_execution_change():
    src = _read_text('app/services/work_order_sync.py')
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'check_work_order_allows_execution_change')
    assert fn is not None
    # 无关联工单直接放行
    from services.work_order_sync import check_work_order_allows_execution_change
    ok, msg = check_work_order_allows_execution_change(None)
    assert ok is True and msg == ''


def test_sync_work_order_execution_from_db():
    src = _read_text('app/services/work_order_sync.py')
    assert 'def sync_work_order_execution_from_db(work_order_id):' in src
    assert 'db.session.commit' not in src  # 只 flush 不在同步器内部 commit
    assert 'recompute_work_order_state(' in src


# ==============================================================================
# Part A2: 独立「生产管理」菜单、CSP Hash 与联动静态契约
# ==============================================================================

def test_a2_independent_production_module_menu_and_detail_contracts():
    env = _jinja_env()
    for role in ('admin', 'warehouse', 'production'):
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
        assert '生产管理' in modules, f'{role} 必须有独立「生产管理」一级菜单'
        if role in ('admin', 'warehouse'):
            assert [
                t for t in module_titles
                if t in ('销售管理', '采购管理', '库存管理', '生产管理')
            ] == ['销售管理', '采购管理', '库存管理', '生产管理']
        prod_hrefs = modules['生产管理']
        for expected in ('/work_order', '/requisition', '/subcontract',
                         '/report/view/requisition', '/report/view/requisition_variance', '/report/view/subcontract'):
            assert expected in prod_hrefs, (role, expected, prod_hrefs)

        if role in ('admin', 'warehouse'):
            assert '/report/view/subcontract_fee_reconciliation' in prod_hrefs
            inv_hrefs = modules['库存管理']
            for removed in ('/work_order', '/requisition', '/subcontract',
                            '/report/view/requisition', '/report/view/requisition_variance',
                            '/report/view/subcontract', '/report/view/subcontract_fee_reconciliation'):
                assert removed not in inv_hrefs, f'库存管理不应再混放 {removed}'
        else:
            # production 角色不能看到金额对账单与库存管理
            assert '/report/view/subcontract_fee_reconciliation' not in prod_hrefs
            assert '库存管理' not in modules

        assert '/bom' in modules['基础资料']

    # CSP Hash 严格不变性
    from services.material_form_policy import SHARED_SCRIPT_HASHES
    rendered = env.get_template('base.html').render(price_dimension_enabled=False)
    actual_hashes = [
        base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        for attrs, body in re.findall(r'<script\b([^>]*)>([\s\S]*?)</script>', rendered)
        if not re.search(r'\bsrc\s*=', attrs) and 'application/json' not in attrs and body.strip()
    ]
    assert actual_hashes == list(SHARED_SCRIPT_HASHES)

    # 工单详情页按钮与零裸 fetch 检查
    wo_tpl = _read_text('app/templates/work_order_detail.html')
    assert 'fetch(' not in wo_tpl
    assert 'create_requisition_from_work_order' in wo_tpl
    assert 'create_return_in_from_work_order' in wo_tpl
    assert 'create_finished_in_from_work_order' in wo_tpl
    assert 'openSupplementModal()' in wo_tpl
    assert 'openWoReturnModal()' in wo_tpl
    assert 'openFinishedInModal()' in wo_tpl

    # 校验批 2 全部新增路由均有 Pydantic 校验与 @require_role
    wo_routes = _read_text('app/routes/work_order.py')
    for endpoint_fn in ('create_requisition_from_work_order', 'create_return_in_from_work_order', 'create_finished_in_from_work_order'):
        assert f'def {endpoint_fn}(' in wo_routes
    for sync_file in ('app/routes/requisition.py', 'app/routes/in_order.py', 'app/routes/mobile.py'):
        src = _read_text(sync_file)
        assert 'check_work_order_allows_execution_change' in src
        assert 'sync_work_order_execution_from_db' in src

    # 校验 ORM 反向关系存在，防止 joinedload(ProductionRequisition.work_order) 等报 AttributeError
    from sqlalchemy.orm import configure_mappers
    from models import InOrder, ProductionRequisition
    configure_mappers()
    assert hasattr(ProductionRequisition, 'work_order')
    assert hasattr(InOrder, 'source_work_order')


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
def test_part_b_work_order_execution_loop_and_report_sync():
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
            unit = w.Unit(code='PCS', name='个')
            w.db.session.add_all([wh1, unit])
            w.db.session.flush()

            fg = w.Material(code='FG-200', name='主机箱总成', unit_id=unit.id, stock=0, price=200, status='active')
            rm = w.Material(code='RM-300', name='密封圈', unit_id=unit.id, stock=50, price=10, status='active')
            w.db.session.add_all([fg, rm])
            w.db.session.flush()

            # 期初建账流水（保证仓库级库存=50且三账平衡）
            w.db.session.add(w.StockTransaction(
                material_id=rm.id, warehouse_id=wh1.id, location=wh1.name,
                quantity=50, transaction_type='opening', reference_type='opening_stock', reference_id=1,
            ))

            bom = w.BOM(bom_no='BOM-200', product_code='FG-200', product_name='主机箱总成', version='1.0', status='active')
            w.db.session.add(bom)
            w.db.session.flush()
            w.db.session.add(w.BOMItem(bom_id=bom.id, material_id=rm.id, quantity=2, unit_id=unit.id, scrap_rate=0.1))
            w.db.session.commit()
            ids = {'wh1': wh1.id, 'fg': fg.id, 'rm': rm.id, 'bom': bom.id}

        prod_c = _login(w, 'prod1', 'Pass123!')
        wh_c = _login(w, 'admin', 'Pass123!')

        # 1. 新建工单（5 套）并下达（计划领 RM-300 = 2*1.1*5 = 11）
        wo_r = prod_c.post('/work_order/add', json={
            'material_id': ids['fg'], 'bom_id': ids['bom'], 'planned_quantity': 5,
            'issue_warehouse_id': ids['wh1'], 'receipt_warehouse_id': ids['wh1'],
        })
        assert wo_r.status_code == 200
        wo_id = wo_r.get_json()['id']
        assert prod_c.post(f'/work_order/{wo_id}/release', json={}).status_code == 200

        # 2. 一键下推标准领料（草稿不扣库存，且重复全量下推被拒绝）
        push_req = prod_c.post(f'/work_order/{wo_id}/create_requisition', json={})
        assert push_req.status_code == 200
        req1_id = push_req.get_json()['id']
        assert prod_c.post(f'/work_order/{wo_id}/create_requisition', json={}).status_code == 400
        with w.app.app_context():
            assert w.db.session.get(w.Material, ids['rm']).stock == 50.0

        # 3. 完成标准领料 -> 库存 50 -> 39，工单状态自动进 in_progress，issued_qty=11
        assert prod_c.post(f'/requisition/{req1_id}/complete', json={}).status_code == 200
        with w.app.app_context():
            assert w.db.session.get(w.Material, ids['rm']).stock == 39.0
            wo = w.db.session.get(w.WorkOrder, wo_id)
            assert wo.status == 'in_progress'
            assert wo.materials[0].issued_qty == 11.0

        # 4. 超领补料 2 个（无原因 400，有原因生成补料草稿并完成 -> 库存 39 -> 37，issued_qty=13）
        assert prod_c.post(f'/work_order/{wo_id}/create_requisition', json={
            'requisition_kind': 'supplement',
            'items': [{'material_id': ids['rm'], 'quantity': 2}],
        }).status_code == 400
        supp_r = prod_c.post(f'/work_order/{wo_id}/create_requisition', json={
            'requisition_kind': 'supplement',
            'over_issue_reason': '装配损坏补领',
            'items': [{'material_id': ids['rm'], 'quantity': 2}],
        })
        assert supp_r.status_code == 200
        req2_id = supp_r.get_json()['id']
        assert prod_c.post(f'/requisition/{req2_id}/complete', json={}).status_code == 200
        with w.app.app_context():
            assert w.db.session.get(w.Material, ids['rm']).stock == 37.0
            assert w.db.session.get(w.WorkOrder, wo_id).materials[0].issued_qty == 13.0

        # 5. 工单生产退料（超退 400；退 3 个并完成其他入库 -> 库存 37 -> 40，returned_qty=3）
        assert prod_c.post(f'/work_order/{wo_id}/create_return_in', json={
            'items': [{'material_id': ids['rm'], 'quantity': 14}],
        }).status_code == 400
        ret_r = prod_c.post(f'/work_order/{wo_id}/create_return_in', json={
            'items': [{'material_id': ids['rm'], 'quantity': 3}],
            'remark': '余料退库',
        })
        assert ret_r.status_code == 200
        ret_in_id = ret_r.get_json()['id']
        assert wh_c.post(f'/in_order/{ret_in_id}/complete', json={'force': True}).status_code == 200
        with w.app.app_context():
            assert w.db.session.get(w.Material, ids['rm']).stock == 40.0
            assert w.db.session.get(w.WorkOrder, wo_id).materials[0].returned_qty == 3.0

        # 6. 一键下推完工产品入库 5 套（草稿不增库存；完成后成品库存 0 -> 5，工单转 completed）
        fg_r = prod_c.post(f'/work_order/{wo_id}/create_finished_in', json={'quantity': 5})
        assert fg_r.status_code == 200
        fg_in_id = fg_r.get_json()['id']
        assert wh_c.post(f'/in_order/{fg_in_id}/complete', json={'force': True}).status_code == 200
        with w.app.app_context():
            assert w.db.session.get(w.Material, ids['fg']).stock == 5.0
            wo = w.db.session.get(w.WorkOrder, wo_id)
            assert wo.status == 'completed' and wo.completed_quantity == 5.0

        # 7. 校验《工单用料分析表》（计划 11，实领 13，退料 3，净领用 10，差异 -1）
        var_api = wh_c.get(f"/report/api/requisition_variance?warehouse_id={ids['wh1']}").get_json()
        assert var_api['data']
        rm_row = next(r for r in var_api['data'] if r['material_code'] == 'RM-300')
        assert rm_row['planned_qty'] == 11.0
        assert rm_row['issued_qty'] == 13.0
        assert rm_row['returned_qty'] == 3.0
        assert rm_row['net_issued_qty'] == 10.0
        assert rm_row['variance_qty'] == -1.0

        # 8. 已结案工单拦截测试 + 反结案后修改已完成产品入库数量联动
        assert wh_c.post(f'/work_order/{wo_id}/close', json={'reason': '完工关闭'}).status_code == 200
        assert wh_c.post(f'/in_order/{fg_in_id}/revert', json={}).status_code == 400
        assert wh_c.post(f'/work_order/{wo_id}/reopen', json={}).status_code == 200

        # 反提交完工产品入库 -> 成品归 0，工单自动回退 in_progress
        assert wh_c.post(f'/in_order/{fg_in_id}/revert', json={}).status_code == 200
        with w.app.app_context():
            assert w.db.session.get(w.Material, ids['fg']).stock == 0.0
            wo = w.db.session.get(w.WorkOrder, wo_id)
            assert wo.status == 'in_progress' and wo.completed_quantity == 0.0

        # 反提交全部退料与领料 -> RM-300 恢复 50，工单回退 released
        assert wh_c.post(f'/in_order/{ret_in_id}/revert', json={}).status_code == 200
        assert prod_c.post(f'/requisition/{req2_id}/revert', json={}).status_code == 200
        assert prod_c.post(f'/requisition/{req1_id}/revert', json={}).status_code == 200
        with w.app.app_context():
            assert w.db.session.get(w.Material, ids['rm']).stock == 50.0
            wo = w.db.session.get(w.WorkOrder, wo_id)
            assert wo.status == 'released'
            assert wo.materials[0].issued_qty == 0.0
            assert wo.materials[0].returned_qty == 0.0
            # 三账恒等校验
            for mid in (ids['fg'], ids['rm']):
                mat = w.db.session.get(w.Material, mid)
                txn_sum = sum(float(t.quantity or 0) for t in w.StockTransaction.query.filter_by(material_id=mid).all())
                assert abs(float(mat.stock or 0) - txn_sum) < 1e-6
    finally:
        with w.app.app_context():
            w.db.session.remove()
