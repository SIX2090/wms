"""Exercise the draft adapters that the edit forms pass to DocumentDraft."""
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

ADAPTER = r"""
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(process.argv[1], 'utf8');
const field = process.argv[2];
const check = process.argv[3];
const first = source.lastIndexOf('if (window.WMS && window.WMS.DocumentDraft)');
const end = source.indexOf('\n    }', first);
assert.ok(first >= 0 && end > first);
const rows = [{line_id: 1, price: 0}, {line_id: 2, price: 29.42, material_id: 1, material_code: 'B-M', material_name: 'as recorded'}];

function bind(priced) {
    let config;
    const context = {
        window: {WMS: {DocumentDraft: {attach(options) { config = options; }}}},
        document: {
            querySelector: () => ({value: '7'}),
            getElementById: () => ({dataset: {quantityOnly: priced ? '0' : '1'}})
        },
        existingItems: rows, initialItems: rows, orderId: '7', priceDimensionEnabled: priced,
        _salesEditCfg: {priceDimensionEnabled: priced},
        canEdit: true, canEditRequestDraft: true, canEditAfterSaleOut: true,
        renumberRows() {}, renumber() {}, recalcRow() {}, recalc() {},
        calcAmount() {}, calcTotal() {}, updateRowAmount() {}, updateTotals() {},
        fillRow() {}
    };
    const requestId = source.match(/function requestLineId\(row\) \{[\s\S]*?\n\}/);
    require('node:vm').runInNewContext((requestId ? requestId[0] : '') + source.slice(first, end + 6), context);
    return config;
}
function row(original) {
    const controls = {'.material-code': {value: 'B-M', dataset: {materialId: '1'}}};
    return {
        [field]: original, dataset: {salesLineId: String(original.line_id)},
        querySelector(name) { return controls[name] ||= {value: '', dataset: {}}; }
    };
}
const hidden = bind(false), visible = bind(true);
if (check === 'blank') {
    const empty = row({});
    empty.querySelector('.material-code').value = '';
    const second = row(rows[1]);
    const metadata = visible.captureRowMeta(empty);
    visible.restoreRowMeta(second, metadata);
    assert.equal(second.querySelector('.material-code').value, '', 'empty draft row cannot reuse old code');
    assert.equal(second.dataset.salesLineId, '');
    process.exit(0);
}
assert.notEqual(hidden.scope, visible.scope, 'price modes cannot share a draft');
for (const config of [hidden, visible]) {
    const metadata = config.captureRowMeta(row(rows[1]));
    assert.deepEqual(Object.keys(metadata), ['id'], 'only store the line ID');
    const survivor = row(rows[0]);
    config.restoreRowMeta(survivor, {...metadata, price: 888});
    assert.equal(survivor[field].line_id, 2);
    assert.equal(survivor[field].price, 29.42);
    if (field === '_requestOriginal') assert.equal(survivor.querySelector('.material-name').value, 'as recorded');
    if (field === '_salesSnapshot') assert.equal(survivor.dataset.salesLineId, '2');
    config.restoreRowMeta(survivor, {id: '999'});
    assert.equal(survivor[field], null, 'do not inherit a deleted or foreign line');
    if (field === '_salesSnapshot') assert.equal(survivor.dataset.salesLineId, '');
}
"""


@pytest.mark.parametrize("template, field", [
    ("purchase_order_add", "_purchaseSnapshot"),
    ("purchase_request_add", "_requestOriginal"),
    ("sales_order_edit", "_salesSnapshot"),
    ("after_sale_out_add", "_afterSaleOriginal"),
])
def test_draft_restores_current_order_line_after_deletion(template, field):
    script = ROOT / "app" / "templates" / f"{template}.html"
    if template == "after_sale_out_add":
        assert "js/pages/after-sale-out-add.js" in script.read_text(encoding="utf-8")
        script = ROOT / "app/static/js/pages/after-sale-out-add.js"
    result = subprocess.run(
        ["node", "-e", ADAPTER, str(script), field], capture_output=True,
        encoding="utf-8", timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_sales_draft_empty_row_cannot_restore_deleted_material():
    script = ROOT / "app" / "templates" / "sales_order_edit.html"
    result = subprocess.run(
        ["node", "-e", ADAPTER, str(script), "_salesSnapshot", "blank"],
        capture_output=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
