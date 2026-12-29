// Run the workbench renderers with the real per-order sheetData from Flask.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../app/static/js/pages/project-bom-workbench.js'), 'utf8');
const cutoff = source.indexOf('  const saved = init.draft?.cursor;');
assert.ok(cutoff > 0);
const [second, revised, empty] = JSON.parse(fs.readFileSync(0, 'utf8'));

function workbench(data) {
    const nodes = {
        '#sheetData': {textContent: JSON.stringify(data)},
        '#grid': {clientWidth: 1200, style: {setProperty() {}}, querySelector: () => null},
        '#dlg': {style: {}, showModal() { this.open = true; }, addEventListener() {}},
    };
    const document = {
        // Undo/redo buttons exist only when the edit menu has been opened.
        querySelector: s => /^\[data-a=(undo|redo)\]$/.test(s) ? null : (nodes[s] ??= {}),
        querySelectorAll: () => [],
        body: {insertAdjacentHTML() {}}, addEventListener() {},
    };
    const context = {document, window: {addEventListener() {}}, WMS: {}, crypto: require('node:crypto')};
    // Exercise the normal page functions without mounting the interactive spreadsheet.
    vm.runInNewContext(source.slice(0, cutoff) + `
        window.draw = (n, filter = '') => { tab = n; quick = filter; model(); titlebar(); if (n === 6) versions(); };
        window.action = action;
        window.editNote = () => {
            const r = state.rows[0];
            r.note = 'revision check';
            refreshEdit(r.code, r.code, 'note');
            review();
        };
        window.order = n => {
            tab = n; warehouse = String(init.warehouses[0][0]); measured = init.today;
            rowsVisible = [{id: 'selected', code: 'RETRY', short: 2, can: 2}];
            chosen.add('selected');
            orderDialog();
        };
    })();`, context);
    return {...context.window, html: s => nodes['#' + s].innerHTML};
}

if (process.argv[2] === 'edit') {
    const page = workbench(second);
    page.draw(0);
    page.editNote();
    assert.match(page.html('grid'), /revision check/);
    assert.match(page.html('dlg'), /确认保存新版/);
    assert.match(page.html('dlg'), /比较基准 V2/);
    assert.doesNotMatch(page.html('dlg'), /生效为\s*V\d+/);
    return;
}
assert.equal(process.argv[2], 'versions');
for (const [data, number] of [[second, 2], [revised, 3]]) {
    const page = workbench(data);
    page.draw(0, 'short');
    assert.ok(page.html('version').includes('V' + number + ' · 工作草稿'), page.html('version'));
    assert.ok(page.html('filters').includes('按生效 V' + number));
    page.draw(2);
    assert.ok(page.html('tabs').includes('生效版本 V' + number));
    for (const tab of [2, 4]) {
        page.order(tab);
        assert.ok(page.html('dlg').includes('生效版 V' + number));
    }
    page.draw(6);
    assert.ok(page.html('grid').includes('V' + number + ' · 生效版'));
    const last = data.versions.length - 1;
    page.action('restore:' + last);
    assert.ok(page.html('dlg').includes('从 V' + number + ' 生成工作稿'));
    page.action('diff:0');
    assert.ok(page.html('dlg').includes('比较基准 V' + number));
    if (number === 3) {
        assert.match(page.html('grid'), />V1</);
        assert.doesNotMatch(page.html('grid'), />V2/);
        assert.match(page.html('dlg'), /V1/);
    }
}
const first = workbench(empty);
first.draw(0, 'short');
assert.match(first.html('version'), /首次建表/);
assert.doesNotMatch(first.html('filters'), /V(?:0|undefined)/);
const stale = workbench({...revised, stale: true, draft: revised.versions[0]});
stale.draw(0);
assert.match(stale.html('version'), /旧草稿/);
assert.doesNotMatch(stale.html('version'), /V3/);
