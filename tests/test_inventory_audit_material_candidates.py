"""Old inventory forms must search the shared service without rewriting entered rows."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest
from tests.frontend_page_source import page_source

from tests.test_in_order_material_search_runtime import function

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(('page', 'kind'), [
    ('document_table_form', 'requisition'),
    ('document_table_form', 'check'),
    ('document_table_form', 'transfer'),
    ('document_table_form', 'bom'),
    ('adjustment_add', 'adjustment'),
    ('after_sale_out_add', 'after_sale_out'),
])
def test_old_forms_search_new_materials_and_discard_slow_results(page, kind):
    source = page_source(ROOT / f'app/templates/{page}.html')
    payload = {
        'type': kind,
        'dropdown': function(source, 'showDropdown'),
        'unitName': function(source, 'getMaterialUnit') if 'function getMaterialUnit(' in source else '',
        'unitId': function(source, 'getMaterialUnitId') if page == 'document_table_form' else '',
        'cache': (ROOT / 'app/static/js/material-cache.js').read_text(encoding='utf-8'),
    }
    script = r"""
const vm = require('node:vm');
const assert = require('node:assert/strict');
const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const calls = [];
const existing = {quantity: '1.25', remark: '未保存备注', unitId: '7'};
const input = {value: 'OLD', isConnected: true};
const dropdown = {style: {}, innerHTML: '', querySelectorAll: () => []};
const row = {querySelector(selector) { return selector === '.material-code' ? input : dropdown; }};
const materials = [{id: 5, code: 'KEEP', name: '原来的物料'}];
const ctx = {
    WMS: {api: {getRaw: (url) => new Promise(resolve => calls.push({url, resolve}))}, positionDropdown() {}},
    document: {activeElement: input, querySelector: () => ({value: '审计仓'})},
    setTimeout: setImmediate, materials, docType: p.type, activeDropdown: null,
    readonly: false, escapeHtml: String, formatQty: String,
    refreshUnits: () => unitsRefreshed++,
};
let unitsRefreshed = 0;
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(p.cache, ctx);
vm.runInContext(p.dropdown, ctx);
vm.runInContext(p.unitName, ctx);
vm.runInContext(p.unitId, ctx);
const tick = () => new Promise(resolve => setImmediate(resolve));

(async () => {
    ctx.showDropdown(row, false);
    await tick();
    input.value = 'NEW&+1';
    ctx.showDropdown(row, false);
    await tick();
    assert.equal(calls.length, 2);
    const url = new URL(calls[1].url, 'http://fixture');
    assert.equal(url.pathname, '/api/material/search');
    assert.equal(url.searchParams.get('warehouse'), '审计仓');
    assert.equal(url.searchParams.get('kw'), 'NEW&+1');
    calls[1].resolve({status: 'success', data: [{id: 9, code: 'NEW&+1', name: '新物料', unit: '改名单位', unit_id: 7}]});
    await tick();
    calls[0].resolve({status: 'success', data: [{id: 8, code: 'OLD', name: '慢响应'}]});
    await tick();
    assert.match(dropdown.innerHTML, /新物料.*改名单位/s);
    assert.doesNotMatch(dropdown.innerHTML, /慢响应/);
    assert.deepEqual(materials.map(m => m.id), [5, 9]);
    if (p.unitId) assert.equal(ctx.getMaterialUnitId(materials[1]), 7);
    assert.deepEqual(existing, {quantity: '1.25', remark: '未保存备注', unitId: '7'});
    assert.equal(unitsRefreshed, p.type === 'bom' ? 1 : 0);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    binary = shutil.which('node')
    assert binary, 'Node.js is required for material candidate tests'
    result = subprocess.run([binary, '-e', script], input=json.dumps(payload), text=True,
                            encoding='utf-8', capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
