const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const page = process.argv[2];
const read = name => fs.readFileSync(path.resolve(__dirname, '..', name), 'utf8');
const template = read('app/templates/' + page + '.html');
const selectors = page === 'sales_order_edit' && /{%\s*extends\s+"sales_order_add\.html"\s*%}/.test(template)
    ? read('app/templates/sales_order_add.html') : template;
const listen = () => ({
    listeners: {},
    addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); },
    emit(type, event = {}) { for (const handler of this.listeners[type] || []) handler.call(this, event); },
});
const channels = [];
class BroadcastChannel {
    constructor(name) { this.name = name; channels.push(this); }
    emit(type, event) { if (this['on' + type]) this['on' + type](event); }
}
const encode = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
const flush = async () => { for (let i = 0; i < 4; i++) await new Promise(setImmediate); };
const nameByUrl = {
    '/api/customers': {label: 'XC - 新客户', changed: {id: 9, code: 'XC', name: '新客户'}},
    '/warehouse/api/list': {label: '新仓库', changed: {id: 9, name: '新仓库'}},
    '/api/employees': {label: '新员工 - 经办', changed: {id: 9, name: '新员工', position: '经办'}},
    '/api/suppliers': {label: '新供应商', changed: {id: 9, name: '新供应商', code: 'XS'}},
};
const old = {id: 1, code: 'OLD', name: '旧资料'};
const server = {};
let requests = [];
const document = listen();
const ctx = {...listen(), document, BroadcastChannel, escapeHtml: encode, Event: class {}, console, setTimeout, clearTimeout,
    WMS: {api: {getRaw(url) {
        requests.push(url);
        const items = server[url] || [old];
        if (url === '/warehouse/api/list') return Promise.resolve({warehouses: items});
        if (url === '/api/employees') return Promise.resolve({status: 'success', data: {items}});
        return Promise.resolve(items);
    }}, positionDropdown() {}},
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(read('app/static/js/list-cache.js'), ctx);
vm.runInContext(read('app/static/js/select-refresh.js'), ctx);

function declaration(name) {
    const start = template.indexOf('function ' + name + '(');
    assert(start >= 0, name);
    return template.slice(start, template.indexOf('\n}', start) + 2);
}

async function testSelects() {
    const config = page === 'in_order_add'
        ? {'customer_id': ['/api/customers', 'customer_updated', '新客户'], 'warehouse_id': ['/warehouse/api/list', 'warehouse_updated']}
        : {'customer_id': ['/api/customers', 'customer_updated'], 'warehouse_id': ['/warehouse/api/list', 'warehouse_updated'],
           'salesperson_id': ['/api/employees', 'employee_updated']};
    const fields = Object.fromEntries([...selectors.matchAll(/<select ([^>]+)>/g)].flatMap(match => {
        const name = match[1].match(/name="([^"]+)"/)?.[1];
        if (!config[name]) return [];
        const marker = match[1].match(/data-master-options="([^"]+)"/)?.[1];
        const options = [{value: '', textContent: '请选择'}, {value: '1', textContent: '旧资料'}];
        const field = {...listen(), value: '1', options, marker, isConnected: true,
            dataset: {masterOptions: marker, masterCaption: match[1].match(/data-master-caption="([^"]+)"/)?.[1]},
            hasAttribute(name) { return name === 'data-master-active-only' && /\bdata-master-active-only\b/.test(match[1]); },
            dispatchEvent() { throw new Error('refresh silently changed the operator selection'); }};
        Object.defineProperty(field, 'innerHTML', {
            get() { return this.html; },
            set(h) {
                this.html = h;
                this.options = [...h.matchAll(/<option value="([^"]*)"([^>]*)>([^<]*)<\/option>/g)]
                    .map(m => ({value: m[1], textContent: m[3], disabled: /\bdisabled\b/.test(m[2]), selected: /\bselected\b/.test(m[2])}));
                this.value = this.options.find(option => option.selected)?.value || '';
            },
        });
        return [[name, field]];
    }));
    document.querySelectorAll = selector => selector === '[data-master-options]' ?
        Object.values(fields).filter(field => field.marker) : [];
    document.emit('DOMContentLoaded');
    for (const [name, [url, update, label]] of Object.entries(config)) {
        const field = fields[name];
        server[url] = [old, nameByUrl[url].changed];
        field.emit('focus');
        await flush();
        assert(requests.includes(url), 'opening missing master lookup on ' + page + '/' + name);
        assert(field.innerHTML.includes(label || nameByUrl[url].label), 'latest master option missing');
        assert.equal(field.value, '1');
        // Removed/inactive selected master must stay visible until the operator chooses a replacement.
        server[url] = [{...nameByUrl[url].changed, name: '重命名'}];
        for (const channel of channels) channel.emit('message', {data: {type: update}});
        await flush();
        assert(field.innerHTML.includes('重命名'));
        assert.equal(field.value, '1');
        assert(field.options.some(option => option.value === '1' && option.textContent.includes('旧资料')));
        if (field.hasAttribute('data-master-active-only')) {
            assert(field.options.find(option => option.value === '1').disabled, 'an inactive selected warehouse requires reselection');
        }
    }
}

async function testSuppliers() {
    const input = {...listen(), value: '', isConnected: true};
    const id = {value: ''};
    const dropdown = {...listen(), style: {display: 'none'}, querySelectorAll: () => []};
    const button = listen();
    const row = {isConnected: true, querySelector: selector => ({
        '.supplier-name': input, '.supplier-id': id, '.supplier-dropdown': dropdown, '.supplier-select-btn': button,
    })[selector]};
    document.activeElement = input;
    document.getElementById = id => ({supplierName: input, supplierDropdown: dropdown, supplierId: fieldId})[id];
    const fieldId = id;
    vm.runInContext("const suppliers = [{id:1,name:'旧供应商'}]; let activeSupplierDropdown = null;", ctx);
    const names = page === 'purchase_order_add'
        ? ['supplierSearchText', 'findSupplierByName', 'setSupplier', 'hideSupplierDropdown', 'showSupplierDropdown', 'setupSupplierInput']
        : ['bindSupplierInput', 'showSupplierDropdown'];
    for (const name of names) vm.runInContext(declaration(name), ctx);
    if (page === 'purchase_order_add') ctx.setupSupplierInput();
    else ctx.bindSupplierInput(row);
    // Keep the field focused while the other operator creates the supplier.
    input.emit('focus');
    await flush();
    requests = [];
    server['/api/suppliers'] = [old, nameByUrl['/api/suppliers'].changed];
    input.value = '新';
    input.emit('input');
    input.value = '新供应商';
    input.emit('input');
    await new Promise(resolve => setTimeout(resolve, 250));
    await flush();
    assert.deepEqual(requests, ['/api/suppliers'], 'one fresh lookup is required after typing in the still-focused field');
    assert(dropdown.innerHTML.includes('新供应商'), String(dropdown.innerHTML));
    assert.equal(input.value, '新供应商');
    assert.equal(String(id.value), '9');
}

(page.startsWith('purchase_') ? testSuppliers() : testSelects())
    .then(() => process.stdout.write('ok\n'))
    .catch(error => { console.error(error); process.exitCode = 1; });
