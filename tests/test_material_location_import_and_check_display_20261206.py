# -*- coding: utf-8 -*-
"""批量导入物料存放库位（2 列方案）与盘点单库位展示/打印排序回归测试。"""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import Workbook, load_workbook
from werkzeug.security import generate_password_hash

import app as wms
from services.material_location_import import (
    apply_material_location_import_plan,
    build_material_location_template_stream,
    parse_and_plan_material_location_import,
)
from services.stocktake import (
    sort_stocktake_items_for_print,
    stocktake_item_display_location,
    stocktake_location_sort_key,
)

ROOT = Path(__file__).resolve().parents[1]


def _make_xlsx(rows):
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


@pytest.fixture()
def scene(monkeypatch):
    from flask import g

    monkeypatch.setitem(wms.app.config, 'TESTING', True)
    monkeypatch.setitem(wms.app.config, 'WTF_CSRF_ENABLED', False)

    def _refresh_fixture_user():
        g.pop('_login_user', None)

    hooks = dict(wms.app.before_request_funcs)
    hooks[None] = [_refresh_fixture_user, *hooks.get(None, [])]
    monkeypatch.setattr(wms.app, 'before_request_funcs', hooks)
    with wms.app.app_context():
        wms.db.session.remove()
        wms.db.drop_all()
        wms.db.create_all()

        wms.set_system_setting('location_management_enabled', '0')
        admin = wms.User(
            username='loc_admin',
            role='admin',
            password_hash=generate_password_hash('pw123'),
            must_change_password=False,
        )
        purchaser = wms.User(
            username='loc_buyer',
            role='purchase',
            password_hash=generate_password_hash('pw123'),
            must_change_password=False,
        )
        wh = wms.Warehouse(code='WHA', name='A仓库', is_default=True, status='active')
        unit = wms.Unit(code='PCS', name='个')
        wms.db.session.add_all([admin, purchaser, wh, unit])
        wms.db.session.flush()

        m1 = wms.Material(code='M-001', name='轴承6204', spec='6204', unit_id=unit.id, storage_location=None, stock=10)
        m2 = wms.Material(code='M-002', name='螺母M8', spec='M8', unit_id=unit.id, storage_location='A10', stock=20)
        m3 = wms.Material(code='M-003', name='垫片M8', spec='M8', unit_id=unit.id, storage_location='B1', stock=30)
        m4 = wms.Material(code='M-004', name='未维护库位件', spec='S4', unit_id=unit.id, storage_location=None, stock=5)
        wms.db.session.add_all([m1, m2, m3, m4])
        wms.db.session.commit()

        client = wms.app.test_client()
        resp = client.post('/login', data={'username': 'loc_admin', 'password': 'pw123'})
        assert resp.status_code in (302, 303)
        yield client, wh, {'m1': m1.id, 'm2': m2.id, 'm3': m3.id, 'm4': m4.id}


def test_build_material_location_template_stream(scene):
    client, _, _ = scene
    direct = build_material_location_template_stream()
    wb = load_workbook(direct)
    rows = list(wb.active.iter_rows(values_only=True))
    assert rows[0] == ('物料编码', '库位')
    assert rows[1] == ('MAT-001', 'A1')

    for url in ('/material/location_import/template', '/export/template/material_location'):
        r = client.get(url)
        assert r.status_code == 200
        wb2 = load_workbook(io.BytesIO(r.data))
        assert list(wb2.active.iter_rows(values_only=True))[0] == ('物料编码', '库位')


def test_parse_and_plan_material_location_import(scene):
    _, _, _ = scene
    xlsx = _make_xlsx([
        ['存货编码', '无关说明列', '货位'],
        ['Ｍ－００１', '忽略', 'A2'],
        ['M-002', '忽略', 'A1'],
        ['M-003', '忽略', 'B1'],
        ['M-004', '忽略', ''],
        ['M-002', '重复行', 'A99'],
        ['NO-SUCH', '不存在', 'C1'],
    ])
    plan, err = parse_and_plan_material_location_import(xlsx, max_rows=500, allow_clear=False)
    assert err is None
    assert plan['assign_count'] == 1
    assert plan['change_count'] == 1
    assert plan['clear_count'] == 0
    assert plan['unchanged_count'] == 1
    assert plan['duplicate_count'] == 1
    assert plan['skipped_count'] == 3
    assert plan['updatable_count'] == 2


def test_apply_material_location_import_plan(scene):
    _, _, ids = scene
    xlsx = _make_xlsx([
        ['物料编码', '库位'],
        ['M-001', 'A2'],
        ['M-002', 'A1'],
    ])
    plan, err = parse_and_plan_material_location_import(xlsx, max_rows=500, allow_clear=False)
    assert err is None
    outcome = apply_material_location_import_plan(plan)
    assert outcome['updated_count'] == 2
    assert wms.db.session.get(wms.Material, ids['m1']).storage_location == 'A2'
    assert wms.db.session.get(wms.Material, ids['m2']).storage_location == 'A1'
    assert wms.db.session.get(wms.Material, ids['m3']).storage_location == 'B1'
    assert wms.db.session.get(wms.Material, ids['m4']).storage_location is None


def test_location_import_http_precheck_apply_allow_clear_and_rbac(scene):
    client, _, ids = scene
    xlsx_bytes = _make_xlsx([
        ['物料编码', '库位'],
        ['M-001', 'A2'],
        ['M-002', ''],
        ['M-003', 'A10'],
    ]).getvalue()
    # 1) dry_run 预检不落库
    r_pre = client.post(
        '/material/location_import',
        data={'file': (io.BytesIO(xlsx_bytes), 'locs.xlsx'), 'dry_run': 'true', 'allow_clear': '0'},
        content_type='multipart/form-data',
    )
    assert r_pre.status_code == 200
    body = r_pre.get_json()
    assert body['status'] == 'success' and body['dry_run'] is True
    assert body['updatable_count'] == 2
    assert body['skipped_count'] == 1
    assert wms.db.session.get(wms.Material, ids['m1']).storage_location is None
    assert wms.db.session.get(wms.Material, ids['m2']).storage_location == 'A10'

    # 2) 默认不清空原库位正式导入
    r_apply = client.post(
        '/material/location_import',
        data={'file': (io.BytesIO(xlsx_bytes), 'locs.xlsx'), 'dry_run': 'false', 'allow_clear': '0'},
        content_type='multipart/form-data',
    )
    assert r_apply.status_code == 200
    applied = r_apply.get_json()
    assert applied['status'] == 'success' and applied['updated_count'] == 2
    assert wms.db.session.get(wms.Material, ids['m1']).storage_location == 'A2'
    assert wms.db.session.get(wms.Material, ids['m2']).storage_location == 'A10'
    assert wms.db.session.get(wms.Material, ids['m3']).storage_location == 'A10'
    audit = wms.OperationAudit.query.filter_by(operation='import_material_location').first()
    assert audit is not None

    # 3) 显式勾选 allow_clear 才清空
    clear_bytes = _make_xlsx([['物料编码', '库位'], ['M-002', '']]).getvalue()
    r_clear = client.post(
        '/material/location_import',
        data={'file': (io.BytesIO(clear_bytes), 'clear.xlsx'), 'dry_run': '0', 'allow_clear': '1'},
        content_type='multipart/form-data',
    )
    assert r_clear.status_code == 200
    assert r_clear.get_json()['clear_count'] == 1
    assert wms.db.session.get(wms.Material, ids['m2']).storage_location is None

    # 4) 权限拦截：采购角色无权导入物料库位（AJAX 返回 403 且数据不被改动）
    buyer_client = wms.app.test_client()
    assert buyer_client.post('/login', data={'username': 'loc_buyer', 'password': 'pw123'}).status_code in (302, 303)
    r_forbidden = buyer_client.post(
        '/material/location_import',
        data={'file': (io.BytesIO(clear_bytes), 'clear.xlsx')},
        content_type='multipart/form-data',
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert r_forbidden.status_code == 403
    assert wms.db.session.get(wms.Material, ids['m1']).storage_location == 'A2'


def test_material_list_and_export_location_filter_parity(scene):
    client, _, _ = scene
    html_all = client.get('/material').get_data(as_text=True)
    assert '/batch_import?type=material_location' in html_all
    assert '/material/location_import/template' in html_all

    html_empty = client.get('/material?location_filter=empty').get_data(as_text=True)
    assert 'M-001' in html_empty and 'M-004' in html_empty
    assert 'M-002' not in html_empty and 'M-003' not in html_empty

    html_filled = client.get('/material?location_filter=filled').get_data(as_text=True)
    assert 'M-002' in html_filled and 'M-003' in html_filled
    assert 'M-001' not in html_filled and 'M-004' not in html_filled

    exp = client.get('/material/export?location_filter=empty')
    assert exp.status_code == 200
    wb = load_workbook(io.BytesIO(exp.data))
    codes = [row[0] for row in list(wb.active.iter_rows(values_only=True))[1:]]
    assert set(codes) == {'M-001', 'M-004'}


def test_stocktake_item_display_location():
    item_blank = SimpleNamespace(id=1, area='', material=SimpleNamespace(code='M-Z', storage_location=None))
    item_fallback = SimpleNamespace(id=2, area='', material=SimpleNamespace(code='M-2', storage_location='A2'))
    item_explicit = SimpleNamespace(id=3, area='A1', material=SimpleNamespace(code='M-3', storage_location='Z9'))
    assert stocktake_item_display_location(item_explicit) == 'A1'
    assert stocktake_item_display_location(item_fallback) == 'A2'
    assert stocktake_item_display_location(item_blank) == ''


def test_stocktake_location_sort_key():
    item_a2 = SimpleNamespace(id=2, area='', material=SimpleNamespace(code='M-2', storage_location='A2'))
    item_a10 = SimpleNamespace(id=3, area='', material=SimpleNamespace(code='M-3', storage_location='A10'))
    item_blank = SimpleNamespace(id=1, area='', material=SimpleNamespace(code='M-1', storage_location=None))
    assert stocktake_location_sort_key(item_a2) < stocktake_location_sort_key(item_a10)
    assert stocktake_location_sort_key(item_a10) < stocktake_location_sort_key(item_blank)


def test_sort_stocktake_items_for_print():
    item_blank = SimpleNamespace(id=1, area='', material=SimpleNamespace(code='M-Z', storage_location=None))
    item_a10 = SimpleNamespace(id=2, area='', material=SimpleNamespace(code='M-2', storage_location='A10'))
    item_a2 = SimpleNamespace(id=3, area='', material=SimpleNamespace(code='M-3', storage_location='A2'))
    item_a1_explicit = SimpleNamespace(id=4, area='A1', material=SimpleNamespace(code='M-4', storage_location='Z9'))
    item_b1 = SimpleNamespace(id=5, area='', material=SimpleNamespace(code='M-5', storage_location='B1'))

    ordered = sort_stocktake_items_for_print(
        [item_blank, item_a10, item_b1, item_a2, item_a1_explicit],
        sort_by='location',
    )
    assert [i.id for i in ordered] == [4, 3, 2, 5, 1]

    original = sort_stocktake_items_for_print([item_blank, item_a10, item_a2], sort_by='original')
    assert [i.id for i in original] == [1, 2, 3]


def test_check_detail_print_and_export_display_material_location_without_mutating_area(scene):
    client, wh, ids = scene
    wms.db.session.get(wms.Material, ids['m1']).storage_location = 'A2'
    wms.db.session.get(wms.Material, ids['m2']).storage_location = 'A10'
    wms.db.session.get(wms.Material, ids['m3']).storage_location = 'A1'
    wms.db.session.get(wms.Material, ids['m4']).storage_location = None

    check = wms.InventoryCheck(check_no='CK-LOC-01', warehouse=wh.name, status='pending')
    wms.db.session.add(check)
    wms.db.session.flush()
    # 按非库位顺序插入：空库位 -> A10 -> A2 -> A1
    for mid in (ids['m4'], ids['m2'], ids['m1'], ids['m3']):
        wms.db.session.add(wms.InventoryCheckItem(
            inventory_check_id=check.id,
            material_id=mid,
            system_stock=10,
            actual_stock=10,
            difference=0,
            area='',
        ))
    wms.db.session.commit()

    # 1) 盘点单录入页：显示只读存放库位列，并下发 storage_location
    detail_html = client.get(f'/check/{check.id}').get_data(as_text=True)
    assert 'data-column-key="storage_location">存放库位' in detail_html
    assert 'colspan="8"' in detail_html
    assert '"storage_location": "A10"' in detail_html

    # 2) 网页打印默认按库位升序：A1(M-003) -> A2(M-001) -> A10(M-002) -> 空(M-004)
    print_html = client.get(f'/check/{check.id}/print').get_data(as_text=True)
    pos = [print_html.index(code) for code in ('M-003', 'M-001', 'M-002', 'M-004')]
    assert pos == sorted(pos)
    assert '<td>A1</td>' in print_html and '<td>A2</td>' in print_html and '<td>A10</td>' in print_html

    # 2b) 网页打印切换原顺序
    orig_html = client.get(f'/check/{check.id}/print?sort=original').get_data(as_text=True)
    orig_pos = [orig_html.index(code) for code in ('M-004', 'M-002', 'M-001', 'M-003')]
    assert orig_pos == sorted(orig_pos)

    # 3) Excel 模板打印默认按库位升序，且库位/区域列显示物料库位
    excel_resp = client.get(f'/check/{check.id}/print_excel')
    assert excel_resp.status_code == 200
    wb = load_workbook(io.BytesIO(excel_resp.data))
    ws = wb.active
    data_rows = [
        row for row in ws.iter_rows(values_only=True)
        if row and row[0] in {'M-001', 'M-002', 'M-003', 'M-004'}
    ]
    assert [row[0] for row in data_rows] == ['M-003', 'M-001', 'M-002', 'M-004']
    assert [row[10] or '' for row in data_rows] == ['A1', 'A2', 'A10', '']

    # 4) 单张导出默认保持原序并带出库位（?sort=location 可按库位升序），列表导出保持 15 列结构不变
    single_exp = client.get(f'/check/{check.id}/export')
    assert single_exp.status_code == 200
    s_rows = list(load_workbook(io.BytesIO(single_exp.data)).active.iter_rows(values_only=True))
    assert len(s_rows[0]) == 15
    assert [r[2] for r in s_rows[1:]] == ['M-004', 'M-002', 'M-001', 'M-003']
    assert [r[13] or '' for r in s_rows[1:]] == ['', 'A10', 'A2', 'A1']

    single_exp_sorted = client.get(f'/check/{check.id}/export?sort=location')
    assert single_exp_sorted.status_code == 200
    ss_rows = list(load_workbook(io.BytesIO(single_exp_sorted.data)).active.iter_rows(values_only=True))
    assert [r[2] for r in ss_rows[1:]] == ['M-003', 'M-001', 'M-002', 'M-004']
    assert [r[13] or '' for r in ss_rows[1:]] == ['A1', 'A2', 'A10', '']

    list_exp = client.get(f'/check/export?warehouse_id={wh.id}')
    assert list_exp.status_code == 200
    l_rows = list(load_workbook(io.BytesIO(list_exp.data)).active.iter_rows(values_only=True))
    by_code = {r[3]: r[13] or '' for r in l_rows[1:]}
    assert by_code == {'M-003': 'A1', 'M-001': 'A2', 'M-002': 'A10', 'M-004': ''}

    # 5) 严格验证未污染数据库 InventoryCheckItem.area
    refreshed = wms.InventoryCheckItem.query.filter_by(inventory_check_id=check.id).all()
    assert all((item.area or '') == '' for item in refreshed)


def test_frontend_check_form_and_batch_import_location_node_runtime():
    node = shutil.which('node')
    assert node, 'Node.js is required'
    check_tpl = (ROOT / 'app/templates/document_table_form.html').read_text(encoding='utf-8')
    batch_tpl = (ROOT / 'app/templates/batch_import.html').read_text(encoding='utf-8')
    batch_script = re.search(r'{% block extra_js %}\s*<script>(.*?)</script>', batch_tpl, re.S)
    assert batch_script is not None

    # 验证 document_table_form.html 中 check 表单输入物料编码即带出只读存放库位且不修改 line-area
    assert 'class="material-storage-location" readonly' in check_tpl
    assert "row.querySelector('.material-storage-location').value = material.storage_location || ''" in check_tpl
    assert "row.querySelector('.material-storage-location').value = ''" in check_tpl

    # 在 Node VM 中执行 batch_import.html 的库位两段式预检与确认
    app_js = (ROOT / 'app/static/js/app.js').read_text(encoding='utf-8')
    api_js = (ROOT / 'app/static/js/api.js').read_text(encoding='utf-8')
    start = app_js.index('function escapeHtml(')
    opening = app_js.index('{', start)
    depth = 0
    for end in range(opening, len(app_js)):
        depth += (app_js[end] == '{') - (app_js[end] == '}')
        if depth == 0:
            escape_fn = app_js[start:end + 1]
            break

    program = r'''
const assert = require('node:assert/strict');
const vm = require('node:vm');
const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));

class Node {
  constructor() {
    this.disabled = false;
    this.checked = false;
    this._html = '';
    this.textContent = '';
    this.buttons = [];
    this.classes = new Set(['d-none']);
    this.classList = {
      add: x => this.classes.add(x),
      remove: x => this.classes.delete(x),
      contains: x => this.classes.has(x),
    };
  }
  set innerHTML(v) {
    this._html = v;
    this.buttons = [];
    for (const m of v.matchAll(/<button\b[^>]*onclick="(\w+)\(\)"[^>]*>/g)) {
      const btn = new Node();
      btn.click = () => { if (!btn.disabled) ctx[m[1]](); };
      this.buttons.push(btn);
    }
  }
  get innerHTML() { return this._html; }
  querySelectorAll() { return this.buttons; }
}

const result = new Node(), preview = new Node(), preBtn = new Node(), submitBtn = new Node(), cancelBtn = new Node();
const allowClear = new Node();
allowClear.id = 'materialLocationAllowClear';
allowClear.closest = s => s === '#materialLocationImportForm' ? form : null;
const fileA = { name: 'loc.xlsx', size: 100 };
const fileInput = { type: 'file', files: [fileA], disabled: false, closest: s => s === '#materialLocationImportForm' ? form : null };
const form = {
  id: 'materialLocationImportForm',
  dataset: { url: '/material/location_import' },
  handlers: {},
  parentElement: { querySelector: () => result },
  querySelector: s => s.includes('file') ? fileInput : submitBtn,
  addEventListener: (name, fn) => { form.handlers[name] = fn; },
  requestSubmit: () => form.handlers.submit({ preventDefault() {} }),
};
class FD {
  constructor(f) {
    this.map = new Map([['csrf_token', 'tok']]);
    if (f && !fileInput.disabled && fileInput.files[0]) this.map.set('file', fileInput.files[0]);
    if (allowClear.checked) this.map.set('allow_clear', '1');
  }
  set(k, v) { this.map.set(k, v); }
  get(k) { return this.map.get(k); }
}
const nodes = {
  materialLocationImportForm: form,
  materialLocationPreview: preview,
  materialLocationPrecheckBtn: preBtn,
  materialLocationConfirmBtn: submitBtn,
  materialLocationCancelBtn: cancelBtn,
  materialLocationAllowClear: allowClear,
};
const events = {};
const calls = [];
const document = {
  querySelectorAll: () => [form],
  getElementById: id => nodes[id] || null,
  querySelector: s => s.startsWith('meta') ? { content: 'meta-tok' } : null,
  addEventListener: (name, fn) => { events[name] = fn; },
};
function fetch(url, options) {
  calls.push({ url, options });
  const isDry = options.body.get('dry_run') === 'true';
  const payload = isDry
    ? {
        status: 'success', dry_run: true, total_rows: 1, updatable_count: 1,
        assign_count: 1, change_count: 0, clear_count: 0, unchanged_count: 0,
        skipped_count: 0, duplicate_count: 0, truncated: false,
        rows: [{ row_no: 2, material_code: 'M-001', material_name: '轴承', old_location: '', new_location: 'A1', action: 'update', change_type: 'assign', reason: '' }],
      }
    : { status: 'success', msg: '共更新 1 条物料库位（新增 1 条）', updated_count: 1 };
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(payload) });
}
const ctx = {
  document, FormData: FD, fetch, Promise, URL, Headers, Number,
  Event: class {}, location: { origin: 'http://test.local', href: 'http://test.local/batch_import' },
  setTimeout: () => 0, confirm: () => false,
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(p.escapeFn, ctx);
vm.runInContext(p.apiJs, ctx);
vm.runInContext(p.script, ctx);

const settle = async () => { for (let i = 0; i < 6; i++) await new Promise(r => setImmediate(r)); };
(async () => {
  // 未预检直接 submit 应拦截
  form.requestSubmit();
  await settle();
  assert.equal(calls.length, 0);

  // 执行预检
  ctx.precheckMaterialLocation();
  await settle();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].options.body.get('dry_run'), 'true');
  assert.equal(ctx.materialLocationPrechecked, true);
  assert(preview.innerHTML.includes('<code>M-001</code>'));
  assert(preview.innerHTML.includes('A1'));

  // 切换 allow_clear 选项应立即作废旧预检
  allowClear.checked = true;
  events.change({ target: allowClear });
  assert.equal(ctx.materialLocationPrechecked, false);

  // 重新预检并点击确认按钮提交
  ctx.precheckMaterialLocation();
  await settle();
  assert.equal(calls.length, 2);
  assert.equal(calls[1].options.body.get('allow_clear'), '1');
  preview.buttons[0].click();
  await settle();
  assert.equal(calls.length, 3);
  assert.equal(calls[2].options.body.get('dry_run'), undefined);
  assert(result.innerHTML.includes('共更新 1 条物料库位'));
  assert.equal(ctx.materialLocationPrechecked, false);
})().catch(err => { process.stderr.write(err.stack); process.exitCode = 1; });
'''
    completed = subprocess.run(
        [node, '--max-old-space-size=64', '-e', program],
        input=json.dumps({'escapeFn': escape_fn, 'apiJs': api_js, 'script': batch_script.group(1)}),
        capture_output=True, text=True, encoding='utf-8', timeout=20,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
