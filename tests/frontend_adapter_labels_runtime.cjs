'use strict';
// Use the existing DOM fixture for the real common dialog, plus each page's own adapter.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const root = process.argv[2];
const read = path => fs.readFileSync(root + '/' + path, 'utf8');
const harness = read('tests/frontend_field_settings_runtime.cjs');
const fixture = vm.runInNewContext(harness.slice(0, harness.indexOf('function run()')) + '\nfixture;', {require, process, console});
const store = new Map();
function between(source, start, end) {
    const i = source.indexOf(start);
    const j = source.indexOf(end, i);
    assert(i >= 0 && j > i, start);
    return source.slice(i, j);
}
function nameInput(f, key) {
    const input = f.rowOf(key).querySelector('input[type=text]');
    assert.equal(input.disabled, false, key + ' must allow renaming');
    return input;
}

function material(actor, showPrice = true) {
    const keys = ['select', 'code', 'brand', 'actions'];
    if (showPrice) keys.push('price');
    const f = fixture({keys, store, actor: [actor, 'warehouse']});
    f.table.id = 'materialTable';
    f.table.dataset.personalLayoutScope = 'material';
    const h = f.header.children;
    h[1].childNodes[0].textContent = '物料编码 ';
    h[1].childNodes.push({nodeType: 1, tagName: 'I'}, {nodeType: 1, tagName: 'SPAN'});
    h[2].childNodes[0].textContent = '品牌';
    if (showPrice) h[4].childNodes[0].textContent = '单价';
    const page = read('app/static/js/pages/material-list.js');
    f.ctx.materialPageData = {};
    vm.runInContext(between(read('app/static/js/app.js'), 'function wmsPreferenceStorageKey(', '\n}') + '\n}\n' +
        between(page, 'var MATERIAL_COL_STORAGE_KEY =', '// 点击面板外部关闭'), f.ctx);
    f.ctx.applyMaterialColVisibility();
    f.open = () => f.ctx.toggleMaterialColumnSettings(f.button);
    return f;
}

function bom(actor, clientWidth = 1200) {
    const f = fixture({store});
    const nodes = {
        '#grid': {clientWidth, style: {setProperty(key, value) { this[key] = value; }}},
        '#operator': {textContent: actor},
        '#number': {textContent: 'BOM-1'},
        '#sheetData': {textContent: '{"units":[],"materials":[],"versions":[],"draft":{"rows":[]}}'}
    };
    f.ctx.document.querySelector = s => nodes[s] || null;
    f.ctx.WMS = {DocumentGrid: {}};
    const page = read('app/static/js/pages/project-bom-workbench.js');
    // Run the real layout reader, settings, and header rendering without the editor or network.
    vm.runInContext(between(page, '(() => {', '  const latest =') +
        between(page, '  const labels =', '  const editables =') +
        between(page, '  function settings(', '  function action(') +
        between(page, '  function paint(', '    const paintRow =') +
        'window.table = template; return header; }\nfunction render() { columns = mainKeys.filter(k => !hidden.has(k)); window.head = paint(); }\n' +
        'window.settings = settings; render(); })();', f.ctx);
    f.freeze = nodes['#grid'].style['--freeze'];
    f.open = () => f.ctx.settings(f.button);
    return f;
}

function mobileMaterial() {
    // The shell builds cards before the material page restores personal column preferences.
    const cards = read('tests/frontend_card_cancel.cjs');
    const f = vm.runInNewContext(cards.slice(0, cards.indexOf('(async()=>{')) + '\nfixture();',
        {require, process, console});
    const {ctx, table, row, doc} = f;
    const headers = table.querySelectorAll('thead th');
    const keys = ['select', 'code', 'status', 'image', 'actions', 'remark'];
    for (const group of [headers, f.cells]) {
        group.forEach((cell, i) => {
            cell.dataset.columnKey = keys[i];
            cell.setAttribute('data-column-key', keys[i]);
        });
    }
    for (const th of headers) {
        const text = ctx.document.createElement('span');
        text.nodeType = 3;
        text.textContent = th.textContent;
        th.textContent = '';
        th.appendChild(text);
    }
    // Extend the shared mobile fixture with the DOM APIs used only on targeted rebuild.
    for (const el of [...headers, ...f.cells, table.parentNode]) {
        const list = el.classList;
        list.remove = k => { el.className = el.className.split(' ').filter(x => x !== k).join(' '); };
        list.toggle = (k, yes) => yes ? list.add(k) : list.remove(k);
        Object.defineProperty(el, 'classList', {value: list});
    }
    table.removeEventListener = (type, fn) => { table.events[type] = table.events[type].filter(x => x !== fn); };
    const listenerCount = table.events.change.length;
    let start;
    ctx.document.addEventListener = (type, fn) => { if (type === 'DOMContentLoaded') start = fn; };
    ctx.document.getElementById = id => id === 'materialTable' ? table : null;
    const local = new Map([['material_col_visibility_v1', '["status"]'], ['material_col_labels_v1', '{"remark":"补充说明"}']]);
    Object.assign(ctx, {
        window: ctx, materialPageData: {}, initCheckAll() {}, initToolbarActions() {}, showToast() {},
        localStorage: {getItem: k => local.get(k) ?? null, removeItem: k => local.delete(k)},
        setupDynamicDetailColumnControls() {
            // Restore a prior column order synchronously, as the real detail controller does.
            headers[3].parentNode.appendChild(headers[3]);
            row.appendChild(f.cells[3]);
            return {reset() {}};
        }
    });
    const page = read('app/static/js/pages/material-list.js');
    vm.runInContext(between(page, 'var MATERIAL_COL_STORAGE_KEY =', '    initQuickSelects();') + '\n});', ctx);
    const labels = () => Array.from(f.card.querySelectorAll('.wms-mobile-field-label'), el => el.textContent);
    assert.deepEqual(labels(), ['图片', '备注']);
    assert(f.card.textContent.includes('启用'));
    start();
    assert.deepEqual(labels(), ['补充说明', '图片']);
    assert(!f.card.textContent.includes('启用'));
    local.set('material_col_labels_v1', '{"remark":"登记信息"}');
    ctx.applyMaterialColVisibility();
    ctx.initMobileListCards();
    assert.deepEqual(labels(), ['登记信息', '图片']);
    assert(!f.card.textContent.includes('启用'));
    ctx.resetMaterialColumns();
    assert.deepEqual(labels(), ['备注', '图片']);
    assert(f.card.textContent.includes('启用'));
    assert.equal(doc.querySelectorAll('.wms-mobile-list-card').length, 1);
    assert.equal(table.events.change.length, listenerCount);
    const check = f.card.querySelector('input[type="checkbox"]');
    check.checked = true;
    check.dispatchEvent(new ctx.Event('change', {bubbles: true}));
    assert(f.check.checked);
    assert.equal(f.sourceChanges, 1);
}

if (process.argv[3] === 'material-mobile') {
    mobileMaterial();
} else if (process.argv[3] === 'material') {
    store.set('material_col_visibility_v1', '["brand"]');
    let f = material('A');
    f.open();
    assert.equal(f.rowOf('actions'), undefined);
    assert.equal(f.rowOf('select'), undefined);
    assert.equal(nameInput(f, 'code').value, '物料编码');
    f.rename('code', '取消'); f.cancel('escape');
    assert.equal(f.writes.length, 0);
    f.open(); f.rename('code', '货品编号'); f.rename('price', '参考价'); f.ok();
    assert.equal(f.labels().code, '货品编号');
    assert.deepEqual(Array.from(f.header.children[1].childNodes.slice(1), n => n.tagName), ['I', 'SPAN']);
    f = material('A', false);
    assert.equal(f.labels().code, '货品编号');
    f.open();
    assert.equal(f.rowOf('price'), undefined);
    f.rename('brand', '厂牌'); f.ok();
    f = material('B');
    f.open();
    assert.equal(nameInput(f, 'code').value, '物料编码');
    f = material('A');
    assert.equal(f.labels().price, '参考价');
    f.open();
    assert.equal(f.rowOf('brand').querySelector('input[type=checkbox]').checked, false);
    f.reset(); f.cancel('button');
    assert.equal(f.labels().brand, '厂牌');
    f.open(); f.reset(); f.ok();
    f = material('A');
    assert.equal(f.labels().code.trim(), '物料编码');
    assert.equal(f.labels().price, '单价');
    assert.equal(store.get('material_col_visibility_v1'), '["brand"]');
} else if (process.argv[3] === 'bom') {
    const wide = bom('B');
    assert.match(wide.ctx.table, /<table [^>]*data-disable-field-settings="true"/);
    assert.match(wide.ctx.head, /class="stick /);
    assert(parseFloat(wide.freeze) > 0);
    const narrow = bom('B', 350);
    assert.doesNotMatch(narrow.ctx.head, /class="stick /);
    assert.equal(narrow.freeze, '0px');
    assert.equal(narrow.writes.length, 0);
    assert.equal(bom('B').freeze, wide.freeze);
    store.set('bom-layout-A', '{"widths":{"qty":142},"hidden":["pos"],"frozen":false}');
    let f = bom('A');
    f.open();
    assert.equal(f.rowOf('qty').querySelector('input[type=checkbox]').disabled, true);
    assert.equal(nameInput(f, 'qty').value, '原始用量');
    f.rename('qty', '取消'); f.cancel('button');
    assert.equal(f.writes.length, 0);
    f.open();
    assert.equal(nameInput(f, 'qty').value, '原始用量');
    f.rename('qty', '定额<件>'); f.ok();
    assert(f.ctx.head.includes('定额&lt;件&gt;'));
    assert(!f.ctx.head.includes('定额<件>'));
    const saved = JSON.parse(store.get('bom-layout-A'));
    assert.equal(saved.widths.qty, 142);
    assert.equal(saved.frozen, false);
    assert.deepEqual(saved.hidden, ['pos']);
    assert(!bom('B').ctx.head.includes('定额'));
    f = bom('A');
    assert(f.ctx.head.includes('定额&lt;件&gt;'));
    f.open();
    assert.equal(nameInput(f, 'qty').value, '定额<件>');
    f.reset(); f.cancel('escape');
    assert(f.ctx.head.includes('定额&lt;件&gt;'));
    f.open(); f.reset(); f.ok();
    f = bom('A');
    assert(f.ctx.head.includes('原始用量'));
    assert(!f.ctx.head.includes('定额'));
} else {
    throw Error('unknown adapter');
}
