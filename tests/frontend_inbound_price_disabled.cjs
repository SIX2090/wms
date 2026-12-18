'use strict';
const test = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const template = fs.readFileSync(path.join(__dirname, '../app/templates/in_order_detail.html'), 'utf8');
const start = template.indexOf('function addInlineMaterialRow(');
test.ok(start >= 0);
const close = template.indexOf('\n}', start);
const source = template.slice(start, close + 2);

for (const prices of [false, true]) {
    let keyed = 0; let renumbered = 0; let focused = 0;
    const fields = {};
    for (const field of ['code', 'qty', 'remark', ...(prices ? ['price'] : [])]) {
        fields['.material-' + field + '-field'] = {
            addEventListener(type) { if (type === 'keydown') ++keyed; },
            focus() {},
        };
    }
    const row = {children: [], querySelector: selector => fields[selector] ?? null,
        scrollIntoView() { ++focused; }};
    const tbody = {
        firstChild: null, querySelector: () => null, querySelectorAll: () => [],
        insertBefore(child) { test.equal(child, row); },
    };
    const context = {
        inDetailConfig: {prices},
        document: {querySelector: () => tbody, querySelectorAll: () => [], createElement: () => row},
        bindMaterialQuickInput(input) { test.equal(input, fields['.material-code-field']); },
        renumberDetailRows() { ++renumbered; },
    };
    const actual = vm.runInNewContext(source + '\naddInlineMaterialRow()', context);
    test.equal(actual, row);
    test.ok(row.innerHTML.includes('material-price-field') === prices);
    test.equal(keyed, prices ? 3 : 2);
    test.equal(renumbered, 1);
    test.equal(focused, 1);
}
console.log('Inbound inline add works with price enabled and disabled');
