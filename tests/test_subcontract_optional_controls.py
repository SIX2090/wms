"""Exercise the actual subcontract detail initializer with and without receipt controls."""
from pathlib import Path
import shutil
import subprocess


def test_subcontract_receipt_controls_optional():
    template = Path(__file__).resolve().parents[1] / 'app/templates/subcontract_detail.html'
    source = template.read_text(encoding='utf-8')
    start = source.index('function bindScMaterialInput(')
    end = source.index('function clearProductEmptyRow()', start)
    script = r"""
const assert = require('node:assert/strict');
let ready;
const fields = Object.create(null);
const document = {
    getElementById: key => fields[key] || null,
    addEventListener: (event, handler) => {
        if (event === 'DOMContentLoaded') ready = handler;
    }
};
""" + source[start:end] + r"""
assert.equal(typeof ready, 'function');
// Read-only roles have neither the modal nor its search buttons.
ready();
assert.deepEqual(Object.keys(fields), []);
// With a product selected, typing a different code must discard the previous quantity.
const listeners = [];
fields.receiveCode = {addEventListener(type, fn) { if (type === 'input') listeners.push(fn); }};
fields.receiveOrderProduct = {value: 'SC-1'};
fields.receiveQty = {value: '6'};
fields.receiveName = {value: 'test'};
fields.receiveBalance = {textContent: '10'};
ready();
assert.equal(listeners.length, 1);
listeners[0]();
for (const key of ['receiveOrderProduct', 'receiveQty', 'receiveName']) assert.equal(fields[key].value, '');
assert.equal(fields.receiveBalance.textContent, '');
fields.receiveQty.value = '4';
listeners[0]();
assert.equal(fields.receiveQty.value, '4');
"""
    result = subprocess.run([shutil.which('node'), '-'], input=script, encoding='utf-8',
                            capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
