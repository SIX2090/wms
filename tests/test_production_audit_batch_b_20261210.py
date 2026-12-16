# -*- coding: utf-8 -*-
"""生产管理模块只读审计（修复批 B）与轻量收尾专项回归测试。

覆盖：
1. A9 零耦合纯函数（委外按 BOM 带料、半成品子工单候选、轻 MRP 多次下推历史、临时调整供应属性）；
2. Part A 离线契约（路由 RBAC/Pydantic/写锁、模板语法、零裸非 GET fetch、CSP Hash 与 app.js 预算）；
3. Part B 隔离内存库端到端集成测试（_IS_LINUX_ISOLATED 仅 Linux CI 执行，严禁在 Windows 宿主机 import app）。
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader
from openpyxl import load_workbook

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


def _jinja_env():
    env = Environment(loader=FileSystemLoader(str(APP_DIR / 'templates')))
    env.filters['quantity'] = lambda v: f'{float(v or 0):g}'
    env.filters['urlencode'] = lambda v: str(v or '')
    env.globals['url_for'] = lambda endpoint, **kw: f'/stub/{endpoint}'
    env.globals['csrf_token'] = lambda: 'stub-csrf'
    env.globals['static_asset_version'] = lambda name: 'stub'
    env.globals['price_dimension_enabled'] = False
    env.globals['location_management_enabled'] = False
    env.globals['config'] = {'STATIC_VERSION': '1.0.0'}
    env.globals['current_user'] = SimpleNamespace(is_authenticated=True, role='admin', username='admin', id=1)
    env.globals['request'] = SimpleNamespace(args={}, path='/', full_path='/', query_string=b'')
    env.globals['session'] = {}
    env.globals['filtered_list_return'] = lambda fallback: fallback
    env.globals['document_row_revision'] = lambda *a, **k: '1'
    return env


# ==============================================================================
# Part A1: 新增公开纯函数 A9 独立单元测试（Windows/Linux 均执行）
# ==============================================================================

def test_compute_subcontract_bom_issue_plan():
    """A9 单元测试：委外按多级 BOM 带料、损耗率、已发/待发扣减、停用料拦截及缺失 BOM 提示。"""
    from services.work_order_service import compute_subcontract_bom_issue_plan

    bom_nodes = {
        1: {
            'id': 1, 'bom_no': 'BOM-P1', 'product_code': 'P-1',
            'items': [
                {'material_id': 11, 'material_code': 'SA-1', 'material_name': '半成品组件',
                 'spec': 'S1', 'unit_id': 1, 'unit': '套', 'quantity': 2.0, 'scrap_rate': 0.0, 'child_bom_id': 2},
                {'material_id': 12, 'material_code': 'RM-FAST', 'material_name': '紧固件',
                 'spec': 'M6', 'unit_id': 1, 'unit': '个', 'quantity': 5.0, 'scrap_rate': 0.1, 'child_bom_id': None},
            ],
        },
        2: {
            'id': 2, 'bom_no': 'BOM-SA1', 'product_code': 'SA-1',
            'items': [
                {'material_id': 12, 'material_code': 'RM-FAST', 'material_name': '紧固件',
                 'spec': 'M6', 'unit_id': 1, 'unit': '个', 'quantity': 3.0, 'scrap_rate': 0.0, 'child_bom_id': None},
                {'material_id': 13, 'material_code': 'RM-OLD', 'material_name': '旧垫片',
                 'spec': '', 'unit_id': 1, 'unit': '个', 'quantity': 1.0, 'scrap_rate': 0.0, 'child_bom_id': None},
            ],
        },
    }
    products = [
        {'material_id': 100, 'material_code': 'P-1', 'material_name': '委外成品1', 'quantity': 10},
        {'material_id': 101, 'material_code': 'P-NOBOM', 'material_name': '无BOM产品', 'quantity': 5},
    ]
    res = compute_subcontract_bom_issue_plan(
        products,
        bom_nodes,
        issued_by_mat={12: 50.0},
        pending_issued_by_mat={12: 10.0},
        active_material_ids={12},
    )
    assert res['missing_bom_products'] == ['P-NOBOM 无BOM产品']
    assert res['cycle_detected'] is False
    by_mid = {row['material_id']: row for row in res['items']}
    # RM-FAST = 10 * (5 * 1.1 + 2 * 3) = 115；扣除已发 50 + 待发 10 = 55
    assert by_mid[12]['planned_qty'] == 115.0
    assert by_mid[12]['issued_qty'] == 50.0
    assert by_mid[12]['pending_issued_qty'] == 10.0
    assert by_mid[12]['remaining_qty'] == 55.0
    assert by_mid[12]['suggest_qty'] == 55.0
    assert by_mid[12]['is_inactive'] is False
    # RM-OLD 停用：列示停用标识且 suggest_qty 置 0
    assert by_mid[13]['planned_qty'] == 20.0
    assert by_mid[13]['is_inactive'] is True
    assert by_mid[13]['suggest_qty'] == 0.0

    assert compute_subcontract_bom_issue_plan([], bom_nodes)['items'] == []


def test_collect_child_work_order_candidates():
    """A9 单元测试：识别母工单直接一阶半成品候选并扣除已建子工单余量。"""
    from services.work_order_service import collect_child_work_order_candidates

    bom_nodes = {
        1: {
            'id': 1, 'bom_no': 'BOM-FG', 'product_code': 'FG-1',
            'items': [
                {'material_id': 21, 'material_code': 'SA-1', 'material_name': '一级半成品',
                 'spec': '', 'unit': '件', 'quantity': 2.0, 'scrap_rate': 0.05, 'child_bom_id': 2},
                {'material_id': 22, 'material_code': 'RM-1', 'material_name': '原料',
                 'spec': '', 'unit': '个', 'quantity': 4.0, 'scrap_rate': 0.0, 'child_bom_id': None},
            ],
        },
        2: {
            'id': 2, 'bom_no': 'BOM-SA', 'product_code': 'SA-1',
            'items': [
                {'material_id': 23, 'material_code': 'SA-2', 'material_name': '二级半成品',
                 'spec': '', 'unit': '件', 'quantity': 1.0, 'scrap_rate': 0.0, 'child_bom_id': 3},
            ],
        },
        3: {'id': 3, 'bom_no': 'BOM-SA2', 'product_code': 'SA-2', 'items': []},
    }
    # 仅返回一阶半成品 SA-1（不扁平混入 SA-2）：10 * 2 * 1.05 = 21，已建 6 -> 可建 15
    cands = collect_child_work_order_candidates(1, bom_nodes, 10, existing_child_qty_by_mat={21: 6.0})
    assert len(cands) == 1
    assert cands[0]['material_id'] == 21
    assert cands[0]['child_bom_id'] == 2
    assert cands[0]['child_bom_no'] == 'BOM-SA'
    assert cands[0]['required_qty'] == 21.0
    assert cands[0]['already_child_qty'] == 6.0
    assert cands[0]['pushable_qty'] == 15.0
    assert collect_child_work_order_candidates(None, bom_nodes, 10) == []


def test_extract_mrp_item_push_history():
    """A9 单元测试：解析轻 MRP 多次下推历史并兼容旧单条字段与坏 JSON。"""
    from services.mrp_engine import extract_mrp_item_push_history

    # 1. 新 push_history 多条保留
    meta_json = '{"push_history": {"5": [{"doc_type": "work_order", "doc_id": 11, "doc_no": "WO26120001", "qty": 4, "supply_type": "manufacture"}, {"doc_type": "subcontract_order", "doc_id": 22, "doc_no": "SC26120001", "qty": 6, "supply_type": "subcontract"}]}}'
    hist = extract_mrp_item_push_history(meta_json, 5)
    assert [h['doc_no'] for h in hist] == ['WO26120001', 'SC26120001']
    assert [h['qty'] for h in hist] == [4.0, 6.0]

    # 2. 旧批次兼容单条回退
    compat = extract_mrp_item_push_history('{}', 9, fallback_doc_type='purchase_request', fallback_doc_id=33, fallback_doc_no='PR26120001', fallback_qty=12)
    assert len(compat) == 1
    assert compat[0]['doc_no'] == 'PR26120001'
    assert compat[0]['qty'] == 12.0

    # 3. 坏 JSON 容错
    assert extract_mrp_item_push_history('{invalid', 5) == []


def test_append_mrp_push_history():
    """A9 单元测试：追加多次下推记录不覆盖前序记录与原 source_ids_json 范围信息。"""
    from services.mrp_engine import append_mrp_push_history, extract_mrp_item_push_history

    base = {'scope_type': 'sales_order', 'sales_order_ids': [1, 2]}
    m1 = append_mrp_push_history(base, 8, doc_type='work_order', doc_id=101, doc_no='WO01', qty=3.5, supply_type='manufacture', pushed_at='2026-12-10 10:00:00')
    m2 = append_mrp_push_history(m1, 8, doc_type='subcontract_order', doc_id=202, doc_no='SC02', qty=6.5, supply_type='subcontract', pushed_at='2026-12-10 10:05:00')
    assert m2['scope_type'] == 'sales_order'
    assert m2['sales_order_ids'] == [1, 2]
    hist = extract_mrp_item_push_history(m2, 8)
    assert len(hist) == 2
    assert hist[0]['doc_no'] == 'WO01' and hist[1]['doc_no'] == 'SC02'


def test_can_override_mrp_item_supply_type():
    """A9 单元测试：校验轻 MRP 单行临时调整供应属性规则。"""
    from services.mrp_engine import can_override_mrp_item_supply_type

    ok, msg = can_override_mrp_item_supply_type('manufacture', 'subcontract', 5.0)
    assert ok is True and msg == ''

    ok2, _ = can_override_mrp_item_supply_type('manufacture', 'manufacture', 5.0)
    assert ok2 is False

    ok3, _ = can_override_mrp_item_supply_type('manufacture', 'subcontract', 0.0)
    assert ok3 is False

    ok4, _ = can_override_mrp_item_supply_type('manufacture', 'unknown_type', 5.0)
    assert ok4 is False


# ==============================================================================
# Part A2: 离线契约、模板语法与安全锁检查
# ==============================================================================

def test_part_a_subcontract_bom_issue_and_mrp_history_contracts():
    sub_py = (APP_DIR / 'routes/subcontract.py').read_text(encoding='utf-8')
    sub_detail = (APP_DIR / 'templates/subcontract_detail.html').read_text(encoding='utf-8')
    sub_issue = (APP_DIR / 'templates/subcontract_issue.html').read_text(encoding='utf-8')
    sub_js = (APP_DIR / 'static/js/subcontract-bom-issue.js').read_text(encoding='utf-8')
    mrp_py = (APP_DIR / 'routes/mrp.py').read_text(encoding='utf-8')
    mrp_detail = (APP_DIR / 'templates/mrp_detail.html').read_text(encoding='utf-8')

    # 1. 委外按 BOM 带料契约
    assert 'def subcontract_bom_issue_plan(' in sub_py
    assert 'def create_subcontract_bom_issue_draft(' in sub_py
    assert 'SubcontractBomIssueDraftRequest' in sub_py
    assert '_acquire_order_write_lock' in sub_py
    assert 'openBomIssueDraftModal' in sub_detail
    assert 'subcontract-bom-issue.js' in sub_detail
    assert 'WMS.api.getRaw' in sub_js and 'WMS.api.postRaw' in sub_js
    assert not re.search(r'\bfetch\s*\(', sub_js)
    assert 'fillSubcontractIssueFromBom' in sub_issue
    assert not re.search(r'\bfetch\s*\(', sub_issue)

    # 2. 轻 MRP 追溯与改属性契约
    assert 'def mrp_override_item_supply_type(' in mrp_py
    assert 'MrpOverrideSupplyRequest' in mrp_py
    assert 'append_mrp_push_history' in mrp_py
    assert 'extract_mrp_item_push_history' in mrp_py
    assert 'changeMrpItemSupply(this)' in mrp_detail
    assert 'r.push_history' in mrp_detail
    assert 'fetch(' not in mrp_detail


def test_part_a_work_order_print_paging_child_and_bom_hint_contracts():
    wo_py = (APP_DIR / 'routes/work_order.py').read_text(encoding='utf-8')
    wo_list = (APP_DIR / 'templates/work_order_list.html').read_text(encoding='utf-8')
    wo_detail = (APP_DIR / 'templates/work_order_detail.html').read_text(encoding='utf-8')
    doc_form = (APP_DIR / 'templates/document_table_form.html').read_text(encoding='utf-8')
    app_js = (APP_DIR / 'static/js/app.js').read_text(encoding='utf-8')

    assert 'def work_order_print(' in wo_py
    assert 'def create_child_work_order(' in wo_py
    assert "'total_amount': None" in wo_py
    assert 'WorkOrderCreateChildRequest' in wo_py
    assert 'list_macros.pager' in wo_list
    assert "document_print_menu('work_order', order.id)" in wo_detail
    assert 'openChildWoModal()' in wo_detail
    assert '关联半成品子工单' in wo_detail
    assert 'visibilitychange' in wo_detail
    assert 'fetch(' not in wo_detail
    assert 'placeholder="0.05 或 5%"' in doc_form
    assert len(app_js.splitlines()) <= 4200

    # 模板 Jinja2 语法与 CSP Hash 校验
    env = _jinja_env()
    for tpl in (
        'subcontract_detail.html',
        'subcontract_issue.html',
        'mrp_detail.html',
        'work_order_list.html',
        'work_order_detail.html',
        'document_table_form.html',
    ):
        env.parse((APP_DIR / 'templates' / tpl).read_text(encoding='utf-8'))

    from services.material_form_policy import SHARED_SCRIPT_HASHES
    rendered = env.get_template('base.html').render(price_dimension_enabled=False)
    actual_hashes = [
        base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        for attrs, body in re.findall(r'<script\b([^>]*)>([\s\S]*?)</script>', rendered)
        if not re.search(r'\bsrc\s*=', attrs) and 'application/json' not in attrs and body.strip()
    ]
    assert actual_hashes == list(SHARED_SCRIPT_HASHES)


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


def _xhr_post(client, url, json_data):
    return client.post(url, json=json_data, headers={'X-Requested-With': 'XMLHttpRequest'})


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_subcontract_bom_issue_draft_http():
    from werkzeug.security import generate_password_hash
    w = _import_isolated_app()
    try:
        with w.app.app_context():
            w.db.drop_all()
            w.db.create_all()
            pwd = generate_password_hash('Pass123!')
            for uname, role in (('admin', 'admin'), ('prod1', 'production'), ('wh1_user', 'warehouse'), ('viewer1', 'viewer')):
                w.db.session.add(w.User(username=uname, password_hash=pwd, role=role, must_change_password=False))
            wh = w.Warehouse(code='WH1', name='主仓', status='active', is_default=True)
            unit = w.Unit(code='PCS', name='个')
            sup = w.Supplier(code='SUP-1', name='外协厂A')
            w.db.session.add_all([wh, unit, sup])
            w.db.session.flush()

            fg1 = w.Material(code='SC-FG1', name='委外成品1', unit_id=unit.id, stock=0, price=100, status='active')
            fg2 = w.Material(code='SC-FG2', name='无BOM成品', unit_id=unit.id, stock=0, price=50, status='active')
            rm_active = w.Material(code='SC-RM1', name='有效原料', unit_id=unit.id, stock=80, price=5, status='active')
            rm_inactive = w.Material(code='SC-RM2', name='停用原料', unit_id=unit.id, stock=20, price=5, status='inactive')
            w.db.session.add_all([fg1, fg2, rm_active, rm_inactive])
            w.db.session.flush()
            w.db.session.add(w.StockTransaction(
                material_id=rm_active.id, warehouse_id=wh.id, location=wh.name,
                quantity=80, transaction_type='opening', reference_type='opening_stock', reference_id=1,
            ))

            bom = w.BOM(bom_no='BOM-SC1', product_code='SC-FG1', product_name='委外成品1', version='1.0', status='active')
            w.db.session.add(bom)
            w.db.session.flush()
            w.db.session.add_all([
                w.BOMItem(bom_id=bom.id, material_id=rm_active.id, quantity=2, scrap_rate=0.1, unit_id=unit.id),
                w.BOMItem(bom_id=bom.id, material_id=rm_inactive.id, quantity=1, scrap_rate=0.0, unit_id=unit.id),
            ])

            sc = w.SubcontractOrder(order_no='SC26120099', supplier_id=sup.id, warehouse=wh.name, status='processing')
            w.db.session.add(sc)
            w.db.session.flush()
            w.db.session.add_all([
                w.SubcontractItem(subcontract_order_id=sc.id, material_id=fg1.id, unit_id=unit.id, quantity=10),
                w.SubcontractItem(subcontract_order_id=sc.id, material_id=fg2.id, unit_id=unit.id, quantity=5),
            ])
            w.db.session.commit()
            ids = {'sc': sc.id, 'rm_active': rm_active.id, 'rm_inactive': rm_inactive.id,
                   'product': fg1.id, 'unit': unit.id, 'supplier': sup.id, 'warehouse': wh.name, 'bom': bom.id}

        wh_c = _login(w, 'wh1_user', 'Pass123!')
        view_c = _login(w, 'viewer1', 'Pass123!')

        # 1. 只读角色无权创建发料草稿
        assert _xhr_post(view_c, f"/subcontract/{ids['sc']}/create_bom_issue_draft", {}).status_code == 403

        # 2. 计划展开校验：10 * 2 * (1+0.1) = 22，停用料 suggest_qty=0，无 BOM 提示精确
        plan_resp = wh_c.get(f"/subcontract/{ids['sc']}/bom_issue_plan")
        assert plan_resp.status_code == 200
        plan = plan_resp.get_json()
        assert plan['status'] == 'success'
        assert any('SC-FG2' in x for x in plan['missing_bom_products'])
        by_mid = {row['material_id']: row for row in plan['items']}
        assert by_mid[ids['rm_active']]['planned_qty'] == 22.0
        assert by_mid[ids['rm_active']]['suggest_qty'] == 22.0
        assert by_mid[ids['rm_active']]['current_stock'] == 80.0
        assert by_mid[ids['rm_inactive']]['is_inactive'] is True
        assert by_mid[ids['rm_inactive']]['suggest_qty'] == 0.0

        # 未配置 BOM 的产品可在预览中提示，但不得仅为其余产品生成部分发料草稿。
        rejected = _xhr_post(wh_c, f"/subcontract/{ids['sc']}/create_bom_issue_draft", {})
        assert rejected.status_code == 400 and 'BOM 缺失' in rejected.get_json()['msg']
        with w.app.app_context():
            assert w.SubcontractIssue.query.count() == 0
            assert w.db.session.get(w.SubcontractOrder, ids['sc']).bom_snapshot is None
            assert w.db.session.get(w.Material, ids['rm_active']).stock == 80.0

            # 相同的十件成品，改用整单均有明确 BOM 的加工单验证成功链。
            complete = w.SubcontractOrder(order_no='SC26120100', supplier_id=ids['supplier'],
                                          warehouse=ids['warehouse'], status='processing')
            w.db.session.add(complete)
            w.db.session.flush()
            complete_id = complete.id
            w.db.session.add(w.SubcontractItem(subcontract_order_id=complete_id, material_id=ids['product'],
                                              unit_id=ids['unit'], quantity=10))
            w.db.session.commit()

        # 3. 仓库一键按 BOM 生成发料草稿，不直接扣库存
        create_resp = _xhr_post(wh_c, f"/subcontract/{complete_id}/create_bom_issue_draft", {})
        assert create_resp.status_code == 200
        cdata = create_resp.get_json()
        assert cdata['status'] == 'success'

        with w.app.app_context():
            iss = w.db.session.get(w.SubcontractIssue, cdata['id'])
            assert iss.status == 'pending'
            assert iss.subcontract_order_id == complete_id
            snapshot = w.db.session.get(w.SubcontractOrder, complete_id).bom_snapshot
            assert snapshot[str(ids['product'])]['bom_id'] == ids['bom']
            assert len(iss.items) == 1
            assert iss.items[0].material_id == ids['rm_active']
            assert iss.items[0].quantity == 22.0
            assert w.db.session.get(w.Material, ids['rm_active']).stock == 80.0

        # 4. 待发草稿占用生效：再次查计划剩余建议为 0
        plan2 = wh_c.get(f"/subcontract/{complete_id}/bom_issue_plan").get_json()
        by_mid2 = {row['material_id']: row for row in plan2['items']}
        assert by_mid2[ids['rm_active']]['pending_issued_qty'] == 22.0
        assert by_mid2[ids['rm_active']]['suggest_qty'] == 0.0
    finally:
        with w.app.app_context():
            w.db.session.remove()


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_mrp_multi_push_history_and_supply_override_http():
    from werkzeug.security import generate_password_hash
    w = _import_isolated_app()
    try:
        with w.app.app_context():
            w.db.drop_all()
            w.db.create_all()
            pwd = generate_password_hash('Pass123!')
            for uname, role in (('prod1', 'production'), ('viewer1', 'viewer')):
                w.db.session.add(w.User(username=uname, password_hash=pwd, role=role, must_change_password=False))
            wh = w.Warehouse(code='WH1', name='主仓', status='active', is_default=True)
            unit = w.Unit(code='PCS', name='件')
            sup = w.Supplier(code='S1', name='委外商甲')
            w.db.session.add_all([wh, unit, sup])
            w.db.session.flush()
            fg = w.Material(code='FG-M1', name='双属性成品', unit_id=unit.id, stock=0, price=100, supply_type='manufacture', status='active')
            w.db.session.add(fg)
            w.db.session.commit()
            ids = {'wh': wh.id, 'sup': sup.id, 'fg': fg.id}

        prod_c = _login(w, 'prod1', 'Pass123!')
        view_c = _login(w, 'viewer1', 'Pass123!')

        run_resp = _xhr_post(prod_c, '/mrp/run', {
            'scope_type': 'manual',
            'manual_items': [{'material_id': ids['fg'], 'quantity': 10}],
            'warehouse_id': ids['wh'],
        })
        assert run_resp.status_code == 200
        run_id = run_resp.get_json()['id']

        with w.app.app_context():
            run = w.db.session.get(w.MrpRun, run_id)
            item_id = run.items[0].id

        # 1. 先下推 4 个生成生产工单
        wo_resp = _xhr_post(prod_c, f'/mrp/{run_id}/push_work_order', {
            'issue_warehouse_id': ids['wh'],
            'receipt_warehouse_id': ids['wh'],
            'items': [{'item_id': item_id, 'quantity': 4}],
        })
        assert wo_resp.status_code == 200
        wo_no = wo_resp.get_json()['created'][0]['work_order_no']

        # 2. 只读角色无权临时改属性；生产角色可改剩余 6 个为委外（不改 Material.supply_type）
        assert _xhr_post(view_c, f'/mrp/{run_id}/item/{item_id}/supply_type', {'supply_type': 'subcontract'}).status_code == 403
        ov_resp = _xhr_post(prod_c, f'/mrp/{run_id}/item/{item_id}/supply_type', {
            'supply_type': 'subcontract', 'reason': '车间满载外包',
        })
        assert ov_resp.status_code == 200
        assert ov_resp.get_json()['supply_type'] == 'subcontract'

        with w.app.app_context():
            assert w.db.session.get(w.Material, ids['fg']).supply_type == 'manufacture'

        # 3. 剩余 6 个改推委外订单
        sc_resp = _xhr_post(prod_c, f'/mrp/{run_id}/push_subcontract', {
            'supplier_id': ids['sup'],
            'warehouse_id': ids['wh'],
            'items': [{'item_id': item_id, 'quantity': 6}],
        })
        assert sc_resp.status_code == 200
        sc_no = sc_resp.get_json()['order_no']

        # 4. 余量为 0 后禁止继续调属性
        assert _xhr_post(prod_c, f'/mrp/{run_id}/item/{item_id}/supply_type', {'supply_type': 'purchase'}).status_code == 400

        # 5. 详情页与 Excel 导出同时保留前序 WO 与后续 SC 双单号追溯
        detail_html = prod_c.get(f'/mrp/{run_id}').get_data(as_text=True)
        assert wo_no in detail_html and sc_no in detail_html

        exp_resp = prod_c.get(f'/mrp/{run_id}/export')
        assert exp_resp.status_code == 200
        wb = load_workbook(io.BytesIO(exp_resp.data))
        ws = wb.active
        doc_cell = str(ws.cell(row=2, column=20).value or '')
        assert wo_no in doc_cell and sc_no in doc_cell
    finally:
        with w.app.app_context():
            w.db.session.remove()


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_work_order_print_pagination_child_wo_and_rbac_http():
    from werkzeug.security import generate_password_hash
    w = _import_isolated_app()
    try:
        with w.app.app_context():
            w.db.drop_all()
            w.db.create_all()
            pwd = generate_password_hash('Pass123!')
            for uname, role in (('prod1', 'production'), ('wh1_user', 'warehouse'), ('sales1', 'sales'), ('viewer1', 'viewer')):
                w.db.session.add(w.User(username=uname, password_hash=pwd, role=role, must_change_password=False))
            wh = w.Warehouse(code='WH1', name='主仓', status='active', is_default=True)
            unit = w.Unit(code='PCS', name='件')
            w.db.session.add_all([wh, unit])
            w.db.session.flush()

            fg = w.Material(code='FG-P', name='母成品', unit_id=unit.id, stock=0, price=200, status='active')
            sa = w.Material(code='SA-C', name='半成品组件', unit_id=unit.id, stock=0, price=80, status='active')
            rm = w.Material(code='RM-R', name='底层原料', unit_id=unit.id, stock=50, price=5, status='active')
            w.db.session.add_all([fg, sa, rm])
            w.db.session.flush()

            bom_fg = w.BOM(bom_no='BOM-FGP', product_code='FG-P', product_name='母成品', version='1.0', status='active')
            bom_sa = w.BOM(bom_no='BOM-SAC', product_code='SA-C', product_name='半成品组件', version='1.0', status='active')
            w.db.session.add_all([bom_fg, bom_sa])
            w.db.session.flush()
            w.db.session.add_all([
                w.BOMItem(bom_id=bom_fg.id, material_id=sa.id, quantity=2, scrap_rate=0.05, unit_id=unit.id),
                w.BOMItem(bom_id=bom_sa.id, material_id=rm.id, quantity=3, scrap_rate=0.0, unit_id=unit.id),
            ])
            w.db.session.commit()
            ids = {'wh': wh.id, 'fg': fg.id, 'bom_fg': bom_fg.id}

        prod_c = _login(w, 'prod1', 'Pass123!')
        sales_c = _login(w, 'sales1', 'Pass123!')
        view_c = _login(w, 'viewer1', 'Pass123!')

        add_resp = _xhr_post(prod_c, '/work_order/add', {
            'material_id': ids['fg'],
            'bom_id': ids['bom_fg'],
            'planned_quantity': 10,
            'issue_warehouse_id': ids['wh'],
            'receipt_warehouse_id': ids['wh'],
        })
        assert add_resp.status_code == 200
        wo_id = add_resp.get_json()['id']
        wo_no = add_resp.get_json()['work_order_no']

        assert _xhr_post(prod_c, f'/work_order/{wo_id}/release', {}).status_code == 200

        # 1. 工单默认打印页（含中文状态、用料明细，绝不泄露金额）
        pr_resp = prod_c.get(f'/work_order/{wo_id}/print')
        assert pr_resp.status_code == 200
        pr_html = pr_resp.get_data(as_text=True)
        assert wo_no in pr_html
        assert '已下达' in pr_html
        assert 'RM-R' in pr_html
        assert '金额合计' not in pr_html

        # 2. RBAC 校验与下推半成品子工单（10 * 2 * 1.05 = 21）
        assert _xhr_post(sales_c, f'/work_order/{wo_id}/create_child_work_order', {}).status_code == 403
        assert _xhr_post(view_c, f'/work_order/{wo_id}/create_child_work_order', {}).status_code == 403

        child_resp = _xhr_post(prod_c, f'/work_order/{wo_id}/create_child_work_order', {})
        assert child_resp.status_code == 200
        child_data = child_resp.get_json()['child_work_orders'][0]
        assert child_data['quantity'] == 21.0
        child_id = child_data['id']
        child_no = child_data['work_order_no']

        # 3. 双向追溯、反下达拦截与列表分页/导出母工单号列
        parent_html = prod_c.get(f'/work_order/{wo_id}').get_data(as_text=True)
        child_html = prod_c.get(f'/work_order/{child_id}').get_data(as_text=True)
        assert child_no in parent_html
        assert wo_no in child_html
        assert _xhr_post(prod_c, f'/work_order/{wo_id}/unrelease', {}).status_code == 400

        list_html = prod_c.get('/work_order?page=1&per_page=20').get_data(as_text=True)
        assert child_no in list_html and wo_no in list_html

        exp_resp = prod_c.get('/work_order/export')
        assert exp_resp.status_code == 200
        wb = load_workbook(io.BytesIO(exp_resp.data))
        ws = wb.active
        headers = [ws.cell(row=1, column=i).value for i in range(1, ws.max_column + 1)]
        assert '母工单号' in headers
        parent_col = headers.index('母工单号') + 1
        exported_parents = {ws.cell(row=r, column=parent_col).value for r in range(2, ws.max_row + 1)}
        assert wo_no in exported_parents
    finally:
        with w.app.app_context():
            w.db.session.remove()
