"""BUG-2026-12-27-002: keep stock draft callbacks, avoid rescanning the whole table per input."""
from pathlib import Path
import subprocess

import pytest
from tests.frontend_page_source import page_source

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
const assert = require('node:assert/strict');
const draft = require('./app/static/js/document-draft-autosave.js');
const kind = process.argv[1];
const optIn = kind !== 'legacy';
const failing = kind === 'error';
const table = {dataset: {}};
if (failing) table.dataset.detailSortSuspend = 'outer';
const body = {rows: [], closest: selector => selector === 'table' ? table : null};
const doc = {getElementById: id => id === 'body' ? body : null};
const rows = Array.from({length: 101}, (_, index) => ({
    material_code: 'M' + index, quantity: index === 0 ? '1.2345' : '2.30',
    price: '8.01', rowMeta: {source: 90 + index}
}));
let saved, eventCount = 0, scans = 0, recalc = 0, totals = 0, renumbered = 0;
const batches = new Set();
const storage = {getItem: () => saved};
function createRow(defer, batch) {
    if (!defer) scans++;
    if (batch) batches.add(batch);
    const control = {
        value: '',
        dispatchEvent(event) {
            assert.equal(event.type, 'input');
            assert.equal(event.bubbles, true);
            eventCount++;
            if (table.dataset.detailSortSuspend !== '1') scans++;
        }
    };
    const tr = {control, querySelector(key) {
        if (key === 'td[data-column-key="quantity"]') return {querySelector: () => control};
        if (key === 'td[data-column-key="price"]') return {querySelector: () => ({readOnly: true})};
        return null;
    }};
    body.rows.push(tr);
    return tr;
}
const instance = draft.attach({
    document: doc, form: {}, bodyId: 'body', scope: 'test', storage,
    batchRestore: optIn, createRow, captureRows: () => [], captureHeader: () => ({}),
    restoreMaterialCode(row, code) { row.code = code; },
    restoreRowMeta(row, meta) { row.source = meta.source; },
    recalcRow(row) {
        if (failing && recalc === 2) throw new Error('formula failure');
        const expected = rows[recalc++];
        assert.equal(row.code, expected.material_code);
        assert.equal(row.source, expected.rowMeta.source);
        assert.equal(row.control.value, expected.quantity);
        if (table.dataset.detailSortSuspend !== '1') scans++;
    },
    renumberRows() { renumbered++; },
    recalcTotal() {
        assert.equal(table.dataset.detailSortSuspend, undefined);
        assert.equal(recalc, rows.length);
        totals++;
    }
});
saved = JSON.stringify({savedAt: Date.now(), rows, header: {}, rowsChanged: true});
if (failing) {
    assert.throws(() => instance.restore(), /formula failure/);
    assert.equal(table.dataset.detailSortSuspend, 'outer');
    assert.equal(totals, 0);
    assert.equal(instance.read().rows.length, rows.length);
} else {
    assert.equal(instance.restore(), true);
    assert.equal(body.rows.length, rows.length);
    assert.equal(eventCount, rows.length);
    assert.equal(renumbered, 1);
    assert.equal(totals, 1);
    assert.equal(scans, optIn ? 0 : rows.length * 3, 'per-row table scans');
    assert.equal(batches.size, optIn ? 1 : 0);
    assert.equal(Object.hasOwn(table.dataset, 'detailSortSuspend'), false);
}
instance.destroy();
"""


@pytest.mark.parametrize('case', ['stock', 'legacy', 'error'])
def test_stock_draft_restore_callbacks(case):
    run = subprocess.run(['node', '-e', SCRIPT, case], cwd=ROOT, capture_output=True,
                         encoding='utf-8', timeout=20)
    assert run.returncode == 0, run.stdout + run.stderr


@pytest.mark.parametrize('kind', ['in', 'out'])
def test_stock_draft_restore_opt_in(kind):
    page = page_source(ROOT / 'app/templates' / f'{kind}_order_add.html')
    start = page.index('window.' + kind + 'OrderDraftGuard = window.WMS.DocumentDraft.attach({')
    options = page[start:page.index('});', start)]
    assert 'batchRestore: true' in options
