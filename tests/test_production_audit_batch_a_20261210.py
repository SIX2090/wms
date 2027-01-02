# -*- coding: utf-8 -*-
"""生产管理模块全面审计 · 修复批 A（P0 阻断全清 + 核心真闸补齐）离线与隔离集成测试。

Part A：零应用导入的纯函数逻辑、Jinja2 模板、前端选料与路由/权限静态契约验证（Windows/Linux 均跑）。
Part B：_IS_LINUX_ISOLATED 内存库端到端全闭环测试（仅 Linux CI 执行，严禁在 Windows 宿主机 import app）。
"""
from __future__ import annotations

import ast
import io
import os
import sys
from datetime import date, timedelta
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
# Part A: 纯函数、模板语法与源码契约检查（Windows/Linux 均执行）
# ==============================================================================

def test_part_a_mrp_engine_cycle_retains_downstream_subtree():
    """PROD-P0-03：多级 BOM 存在回指环路 A -> B -> A 且 B -> C 时，禁止抬高 A 层级导致 B/C 静默丢失。"""
    from services.mrp_engine import compute_mrp_low_level_codes, run_mrp_calculation

    demands = [{
        'material_id': 1,
        'quantity': 5,
        'required_date': date(2026, 12, 25),
        'source_type': 'manual',
        'source_no': 'MAN-CYCLE',
        'explode_bom': True,
    }]
    bom_nodes = {
        10: {
            'id': 10,
            'product_code': 'A',
            'items': [{'material_id': 2, 'material_code': 'B', 'quantity': 2, 'scrap_rate': 0.0}],
        },
        20: {
            'id': 20,
            'product_code': 'B',
            'items': [
                {'material_id': 1, 'material_code': 'A', 'quantity': 1, 'scrap_rate': 0.0},
                {'material_id': 3, 'material_code': 'C', 'quantity': 3, 'scrap_rate': 0.0},
            ],
        },
    }
    profiles = {
        1: {'code': 'A', 'name': '成品A', 'status': 'active', 'supply_type': 'manufacture', 'default_bom_id': 10},
        2: {'code': 'B', 'name': '半成品B', 'status': 'active', 'supply_type': 'manufacture', 'default_bom_id': 20},
        3: {'code': 'C', 'name': '外购料C', 'status': 'active', 'supply_type': 'purchase', 'default_bom_id': None},
    }
    level_map, cycle_warn = compute_mrp_low_level_codes(demands, bom_nodes, material_profiles=profiles)
    assert cycle_warn is True
    assert level_map[1] == 0
    assert level_map[2] == 1
    assert level_map[3] == 2

    res = run_mrp_calculation(demands, bom_nodes, profiles, stock_map={1: 1, 2: 2, 3: 5})
    assert res['cycle_warning'] is True
    by_code = {it['material_code']: it for it in res['items']}
    # A 净缺口 = 5 - 1 = 4 -> B 毛需求 = 4*2 = 8 -> B 净缺口 = 8 - 2 = 6 -> C 毛需求 = 6*3 = 18 -> C 净缺口 = 18 - 5 = 13
    assert set(by_code) == {'A', 'B', 'C'}
    assert by_code['A']['net_requirement'] == 4.0
    assert by_code['B']['gross_requirement'] == 8.0
    assert by_code['B']['net_requirement'] == 6.0
    assert by_code['C']['gross_requirement'] == 18.0
    assert by_code['C']['net_requirement'] == 13.0


def test_part_a_material_and_bom_fields_and_templates_contract():
    """PROD-P0-01 & PROD-P1-01：物料供应属性/提前期、BOM损耗率、跨级环路、WorkOrder删除引用保护与模板安全。"""
    mat_add = (APP_DIR / 'templates/material_add.html').read_text(encoding='utf-8')
    mat_list = (APP_DIR / 'templates/material.html').read_text(encoding='utf-8')
    mat_js = (APP_DIR / 'static/js/pages/material-list.js').read_text(encoding='utf-8')
    mat_py = (APP_DIR / 'routes/material.py').read_text(encoding='utf-8')
    doc_form = (APP_DIR / 'templates/document_table_form.html').read_text(encoding='utf-8')
    bom_py = (APP_DIR / 'routes/bom.py').read_text(encoding='utf-8')
    export_py = (APP_DIR / 'routes/export.py').read_text(encoding='utf-8')
    utils_py = (APP_DIR / 'utils.py').read_text(encoding='utf-8')

    for src in (mat_add, mat_list):
        assert 'name="supply_type"' in src
        assert 'name="lead_time_days"' in src
        assert '最小库存' not in src
        assert '再订货点' not in src
        assert '再订购点' not in src
    assert 'edit_supply_type' in mat_list and 'add_supply_type' in mat_list
    assert 'edit_supply_type' in mat_js and 'add_supply_type' in mat_js
    assert 'edit_lead_time_days' in mat_js and 'add_lead_time_days' in mat_js
    assert '_normalize_supply_type' in mat_py
    assert '_parse_lead_time_days' in mat_py
    assert "'supply_type'" in utils_py and "'lead_time_days'" in utils_py

    assert 'line-scrap-rate' in doc_form
    assert 'data-column-key="scrap_rate"' in doc_form
    assert '_parse_bom_scrap_rate' in bom_py
    assert '_check_bom_cycle_for_product' in bom_py
    assert 'WorkOrder.query.filter_by(bom_id=bom.id).first()' in bom_py
    assert "'损耗率'" in export_py
    assert "'scrap_rate'" in utils_py


def test_part_a_async_picker_mrp_locks_and_no_truncation_contract():
    """PROD-P0-02/04/05/06 & PROD-P1-07：去硬截断异步选料、防错绑BOM、写锁幂等、单仓隔离与Jinja解析。"""
    mrp_py = (APP_DIR / 'routes/mrp.py').read_text(encoding='utf-8')
    wo_py = (APP_DIR / 'routes/work_order.py').read_text(encoding='utf-8')
    mrp_wb = (APP_DIR / 'templates/mrp_workbench.html').read_text(encoding='utf-8')
    mrp_dt = (APP_DIR / 'templates/mrp_detail.html').read_text(encoding='utf-8')
    wo_add = (APP_DIR / 'templates/work_order_add.html').read_text(encoding='utf-8')
    wo_dt = (APP_DIR / 'templates/work_order_detail.html').read_text(encoding='utf-8')
    wo_list = (APP_DIR / 'templates/work_order_list.html').read_text(encoding='utf-8')

    # 无静态全量硬截断 600/800/500
    assert '.limit(600)' not in mrp_py
    assert '.limit(800)' not in wo_py
    assert '.limit(500)' not in wo_py
    assert 'manualMaterialOptions' not in mrp_wb
    assert 'extra_materials' not in wo_dt
    assert 'build_work_order_material_snapshot(' not in mrp_py.split('def mrp_push_work_order')[1].split('def mrp_push_subcontract')[0]

    # 单仓 PO/PR 隔离、排除 draft 在途与防 mixed 重算
    assert 'if target_wh is None:' in mrp_py
    assert "wo.status not in ('released', 'in_progress')" in mrp_py
    assert "wo.status == 'draft' and wo.source_type == 'mrp'" in mrp_py

    # 全模板禁用裸 fetch，引入 document-material-picker.js
    for name, src in (
        ('mrp_workbench.html', mrp_wb),
        ('mrp_detail.html', mrp_dt),
        ('work_order_add.html', wo_add),
        ('work_order_detail.html', wo_dt),
    ):
        assert 'fetch(' not in src, name
    for src in (mrp_wb, wo_add, wo_dt):
        assert 'document-material-picker.js' in src
        assert 'WMS.MaterialPicker.create' in src

    # 校验 Jinja2 语法无误
    env = Environment(loader=FileSystemLoader(str(APP_DIR / 'templates')))
    for rel in (
        'material_add.html',
        'material.html',
        'document_table_form.html',
        'requisition.html',
        'subcontract_detail.html',
        'subcontract_issue.html',
        'subcontract_receive.html',
        'mrp_workbench.html',
        'mrp_detail.html',
        'work_order_add.html',
        'work_order_detail.html',
        'work_order_list.html',
    ):
        env.parse((APP_DIR / 'templates' / rel).read_text(encoding='utf-8'))

    # 写锁与幂等 AST 检查
    for rel in ('routes/mrp.py', 'routes/work_order.py'):
        raw_text = (APP_DIR / rel).read_text(encoding='utf-8-sig')
        tree = ast.parse(raw_text)
        funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        if rel == 'routes/mrp.py':
            for fn in ('mrp_push_purchase_request', 'mrp_push_work_order', 'mrp_push_subcontract'):
                decos = [ast.unparse(d) for d in funcs[fn].decorator_list]
                src_fn = ast.get_source_segment(raw_text, funcs[fn])
                assert any('web_document_command_idempotent' in d for d in decos)
                assert '_acquire_order_write_lock' in src_fn
                assert 'stage_document_response' in src_fn
        else:
            for fn in ('work_order_update', 'work_order_release', 'work_order_unrelease',
                       'work_order_close', 'work_order_reopen', 'work_order_delete'):
                src_fn = ast.get_source_segment(raw_text, funcs[fn])
                assert '_acquire_order_write_lock' in src_fn
            for fn in ('create_work_order_from_sales', 'create_requisition_from_work_order',
                       'create_return_in_from_work_order', 'create_finished_in_from_work_order'):
                decos = [ast.unparse(d) for d in funcs[fn].decorator_list]
                src_fn = ast.get_source_segment(raw_text, funcs[fn])
                assert any('web_document_command_idempotent' in d for d in decos)
                assert '_acquire_order_write_lock' in src_fn
                assert 'stage_document_response' in src_fn

    assert 'current_user.role != \'sales\'' in wo_list


def _patch_sync_env(monkeypatch, *, wo=None, req_rows=None, in_rows=None, code='RM-A9'):
    import types
    from types import SimpleNamespace
    import sqlalchemy.orm as sa_orm
    import services.work_order_sync as wsync
    import services.alternative_basis as basis

    class _FakeQ:
        def __init__(self, first_obj=None, all_objs=None):
            self._first = first_obj
            self._all = list(all_objs or ())
        def options(self, *a, **k): return self
        def filter_by(self, **k): return self
        def filter(self, *a, **k): return self
        def join(self, *a, **k): return self
        def populate_existing(self): return self
        def first(self): return self._first
        def all(self): return list(self._all)

    fake_models = types.ModuleType('models')
    fake_models.WorkOrder = SimpleNamespace(materials='m', query=_FakeQ(first_obj=wo))
    fake_models.ProductionRequisition = SimpleNamespace(
        work_order_id='wo_id', status='st', id='id', req_no='rn', items='it',
        query=_FakeQ(all_objs=req_rows),
    )
    from sqlalchemy import column
    fake_models.InOrder = SimpleNamespace(
        source_work_order_id='wo_id', work_order_in_kind='k', status=column('status'), id='id',
        source_project_requisition_id=column('source_project_requisition_id'),
        purpose=column('purpose'), items='it', query=_FakeQ(all_objs=in_rows),
    )
    fake_models.Material = object
    monkeypatch.setitem(sys.modules, 'models', fake_models)
    monkeypatch.setattr(sa_orm, 'selectinload', lambda *a: None)
    fake_session = SimpleNamespace(
        get=lambda m, ident, *, with_for_update=False, populate_existing=False: wo if m is fake_models.WorkOrder else SimpleNamespace(code=code),
        flush=lambda: None,
    )
    def alternate_lines(*columns):
        assert columns == (basis.Req.id, basis.Req.work_order_id, basis.Req.status,
                           basis.Line.substitution, basis.Line.quantity)
        return _FakeQ(all_objs=[(r.id, r.work_order_id, r.status, i.substitution, i.quantity)
                                for r in req_rows or () for i in r.items if i.substitution])
    fake_session.query = alternate_lines
    monkeypatch.setattr(wsync, 'db', SimpleNamespace(session=fake_session))
    monkeypatch.setattr(basis, 'db', wsync.db)
    return wsync


def test_check_work_order_requisition_over_issue(monkeypatch):
    """A9 直接单测：工单领料超领原因真闸在无关联时放行、超领无原因时拦截。"""
    from types import SimpleNamespace

    wo = SimpleNamespace(
        id=1, work_order_no='WO-A9-1', status='released',
        materials=[SimpleNamespace(material_id=10, planned_qty=5.0, issued_qty=0.0, returned_qty=0.0)],
    )
    wsync = _patch_sync_env(monkeypatch, wo=wo, req_rows=[], code='RM-A9')
    monkeypatch.setattr(wsync, 'check_work_order_allows_execution_change', lambda wid, **kw: (True, ''))

    assert wsync.check_work_order_requisition_over_issue(SimpleNamespace(work_order_id=None)) == (True, False, '')
    req_doc = SimpleNamespace(id=99, work_order_id=1, requisition_kind='standard', over_issue_reason='', items=[])
    ok, is_over, msg = wsync.check_work_order_requisition_over_issue(
        req_doc, candidate_items=[{'material_id': 10, 'quantity': 8.0}],
    )
    assert ok is False and is_over is True and 'RM-A9' in msg


def test_check_work_order_return_remaining(monkeypatch):
    """A9 直接单测：工单退料防超退真闸在超退时明确拦截。"""
    from types import SimpleNamespace

    req_completed = SimpleNamespace(items=[SimpleNamespace(material_id=10, quantity=3.0, substitution=None)])
    wo = SimpleNamespace(id=1, completed_quantity=0, status='released')
    wsync = _patch_sync_env(monkeypatch, wo=wo, req_rows=[req_completed], in_rows=[], code='RM-RET')

    assert wsync.check_work_order_return_remaining(None) == (True, '')
    assert wsync.check_work_order_return_remaining(
        SimpleNamespace(source_work_order_id=None, purpose='普通其他入库', items=[])
    ) == (True, '')

    in_doc = SimpleNamespace(
        id=88, source_work_order_id=1, work_order_in_kind='production_return', purpose='',
        items=[SimpleNamespace(material_id=10, quantity=5.0)],
    )
    ok, msg = wsync.check_work_order_return_remaining(in_doc)
    assert ok is False and 'RM-RET' in msg


def test_check_work_order_requisition_revert_allowed(monkeypatch):
    """A9 直接单测：领料反提交在已有退料导致剩余实领不足时拒绝撤销。"""
    from types import SimpleNamespace

    wo_ret_doc = SimpleNamespace(items=[SimpleNamespace(material_id=10, quantity=4.0)])
    wsync = _patch_sync_env(monkeypatch, req_rows=[], in_rows=[wo_ret_doc], code='RM-REV')

    assert wsync.check_work_order_requisition_revert_allowed(None) == (True, '')
    req_doc = SimpleNamespace(id=55, req_no='REQ-A9', work_order_id=1, items=[SimpleNamespace(material_id=10, quantity=5.0)])
    ok, msg = wsync.check_work_order_requisition_revert_allowed(req_doc)
    assert ok is False and '反提交' in msg


def test_part_a_execution_gates_rbac_and_requisition_masking_contracts():
    """PROD-P0-07/08/09/10/11：缓存失效、真闸函数、RBAC放行与 requisition 价格脱敏源码契约。"""
    sync_py = (APP_DIR / 'services/work_order_sync.py').read_text(encoding='utf-8')
    in_py = (APP_DIR / 'routes/in_order.py').read_text(encoding='utf-8')
    mob_py = (APP_DIR / 'routes/mobile.py').read_text(encoding='utf-8')
    req_py = (APP_DIR / 'routes/requisition.py').read_text(encoding='utf-8')
    sub_py = (APP_DIR / 'routes/subcontract.py').read_text(encoding='utf-8')
    wo_py = (APP_DIR / 'routes/work_order.py').read_text(encoding='utf-8')
    request_py = (APP_DIR / 'services/report_request.py').read_text(encoding='utf-8')
    sub_dt = (APP_DIR / 'templates/subcontract_detail.html').read_text(encoding='utf-8')

    assert '.populate_existing()' in sync_py
    assert 'def check_work_order_requisition_over_issue(' in sync_py
    assert 'def check_work_order_return_remaining(' in sync_py
    assert 'def check_work_order_requisition_revert_allowed(' in sync_py
    assert "db.session.expire(order, ['items'])" in in_py
    assert 'check_work_order_return_remaining' in in_py
    assert 'check_work_order_return_remaining' in mob_py
    assert 'check_work_order_requisition_over_issue' in req_py
    assert 'check_work_order_requisition_revert_allowed' in req_py

    # RBAC 核对：sales 可查工单、warehouse 共享领料与委外发收货
    assert "@require_role('warehouse', 'production', 'finance', 'sales')" in wo_py
    assert "@require_role('production')" not in req_py
    assert "can_execute_subcontract = current_user.role in ['admin', 'production', 'warehouse']" in sub_dt
    # subcontract 单头 add/edit 仍仅 production（+admin）
    assert "def add_subcontract():" in sub_py
    assert "def complete_subcontract_issue(id):" in sub_py

    # 领料表单与报表各自保有编辑权限和价格开关。
    forms_py = (APP_DIR / 'services/document_forms.py').read_text(encoding='utf-8')
    form_tree = ast.parse(forms_py)
    form = next(node for node in form_tree.body
                if isinstance(node, ast.FunctionDef) and node.name == '_render_requisition_form')
    assert "current_user.role in ('admin', 'production', 'warehouse')" in ast.get_source_segment(forms_py, form)
    report_py = (APP_DIR / 'services/requisition_report.py').read_text(encoding='utf-8')
    sec_report_req = report_py.split('def _sql_paged_requisition_report(filters):')[1]
    assert '_hide_report_prices' in sec_report_req
    assert "filters.get('include_prices', True)" in sec_report_req
    assert "'requisition'" in request_py.split('def _build_report_filters(')[1]


# ==============================================================================
# Part B: 隔离内存库端到端闭环验证（仅 Linux CI 执行）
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
    assert c.post('/login', data={'username': username, 'password': password}).status_code in (200, 302)
    return c


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_material_bom_fields_cycle_and_delete_guard_http():
    from openpyxl import Workbook, load_workbook
    from werkzeug.security import generate_password_hash
    w = _import_isolated_app()
    try:
        with w.app.app_context():
            w.db.drop_all()
            w.db.create_all()
            pwd = generate_password_hash('Pass123!')
            for uname, role in (('admin', 'admin'), ('wh1', 'warehouse'), ('prod1', 'production')):
                w.db.session.add(w.User(username=uname, password_hash=pwd, role=role, must_change_password=False))
            wh = w.Warehouse(code='WH1', name='主仓', status='active', is_default=True)
            unit = w.Unit(code='PCS', name='个')
            w.db.session.add_all([wh, unit])
            w.db.session.flush()
            m_dead = w.Material(code='RM-DEAD', name='停用料', unit_id=unit.id, stock=0, price=1, status='inactive')
            w.db.session.add(m_dead)
            w.db.session.commit()
            ids = {'unit': unit.id, 'wh': wh.id}

        wh_c = _login(w, 'wh1', 'Pass123!')
        prod_c = _login(w, 'prod1', 'Pass123!')

        # 1. 新增物料带供应属性 subcontract 与提前期 7 天，并校验 GET/导出
        r_add = wh_c.post('/material/add', data={
            'code': 'SUB-A', 'name': '委外壳体A', 'unit_id': ids['unit'],
            'supply_type': 'subcontract', 'lead_time_days': '7', 'price': '12',
        })
        assert r_add.status_code == 200 and r_add.get_json()['status'] == 'success'
        with w.app.app_context():
            sub_m = w.Material.query.filter_by(code='SUB-A').one()
            assert sub_m.supply_type == 'subcontract'
            assert sub_m.lead_time_days == 7
            sub_id = sub_m.id

        r_get = wh_c.get(f'/material/{sub_id}')
        assert r_get.status_code == 200
        mat_json = r_get.get_json()['material']
        assert mat_json['supply_type'] == 'subcontract' and mat_json['lead_time_days'] == 7

        # 2. 编辑物料修改 supply_type / lead_time_days 并测试导出表头含新列
        r_edit = wh_c.post(f'/material/edit/{sub_id}', data={
            'edit_revision': mat_json['edit_revision'],
            'code': 'SUB-A', 'name': '委外壳体A', 'unit_id': ids['unit'],
            'price': '12', 'supply_type': 'manufacture', 'lead_time_days': '5',
        })
        assert r_edit.status_code == 200 and r_edit.get_json()['status'] == 'success'

        r_exp = wh_c.get('/material/export')
        assert r_exp.status_code == 200
        wb_out = load_workbook(io.BytesIO(r_exp.data))
        headers = [c for c in next(wb_out.active.iter_rows(min_row=1, max_row=1, values_only=True))]
        assert '供应属性' in headers and '提前期(天)' in headers

        # 3. 导入物料（含自制、提前期），再导入 BOM（含损耗率 + 拦截停用料 + 拦截跨级环路）
        wb_in = Workbook()
        ws = wb_in.active
        ws.append(['物料编码', '物料名称', '单位', '供应属性', '提前期(天)', '单价'])
        ws.append(['FG-TOP', '成品Top', '个', '自制', 3, 100])
        ws.append(['RM-NEW', '原料New', '个', '外购', 2, 5])
        buf = io.BytesIO()
        wb_in.save(buf)
        buf.seek(0)
        assert wh_c.post('/material/import', data={'file': (buf, 'm.xlsx')}, content_type='multipart/form-data').status_code == 200

        with w.app.app_context():
            fg = w.Material.query.filter_by(code='FG-TOP').one()
            sa = w.Material.query.filter_by(code='SUB-A').one()
            rm = w.Material.query.filter_by(code='RM-NEW').one()
            assert fg.supply_type == 'manufacture' and fg.lead_time_days == 3
            mids = {'fg': fg.id, 'sa': sa.id, 'rm': rm.id}

        # BOM 保存支持 scrap_rate，并拦截多级环路 FG-TOP -> SUB-A -> FG-TOP
        b1 = prod_c.post('/bom/save_table', json={
            'header': {'product_code': 'FG-TOP', 'product_name': '成品Top', 'version': 'V1', 'status': 'active'},
            'items': [{'material_id': mids['sa'], 'code': 'SUB-A', 'unit_id': ids['unit'], 'quantity': 2, 'scrap_rate': '5%'}],
        })
        assert b1.status_code == 200
        bom_id = b1.get_json()['id']
        with w.app.app_context():
            bi = w.BOMItem.query.filter_by(bom_id=bom_id).one()
            assert abs(float(bi.scrap_rate or 0) - 0.05) < 1e-6

        b_cycle = prod_c.post('/bom/save_table', json={
            'header': {'product_code': 'SUB-A', 'product_name': '委外壳体A', 'version': 'V1', 'status': 'active'},
            'items': [{'material_id': mids['fg'], 'code': 'FG-TOP', 'unit_id': ids['unit'], 'quantity': 1, 'scrap_rate': 0}],
        })
        assert b_cycle.status_code == 400 and '循环' in b_cycle.get_json()['msg']

        # BOM 导入支持损耗率，跳过停用料与自引用
        wb_bom = Workbook()
        ws_b = wb_bom.active
        ws_b.append(['产品编码', '产品名称', '版本', '物料编码', '物料名称', '单位', '数量', '损耗率'])
        ws_b.append(['SUB-A', '委外壳体A', 'V1', 'RM-DEAD', '停用料', '个', 1, 0])
        ws_b.append(['SUB-A', '委外壳体A', 'V1', 'RM-NEW', '原料New', '个', 3, '2%'])
        buf_b = io.BytesIO()
        wb_bom.save(buf_b)
        buf_b.seek(0)
        r_imp_b = prod_c.post('/bom/import', data={'file': (buf_b, 'b.xlsx')}, content_type='multipart/form-data')
        assert r_imp_b.status_code == 200
        assert '已停用' in (r_imp_b.get_json().get('warnings') or '')
        with w.app.app_context():
            b_sub = w.BOM.query.filter_by(product_code='SUB-A').one()
            assert abs(float(b_sub.items[0].scrap_rate or 0) - 0.02) < 1e-6

        # WorkOrder 引用 BOM 时禁止删除 BOM
        wo_r = prod_c.post('/work_order/add', json={
            'material_id': mids['fg'], 'bom_id': bom_id, 'planned_quantity': 4,
            'issue_warehouse_id': ids['wh'], 'receipt_warehouse_id': ids['wh'],
        })
        assert wo_r.status_code == 200
        del_r = prod_c.post(f'/bom/delete/{bom_id}')
        assert del_r.status_code == 400 and '生产工单' in del_r.get_json()['msg']
    finally:
        with w.app.app_context():
            w.db.session.remove()
            w.db.drop_all()


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_mrp_isolation_mixed_dedup_and_no_pre_snapshot_http():
    from werkzeug.security import generate_password_hash
    w = _import_isolated_app()
    try:
        with w.app.app_context():
            w.db.drop_all()
            w.db.create_all()
            pwd = generate_password_hash('Pass123!')
            w.db.session.add(w.User(username='prod1', password_hash=pwd, role='production', must_change_password=False))
            wh1 = w.Warehouse(code='WH1', name='发料仓1', status='active', is_default=True)
            wh2 = w.Warehouse(code='WH2', name='入库仓2', status='active')
            unit = w.Unit(code='PCS', name='个')
            cust = w.Customer(code='C1', name='客户1')
            sup = w.Supplier(code='S1', name='供应商1')
            w.db.session.add_all([wh1, wh2, unit, cust, sup])
            w.db.session.flush()

            fg = w.Material(code='FG-X', name='整机X', unit_id=unit.id, stock=0, price=100, supply_type='manufacture', status='active')
            rm = w.Material(code='RM-X', name='零件X', unit_id=unit.id, stock=0, price=10, supply_type='purchase', status='active')
            w.db.session.add_all([fg, rm])
            w.db.session.flush()

            bom = w.BOM(bom_no='BOM-X', product_code='FG-X', product_name='整机X', version='1.0', status='active')
            w.db.session.add(bom)
            w.db.session.flush()
            w.db.session.add(w.BOMItem(bom_id=bom.id, material_id=rm.id, quantity=2, unit_id=unit.id))

            so = w.SalesOrder(
                order_no='SO-X1', customer_id=cust.id, warehouse=wh1.name, warehouse_id=wh1.id,
                delivery_date=date.today() + timedelta(days=10), status='confirmed', shipment_status='pending',
            )
            w.db.session.add(so)
            w.db.session.flush()
            w.db.session.add(w.SalesOrderItem(sales_order_id=so.id, material_id=fg.id, quantity=10, shipped_quantity=0, price=100))

            # 无仓库归属的 PO 在途（RM-X = 5）以及 draft 草稿工单（FG-X = 6）均不得计入 wh1 单仓在途
            po = w.PurchaseOrder(order_no='PO-X1', supplier_id=sup.id, status='pending')
            w.db.session.add(po)
            w.db.session.flush()
            w.db.session.add(w.PurchaseOrderItem(purchase_order_id=po.id, material_id=rm.id, quantity=5, received_quantity=0, price=10))
            draft_wo = w.WorkOrder(
                work_order_no='WO-DRAFT-T', source_type='manual', material_id=fg.id, bom_id=bom.id,
                planned_quantity=6, issue_warehouse_id=wh1.id, receipt_warehouse_id=wh1.id, status='draft',
            )
            w.db.session.add(draft_wo)
            w.db.session.flush()
            draft_wo_id = draft_wo.id
            w.db.session.commit()
            ids = {'wh1': wh1.id, 'wh2': wh2.id, 'so': so.id, 'fg': fg.id, 'rm': rm.id, 'bom': bom.id, 'draft_wo': draft_wo_id}

        prod_c = _login(w, 'prod1', 'Pass123!')

        # 1. wh1 单仓按销售订单算料：不含无仓 PO(5) 与 draft_wo(6)，FG-X 净缺口 = 10, RM-X 毛/净 = 20
        r1 = prod_c.post('/mrp/run', json={
            'scope_type': 'sales_order', 'sales_order_ids': [ids['so']],
            'warehouse_id': ids['wh1'], 'include_in_transit': True,
        }).get_json()
        run1_id = r1['id']
        with w.app.app_context():
            run1 = w.db.session.get(w.MrpRun, run1_id)
            by_mid = {it.material_id: it for it in run1.items}
            assert by_mid[ids['fg']].in_transit_qty == 0.0 and by_mid[ids['fg']].net_requirement == 10.0
            assert by_mid[ids['rm']].in_transit_qty == 0.0 and by_mid[ids['rm']].net_requirement == 20.0
            fg_item_id = by_mid[ids['fg']].id

        # 2. MRP 下推工单草稿（使用相同 X-Idempotency-Key 重试不重复建单），且草稿不预写 wo.materials
        push_body = {
            'issue_warehouse_id': ids['wh1'], 'receipt_warehouse_id': ids['wh1'],
            'items': [{'item_id': fg_item_id, 'quantity': 10}],
        }
        headers_idem = {'X-Idempotency-Key': 'mrp-push-wo-idem-001'}
        p_a = prod_c.post(f'/mrp/{run1_id}/push_work_order', json=push_body, headers=headers_idem)
        p_b = prod_c.post(f'/mrp/{run1_id}/push_work_order', json=push_body, headers=headers_idem)
        assert p_a.status_code == 200 and p_b.status_code == 200
        assert p_a.get_json()['created'][0]['id'] == p_b.get_json()['created'][0]['id']
        wo_id = p_a.get_json()['created'][0]['id']
        with w.app.app_context():
            wo = w.db.session.get(w.WorkOrder, wo_id)
            assert len(wo.materials) == 0

        # 移除阶段1的独立手工草稿工单，专注验证 MRP 下推工单在草稿与下达态下的 mixed 防重算口径
        with w.app.app_context():
            d_wo = w.db.session.get(w.WorkOrder, ids['draft_wo'])
            if d_wo is not None:
                w.db.session.delete(d_wo)
                w.db.session.commit()

        # draft 态 MRP 工单与 SO-X1 同跑全仓 mixed：draft MRP 工单不参与算料，RM-X 毛需求应为 20
        r_mix_draft = prod_c.post('/mrp/run', json={'scope_type': 'mixed', 'include_in_transit': False, 'include_allocations': False})
        assert r_mix_draft.status_code == 200
        with w.app.app_context():
            mix_draft_run = w.db.session.get(w.MrpRun, r_mix_draft.get_json()['id'])
            by_mid_d = {it.material_id: it for it in mix_draft_run.items}
            assert by_mid_d[ids['rm']].gross_requirement == 20.0

        # 下达该 MRP 下推工单后再跑全仓 mixed：不应与 SO-X1 发生双重算料（RM-X 毛需求仍应为 20 而非 40！）
        assert prod_c.post(f'/work_order/{wo_id}/release', json={}).status_code == 200
        r_mix = prod_c.post('/mrp/run', json={'scope_type': 'mixed', 'include_in_transit': False, 'include_allocations': False})
        assert r_mix.status_code == 200
        with w.app.app_context():
            mix_run = w.db.session.get(w.MrpRun, r_mix.get_json()['id'])
            by_mid = {it.material_id: it for it in mix_run.items}
            assert by_mid[ids['rm']].gross_requirement == 20.0
    finally:
        with w.app.app_context():
            w.db.session.remove()
            w.db.drop_all()


def _seed_execution_env(w):
    from werkzeug.security import generate_password_hash
    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        pwd = generate_password_hash('Pass123!')
        for uname, role in (('admin', 'admin'), ('wh1', 'warehouse'), ('prod1', 'production'), ('sales1', 'sales')):
            w.db.session.add(w.User(username=uname, password_hash=pwd, role=role, must_change_password=False))
        wh = w.Warehouse(code='WH1', name='主仓', status='active', is_default=True)
        unit = w.Unit(code='PCS', name='个')
        cust = w.Customer(code='C1', name='客户A')
        sup = w.Supplier(code='S1', name='外协厂A')
        w.db.session.add_all([wh, unit, cust, sup])
        w.db.session.flush()

        fg = w.Material(code='FG-G', name='成品G', unit_id=unit.id, stock=0, price=100, status='active')
        rm = w.Material(code='RM-G', name='原料G', unit_id=unit.id, stock=100, price=25, status='active')
        other = w.Material(code='FG-OTHER', name='别家成品', unit_id=unit.id, stock=0, price=50, status='active')
        w.db.session.add_all([fg, rm, other])
        w.db.session.flush()
        w.db.session.add(w.StockTransaction(
            material_id=rm.id, warehouse_id=wh.id, location=wh.name,
            quantity=100, transaction_type='opening', reference_type='opening_stock', reference_id=1,
        ))

        bom_fg = w.BOM(bom_no='BOM-FG-G', product_code='FG-G', product_name='成品G', version='1.0', status='active')
        bom_other = w.BOM(bom_no='BOM-OTHER', product_code='FG-OTHER', product_name='别家成品', version='1.0', status='active')
        w.db.session.add_all([bom_fg, bom_other])
        w.db.session.flush()
        w.db.session.add(w.BOMItem(bom_id=bom_fg.id, material_id=rm.id, quantity=2, unit_id=unit.id))

        so = w.SalesOrder(
            order_no='SO-G1', customer_id=cust.id, warehouse=wh.name, warehouse_id=wh.id,
            delivery_date=date.today() + timedelta(days=5), status='confirmed', shipment_status='pending',
        )
        w.db.session.add(so)
        w.db.session.flush()
        w.db.session.add(w.SalesOrderItem(sales_order_id=so.id, material_id=fg.id, quantity=5, shipped_quantity=0, price=100))

        sc = w.SubcontractOrder(order_no='SC-G1', supplier_id=sup.id, warehouse=wh.name, status='pending', total_amount=0)
        w.db.session.add(sc)
        w.db.session.flush()
        w.db.session.add(w.SubcontractItem(subcontract_order_id=sc.id, material_id=fg.id, unit_id=unit.id, quantity=2))
        w.db.session.commit()
        return {'wh': wh.id, 'unit': unit.id, 'fg': fg.id, 'rm': rm.id, 'other': other.id,
                'bom_fg': bom_fg.id, 'bom_other': bom_other.id, 'so': so.id, 'sc': sc.id}


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_execution_true_gates_and_cache_http():
    from document_revision_client import document_post
    w = _import_isolated_app()
    try:
        ids = _seed_execution_env(w)
        sales_c, wh_c, prod_c = _login(w, 'sales1', 'Pass123!'), _login(w, 'wh1', 'Pass123!'), _login(w, 'prod1', 'Pass123!')

        r_so_wo = sales_c.post(f"/sales/{ids['so']}/create_work_order", json={})
        assert r_so_wo.status_code == 200, r_so_wo.get_data(as_text=True)
        wo_id = r_so_wo.get_json()['work_orders'][0]['id']
        assert sales_c.get('/work_order').status_code == 200
        assert sales_c.get(f'/work_order/{wo_id}').status_code == 200

        assert prod_c.post('/work_order/add', json={
            'material_id': ids['fg'], 'bom_id': ids['bom_other'], 'planned_quantity': 2,
            'issue_warehouse_id': ids['wh'], 'receipt_warehouse_id': ids['wh'],
        }).status_code == 400
        from tests.test_document_edit_conflicts import revision
        edit_token = revision(prod_c, f'/work_order/{wo_id}')
        assert edit_token
        assert prod_c.post(f'/work_order/{wo_id}/update', headers={'X-WMS-Document-Revision': edit_token}, json={
            'bom_id': ids['bom_fg'], 'planned_quantity': 9,
            'issue_warehouse_id': ids['wh'], 'receipt_warehouse_id': ids['wh'],
        }).status_code == 400
        r_rel = wh_c.post(f'/work_order/{wo_id}/release', json={})
        assert r_rel.status_code == 200, r_rel.get_data(as_text=True)

        req_push = wh_c.post(f'/work_order/{wo_id}/create_requisition', json={
            'requisition_kind': 'standard', 'items': [{'material_id': ids['rm'], 'quantity': 4}],
        })
        assert req_push.status_code == 200, req_push.get_data(as_text=True)
        req_id = req_push.get_json()['id']

        bad_save = document_post(wh_c, '/requisition/save_table', json={
            'order_id': req_id, 'header': {'warehouse_id': ids['wh']},
            'items': [{'material_id': ids['rm'], 'code': 'RM-G', 'quantity': 15, 'unit_id': ids['unit']}],
        })
        assert bad_save.status_code == 400, bad_save.get_data(as_text=True)
        ok_save = document_post(wh_c, '/requisition/save_table', json={
            'order_id': req_id, 'header': {'warehouse_id': ids['wh'], 'over_issue_reason': '损耗补领'},
            'items': [{'material_id': ids['rm'], 'code': 'RM-G', 'quantity': 12, 'unit_id': ids['unit']}],
        })
        assert ok_save.status_code == 200, ok_save.get_data(as_text=True)
        r_req_comp = wh_c.post(f'/requisition/{req_id}/complete', json={})
        assert r_req_comp.status_code == 200, r_req_comp.get_data(as_text=True)

        ret_push = wh_c.post(f'/work_order/{wo_id}/create_return_in', json={'items': [{'material_id': ids['rm'], 'quantity': 2}]})
        assert ret_push.status_code == 200, ret_push.get_data(as_text=True)
        ret_in_id = ret_push.get_json()['id']
        for qty_val, exp_code in ((20, 400), (2, 200)):
            with w.app.app_context():
                ri = w.InOrderItem.query.filter_by(in_order_id=ret_in_id).one()
                ri.quantity = qty_val
                w.db.session.commit()
            r_ret = wh_c.post(f'/in_order/{ret_in_id}/complete', json={})
            assert r_ret.status_code == exp_code, r_ret.get_data(as_text=True)
        assert wh_c.post(f'/requisition/{req_id}/revert', json={}).status_code == 400

        fin_push = wh_c.post(f'/work_order/{wo_id}/create_finished_in', json={'quantity': 2})
        assert fin_push.status_code == 200, fin_push.get_data(as_text=True)
        fin_in_id = fin_push.get_json()['id']
        assert wh_c.post(f'/in_order/{fin_in_id}/complete', json={}).status_code == 200
        with w.app.app_context():
            it_id = w.InOrderItem.query.filter_by(in_order_id=fin_in_id).one().id
        up_comp = document_post(wh_c, f'/in_order/{fin_in_id}/update_completed', json={
            'reason': '补录第二箱完工',
            'items': [{'id': it_id, 'quantity': 2, 'price': 100}, {'is_new': True, 'code': 'FG-G', 'quantity': 3, 'price': 100}],
        })
        assert up_comp.status_code == 200, up_comp.get_data(as_text=True)
        with w.app.app_context():
            wo_obj = w.db.session.get(w.WorkOrder, wo_id)
            assert wo_obj.completed_quantity == 5.0 and wo_obj.status == 'completed'
            assert w.db.session.get(w.Material, ids['fg']).stock == 5.0
    finally:
        with w.app.app_context():
            w.db.session.remove()
            w.db.drop_all()


@pytest.mark.skipif(not _IS_LINUX_ISOLATED, reason='Part B 仅在 Linux 隔离内存库 CI 中运行')
def test_part_b_warehouse_subcontract_and_requisition_price_mask_http():
    from bs4 import BeautifulSoup
    from openpyxl import load_workbook
    w = _import_isolated_app()
    try:
        ids = _seed_execution_env(w)
        wh_c, admin_c = _login(w, 'wh1', 'Pass123!'), _login(w, 'admin', 'Pass123!')

        sc_iss = wh_c.post(f"/subcontract/{ids['sc']}/issue", data={'material_code': 'RM-G', 'quantity': '2'})
        assert sc_iss.status_code == 200 and sc_iss.get_json()['status'] == 'success', sc_iss.get_data(as_text=True)
        sc_rec = wh_c.post(f"/subcontract/{ids['sc']}/receive", data={'material_code': 'FG-G', 'quantity': '2', 'price': '15'})
        assert sc_rec.status_code == 200 and sc_rec.get_json()['status'] == 'success', sc_rec.get_data(as_text=True)

        with w.app.app_context():
            w.set_system_setting('price_dimension_enabled', '0')
            w.db.session.commit()
        api_res = admin_c.get(f"/report/api/requisition?warehouse_id={ids['wh']}")
        assert api_res.status_code == 200, api_res.get_data(as_text=True)
        payload = api_res.get_json()
        assert 'amount' not in [c['field'] for c in payload['columns']]
        assert 'amount' not in payload.get('summary', {})
        for row in payload.get('data', []):
            assert 'amount' not in row

        exp_res = admin_c.get(f"/report/api/requisition?warehouse_id={ids['wh']}&export=excel")
        assert exp_res.status_code == 200
        wb_req = load_workbook(io.BytesIO(exp_res.data))
        req_headers = [c for c in next(wb_req.active.iter_rows(min_row=1, max_row=1, values_only=True)) if c]
        assert not any('金额' in str(h) for h in req_headers)

        view_html = admin_c.get(f"/report/view/requisition?warehouse_id={ids['wh']}").get_data(as_text=True)
        amount_card = BeautifulSoup(view_html, 'html.parser').select_one('#reportAmountCard')
        assert amount_card is not None and amount_card.has_attr('hidden')
    finally:
        with w.app.app_context():
            w.db.session.remove()
            w.db.drop_all()
