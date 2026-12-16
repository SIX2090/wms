"""U03 在 Node 中执行工作台实际筛选、清空和提交代码，核对最终请求。"""
from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize('scope,kind', [('sales_order', 'so'), ('work_order', 'wo')])
def test_mrp_selection_clears_hidden_orders(scope, kind):
    html = (Path(__file__).resolve().parents[1] / 'app/templates/mrp_workbench.html').read_text('utf-8')
    js = html[html.index('function filterMrpTableRows'):html.index('function deleteMrpRun')]
    selector = f'.mrp-{kind}-chk'
    assert f"selectAllBoxes('{selector}', false)" in html
    program = r"""
const assert = require('node:assert/strict');
const [scope, selector] = process.argv.slice(2);
const sent = [], warnings = [];
const WMS = {api: {postRaw(url, data) { sent.push(data); return new Promise(() => {}); }}};
function showToast(message, type) { warnings.push([message, type]); }
const rows = ['DOC-1', 'DOC-2'].map((textContent, i) => {
  const hidden = new Set();
  const row = {textContent, classList: {
    contains: k => hidden.has(k), remove: k => hidden.delete(k),
    toggle: (k, v) => v ? hidden.add(k) : hidden.delete(k)
  }};
  row.box = {value: String(i+1), checked: false, dataset: {orderNo: textContent}, closest: () => row};
  return row;
});
const boxes = rows.map(r => r.box);
const summary = {dataset: {selector}, textContent: ''};
const document = {
  getElementById: () => null,
  querySelector: () => ({value: scope}),
  querySelectorAll(s) {
    if (s === 'rows') return rows;
    if (s === '.mrp-selection') return [summary];
    if (s === selector) return boxes;
    if (s === selector + ':checked') return boxes.filter(b => b.checked);
    return [];
  }
};
boxes[0].checked = true;
filterMrpTableRows('rows', 'DOC-2');
assert.equal(rows[0].classList.contains('d-none'), true);
assert.equal(boxes[0].checked, true);
const filtered = summary.textContent;
selectAllBoxes(selector, false);
submitMrpRun();
assert.deepEqual(sent, []);
assert.deepEqual(boxes.map(b => b.checked), [false, false]);
assert.equal(warnings[0][1], 'warning');
assert.match(filtered, /隐藏 1/);
assert.match(filtered, /DOC-1/);
assert.doesNotMatch(summary.textContent, /DOC-1/);
selectAllBoxes(selector, true);
filterMrpTableRows('rows', '');
submitMrpRun();
assert.equal(sent.length, 1);
assert.deepEqual(sent[0].sales_order_ids, scope === 'sales_order' ? [2] : []);
assert.deepEqual(sent[0].work_order_ids, scope === 'work_order' ? [2] : []);
selectAllBoxes(selector, true);
filterMrpTableRows('rows', 'no match');
selectAllBoxes(selector, false);
assert.deepEqual(boxes.map(b => b.checked), [false, false]);
"""
    subprocess.run(['node', '-', scope, selector], input=js + program, encoding='utf-8',
                   check=True, timeout=15)
