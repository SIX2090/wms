"""Inbound draft scopes and receipt identities, using the template's actual binding."""
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r"""
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const source = readFileSync('app/static/js/pages/in-order-draft.js', 'utf8');
const code = readFileSync('app/static/js/pages/in-order-add.js', 'utf8');
const adapter = code.slice(code.indexOf('function captureReceiptRowMeta('),
                           code.indexOf(';(globalThis.WmsSheet', code.indexOf('function restoreReceiptRowMeta(')));
const start = source.indexOf('(function() {', source.indexOf('// ==================== 草稿自动保存'));
const stop = source.indexOf('})();', start);
assert.ok(start > 0 && stop > start && adapter.includes('function restoreReceiptRowMeta('));
function bind(priced, orderId) {
    let ready, config;
    const form = {addEventListener() {}};
    const rows = [1, 2].map(id => ({dataset: {lineId: String(id), sourcePurchaseOrderItemId: id === 1 ? '51' : ''},
                                  querySelector() { return null; }}));
    const ctx = {
        document: {
            getElementById(id) { return id === 'wmsDocumentPage' ? {} : null; },
            querySelector(key) {
                if (key === '#addForm') return form;
                if (key.includes('business_type')) return {value: '采购入库'};
                if (key.includes('order_id')) return {value: orderId};
                if (key.includes('data-column-key="price"')) return priced ? {} : null;
                return null;
            },
            querySelectorAll(key) { return key === '#materialTableBody tr' ? rows : []; },
            addEventListener(event, callback) { if (event === 'DOMContentLoaded') ready = callback; }
        },
        window: {WMS: {DocumentDraft: {attach(options) { config = options; } }}, addEventListener() {}},
        setInterval() {}
    };
    require('node:vm').runInNewContext(adapter + '\n' + source.slice(start, stop + 5), ctx);
    ready();
    return {config, rows};
}
if (process.argv[1] === 'scope') {
    for (const id of ['', '8']) {
        const priced = bind(true, id).config.scope, hidden = bind(false, id).config.scope;
        assert.notEqual(priced, hidden, 'price modes cannot share a receipt draft');
        for (const value of [priced, hidden]) {
            assert.notEqual(value, 'in_order:采购入库:' + (id || 'new'));
        }
    }
} else {
    const {config, rows} = bind(true, '8');
    const data = config.captureRowMeta(rows[1]);
    config.restoreRowMeta(rows[0], data);
    assert.equal(rows[0].dataset.lineId, '2', 'a surviving receipt row must retain its own ID');
    assert.equal(rows[0].dataset.sourcePurchaseOrderItemId, '');
    config.restoreRowMeta(rows[0], {...data, lineId: '999'});
    assert.equal(rows[0].dataset.lineId, '');
}
"""


@pytest.mark.parametrize("scenario", ["scope", "identity"])
def test_inbound_draft_preserves_price_mode_and_line_identity(scenario):
    result = subprocess.run(
        ["node", "-e", SCRIPT, scenario], cwd=ROOT,
        capture_output=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
