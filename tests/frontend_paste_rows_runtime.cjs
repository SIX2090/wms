'use strict';
// Count template parsing, not elapsed time. Use the page's real parser, row factory and event closures.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const inbound = process.argv[3] === 'in';
const path = inbound ? '/app/static/js/pages/in-order-add.js' : '/app/static/js/pages/out-order-add.js';
const src = fs.readFileSync(process.argv[2] + path, 'utf8');
const factory = src.indexOf(inbound ? 'function populateMaterialRow(' : 'function _initOutOrderRow(');
const add = src.indexOf('function addNewRow(', factory);
const parse = src.indexOf('async function parsePastedData(');
const end = src.indexOf('\nfunction findEmptyRow(', parse);
assert(factory >= 0 && add > factory && parse > add && end > parse);

const rows = [];
let parses = 0, saves = 0, closed = 0, edited;
function control(value = '') {
    return {value, dataset: {}, events: {}, addEventListener(key, callback) {
        assert(!this.events[key], 'duplicate ' + key);
        this.events[key] = callback;
    }};
}
function emptyRow() {
    const inputs = new Map();
    return {
        dataset: {}, firstElementChild: null, inputs,
        set innerHTML(markup) {
            parses++;
            this.firstElementChild = this.querySelector('.row-num');
            this.firstElementChild.textContent = markup.match(/class="row-num">(\d+)</)[1];
        },
        querySelector(key) {
            if (key === '[data-column-key="remark"]') return {appendChild: el => inputs.set('.' + el.className, el)};
            if (key === '.line-source-in-item-id' && !inputs.has(key)) return null;
            if (!inputs.has(key)) inputs.set(key, control());
            return inputs.get(key);
        },
        cloneNode(deep) {
            assert.equal(deep, true);
            const copy = emptyRow();
            copy.dataset = {...this.dataset};
            for (const [key, el] of inputs) copy.inputs.set(key, control(el.value));
            copy.firstElementChild = copy.querySelector('.row-num');
            return copy;
        }
    };
}
const body = {rows, insertRow() {return this.appendChild(emptyRow());}, appendChild(row) {rows.push(row);return row;}};
const nodes = {
    materialTable: {dataset: {}}, materialTableBody: body,
    pasteArea: {value: '', isConnected: true}, pasteModal: {remove() {closed++;}},
};
const button = {disabled: false};
const ctx = {
    document: {
        getElementById: id => nodes[id], querySelector: () => button, createElement: () => control(),
        documentElement: {dataset: {batchManagement: 'off'}},
    },
    receiptPage: {isProductIn: false, businessType: '采购入库', pricesVisible: true},
    isOtherIn: false, isOtherOut: false, isSaleOrder: false, isPurchaseReturn: true,
    priceDimensionEnabled: true, salesQuantityOnly: false,
    materials: [{code:'M1', price:9}, {code:'M2', price:7}],
    WMS: {
        materialCache: {warehouseFromForm: () => 'W', isRefreshing: () => false},
        ContractAutocomplete: {bindRow(row) {
            assert(!row.dataset.bound, 'copied autocomplete marker');
            row.dataset.bound = '1';
        }},
        activeDocumentDraft: {scheduleSave() {saves++;}},
    },
    fillMaterialFields(row, material) {
        for (const key of ['.material-code', '.material-qty', '.material-price', '.line-contract-no']) {
            assert.equal(row.querySelector(key).value, '', key);
        }
        if (!inbound) assert.equal(row.querySelector('.line-source-in-item-id').value, '');
        row.querySelector('.material-code').value = material.code;
        row.querySelector('.line-contract-no').value = material.code;
    },
    calcAmount(row) {edited = row;},
    calcTotal() {},
    formatQtyTrim: String,
    showToast(message, kind) {if (kind !== 'success') throw Error(message);},
};
ctx.window = ctx;
vm.runInNewContext(src.slice(factory, src.indexOf('\n}', add) + 2) + '\n' + src.slice(parse, end), ctx);
async function run() {
    nodes.pasteArea.value = 'M1\t2\t0\nM2\t3\t4\nM1\t5\t6';
    await ctx.parsePastedData();
    nodes.pasteArea.value = 'M2\t7\t8\nM1\t9\t10';
    await ctx.parsePastedData();
    assert.equal(saves, 2);
    assert.equal(closed, 2);
    assert.deepEqual(rows.map(row => ['.material-code', '.material-qty', '.material-price']
        .map(key => row.querySelector(key).value)), [
        ['M1', '2', '0.00'], ['M2', '3', '4.00'], ['M1', '5', '6.00'],
        ['M2', '7', '8.00'], ['M1', '9', '10.00']
    ]);
    rows.forEach((row, index) => {
        assert.equal(Number(row.querySelector('.row-num').textContent), index + 1);
        assert.equal(row.dataset.bound, '1');
        edited = null;
        row.querySelector('.material-qty').events.input();
        assert.equal(edited, row);
    });
    assert.equal(parses, 2, 'each paste must parse its own empty template only once');
    ctx.addNewRow();
    assert.equal(parses, 3, 'ordinary entry must create a fresh row');
}
run().catch(error => {process.stderr.write(error.stack);process.exitCode = 1;});
