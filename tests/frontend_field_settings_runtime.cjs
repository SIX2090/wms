'use strict';
// Minimal DOM adapter; every column controller, dialog handler and report renderer
// under test is loaded verbatim from the production files.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const root = process.argv[2];
const scenario = process.argv[3];
const app = fs.readFileSync(root + '/app/static/js/app.js', 'utf8');
const report = fs.readFileSync(root + '/app/templates/report_view.html', 'utf8');
const common = fs.readFileSync(root + '/app/static/js/field-settings.js', 'utf8');
const dynamicSource = app.slice(app.indexOf('function setupDynamicDetailColumnControls('), app.indexOf('function autoSetupResizableTables('));
function fn(text, name) {
    const start = text.indexOf('function ' + name + '(');
    assert(start >= 0, name);
    return text.slice(start, text.indexOf('\n}', start) + 2);
}
const helpers = ['escapeHtml', 'rememberWmsColumnDefaults'].filter(name => app.includes('function ' + name + '(')).map(name => fn(app, name)).join('\n');
const clean = value => JSON.parse(JSON.stringify(value));

function fixture(options = {}) {
    const store = options.store || new Map();
    const writes = [], listeners = {}, observers = [];
    let host;
    const keys = options.keys || ['quantity', 'memo', 'price'];
    let document;
    class Element {
        constructor(tag) {
            this.tagName = tag.toUpperCase(); this.nodeType = 1;
            this.children = []; this.childNodes = []; this.parentElement = null;
            this.dataset = {}; this.attrs = {}; this.handlers = {}; this.style = {};
            this.hidden = false; this.value = ''; this.disabled = false; this.tabIndex = 0; this.isConnected = true;
            this.classes = new Set();
            this.classList = {contains: key => this.classes.has(key), add: key => this.classes.add(key), remove: key => this.classes.delete(key), toggle: (key, value) => value ? this.classes.add(key) : this.classes.delete(key)};
        }
        get cells() { return this.children; }
        get firstElementChild() { return this.children[0] || null; }
        appendChild(node) {
            if (node.fragment) { [...node.children].forEach(child => this.appendChild(child)); return node; }
            if (node.parentElement) {
                if (document?.activeElement && node.contains(document.activeElement)) document.activeElement = null;
                const index = node.parentElement.children.indexOf(node);
                if (index >= 0) node.parentElement.children.splice(index, 1);
            }
            this.children.push(node); node.parentElement = this; return node;
        }
        set innerHTML(html) {
            this.children = []; this.childNodes = [];
            if (this.tagName === 'TH') this.childNodes = [{nodeType: 3, textContent: html.split('<')[0]}];
            if (this.tagName === 'TBODY') {
                for (const rowMatch of html.matchAll(/<tr>([\s\S]*?)<\/tr>/g)) {
                    const row = new Element('tr');
                    for (const cellMatch of rowMatch[1].matchAll(/<td data-column-key="([^"]+)">([\s\S]*?)<\/td>/g)) row.appendChild(cell(cellMatch[1], cellMatch[2]));
                    this.appendChild(row);
                }
            }
        }
        addEventListener(type, handler) { (this.handlers[type] ||= []).push(handler); }
        setAttribute(key, value) { this.attrs[key] = value; }
        getAttribute(key) { return this.attrs[key]; }
        getClientRects() { return this.hidden ? [] : [{}]; }
        focus() { document.activeElement = this; (this.handlers.focusin || []).forEach(handler => handler({target: this})); }
        click() { (this.handlers.click || []).forEach(handler => handler({target: this})); }
        closest() { return null; }
        contains(node) { return this === node || this.children.some(child => child.contains && child.contains(node)); }
        matches(selector) { return selector === 'tr' && this.tagName === 'TR'; }
        scrollIntoView() {}
    }
    function cell(key, text = key) {
        const result = new Element('th'); result.dataset.columnKey = key;
        result.childNodes = [{nodeType: 3, textContent: text}]; return result;
    }
    const header = new Element('tr'), body = new Element('tbody'), table = new Element('table');
    keys.forEach(key => header.appendChild(cell(key)));
    function addRow(rowKeys = keys) { const row = new Element('tr'); rowKeys.forEach(key => row.appendChild(cell(key))); body.appendChild(row); return row; }
    addRow();
    table.id = options.report ? 'reportTable' : 'details';
    if (options.columnContext) table.dataset.wmsColumnContext = options.columnContext;
    table.tHead = {rows: [header]}; table.tBodies = [body];
    Object.defineProperty(table, 'rows', {get: () => [header, ...body.children]});
    table.querySelector = selector => selector === 'thead tr' ? header : selector === 'tbody' ? body : selector.startsWith('thead th[') ? header.children.find(item => item.dataset.columnKey === selector.match(/="([^"]+)"/)[1]) : null;
    table.querySelectorAll = selector => selector === 'thead th[data-column-key]' ? header.children : selector === 'tbody tr, tfoot tr' ? body.children : selector.startsWith('[data-column-key=') ? table.rows.flatMap(row => row.children).filter(item => item.dataset.columnKey === selector.match(/="([^"]+)"/)[1]) : [];
    const controls = {}, closeButtons = [new Element('button'), new Element('button')];
    for (const key of ['search', 'ok', 'reset', 'locate']) controls[key] = new Element(key === 'search' ? 'input' : 'button');
    controls.moveBox = new Element('div');
    const moves = ['top', 'up', 'down', 'bottom'].map(direction => { const button = new Element('button'); button.dataset.fsMove = direction; return button; });
    const tabs = ['header', 'detail', 'footer'].map(name => { const tab = new Element('button'); tab.dataset.fsTab = name; return tab; });
    const panels = ['header', 'detail', 'footer'].map(name => { const panel = new Element('div'); panel.dataset.fsPanel = name; return panel; });
    const settingsBody = new Element('tbody'); settingsBody.querySelectorAll = () => settingsBody.children;
    function settingsRow() {
        const row = new Element('tr'), text = new Element('input'), checkbox = new Element('input');
        Object.defineProperty(row, 'innerHTML', {set(html) { row.children = Array.from({length: 4}, () => new Element('td')); checkbox.disabled = /type="checkbox"[^>]*\bdisabled/.test(html); }});
        row.querySelector = selector => selector.includes('checkbox') ? checkbox : text;
        return row;
    }
    function makeHost() {
        const result = new Element('div');
        result.querySelector = selector => selector === '[data-fs-body]' ? settingsBody : selector === '[data-fs-tab="detail"]' ? tabs[1] : selector === '.wms-field-settings__move' ? controls.moveBox : selector.startsWith('[data-fs-body] tr[data-key=') ? settingsBody.children.find(row => row.dataset.key === selector.match(/="([^"]+)"/)[1]) : selector.includes('tr.selected') ? settingsBody.children.find(row => row.classes.has('selected')) : controls[(selector.match(/^\[data-fs-(.+)\]$/) || [])[1]];
        result.querySelectorAll = selector => selector === '[data-fs-close]' ? closeButtons : selector === '[data-fs-tab]' ? tabs : selector === '[data-fs-panel]' ? panels : selector === '[data-fs-move]' ? moves : [];
        return result;
    }
    document = {
        body: new Element('body'), activeElement: null,
        querySelector: selector => selector === 'meta[name=wms-preference-actor]' && options.actor
            ? {content: options.actor[0], dataset: {role: options.actor[1]}}
            : null,
        querySelectorAll: selector => selector === 'table' ? [table] : [],
        getElementById: id => id === 'wms-detail-column-style' ? {} : id === table.id ? table : id === 'wmsFieldSettingsBackdrop' ? host || null : null,
        createElement: tag => tag === 'tr' ? settingsRow() : ['th', 'input'].includes(tag) ? new Element(tag) : (host = makeHost()),
        createDocumentFragment: () => Object.assign(new Element('fragment'), {fragment: true}),
        createTextNode: text => ({nodeType: 3, textContent: text}),
        addEventListener: (type, handler) => (listeners[type] ||= []).push(handler)
    };
    const ctx = {
        document, location: {pathname: '/isolated'}, CSS: {escape: value => value}, Node: {ELEMENT_NODE: 1}, console,
        localStorage: {
            getItem: key => store.has(key) ? store.get(key) : null,
            setItem(key, value) { writes.push({op: 'set', key, value}); store.set(key, value); },
            removeItem(key) { writes.push({op: 'remove', key}); store.delete(key); }
        },
        MutationObserver: class { constructor(handler) { this.handler = handler; } observe(target) { observers.push({handler: this.handler, target}); } }
    };
    ctx.window = ctx; vm.createContext(ctx); vm.runInContext(helpers + '\n' + dynamicSource + '\n' + common, ctx);
    const fieldKey = 'wms:field-settings:v3:/isolated:' + table.id;
    const scope = {querySelectorAll: () => [table]}, button = new Element('button');
    button.closest = selector => selector === 'button,a' ? button : selector === '.modal.show' || selector === '#wmsFieldSettingsBackdrop' ? null : scope;
    if (options.toolbar) {
        button.textContent = '栏目设置';
        button.setAttribute('data-field-settings-table', table.id);
        // The toolbar sits outside the table card; generic scope lookup cannot find it.
        scope.querySelectorAll = () => [];
    }
    const initialize = () => (listeners.DOMContentLoaded || []).forEach(handler => handler());
    const order = () => header.children.map(item => item.dataset.columnKey);
    const bodyOrder = () => body.children[0].children.map(item => item.dataset.columnKey);
    const labels = () => Object.fromEntries(header.children.map(item => [item.dataset.columnKey, item.childNodes[0]?.textContent]));
    const open = () => ctx.WmsFieldSettings.open(button);
    const reset = () => controls.reset.click();
    const ok = () => controls.ok.click();
    const cancel = type => type === 'escape' ? (listeners.keydown || []).forEach(handler => handler({key: 'Escape', preventDefault() {}, stopImmediatePropagation() {}})) : type === 'backdrop' ? host.handlers.click.forEach(handler => handler({target: host})) : closeButtons[1].click();
    const rowOf = key => settingsBody.children.find(row => row.dataset.key === key);
    function rename(key, value) { const input = rowOf(key).querySelector('input[type=text]'); input.value = value; input.handlers.input.forEach(handler => handler.call(input)); }
    function move(key, direction) { rowOf(key).click(); moves.find(button => button.dataset.fsMove === direction).click(); }
    const dynamic = () => ctx.setupDynamicDetailColumnControls({tableSelector: table, orderKey: 'own-order', widthKey: 'own-width', lockedColumns: options.locked || []});
    function flush(added = []) { for (const observer of observers) observer.handler([{type: 'childList', addedNodes: added}]); }
    const clickToolbar = () => (listeners.click || []).forEach(handler => handler({target: button, preventDefault() {}, stopImmediatePropagation() {}}));
    return {ctx, store, writes, table, header, body, controls, fieldKey, initialize, order, bodyOrder, labels, open, reset, ok, cancel, rename, move, dynamic, flush, addRow, cell, rowOf, clickToolbar, button};
}

function run() {
    if (scenario === 'external-layout-adapter-transaction') {
        const f=fixture();
        const state={writes:[], options:{frozen:true}};
        const config={
            columns:[{key:'quantity',defaultLabel:'数量',locked:true},{key:'memo',defaultLabel:'备注'},{key:'price',defaultLabel:'单价'}],
            allowOrder:false,
            current:{order:['quantity','memo','price'],hidden:['memo','quantity'],options:{frozen:false}},
            defaults:{hidden:['price'],options:{frozen:true}},
            apply(next,intent) {state.writes.push({next:clean(next),intent:clean(intent)});}
        };
        const open=()=>f.ctx.WmsFieldSettings.openAdapter(f.button,config);
        open();
        assert.equal(f.rowOf('quantity').querySelector('input[type=checkbox]').disabled,true);
        assert.equal(f.rowOf('quantity').querySelector('input[type=checkbox]').checked,true);
        assert.equal(f.rowOf('memo').querySelector('input[type=text]').disabled,true);
        f.reset(); f.cancel('escape'); assert.equal(state.writes.length,0);
        open(); f.ok(); assert.equal(state.writes.length,0);
        open(); f.reset(); f.ok();
        assert.deepEqual(state.writes[0].next.hidden,['price']);
        assert.deepEqual(state.writes[0].intent.options,{frozen:true});
        assert.equal(state.writes[0].intent.reset,true);
        return;
    }

    if (scenario === 'explicit-report-preserves-unavailable-columns') {
        const store = new Map();
        const make = keys => fixture({report:true, toolbar:true, actor:['100','finance'], columnContext:'report', store, keys});
        const on = make();
        on.initialize();
        on.open();
        on.rename('price','saved price title');
        const checkbox = on.rowOf('price').querySelector('input[type=checkbox]');
        checkbox.checked = false;
        checkbox.handlers.change.forEach(handler => handler.call(checkbox));
        on.move('price','top');
        on.ok();

        const off = make(['quantity','memo']);
        off.initialize();
        off.open();
        assert.equal(off.rowOf('price'),undefined,'unavailable columns remain outside the picker');
        off.rename('memo','saved memo title');
        off.ok();

        const restored = make();
        restored.initialize();
        restored.open();
        assert.equal(restored.order()[0],'price');
        assert.equal(restored.labels().price,'saved price title');
        assert.equal(restored.labels().memo,'saved memo title');
        assert.equal(restored.rowOf('price').querySelector('input[type=checkbox]').checked,false);
        return;
    }
    if (scenario === 'explicit-report-actor-isolation') {
        const store = new Map();
        const make = (actor, keys) => fixture({report:true, toolbar:true, columnContext:'report', actor, store, keys});
        const own = make(['100','finance']);
        const original = JSON.stringify({order:['quantity','memo','price'],hidden:[],labels:{memo:'legacy'}});
        store.set(own.fieldKey, original);
        own.initialize();
        assert.equal(own.labels().memo, 'legacy');
        own.open(); own.ok();
        assert.equal(own.writes.length, 0, 'open/confirm without edits does not write');
        own.open(); own.rename('memo','finance-only'); own.ok();
        const financeKey = 'wms:personal-layout:' + JSON.stringify(['100','finance',own.fieldKey]);
        assert.equal(JSON.parse(store.get(financeKey)).labels.memo,'finance-only');
        assert.equal(store.get(own.fieldKey),original);
        for (const actor of [['100','readonly'],['101','finance']]) {
            const read = make(actor, ['quantity','memo']);
            read.initialize();
            assert.equal(read.labels().memo,'legacy');
            read.open();
            assert.equal(read.rowOf('price'), undefined, 'missing server-rendered columns do not reappear');
            read.rename('memo','discard');read.cancel('escape');
            assert.equal(read.writes.length,0);
            read.open();read.rename('memo','private');read.ok();
            const key = 'wms:personal-layout:' + JSON.stringify([actor[0],actor[1],read.fieldKey]);
            assert.equal(JSON.parse(store.get(key)).labels.memo,'private');
        }
        assert.equal(JSON.parse(store.get(financeKey)).labels.memo,'finance-only');
        assert.equal(store.get(own.fieldKey),original);
        return;
    }
    if (scenario === 'sheet-absent-price') {
        const source = fs.readFileSync(root + '/app/static/js/document-sheet.js', 'utf8');
        const start = source.indexOf('    function preferences(');
        const end = source.indexOf('\n    }', start);
        assert(start >= 0 && end > start);
        const store = new Map();
        const shared = 'wms:sheet:fields:in_order:采购入库';
        function page(keys) {
            const f = fixture({keys, store});
            f.table.dataset.sheetColumns = 'in_order:采购入库';
            const fields = {quantity:'数量', memo:'备注', price:'单价'};
            for (const th of f.header.cells) th.dataset.sheetColumn = fields[th.dataset.columnKey];
            vm.runInContext(source.slice(start, end + 6) + '\nwindow.WmsSheet = {preferences};', f.ctx);
            f.initialize(); f.open();
            return f;
        }
        const on = page(['quantity','memo','price']);
        on.rename('price','旧单价'); on.move('price','top'); on.ok();
        const off = page(['quantity','memo']);
        assert.equal(off.rowOf('price'), undefined);
        off.rename('memo','只改备注'); off.ok();
        assert.deepEqual(JSON.parse(store.get(shared)).order, ['单价','数量','备注']);
        assert.deepEqual(JSON.parse(store.get(off.fieldKey)).order, ['price','quantity','memo']);
        const restored = page(['quantity','memo','price']);
        assert.deepEqual(restored.order(), ['price','quantity','memo']);
        assert.equal(restored.labels().price, '旧单价');
        assert.equal(restored.labels().memo, '只改备注');
        return;
    }
    if (scenario === 'quantity-only-dialog') {
        const keys = ['quantity', 'price', 'amount', 'brand', 'memo'];
        const f = fixture({keys});
        f.table.dataset.quantityOnly = '1';
        f.table.dataset.hideSalesBrand = '';
        f.store.set(f.fieldKey, JSON.stringify({order:keys, hidden:['price'], labels:{price:'旧单价', memo:'旧备注'}}));
        f.initialize(); f.open();
        for (const key of ['price', 'amount', 'brand']) assert.equal(f.rowOf(key), undefined, key);
        f.move('memo', 'up'); f.ok();
        assert.deepEqual(f.order(), ['memo', 'price', 'amount', 'brand', 'quantity']);
        assert.deepEqual(f.bodyOrder(), f.order());
        f.open(); f.reset(); f.ok();
        const on = fixture({keys, store:f.store});
        on.initialize(); on.open();
        assert.deepEqual(on.order(), keys);
        assert.equal(on.labels().memo, 'memo');
        assert.equal(on.labels().price, '旧单价');
        assert.equal(on.rowOf('price').querySelector('input[type=checkbox]').checked, false);
        assert(on.rowOf('amount') && on.rowOf('brand'));
        return;
    }
    if (scenario === 'warehouse-list-layout') {
        const store = new Map();
        function page(scope, actor = ['21','warehouse']) {
            const f = fixture({store, actor, columnContext:'list'});
            f.table.dataset.wmsLayoutScope = scope;
            const query = f.ctx.document.querySelector;
            f.ctx.document.querySelector = s => s === 'form[data-wms-query-presets]' ? {} : query(s);
            vm.runInContext(fn(app,'wmsPreferenceStorageKey'), f.ctx);
            f.initialize(); f.open();
            return f;
        }
        const oldKey = 'wms:personal-layout:' + JSON.stringify(['21','warehouse','wms:field-settings:v3:/isolated:details']);
        const oldValue = JSON.stringify({order:['memo','quantity','price'], hidden:[], labels:{memo:'原备注'}});
        store.set(oldKey, oldValue);
        const a = page('outOrderTable:领料单:1');
        assert.equal(a.labels().memo, '原备注');
        assert.equal(a.writes.length, 0);
        a.rename('memo','一仓领料'); a.ok();
        assert.equal(store.get(oldKey), oldValue);
        assert.equal(page('outOrderTable:领料单:2').labels().memo, '原备注');
        assert.equal(page('outOrderTable:销售出库:1').labels().memo, '原备注');
        assert.equal(page('inOrderTable:采购入库:1').labels().memo, '原备注');
        assert.equal(page('outOrderTable:领料单:1',['21','finance']).labels().memo, 'memo');
        assert.equal(page('outOrderTable:领料单:1',['22','warehouse']).labels().memo, 'memo');
        const dragged = page('outOrderTable:领料单:1');
        dragged.cancel();
        dragged.header.appendChild(dragged.header.children[0]);
        assert.equal(dragged.ctx.WmsFieldSettings.saveListOrder(dragged.table), true);
        dragged.flush();
        const a2 = page('outOrderTable:领料单:1');
        assert.deepEqual(a2.order(), ['quantity','price','memo']);
        assert.deepEqual(a2.bodyOrder(), a2.order());
        assert.deepEqual(page('outOrderTable:领料单:2').order(), ['memo','quantity','price']);
        assert.equal(a2.labels().memo,'一仓领料');
        a2.reset(); a2.ok();
        assert.equal(page('outOrderTable:领料单:1').labels().memo,'memo');
        assert.equal(store.get(oldKey), oldValue);
        return;
    }
    if (scenario === 'column-order-keeps-active-input') {
        const f = fixture();
        const controller = f.dynamic();
        controller.setOrder(['memo', 'quantity', 'price']);
        const input = f.ctx.document.createElement('input');
        f.body.children[0].children[0].appendChild(input);
        input.focus();
        const newRow = f.addRow();
        controller.applyOrder();
        assert(f.ctx.document.activeElement === input, 'adding a row keeps focus in the existing material input');
        assert.deepEqual(newRow.children.map(cell => cell.dataset.columnKey), ['memo', 'quantity', 'price']);
        return;
    }
    if (scenario.startsWith('business-profile-')) {
        const g = fixture();
        const legacy = JSON.stringify({order:['price','memo','quantity'],hidden:['quantity'],labels:{memo:'采购备注'}});
        g.store.set(g.fieldKey, legacy);
        g.table.dataset.fieldSettingsKey = 'finished-goods-detail';
        if (scenario.endsWith('dynamic-first')) { g.dynamic(); g.initialize(); }
        else { g.initialize(); g.dynamic(); }
        assert.deepEqual(g.order(), ['quantity','memo','price'], 'a product profile ignores the old purchase order');
        g.open(); g.rename('memo','生产备注'); g.ok(); g.flush();
        assert.equal(g.store.get(g.fieldKey), legacy, 'keep other receipt preferences unchanged');
        const saved = JSON.parse(g.store.get('wms:field-settings:v3:finished-goods-detail'));
        assert.equal(saved.labels.memo, '生产备注');
        assert.deepEqual(saved.hidden, []);
        return;
    }
    if (scenario === 'toolbar-column-settings') {
        const f = fixture({toolbar: true});
        f.initialize(); f.clickToolbar();
        assert(f.rowOf('memo'), 'toolbar must open the actual column dialog');
        f.rename('memo', '盘点备注'); f.move('memo', 'top');
        const checkbox = f.rowOf('price').querySelector('input[type=checkbox]');
        checkbox.checked = false; checkbox.handlers.change.forEach(handler => handler.call(checkbox));
        f.ok(); f.flush();
        const reload = fixture({toolbar: true, store: f.store});
        reload.initialize(); reload.clickToolbar();
        assert.equal(reload.labels().memo, '盘点备注');
        assert.deepEqual(reload.order(), ['memo', 'quantity', 'price']);
        assert.equal(reload.rowOf('price').querySelector('input[type=checkbox]').checked, false);
        reload.reset(); reload.ok(); reload.flush();
        assert.deepEqual(reload.order(), ['quantity', 'memo', 'price']);
        assert.equal(reload.labels().memo, 'memo');
        assert.deepEqual(JSON.parse(reload.store.get(reload.fieldKey)).hidden, []);
        return;
    }
    if (scenario.startsWith('business-columns-')) {
        const keys = ['row_no', 'material_code', 'quantity', 'contract_no', 'project_name', 'new_business_field', 'actions'];
        const dynamic = scenario.includes('dynamic');
        const options = {keys, report: scenario.includes('report'), locked: ['row_no', 'actions']};
        const g = fixture(options);
        if (dynamic) g.dynamic();
        g.initialize(); g.open();
        for (const key of keys.slice(1, -1)) {
            const checkbox = g.rowOf(key).querySelector('input[type=checkbox]');
            assert.equal(checkbox.disabled, false, key + ' must allow hiding');
            checkbox.checked = false;
            checkbox.handlers.change.forEach(handler => handler.call(checkbox));
        }
        assert.equal(g.rowOf('row_no').querySelector('input[type=checkbox]').disabled, true);
        assert.equal(g.rowOf('actions').querySelector('input[type=checkbox]').disabled, true);
        g.move('project_name', 'up'); g.move('project_name', 'up');
        g.move('contract_no', 'down');
        const expected = ['row_no', 'material_code', 'project_name', 'quantity', 'new_business_field', 'contract_no', 'actions'];
        g.ok(); g.flush();
        assert.deepEqual(g.order(), expected); assert.deepEqual(g.bodyOrder(), expected);
        const saved = JSON.parse(g.store.get(g.fieldKey));
        assert.deepEqual(saved.hidden.sort(), keys.slice(1, -1).sort());
        const reload = fixture({...options, store: g.store});
        if (dynamic) reload.dynamic();
        reload.initialize(); reload.open();
        assert.deepEqual(reload.order(), expected);
        for (const key of saved.hidden) {
            assert(reload.header.children.find(cell => cell.dataset.columnKey === key).classes.has('wms-field-column-hidden'));
            assert.equal(reload.rowOf(key).querySelector('input[type=checkbox]').checked, false);
        }
        const later = reload.cell('later_added_field', 'later_added_field');
        reload.header.appendChild(later); reload.addRow([...expected, 'later_added_field']); reload.flush();
        reload.open();
        let added = reload.rowOf('later_added_field').querySelector('input[type=checkbox]');
        assert.equal(added.disabled, false); assert.equal(added.checked, true);
        reload.move('later_added_field', 'up');
        added = reload.rowOf('later_added_field').querySelector('input[type=checkbox]');
        added.checked = false; added.handlers.change.forEach(handler => handler.call(added));
        reload.ok(); reload.flush();
        assert(JSON.parse(reload.store.get(reload.fieldKey)).hidden.includes('later_added_field'));
        reload.open(); reload.reset(); reload.ok();
        assert.deepEqual(JSON.parse(reload.store.get(reload.fieldKey)).hidden, []);
        return;
    }
    const defaults = ['quantity', 'memo', 'price'];
    const sharedOrder = ['memo', 'price', 'quantity'];
    const ownOrder = ['price', 'quantity', 'memo'];
    const initial = {order: sharedOrder, hidden: ['memo'], labels: {memo: 'custom-memo'}};
    const widthBytes = '{"quantity":125,"memo":222,"price":88}';
    const f = fixture();
    f.store.set(f.fieldKey, JSON.stringify(initial));
    if (scenario.startsWith('plain-')) {
        f.initialize(); f.open();
        if (scenario === 'plain-move-ok') { f.move('quantity', 'top'); f.ok(); assert.deepEqual(f.order(), defaults); return; }
        if (scenario === 'plain-edit-cancel') { f.rename('memo', 'edited'); f.cancel('button'); assert.deepEqual(f.labels().memo, 'custom-memo'); return; }
        const before = f.store.get(f.fieldKey); f.reset();
        assert.equal(f.store.get(f.fieldKey), before, 'reset is draft-only');
        assert.deepEqual(f.order(), sharedOrder, 'reset cannot apply before OK');
        if (scenario.endsWith('-ok')) { f.ok(); f.flush(); assert.deepEqual(f.order(), defaults); assert.deepEqual(f.bodyOrder(), defaults); assert.equal(f.labels().memo, 'memo'); f.open(); f.reset(); f.ok(); assert.deepEqual(f.order(), defaults); }
        else { f.cancel(scenario.split('-').at(-1)); f.flush(); assert.equal(f.store.get(f.fieldKey), before); assert.deepEqual(f.order(), sharedOrder); assert.equal(f.labels().memo, 'custom-memo'); f.open(); f.ok(); assert.equal(f.store.get(f.fieldKey), before); }
        return;
    }
    if (scenario.startsWith('dynamic-')) {
        const commonFirst = scenario.includes('common-first');
        const hasOwn = scenario.includes('-own-');
        const malformed = scenario.includes('-malformed-');
        f.store.set('own-width', widthBytes);
        if (hasOwn) f.store.set('own-order', JSON.stringify(ownOrder));
        if (malformed) f.store.set('own-order', '{broken-json');
        let controller;
        if (commonFirst) { f.initialize(); controller = f.dynamic(); }
        else { controller = f.dynamic(); f.initialize(); }
        assert.deepEqual(f.order(), hasOwn ? ownOrder : sharedOrder, 'initial ordering honors own key or shared fallback in either startup order');
        const initialBytes = f.store.get(f.fieldKey), ownBytes = f.store.get('own-order');
        if (scenario.includes('-native-')) {
            controller.reset(); assert.deepEqual(f.order(), defaults); assert.equal(f.store.has('own-width'), false);
            const reload = fixture({store: f.store}); reload.dynamic(); reload.initialize(); assert.deepEqual(reload.order(), defaults, 'native reset survives reload despite retained common preference'); assert.equal(reload.store.has('own-width'), false); return;
        }
        if (scenario.includes('-drag-name-')) {
            controller.setOrder(ownOrder); f.open(); f.rename('memo', 'renamed-after-drag'); const count = f.writes.length; f.ok();
            assert.deepEqual(f.order(), ownOrder); assert.equal(f.labels().memo, 'renamed-after-drag'); assert(f.writes.slice(count).every(write => write.key !== 'own-order'), 'name-only OK cannot persist a stale order'); assert.equal(f.store.get('own-width'), widthBytes); return;
        }
        f.open();
        if (scenario.includes('-move-')) { f.move('quantity', 'top'); f.move('price', 'bottom'); } else f.reset();
        if (scenario.includes('-cancel-')) { f.cancel('button'); assert.equal(f.store.get(f.fieldKey), initialBytes); assert.equal(f.store.get('own-order'), ownBytes); }
        else { f.ok(); assert.deepEqual(f.order(), defaults); assert.deepEqual(f.bodyOrder(), defaults); assert.deepEqual(JSON.parse(f.store.get('own-order')), defaults); f.flush(); controller.applyOrder(); assert.deepEqual(f.order(), defaults); const reload = fixture({store: f.store}); reload.dynamic(); reload.initialize(); assert.deepEqual(reload.order(), defaults); }
        assert.equal(f.store.get('own-width'), widthBytes);
        assert.equal(f.header.children.find(item => item.dataset.columnKey === 'quantity').style.width, '125px');
        return;
    }
    if (scenario.startsWith('report-')) {
        const g = fixture({report: true, keys: []});
        Object.assign(g.ctx, {tableHeaderRow: g.header, tableBody: g.body, currentColumns: [], currentRows: [], currentSortField: '', currentSortOrder: 'asc', reportType: 'ledger', STATUS_LABELS: {}, STATUS_BADGES: {}, loadData() {}});
        const code = ['formatValue', 'renderTable', 'refreshReportMobileCards', 'applyReportFieldSettings', '_defaultLedgerColumns'].map(name => fn(report, name)).join('\n');
        vm.runInContext(code, g.ctx);
        const columns = clean(g.ctx._defaultLedgerColumns()), originalOrder = columns.map(column => column.field);
        g.store.set(g.fieldKey, JSON.stringify({order: [...originalOrder].reverse(), hidden: ['remark'], labels: {remark: 'custom-remark'}}));
        const rows = scenario.includes('-empty-') ? [] : [Object.fromEntries(columns.map(column => [column.field, column.type === 'number' ? 3 : column.field]))];
        if (scenario.includes('-common-first-')) g.initialize();
        g.ctx.renderTable(columns, rows);
        if (!scenario.includes('-common-first-')) g.initialize();
        if (scenario.includes('-new-column-')) { columns.push({field: 'new_column', title: 'new-column-label'}); g.ctx.renderTable(columns, rows); }
        g.open(); g.reset(); g.ok();
        assert.deepEqual(g.order(), columns.map(column => column.field));
        assert.equal(g.labels().remark.trim(), columns.find(column => column.field === 'remark').title);
        if (scenario.includes('-new-column-')) assert.equal(g.labels().new_column.trim(), 'new-column-label');
        g.ctx.renderTable(columns, rows); g.flush(); assert.deepEqual(g.order(), columns.map(column => column.field));
        return;
    }
    if (scenario === 'new-column-observer') {
        f.initialize(); f.open(); f.reset(); f.ok();
        f.header.appendChild(f.cell('new_column', 'new-column-label'));
        const added = f.addRow([...defaults, 'new_column']); f.flush([added]);
        f.open(); f.reset(); f.ok(); f.flush(); assert.deepEqual(f.order(), [...defaults, 'new_column']); assert.equal(f.labels().new_column, 'new-column-label'); return;
    }
    throw Error('Unknown scenario ' + scenario);
}
run();
