'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const grid = require(path.join(ROOT, 'app/static/js/document-grid-clipboard.js'));

function runPureTests() {
    // 1. TSV 解析与序列化（含 BOM、引号、换行、制表符、前导零）
    const sample = [['001-A', '配电"柜', '一行\n二行', '台', '1'], ['002', '柜', '带\t制表符', '台', '2']];
    assert.deepEqual(grid.parseTsv('\uFEFF' + grid.toTsv(sample) + '\r\n'), sample);
    assert.throws(() => grid.parseTsv('"unclosed'), /引号未闭合/);
    assert.throws(() => grid.parseTsv('   \n\t\n'), /剪贴板为空/);
    assert.throws(() => grid.parseTsv(Array(1001).fill('a').join('\n')), /最多粘贴 1000 行/);

    const large = {
        maxTotalRows: 5000, startRowIndex: 0, startColIndex: 0,
        visibleColumns: [{key: 'material_code', label: '物料编码'}],
        text: ['物料编码', ...Array.from({length: 5000}, (_, i) => String(100000 + i))].join('\n')
    };
    // 用各页面实际传给共用表格的行数限制，防止盘点放宽误影响同模板的其他单据。
    function pageLimit(file, docType) {
        const source = require('node:fs').readFileSync(path.join(ROOT, file), 'utf8');
        const option = source.split('WMS.DocumentGrid.attach({')[1].match(/maxPasteRows:\s*([^,\n]+)/);
        return option ? require('node:vm').runInNewContext(option[1], {docType, WMS: {DocumentGrid: grid}}) : grid.MAX_PASTE_ROWS;
    }
    const form = 'app/templates/document_table_form.html';
    for (const limit of [pageLimit('app/static/js/pages/opening-stock.js'), pageLimit(form, 'check')]) {
        assert.equal(limit, 5000);
        assert.equal(grid.planMatrixPaste({...large, maxTotalRows: limit}).patches.length, 5000);
        assert.equal(grid.planMatrixPaste({...large, maxTotalRows: limit, text: large.text + '\n105000'}).ok, false);
    }
    for (const type of ['transfer', 'requisition', 'bom']) assert.equal(pageLimit(form, type), 1000);
    const planned = grid.planMatrixPaste(large);
    assert.equal(planned.patches.length, 5000);
    assert.equal(planned.patches[4999].cells[0].value, '104999');
    assert.equal(grid.planMatrixPaste({...large, startRowIndex: 1}).ok, false);

    // 2. 脏数字清洗与四档校验
    assert.equal(grid.cleanNumericText(' ￥1,200.50 '), '1200.50');
    assert.equal(grid.cleanNumericText('１００.５'), '100.5');
    assert.equal(grid.cleanNumericText('.5'), '0.5');
    assert.deepEqual(grid.validateNumber('¥1,200.50', 'positive'), { ok: true, value: '1200.50' });
    assert.equal(grid.validateNumber('0', 'positive').ok, false);
    assert.equal(grid.validateNumber('0', 'nonnegative').ok, true);
    assert.deepEqual(grid.validateNumber('', 'stocktake_nullable'), { ok: true, value: '' });
    assert.deepEqual(grid.validateNumber('0', 'stocktake_nullable'), { ok: true, value: '0' });
    assert.equal(grid.validateNumber('-5.5', 'nonzero_signed').ok, true);
    assert.equal(grid.validateNumber('0', 'nonzero_signed').ok, false);
    assert.equal(grid.validateNumber('1.234', 'positive').ok, false);
    // 期初库存 4 位小数规则
    assert.deepEqual(grid.validateNumber('12.3456', 'nonnegative', 4), { ok: true, value: '12.3456' });
    assert.equal(grid.validateNumber('12.34567', 'nonnegative', 4).ok, false);

    // 2b. 销售订单税率清洗（支持 0~1 小数与百分比自动转换）
    assert.deepEqual(grid.cleanTaxRateText('13%'), { ok: true, value: '0.13' });
    assert.deepEqual(grid.cleanTaxRateText('6.5％'), { ok: true, value: '0.065' });
    assert.deepEqual(grid.cleanTaxRateText('0.13'), { ok: true, value: '0.13' });
    assert.deepEqual(grid.cleanTaxRateText('0%'), { ok: true, value: '0' });
    assert.deepEqual(grid.cleanTaxRateText(''), { ok: true, value: '' });
    assert.equal(grid.cleanTaxRateText('13').ok, false);
    assert.equal(grid.cleanTaxRateText('150%').ok, false);
    assert.equal(grid.cleanTaxRateText('-0.1').ok, false);

    // 3. 日期与布尔清洗
    assert.deepEqual(grid.cleanDateText('2026/6/1'), { ok: true, value: '2026-06-01' });
    assert.deepEqual(grid.cleanDateText('2026.12.06'), { ok: true, value: '2026-12-06' });
    assert.equal(grid.cleanDateText('2026-02-31').ok, false);
    assert.deepEqual(grid.cleanBooleanText('客供'), { ok: true, value: true });
    assert.deepEqual(grid.cleanBooleanText('否'), { ok: true, value: false });

    // 4. 安全四则算式解析（防注入 & 除零）
    assert.equal(grid.evaluateSimpleFormula('=24*15'), '360');
    assert.equal(grid.evaluateSimpleFormula('=(10 + 2.5) * 4 / 2'), '25');
    assert.equal(grid.evaluateSimpleFormula('＝１０×３＋２.５'), '32.5');
    assert.equal(grid.evaluateSimpleFormula('=10/0'), null);
    assert.equal(grid.evaluateSimpleFormula('=process.exit(1)'), null);
    assert.equal(grid.evaluateSimpleFormula('=alert(1)'), null);
    assert.equal(grid.evaluateSimpleFormula('10+5'), null);

    // 5. 序号递增与精确求和（无浮点尾差）
    assert.equal(grid.incrementSeriesValue('PA03-01', 2), 'PA03-03');
    assert.equal(grid.incrementSeriesValue('009', 1), '010');
    assert.equal(grid.incrementSeriesValue('纯文字', 3), '纯文字');
    const summary = grid.summarizeNumericValues(['0.1', '0.2', '¥1,000.30', '非数字']);
    assert.equal(summary.count, 3);
    assert.equal(summary.sum, '1000.6');

    // 6. 跨单整行粘贴自动跳过只读列 + 首行表头跳过 + 算式求值 + 脏格式清洗
    const cols = [
        { key: 'material_code', label: '物料编码' },
        { key: 'material_name', label: '物料名称', readonly: true },
        { key: 'spec', label: '规格', readonly: true },
        { key: 'quantity', label: '数量', type: 'number', numberRule: 'positive', allowFormula: true },
        { key: 'price', label: '单价', type: 'number', numberRule: 'optional_nonnegative', allowFormula: true },
        { key: 'amount', label: '金额', readonly: true }
    ];
    const crossDocText = [
        '物料编码\t物料名称\t规格\t数量\t单价\t金额',
        'M001\t螺栓\tM8\t=2*5\t¥1,200.50\t12005',
        'M002\t螺母\tM8\t3\t0\t0'
    ].join('\r\n');
    const plan = grid.planMatrixPaste({
        text: crossDocText,
        visibleColumns: cols,
        startColIndex: 0,
        startRowIndex: 0
    });
    assert.equal(plan.ok, true);
    assert.equal(plan.patches.length, 2);
    assert.deepEqual(
        plan.patches[0].cells.map(c => [c.colDef.key, c.value]),
        [['material_code', 'M001'], ['quantity', '10'], ['price', '1200.50']]
    );

    // 7. 单值平铺进框选区域 & 来源行锁拦截
    const tiled = grid.planMatrixPaste({
        text: '8.5',
        visibleColumns: cols,
        startColIndex: 3,
        startRowIndex: 0,
        selectionRect: { rows: 3, cols: 1 }
    });
    assert.equal(tiled.ok, true);
    assert.equal(tiled.patches.length, 3);
    assert.deepEqual(tiled.patches.map(p => p.cells[0].value), ['8.5', '8.5', '8.5']);

    const locked = grid.planMatrixPaste({
        text: 'M999',
        visibleColumns: cols,
        startColIndex: 0,
        startRowIndex: 0,
        isCellLocked: (r, col) => r === 0 && col.key === 'material_code'
    });
    assert.equal(locked.ok, false);
    assert.match(locked.errors[0].message, /锁定/);

    // 8. 整块原子预校验：第 2 行错误导致全块拒绝
    const bad = grid.planMatrixPaste({
        text: '5\n-1',
        visibleColumns: cols,
        startColIndex: 3,
        startRowIndex: 0
    });
    assert.equal(bad.ok, false);
    assert.equal(bad.errors[0].row, 2);

    // 8b. 销售订单税率列粘贴自动将 13% 清洗为 0.13
    const taxPlan = grid.planMatrixPaste({
        text: '13%\r\n0.06',
        visibleColumns: [{ key: 'tax_rate', label: '税率', type: 'tax_rate' }],
        startColIndex: 0,
        startRowIndex: 0
    });
    assert.equal(taxPlan.ok, true);
    assert.deepEqual(taxPlan.patches.map(p => p.cells[0].value), ['0.13', '0.06']);
}

// 9. 轻量 DOM 运行时测试（验证选区、下拉让权、单格原生放行、异步物料查询、切仓竞态、Ctrl+Z/Y、只读模式）
function makeElement(tag, ownerDoc) {
    const listeners = new Map();
    const classes = new Set();
    let _ownText = '';
    let _ownHtml = '';
    let _connected = true;
    function setTreeConnected(node, val) {
        if (!node || typeof node !== 'object') return;
        if (typeof node._setConnected === 'function') node._setConnected(val);
        else node.isConnected = val;
    }
    const el = {
        tagName: tag.toUpperCase(),
        ownerDocument: ownerDoc,
        parentNode: null,
        children: [],
        dataset: {},
        style: {},
        hidden: false,
        value: '',
        type: 'text',
        readOnly: false,
        disabled: false,
        checked: false,
        _setConnected(val) {
            _connected = !!val;
            el.children.forEach(ch => setTreeConnected(ch, _connected));
        },
        classList: {
            add: (...c) => c.forEach(x => classes.add(x)),
            remove: (...c) => c.forEach(x => classes.delete(x)),
            contains: c => classes.has(c)
        },
        appendChild(child) {
            if (child.parentNode && child.parentNode !== el) {
                const oldIdx = child.parentNode.children.indexOf(child);
                if (oldIdx >= 0) child.parentNode.children.splice(oldIdx, 1);
            }
            child.parentNode = el;
            el.children.push(child);
            setTreeConnected(child, _connected);
            return child;
        },
        insertBefore(child, ref) {
            if (child.parentNode) {
                const oldIdx = child.parentNode.children.indexOf(child);
                if (oldIdx >= 0) child.parentNode.children.splice(oldIdx, 1);
            }
            child.parentNode = el;
            const idx = el.children.indexOf(ref);
            if (idx < 0) el.children.push(child);
            else el.children.splice(idx, 0, child);
            setTreeConnected(child, _connected);
            return child;
        },
        remove() {
            if (!el.parentNode) return;
            const idx = el.parentNode.children.indexOf(el);
            if (idx >= 0) el.parentNode.children.splice(idx, 1);
            el.parentNode = null;
            el._setConnected(false);
        },
        contains(target) {
            let cur = target;
            while (cur) {
                if (cur === el) return true;
                cur = cur.parentNode;
            }
            return false;
        },
        closest(sel) {
            const parts = sel.split(',').map(s => s.trim());
            let cur = el;
            while (cur) {
                for (const p of parts) {
                    if (p.startsWith('.') && cur.classList.contains(p.slice(1))) return cur;
                    if (p.toUpperCase() === cur.tagName) return cur;
                }
                cur = cur.parentNode;
            }
            return null;
        },
        querySelector(sel) {
            return el.querySelectorAll(sel)[0] || null;
        },
        querySelectorAll(sel) {
            const parts = sel.split(',').map(s => s.trim());
            const out = [];
            function walk(node, matchList) {
                for (const ch of node.children) {
                    if (matchesAny(ch, matchList)) out.push(ch);
                    walk(ch, matchList);
                }
            }
            for (const part of parts) {
                const chain = part.split(/\s+/).filter(Boolean);
                if (chain.length <= 1) {
                    walk(el, [part]);
                } else {
                    let current = [el];
                    for (const step of chain) {
                        const next = [];
                        for (const node of current) {
                            const found = [];
                            (function walkStep(n) {
                                for (const ch of n.children) {
                                    if (matchesAny(ch, [step])) found.push(ch);
                                    walkStep(ch);
                                }
                            })(node);
                            next.push(...found);
                        }
                        current = next;
                    }
                    current.forEach(n => { if (!out.includes(n)) out.push(n); });
                }
            }
            return out;
        },
        addEventListener(type, fn, opts) {
            const key = type + (opts === true ? ':cap' : ':bub');
            if (!listeners.has(key)) listeners.set(key, []);
            listeners.get(key).push(fn);
        },
        removeEventListener(type, fn, opts) {
            const key = type + (opts === true ? ':cap' : ':bub');
            const arr = listeners.get(key);
            if (!arr) return;
            const idx = arr.indexOf(fn);
            if (idx >= 0) arr.splice(idx, 1);
        },
        dispatchEvent(ev) {
            ev.target = ev.target || el;
            const path = [];
            let cur = el;
            while (cur) { path.push(cur); cur = cur.parentNode; }
            for (let i = path.length - 1; i >= 0; i--) {
                const fns = path[i]._listeners.get(ev.type + ':cap') || [];
                for (const fn of [...fns]) {
                    fn(ev);
                    if (ev._stopped) return !ev.defaultPrevented;
                }
            }
            for (let i = 0; i < path.length; i++) {
                const fns = path[i]._listeners.get(ev.type + ':bub') || [];
                for (const fn of [...fns]) {
                    fn(ev);
                    if (ev._stopped) return !ev.defaultPrevented;
                }
            }
            return !ev.defaultPrevented;
        },
        focus() { ownerDoc.activeElement = el; },
        select() {},
        getBoundingClientRect() { return { width: 120, height: 30, left: 0, top: 0 }; },
        getClientRects() { return [{}]; },
        _listeners: listeners
    };
    Object.defineProperty(el, 'isConnected', {
        get: () => _connected,
        set: val => { el._setConnected(val); }
    });
    Object.defineProperty(el, 'textContent', {
        get: () => el.children.length ? el.children.map(c => c.textContent || '').join('') : _ownText,
        set: val => {
            _ownText = String(val == null ? '' : val);
            if (el.children.length) {
                el.children.forEach(ch => { ch.parentNode = null; setTreeConnected(ch, false); });
                el.children.length = 0;
            }
        }
    });
    Object.defineProperty(el, 'innerHTML', {
        get: () => el.children.length ? el.children.map(c => c.innerHTML || c.textContent || '').join('') : (_ownHtml || _ownText),
        set: val => { _ownHtml = String(val == null ? '' : val); }
    });
    Object.defineProperty(el, 'className', {
        get: () => Array.from(classes).join(' '),
        set: val => { classes.clear(); String(val || '').split(/\s+/).filter(Boolean).forEach(c => classes.add(c)); }
    });
    Object.defineProperty(el, 'rows', { get: () => el.children.filter(c => c.tagName === 'TR') });
    Object.defineProperty(el, 'cells', { get: () => el.children.filter(c => c.tagName === 'TD' || c.tagName === 'TH') });
    Object.defineProperty(el, 'tBodies', { get: () => el.children.filter(c => c.tagName === 'TBODY') });
    Object.defineProperty(el, 'tHead', { get: () => el.children.find(c => c.tagName === 'THEAD') || null });
    Object.defineProperty(el, 'nextElementSibling', {
        get: () => {
            if (!el.parentNode) return null;
            const idx = el.parentNode.children.indexOf(el);
            return el.parentNode.children[idx + 1] || null;
        }
    });
    return el;
}

function matchesAny(node, parts) {
    for (const p of parts) {
        const attrMatch = p.match(/^(\w+)?\[data-column-key="([^"]+)"\]$/);
        if (attrMatch) {
            if ((!attrMatch[1] || node.tagName === attrMatch[1].toUpperCase()) && node.dataset.columnKey === attrMatch[2]) return true;
            continue;
        }
        const typeMatch = p.match(/^(\w+)?\[type="([^"]+)"\]$/);
        if (typeMatch) {
            if ((!typeMatch[1] || node.tagName === typeMatch[1].toUpperCase()) && node.type === typeMatch[2]) return true;
            continue;
        }
        const notHiddenMatch = p.match(/^input:not\(\[type="hidden"\]\)$/i);
        if (notHiddenMatch) {
            if (node.tagName === 'INPUT' && node.type !== 'hidden') return true;
            continue;
        }
        if (p.startsWith('#') && node.id === p.slice(1)) return true;
        if (p.startsWith('.') && node.classList.contains(p.slice(1))) return true;
        if (p.toUpperCase() === node.tagName) return true;
    }
    return false;
}

function makeEvent(type, extra) {
    return Object.assign({
        type,
        defaultPrevented: false,
        _stopped: false,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() { this._stopped = true; }
    }, extra);
}

async function runDomRuntimeTests() {
    const doc = makeElement('document', null);
    doc.ownerDocument = doc;
    doc.body = makeElement('body', doc);
    doc.appendChild(doc.body);
    doc.createElement = tag => makeElement(tag, doc);
    doc.createTextNode = text => ({
        tagName: '#TEXT',
        parentNode: null,
        children: [],
        textContent: String(text == null ? '' : text),
        innerHTML: String(text == null ? '' : text),
        isConnected: true,
        classList: { contains: () => false, add() {}, remove() {} },
        dataset: {}
    });
    doc.getElementById = id => doc.body.querySelectorAll('table,tbody,tr,td,div').find(n => n.id === id) || null;
    global.Event = function Event(type) { return makeEvent(type); };
    const toasts = [];
    global.showToast = (msg, type) => toasts.push({ msg, type });

    const table = makeElement('table', doc);
    table.id = 'testGrid';
    const tbody = makeElement('tbody', doc);
    tbody.id = 'testBody';
    table.appendChild(tbody);
    doc.body.appendChild(table);

    const dropdown = makeElement('div', doc);
    dropdown.classList.add('material-dropdown');
    dropdown.style.display = 'none';
    doc.body.appendChild(dropdown);

    function createRow() {
        const tr = makeElement('tr', doc);
        const specs = [
            ['row_no', null, false],
            ['material_code', 'material-code', false],
            ['material_name', 'material-name', true],
            ['quantity', 'material-qty', false],
            ['remark', 'material-remark', false]
        ];
        specs.forEach(([key, cls, ro]) => {
            const td = makeElement('td', doc);
            td.dataset.columnKey = key;
            if (cls) {
                const inp = makeElement('input', doc);
                inp.classList.add(cls);
                inp.readOnly = ro;
                if (key === 'quantity') inp.type = 'number';
                td.appendChild(inp);
            } else {
                td.textContent = String(tbody.rows.length + 1);
            }
            tr.appendChild(td);
        });
        tbody.appendChild(tr);
        return tr;
    }
    createRow();
    createRow();

    let currentWarehouse = 'WH-A';
    const warehouseCatalog = new Map([
        ['M001', { id: 1, code: 'M001', name: '标准螺栓' }],
        ['M002', { id: 2, code: 'M002', name: '防松螺母' }]
    ]);
    let recalcCalls = 0;

    const instance = grid.attach({
        document: doc,
        table,
        bodyId: 'testBody',
        columns: [
            { key: 'material_code', selector: '.material-code', label: '物料编码' },
            { key: 'material_name', selector: '.material-name', label: '物料名称', readonly: true },
            { key: 'quantity', selector: '.material-qty', label: '数量', type: 'number', numberRule: 'positive', allowFormula: true },
            { key: 'remark', selector: '.material-remark', label: '备注' }
        ],
        createRow,
        captureContext: () => ({ warehouse: currentWarehouse }),
        contextUnchanged: snap => snap.warehouse === currentWarehouse,
        lookupMaterials: async codes => {
            const map = new Map();
            codes.forEach(c => { if (warehouseCatalog.has(c)) map.set(c, warehouseCatalog.get(c)); });
            return map;
        },
        fillMaterial: (row, mat) => {
            row.dataset.materialId = String(mat.id);
            row.querySelector('.material-code').value = mat.code;
            row.querySelector('.material-name').value = mat.name;
        },
        clearMaterial: row => {
            row.dataset.materialId = '';
            row.querySelector('.material-code').value = '';
            row.querySelector('.material-name').value = '';
        },
        restoreMaterialCode: (row, code) => {
            const mat = warehouseCatalog.get(code);
            if (mat) {
                row.dataset.materialId = String(mat.id);
                row.querySelector('.material-code').value = mat.code;
                row.querySelector('.material-name').value = mat.name;
            } else {
                row.dataset.materialId = '';
                row.querySelector('.material-code').value = code || '';
                row.querySelector('.material-name').value = '';
            }
        },
        recalcRow: () => { recalcCalls++; },
        recalcTotal: () => { recalcCalls++; }
    });

    assert.equal(table.dataset.documentGridActive, '1');

    // A. 下拉联想打开时，方向键必须完全让权（不 preventDefault）
    const firstCodeInput = tbody.rows[0].querySelector('.material-code');
    dropdown.style.display = 'block';
    const downWhileOpen = makeEvent('keydown', { key: 'ArrowDown' });
    firstCodeInput.dispatchEvent(downWhileOpen);
    assert.equal(downWhileOpen.defaultPrevented, false);
    dropdown.style.display = 'none';

    // A2. 供应商下拉(.supplier-dropdown)与期初物料菜单(.material-menu)打开时同样让权
    const supDropdown = makeElement('div', doc);
    supDropdown.classList.add('supplier-dropdown');
    supDropdown.style.display = 'block';
    doc.body.appendChild(supDropdown);
    const downWhileSupOpen = makeEvent('keydown', { key: 'ArrowDown' });
    firstCodeInput.dispatchEvent(downWhileSupOpen);
    assert.equal(downWhileSupOpen.defaultPrevented, false);
    supDropdown.style.display = 'none';

    const matMenu = makeElement('div', doc);
    matMenu.classList.add('material-menu');
    matMenu.hidden = false;
    matMenu.style.display = 'block';
    doc.body.appendChild(matMenu);
    const downWhileMenuOpen = makeEvent('keydown', { key: 'ArrowDown' });
    firstCodeInput.dispatchEvent(downWhileMenuOpen);
    assert.equal(downWhileMenuOpen.defaultPrevented, false);
    matMenu.hidden = true;
    matMenu.style.display = 'none';

    // B. 单格普通粘贴普通纯文本必须放行浏览器原生（不 preventDefault）
    const plainPaste = makeEvent('paste', { clipboardData: { getData: () => 'M001' } });
    firstCodeInput.dispatchEvent(plainPaste);
    assert.equal(plainPaste.defaultPrevented, false);

    // C. 多行多列跨单整行粘贴（自动跳过只读名称列、异步带出主档、自动增行）
    const ok = await instance.executePaste(
        'M001\t旧名称忽略\t=3*4\t备注A\r\nM002\t旧名称2\t5.5\t备注B\r\nM001\t\t2\t备注C',
        tbody.rows[0].querySelector('td[data-column-key="material_code"]')
    );
    assert.equal(ok, true);
    assert.equal(tbody.rows.length, 3);
    assert.equal(tbody.rows[0].querySelector('.material-name').value, '标准螺栓');
    assert.equal(tbody.rows[0].querySelector('.material-qty').value, '12');
    assert.equal(tbody.rows[1].querySelector('.material-name').value, '防松螺母');
    assert.equal(tbody.rows[2].querySelector('.material-remark').value, '备注C');
    assert.ok(recalcCalls > 0);

    // D. 选中区域复制为标准 TSV
    const tsv = instance.getSelectedTsv();
    assert.match(tsv, /^M001\t标准螺栓\t12\t备注A\r\nM002\t防松螺母\t5\.5\t备注B\r\nM001\t标准螺栓\t2\t备注C$/);

    // E. Ctrl+Z 撤销整块粘贴 + Ctrl+Y 重做
    assert.equal(instance.undo(), true);
    assert.equal(tbody.rows.length, 2);
    assert.equal(tbody.rows[0].querySelector('.material-code').value, '');
    assert.equal(instance.redo(), true);
    assert.equal(tbody.rows.length, 3);
    assert.equal(tbody.rows[0].querySelector('.material-qty').value, '12');

    // F. 批量清空选区（不改只读列）+ 撤销恢复
    assert.equal(instance.clearSelectedCells(), true);
    assert.equal(tbody.rows[0].querySelector('.material-qty').value, '');
    assert.equal(instance.undo(), true);
    assert.equal(tbody.rows[0].querySelector('.material-qty').value, '12');

    // G. WPS 风格右键菜单：防双弹冒泡 + 上/下方一次插 N 行（一步 Ctrl+Z 撤销）+ 批量复制 + 最小行保底 + 内部剪贴板兜底 + 单行向下填充
    const rowActionCalls = [];
    const ctxInstance = grid.attach({
        document: doc,
        table,
        bodyId: 'testBody',
        columns: [
            { key: 'material_code', selector: '.material-code', label: '物料编码' },
            { key: 'quantity', selector: '.material-qty', label: '数量' }
        ],
        createRow,
        rowActions: {
            insertAbove: (row, count) => {
                rowActionCalls.push('insertAbove:' + count);
                const created = [];
                for (let i = 0; i < count; i++) {
                    const nr = createRow();
                    tbody.insertBefore(nr, row);
                    created.push(nr);
                }
                return created;
            },
            insertBelow: (row, count) => {
                rowActionCalls.push('insertBelow:' + count);
                const next = row && row.nextElementSibling ? row.nextElementSibling : null;
                const created = [];
                for (let i = 0; i < count; i++) {
                    const nr = createRow();
                    if (next) tbody.insertBefore(nr, next);
                    created.push(nr);
                }
                return created;
            },
            copy: () => rowActionCalls.push('copy'),
            remove: () => rowActionCalls.push('remove')
        }
    });
    let docContextReceived = false;
    doc.addEventListener('contextmenu', () => { docContextReceived = true; });
    const ctxEv = makeEvent('contextmenu', { clientX: 20, clientY: 20 });
    tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(ctxEv);
    assert.equal(ctxEv.defaultPrevented, true);
    assert.equal(ctxEv._stopped, true);
    assert.equal(docContextReceived, false);
    // G1a. 在上方插入 3 行并一步 Ctrl+Z 撤销恢复原行数
    const beforeInsertCount = tbody.rows.length;
    const aboveRow = doc.body.querySelectorAll('.doc-grid-context-count-row').find(el => el.dataset.action === 'insertAbove');
    assert.ok(aboveRow, '右键菜单应包含「在上方插入行」微调控件');
    const aboveInput = aboveRow.querySelector('.doc-grid-context-count-input');
    aboveInput.value = '3';
    aboveRow.querySelector('.doc-grid-context-count-confirm').dispatchEvent(makeEvent('click'));
    assert.equal(tbody.rows.length, beforeInsertCount + 3);
    assert.equal(ctxInstance.undo(), true);
    assert.equal(tbody.rows.length, beforeInsertCount);
    // G1b. 在下方插入 2 行（回车确认）
    tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('contextmenu', { clientX: 20, clientY: 20 }));
    const belowRow = doc.body.querySelectorAll('.doc-grid-context-count-row').find(el => el.dataset.action === 'insertBelow');
    assert.ok(belowRow, '右键菜单应包含「在下方插入行」微调控件');
    const belowInput = belowRow.querySelector('.doc-grid-context-count-input');
    belowInput.value = '2';
    belowInput.dispatchEvent(makeEvent('keydown', { key: 'Enter' }));
    assert.equal(tbody.rows.length, beforeInsertCount + 2);
    assert.equal(ctxInstance.undo(), true);
    assert.equal(tbody.rows.length, beforeInsertCount);
    // G1c. 复制行与删除行回调
    tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('contextmenu', { clientX: 20, clientY: 20 }));
    doc.body.querySelectorAll('.doc-grid-context-item').find(b => b.innerHTML.includes('复制行')).dispatchEvent(makeEvent('click'));
    tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('contextmenu', { clientX: 20, clientY: 20 }));
    doc.body.querySelectorAll('.doc-grid-context-item').find(b => b.innerHTML.includes('删除行')).dispatchEvent(makeEvent('click'));
    assert.deepEqual(rowActionCalls, ['insertAbove:3', 'insertBelow:2', 'copy', 'remove']);
    // G1d. 系统剪贴板不可读时，右键「复制选区」→「粘贴」自动走应用内剪贴板兜底生效
    const prevQtyRow1 = tbody.rows[1].querySelector('.material-qty').value;
    tbody.rows[0].querySelector('td[data-column-key="quantity"]').dispatchEvent(makeEvent('pointerdown', { button: 0 }));
    tbody.rows[0].querySelector('td[data-column-key="quantity"]').dispatchEvent(makeEvent('contextmenu', { clientX: 20, clientY: 20 }));
    doc.body.querySelectorAll('.doc-grid-context-item').find(b => b.innerHTML.includes('复制选区')).dispatchEvent(makeEvent('click'));
    await new Promise(r => setTimeout(r, 10));
    tbody.rows[1].querySelector('td[data-column-key="quantity"]').dispatchEvent(makeEvent('pointerdown', { button: 0 }));
    tbody.rows[1].querySelector('td[data-column-key="quantity"]').dispatchEvent(makeEvent('contextmenu', { clientX: 20, clientY: 20 }));
    doc.body.querySelectorAll('.doc-grid-context-item').find(b => b.innerHTML.includes('粘贴')).dispatchEvent(makeEvent('click'));
    await new Promise(r => setTimeout(r, 15));
    assert.equal(tbody.rows[1].querySelector('.material-qty').value, tbody.rows[0].querySelector('.material-qty').value);
    tbody.rows[1].querySelector('.material-qty').value = prevQtyRow1;
    // G1e. 单行选区右键菜单中「向下填充」处于可用状态，点击后填充到下方行
    tbody.rows[0].querySelector('td[data-column-key="quantity"]').dispatchEvent(makeEvent('pointerdown', { button: 0 }));
    tbody.rows[0].querySelector('td[data-column-key="quantity"]').dispatchEvent(makeEvent('contextmenu', { clientX: 20, clientY: 20 }));
    const fillDownBtn = doc.body.querySelectorAll('.doc-grid-context-item').find(b => b.innerHTML.includes('向下填充'));
    assert.ok(fillDownBtn && !fillDownBtn.disabled, '单行选区非末行时「向下填充」应可用');
    fillDownBtn.dispatchEvent(makeEvent('click'));
    await new Promise(r => setTimeout(r, 15));
    assert.equal(tbody.rows[1].querySelector('.material-qty').value, tbody.rows[0].querySelector('.material-qty').value);
    assert.equal(ctxInstance.undo(), true);
    ctxInstance.destroy();

    // G2. 受保护行（如期初库存已建账行）严禁通过右键多行删除绕过确认流程
    tbody.rows[0].dataset.protectedSaved = '1';
    const protectedInst = grid.attach({
        document: doc,
        table,
        bodyId: 'testBody',
        columns: [
            { key: 'material_code', selector: '.material-code', label: '物料编码' },
            { key: 'quantity', selector: '.material-qty', label: '数量' }
        ],
        canDeleteRow: tr => tr.dataset.protectedSaved !== '1'
    });
    const beforeCount = tbody.rows.length;
    // 选中第 1~2 行并右键尝试多行删除
    tbody.rows[0].querySelector('td[data-column-key="row_no"]').dispatchEvent(makeEvent('pointerdown', { button: 0 }));
    tbody.rows[1].querySelector('td[data-column-key="row_no"]').dispatchEvent(makeEvent('pointerdown', { button: 0, shiftKey: true }));
    tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('contextmenu', { clientX: 20, clientY: 20 }));
    const delMultiBtn = doc.body.querySelectorAll('.doc-grid-context-item').find(b => b.innerHTML.includes('删除选中'));
    assert.ok(delMultiBtn);
    delMultiBtn.dispatchEvent(makeEvent('click'));
    assert.equal(tbody.rows.length, beforeCount);
    protectedInst.destroy();
    delete tbody.rows[0].dataset.protectedSaved;

    // H. 只读模式（详情查看页）：允许复制 TSV，严禁粘贴/清空
    const roInstance = grid.attach({
        document: doc,
        table,
        bodyId: 'testBody',
        readonly: true,
        columns: [
            { key: 'material_code', selector: '.material-code', label: '物料编码' },
            { key: 'quantity', selector: '.material-qty', label: '数量' }
        ]
    });
    const pasteRo = await roInstance.executePaste('M002\t99', tbody.rows[0].querySelector('td[data-column-key="material_code"]'));
    assert.equal(pasteRo, false);
    assert.equal(tbody.rows[0].querySelector('.material-qty').value, '12');
    roInstance.destroy();

    // I. 批三只读详情页自动列识别（无 data-column-key、含勾选列/序号列/操作列/colSpan 合计行、document 级 copy 与状态栏求和）
    const detailTable = makeElement('table', doc);
    detailTable.id = 'detailViewTable';
    const dHead = makeElement('thead', doc);
    const dHeadRow = makeElement('tr', doc);
    const thSpecs = [
        { label: '', checkbox: true },
        { label: '序号' },
        { label: '物料编码' },
        { label: '物料名称' },
        { label: '数量' },
        { label: '单价' },
        { label: '操作' }
    ];
    thSpecs.forEach(spec => {
        const th = makeElement('th', doc);
        if (spec.checkbox) {
            const cb = makeElement('input', doc);
            cb.type = 'checkbox';
            th.appendChild(cb);
        } else {
            th.textContent = spec.label;
        }
        dHeadRow.appendChild(th);
    });
    dHead.appendChild(dHeadRow);
    detailTable.appendChild(dHead);

    const dBody = makeElement('tbody', doc);
    const dataMatrix = [
        ['1', 'M001', '螺栓', '10', '¥2.50'],
        ['2', 'M002', '螺母', '20', '¥1.25']
    ];
    dataMatrix.forEach(vals => {
        const tr = makeElement('tr', doc);
        const tdCb = makeElement('td', doc);
        const cb = makeElement('input', doc);
        cb.type = 'checkbox';
        tdCb.appendChild(cb);
        tr.appendChild(tdCb);
        vals.forEach(v => {
            const td = makeElement('td', doc);
            td.textContent = v;
            tr.appendChild(td);
        });
        const tdAct = makeElement('td', doc);
        const btn = makeElement('button', doc);
        btn.textContent = '删除';
        tdAct.appendChild(btn);
        tr.appendChild(tdAct);
        dBody.appendChild(tr);
    });
    // 追加一行 colSpan 合并提示行，验证自动跳过
    const mergedTr = makeElement('tr', doc);
    const mergedTd = makeElement('td', doc);
    mergedTd.colSpan = 7;
    mergedTd.textContent = '合并小计';
    mergedTr.appendChild(mergedTd);
    dBody.appendChild(mergedTr);

    detailTable.appendChild(dBody);
    doc.body.appendChild(detailTable);

    const detailInst = grid.attachReadonly(detailTable, { document: doc });
    // 1) 点击第 1 行序号列选整行（仅业务数据列 4 列，自动跳过勾选框/序号/操作按钮）
    dBody.rows[0].cells[1].dispatchEvent(makeEvent('pointerdown', { button: 0 }));
    // Shift+点击第 2 行序号列扩选 2 行
    dBody.rows[1].cells[1].dispatchEvent(makeEvent('pointerdown', { button: 0, shiftKey: true }));
    assert.deepEqual(detailInst.getSelectionRect(), { r1: 0, r2: 1, c1: 0, c2: 3, rows: 2, cols: 4 });
    // 2) 在 document 上触发 copy（模拟只读表格无焦点直接按 Ctrl+C）
    let copiedPlain = '';
    const copyEv = makeEvent('copy', {
        target: doc.body,
        clipboardData: { setData: (k, v) => { if (k === 'text/plain') copiedPlain = v; } }
    });
    doc.dispatchEvent(copyEv);
    assert.equal(copyEv.defaultPrevented, true);
    assert.equal(copiedPlain, 'M001\t螺栓\t10\t2.50\r\nM002\t螺母\t20\t1.25');
    // 3) 右下角状态栏精确汇总数值（10+20+2.5+1.25 = 33.75）
    const statusBar = doc.body.querySelector('.doc-grid-status-bar');
    assert.ok(statusBar && statusBar.innerHTML.includes('33.75'));
    // 4) 拖表头换列（dragstart）绝不触发整列选中；原地 click 表头稳定选整列（仅覆盖 2 条数据行，不含 colSpan 行）
    dHeadRow.cells[4].dispatchEvent(makeEvent('pointerdown', { button: 0 }));
    detailTable.dispatchEvent(makeEvent('dragstart'));
    assert.equal(detailInst.getSelectionRect(), null);
    detailTable.dispatchEvent(makeEvent('dragend'));
    await new Promise(r => setTimeout(r, 10));
    dHeadRow.cells[4].dispatchEvent(makeEvent('click'));
    assert.equal(detailInst.getSelectedTsv(), '10\r\n20');
    // 5) 只读详情页模拟 ExcelTable 方向键移动焦点至可编辑单元格（focusin 同步选区，不留残影双框）
    dBody.rows[0].cells[4].classList.add('editable-cell');
    dBody.rows[1].cells[4].classList.add('editable-cell');
    dBody.rows[0].cells[4].dispatchEvent(makeEvent('pointerdown', { button: 0 }));
    assert.deepEqual(detailInst.getSelectionRect(), { r1: 0, r2: 0, c1: 2, c2: 2, rows: 1, cols: 1 });
    dBody.rows[1].cells[4].dispatchEvent(makeEvent('focusin'));
    assert.deepEqual(detailInst.getSelectionRect(), { r1: 1, r2: 1, c1: 2, c2: 2, rows: 1, cols: 1 });
    assert.equal(dBody.rows[0].cells[4].classList.contains('doc-grid-cell-selected'), false);
    assert.equal(dBody.rows[1].cells[4].classList.contains('doc-grid-cell-selected'), true);
    // 6) 只读详情页禁止清空与弹出编辑右键菜单
    assert.equal(detailInst.clearSelectedCells(), false);
    const roCtx = makeEvent('contextmenu', { clientX: 10, clientY: 10 });
    dBody.rows[0].cells[2].dispatchEvent(roCtx);
    assert.equal(doc.body.querySelector('.doc-grid-context-menu'), null);
    // 7) 按 Esc 清除选区并隐藏状态栏
    doc.dispatchEvent(makeEvent('keydown', { key: 'Escape' }));
    assert.equal(detailInst.getSelectionRect(), null);
    assert.equal(doc.body.querySelector('.doc-grid-status-bar'), null);
    detailInst.destroy();

    // J. 冲突回归专项：原单据功能永远优先（Ctrl+D 防双触发、已 preventDefault 按键让权、.wms-contract-dropdown 让权）
    const conflictInst = grid.attach({
        document: doc,
        table,
        bodyId: 'testBody',
        columns: [
            { key: 'material_code', selector: '.material-code', label: '物料编码' },
            { key: 'material_name', selector: '.material-name', label: '物料名称', readonly: true },
            { key: 'quantity', selector: '.material-qty', label: '数量', type: 'number', numberRule: 'positive' },
            { key: 'remark', selector: '.material-remark', label: '备注' }
        ],
        createRow
    });
    // 准备 3 行测试数据
    tbody.rows[0].querySelector('.material-qty').value = '5';
    tbody.rows[1].querySelector('.material-qty').value = '1';
    tbody.rows[2].querySelector('.material-qty').value = '99';

    // J1. 单格按 Ctrl+D：新引擎不拦截，完整放行给原 WmsFillDown
    let legacyFillDownHits = 0;
    const legacyFillDownListener = e => {
        if (e.defaultPrevented) return;
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'd') legacyFillDownHits++;
    };
    doc.addEventListener('keydown', legacyFillDownListener);
    const qtyInput0 = tbody.rows[0].querySelector('.material-qty');
    tbody.rows[0].querySelector('td[data-column-key="quantity"]').dispatchEvent(makeEvent('pointerdown', { button: 0 }));
    const singleCtrlD = makeEvent('keydown', { key: 'd', ctrlKey: true });
    qtyInput0.dispatchEvent(singleCtrlD);
    assert.equal(singleCtrlD.defaultPrevented, false);
    assert.equal(legacyFillDownHits, 1);

    // J2. 框选前 2 行按 Ctrl+D：仅填前 2 行且 stopPropagation，绝不冒泡触发原 WmsFillDown 覆盖第 3 行
    tbody.rows[1].querySelector('td[data-column-key="quantity"]').dispatchEvent(makeEvent('pointerdown', { button: 0, shiftKey: true }));
    const multiCtrlD = makeEvent('keydown', { key: 'd', ctrlKey: true });
    qtyInput0.dispatchEvent(multiCtrlD);
    await new Promise(r => setTimeout(r, 10));
    assert.equal(multiCtrlD.defaultPrevented, true);
    assert.equal(multiCtrlD._stopped, true);
    assert.equal(legacyFillDownHits, 1); // 原 WmsFillDown 未被二次触发
    assert.equal(tbody.rows[1].querySelector('.material-qty').value, '5');
    assert.equal(tbody.rows[2].querySelector('.material-qty').value, '99'); // 选区外第 3 行完好无损

    // J3. 子输入框先 preventDefault() 消费 ArrowDown（模拟采购申请异步拉取下拉）：新引擎必须让权绝不跳行
    const codeInp0 = tbody.rows[0].querySelector('.material-code');
    const preConsumedDown = makeEvent('keydown', { key: 'ArrowDown', defaultPrevented: true });
    doc.activeElement = codeInp0;
    codeInp0.dispatchEvent(preConsumedDown);
    assert.equal(doc.activeElement, codeInp0); // 焦点未跳去下一行

    // J4. .wms-contract-dropdown 合同联想打开时方向键与回车 100% 让权
    const contractDd = makeElement('div', doc);
    contractDd.classList.add('wms-contract-dropdown');
    contractDd.style.display = 'block';
    doc.body.appendChild(contractDd);
    const downWhileContractOpen = makeEvent('keydown', { key: 'ArrowDown' });
    codeInp0.dispatchEvent(downWhileContractOpen);
    assert.equal(downWhileContractOpen.defaultPrevented, false);
    contractDd.style.display = 'none';

    doc.removeEventListener('keydown', legacyFillDownListener);
    conflictInst.destroy();
}

async function runAuditRegressionTests() {
    const Grid = grid;
    // 1) T-04 & T-09 & A-11 纯函数边界：4位小数算式、非法算式、负号前置货币、汇总精度
    assert.equal(Grid.evaluateSimpleFormula('=0.0001+0.0002', 4), '0.0003');
    assert.equal(Grid.evaluateSimpleFormula('=-1.005', 2), '-1.01');
    assert.equal(Grid.evaluateSimpleFormula('=--5', 2), null);
    assert.equal(Grid.evaluateSimpleFormula('=+++3', 2), null);
    assert.equal(Grid.evaluateSimpleFormula('=999999999999999999999*999999999999999999999', 2), null);
    assert.equal(Grid.evaluateSimpleFormula('=' + '('.repeat(17) + '1' + ')'.repeat(17), 2), null);
    assert.equal(Grid.cleanNumericText('-¥1,234.50'), '-1234.50');
    assert.deepEqual(Grid.validateNumber('-¥1,234.50', 'nonzero_signed', 2), { ok: true, value: '-1234.50' });
    const negSum = Grid.summarizeNumericValues(['-¥100', '¥200']);
    assert.equal(negSum.count, 2);
    assert.equal(negSum.sum, '100');

    // 共用轻量文档环境
    const doc = makeElement('document', null);
    doc.ownerDocument = doc;
    doc.body = makeElement('body', doc);
    doc.appendChild(doc.body);
    doc.createElement = tag => makeElement(tag, doc);
    doc.createTextNode = text => ({
        tagName: '#TEXT', parentNode: null, children: [],
        textContent: String(text == null ? '' : text), innerHTML: String(text == null ? '' : text),
        isConnected: true, classList: { contains: () => false, add() {}, remove() {} }, dataset: {}
    });
    doc.getElementById = id => doc.body.querySelectorAll('table,tbody,tr,td,div').find(n => n.id === id) || null;
    global.Event = function Event(type) { return makeEvent(type); };
    const toasts = [];
    global.showToast = (msg, type) => toasts.push({ msg, type });

    // BUG-2026-12-29-304: 严格校验器不自动放宽，只有经办人确认过的整块可以写入。
    {
        const moneySource = require('node:fs').readFileSync(path.join(ROOT, 'app/static/js/money.js'), 'utf8');
        require('node:vm').runInNewContext(moneySource, { window: global });
        const table = makeElement('table', doc);
        const body = makeElement('tbody', doc);
        body.id = 'precisionRows';
        table.appendChild(body);
        doc.body.appendChild(table);
        const columns = ['quantity', 'price', 'usage'].map(key => ({
            key, label: key, type: 'number', numberRule: key === 'price' ? 'optional_nonnegative' : 'positive'
        }));
        const rows = [0, 1].map(() => {
            const row = makeElement('tr', doc);
            body.appendChild(row);
            return columns.map(col => {
                const td = makeElement('td', doc);
                td.dataset.columnKey = col.key;
                td.appendChild(makeElement('input', doc));
                row.appendChild(td);
                return td;
            });
        });
        let warehouse = 1;
        const inst = Grid.attach({ document: doc, table, bodyId: body.id, columns,
            captureContext: () => warehouse, contextUnchanged: value => warehouse === value });
        const values = () => rows.map(row => row.map(td => td.querySelector('input').value));
        const before = values();
        const previews = [];
        let decision = false;
        const original = global.WMS.confirmDecimalReview;
        global.WMS.confirmDecimalReview = async message => {
            previews.push(message);
            if (decision === 'switch') warehouse++;
            return decision !== false;
        };
        try {
            const paste = () => inst.executePaste('2.555\t1.005\n4\t2.675', rows[0][0]);
            assert.equal(await paste(), false);
            assert.equal(previews.length, 1);
            assert.match(previews[0], /2\.555 → 2\.56/);
            assert.match(previews[0], /1\.005 → 1\.01/);
            assert.match(previews[0], /2\.675 → 2\.68/);
            assert.deepEqual(values(), before);
            decision = 'switch';
            assert.equal(await paste(), false);
            assert.deepEqual(values(), before);
            decision = true;
            for (const raw of ['-0.001', '0.004', '1..005', '1e-3']) {
                assert.equal(await inst.executePaste(raw, rows[0][0]), false);
            }
            assert.equal(await inst.executePaste('2.555', rows[0][2]), false); // BOM
            body.rows[0].dataset.salesSourceId = '9';
            assert.equal(await inst.executePaste('2.555', rows[0][0]), false);
            delete body.rows[0].dataset.salesSourceId;
            assert.deepEqual(values(), before);
            assert.equal(previews.length, 2);
            assert.equal(await paste(), true);
            assert.deepEqual(values().map(row => row.slice(0, 2)), [['2.56', '1.01'], ['4', '2.68']]);
            rows[0][0].querySelector('input').value = '3.555';
            rows[0][0].dispatchEvent(makeEvent('pointerdown', { button: 0 }));
            rows[1][0].dispatchEvent(makeEvent('pointerdown', { button: 0, shiftKey: true }));
            decision = false;
            assert.equal(await inst.fillSelection('down', false), false);
            assert.equal(values()[1][0], '4');
            decision = true;
            assert.equal(await inst.fillSelection('down', false), true);
            assert.equal(values()[1][0], '3.56');
        } finally {
            global.WMS.confirmDecimalReview = original;
            inst.destroy();
        }
    }

    // 2) T-01：撤销/重做隐藏元数据（salesLineId / _salesSnapshot / salesSourceId / supplier-id）与 col.setValue 恢复
    {
        const table = makeElement('table', doc);
        table.id = 't01Table';
        const tbody = makeElement('tbody', doc);
        tbody.id = 't01Body';
        table.appendChild(tbody);
        doc.body.appendChild(table);
        const suppliers = [{ id: '1', name: '甲公司' }, { id: '2', name: '乙公司' }];
        function makeRow() {
            const tr = makeElement('tr', doc);
            const tdCode = makeElement('td', doc); tdCode.dataset.columnKey = 'material_code';
            const inpCode = makeElement('input', doc); inpCode.classList.add('material-code'); tdCode.appendChild(inpCode);
            const tdSup = makeElement('td', doc); tdSup.dataset.columnKey = 'supplier';
            const inpSup = makeElement('input', doc); inpSup.classList.add('supplier-name');
            const hidSup = makeElement('input', doc); hidSup.type = 'hidden'; hidSup.classList.add('supplier-id');
            tdSup.appendChild(inpSup); tdSup.appendChild(hidSup);
            const tdQty = makeElement('td', doc); tdQty.dataset.columnKey = 'quantity';
            const inpQty = makeElement('input', doc); inpQty.classList.add('material-qty'); tdQty.appendChild(inpQty);
            tr.appendChild(tdCode); tr.appendChild(tdSup); tr.appendChild(tdQty);
            tbody.appendChild(tr);
            return tr;
        }
        const r0 = makeRow();
        r0.dataset.salesLineId = 'L-100';
        r0.dataset.salesSourceId = 'SOI-9';
        r0._salesSnapshot = { line_id: 100, code: 'M001', material: { id: 1, code: 'M001' } };
        r0.querySelector('.material-code').value = 'M001';
        r0.querySelector('.supplier-name').value = '甲公司';
        r0.querySelector('.supplier-id').value = '1';
        r0.querySelector('.material-qty').value = '5';
        const r1 = makeRow();
        r1.querySelector('.material-code').value = 'M002';
        r1.querySelector('.material-qty').value = '2';

        const inst = Grid.attach({
            document: doc, table, bodyId: 't01Body',
            columns: [
                { key: 'material_code', selector: '.material-code', label: '物料编码' },
                {
                    key: 'supplier', selector: '.supplier-name', label: '供应商',
                    setValue: (row, _cell, ctrl, val) => {
                        ctrl.value = val;
                        const hit = suppliers.find(s => s.name === val);
                        row.querySelector('.supplier-id').value = hit ? hit.id : '';
                    }
                },
                { key: 'quantity', selector: '.material-qty', label: '数量', type: 'number', numberRule: 'positive', allowFormula: true }
            ],
            createRow: makeRow,
            captureRowMeta: row => ({
                salesLineId: row.dataset.salesLineId || '',
                salesSourceId: row.dataset.salesSourceId || '',
                salesSnapshot: row._salesSnapshot ? Object.assign({}, row._salesSnapshot) : null,
                supplierId: row.querySelector('.supplier-id').value || ''
            }),
            restoreRowMeta: (row, meta) => {
                row.dataset.salesLineId = meta.salesLineId || '';
                row.dataset.salesSourceId = meta.salesSourceId || '';
                row._salesSnapshot = meta.salesSnapshot ? Object.assign({}, meta.salesSnapshot) : null;
                row.querySelector('.supplier-id').value = meta.supplierId || '';
            },
            restoreMaterialCode: (row, code) => { row.querySelector('.material-code').value = code || ''; }
        });
        // 覆盖供应商为乙公司后撤销：.supplier-id 必须同步恢复为 '1'
        const pOk = await inst.executePaste('乙公司\r\n乙公司', r0.querySelector('td[data-column-key="supplier"]'));
        assert.equal(pOk, true);
        assert.equal(r0.querySelector('.supplier-id').value, '2');
        assert.equal(inst.undo(), true);
        assert.equal(tbody.rows[0].querySelector('.supplier-name').value, '甲公司');
        assert.equal(tbody.rows[0].querySelector('.supplier-id').value, '1');
        // 框选 2 行右键删除选中 2 行再 Ctrl+Z 撤销：重建行必须恢复 salesLineId / salesSourceId / _salesSnapshot
        tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('pointerdown', { button: 0 }));
        tbody.rows[1].querySelector('td[data-column-key="quantity"]').dispatchEvent(makeEvent('pointerdown', { button: 0, shiftKey: true }));
        tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('contextmenu', { clientX: 10, clientY: 10 }));
        const delBtn = doc.body.querySelectorAll('.doc-grid-context-item').find(b => b.textContent.includes('删除选中'));
        assert.ok(delBtn);
        delBtn.dispatchEvent(makeEvent('click'));
        assert.equal(tbody.rows.length, 1);
        assert.equal(inst.undo(), true);
        assert.equal(tbody.rows.length, 2);
        assert.equal(tbody.rows[0].dataset.salesLineId, 'L-100');
        assert.equal(tbody.rows[0].dataset.salesSourceId, 'SOI-9');
        assert.equal(tbody.rows[0]._salesSnapshot.line_id, 100);
        inst.destroy();
    }

    // 3) T-02：期初已建账行锁定 + 非法仓库前置报错不置空 + 排序暂停标志
    {
        const table = makeElement('table', doc);
        table.id = 't02Table';
        const tbody = makeElement('tbody', doc);
        tbody.id = 't02Body';
        table.appendChild(tbody);
        doc.body.appendChild(table);
        const dataRows = [
            { line_id: 88, warehouse_id: '1', warehouse_name: '1号仓', material_code: 'M001', quantity: '10' },
            { line_id: null, warehouse_id: '1', warehouse_name: '1号仓', material_code: '', quantity: '' }
        ];
        function makeOpeningTr(idx) {
            const tr = makeElement('tr', doc);
            tr.dataset.index = String(idx);
            const tdWh = makeElement('td', doc); tdWh.dataset.columnKey = 'warehouse';
            const sel = makeElement('select', doc); sel.value = dataRows[idx].warehouse_id;
            sel.options = [{ value: '', textContent: '请选择' }, { value: '1', textContent: '1号仓' }];
            sel.selectedIndex = 1;
            tdWh.appendChild(sel);
            const tdCode = makeElement('td', doc); tdCode.dataset.columnKey = 'material_code';
            const inpCode = makeElement('input', doc); inpCode.value = dataRows[idx].material_code; tdCode.appendChild(inpCode);
            const tdQty = makeElement('td', doc); tdQty.dataset.columnKey = 'quantity';
            const inpQty = makeElement('input', doc); inpQty.value = dataRows[idx].quantity; tdQty.appendChild(inpQty);
            tr.appendChild(tdWh); tr.appendChild(tdCode); tr.appendChild(tdQty);
            tbody.appendChild(tr);
            return tr;
        }
        makeOpeningTr(0);
        makeOpeningTr(1);
        let sawSortSuspend = false;
        const inst = Grid.attach({
            document: doc, table, bodyId: 't02Body',
            columns: [
                {
                    key: 'warehouse', label: '仓库',
                    validate: raw => (!raw || raw === '1号仓') ? { ok: true } : { ok: false, error: '未匹配到仓库' },
                    setValue: (tr, _c, ctrl, val) => {
                        if (table.dataset.detailSortSuspend === '1') sawSortSuspend = true;
                        ctrl.value = val === '1号仓' ? '1' : '';
                        dataRows[Number(tr.dataset.index)].warehouse_id = ctrl.value;
                    }
                },
                { key: 'material_code', label: '物料编码' },
                { key: 'quantity', label: '数量', type: 'number', numberRule: 'nonnegative', maxDecimals: 4, allowFormula: true }
            ],
            isCellLocked: (tr, colDef) => {
                const r = dataRows[Number(tr.dataset.index)];
                return !!(r && r.line_id && (colDef.key === 'material_code' || colDef.key === 'warehouse'));
            }
        });
        // 已建账行物料编码被锁定，单列粘贴拒绝修改
        const blocked = await inst.executePaste('M999', tbody.rows[0].querySelector('td[data-column-key="material_code"]'));
        assert.equal(blocked, false);
        assert.equal(tbody.rows[0].querySelector('td[data-column-key="material_code"] input').value, 'M001');
        // 未建账行粘贴不存在仓库：前置报错，绝不静默置空原仓库
        const badWh = await inst.executePaste('不存在的仓', tbody.rows[1].querySelector('td[data-column-key="warehouse"]'));
        assert.equal(badWh, false);
        assert.equal(dataRows[1].warehouse_id, '1');
        // 合法粘贴期间 detailSortSuspend 置位且结束后自动清理
        const okWh = await inst.executePaste('1号仓\tM001\t=0.0001+0.0002', tbody.rows[1].querySelector('td[data-column-key="warehouse"]'));
        assert.equal(okWh, true);
        assert.equal(sawSortSuspend, true);
        assert.equal(table.dataset.detailSortSuspend, undefined);
        assert.equal(tbody.rows[1].querySelector('td[data-column-key="quantity"] input').value, '0.0003');
        inst.destroy();
    }

    // 4) T-03 & T-04 & T-05：fillSelection 切仓竞态/下填校验/不误递增 + 失焦算式正数拦截 + 大小写不敏感查码与超100字符拦截
    {
        const table = makeElement('table', doc);
        table.id = 't03Table';
        const tbody = makeElement('tbody', doc);
        tbody.id = 't03Body';
        table.appendChild(tbody);
        doc.body.appendChild(table);
        function makeRow() {
            const tr = makeElement('tr', doc);
            const tdCode = makeElement('td', doc); tdCode.dataset.columnKey = 'material_code';
            const inpCode = makeElement('input', doc); tdCode.appendChild(inpCode);
            const tdBox = makeElement('td', doc); tdBox.dataset.columnKey = 'box_no';
            const inpBox = makeElement('input', doc); tdBox.appendChild(inpBox);
            const tdQty = makeElement('td', doc); tdQty.dataset.columnKey = 'quantity';
            const inpQty = makeElement('input', doc); tdQty.appendChild(inpQty);
            tr.appendChild(tdCode); tr.appendChild(tdBox); tr.appendChild(tdQty);
            tbody.appendChild(tr);
            return tr;
        }
        makeRow(); makeRow();
        let currentWh = 'W1';
        let lookupCalls = 0;
        const inst = Grid.attach({
            document: doc, table, bodyId: 't03Body',
            columns: [
                { key: 'material_code', label: '物料编码' },
                { key: 'box_no', label: '箱体编号', allowSeries: true },
                { key: 'quantity', label: '数量', type: 'number', numberRule: 'positive', allowFormula: true }
            ],
            captureContext: () => ({ wh: currentWh }),
            contextUnchanged: snap => snap.wh === currentWh,
            lookupMaterials: async codes => {
                lookupCalls++;
                await new Promise(r => setTimeout(r, 15));
                const map = new Map();
                codes.forEach(c => {
                    if (c.toLowerCase() === 'm001') map.set('M001', { id: 1, code: 'M001', name: '标准螺栓' });
                });
                return map;
            },
            fillMaterial: (row, mat) => { row.querySelector('td[data-column-key="material_code"] input').value = mat.code; }
        });
        // T-05a: 小写 m001 粘贴命中主档 M001 并规范回填
        const lowerOk = await inst.executePaste('m001\tBX-01\t5', tbody.rows[0].querySelector('td[data-column-key="material_code"]'));
        assert.equal(lowerOk, true);
        assert.equal(tbody.rows[0].querySelector('td[data-column-key="material_code"] input').value, 'M001');
        // T-05b: 超 100 字符编码前置拦截，不发起网络请求
        const beforeCalls = lookupCalls;
        const tooLongOk = await inst.executePaste('X'.repeat(101), tbody.rows[0].querySelector('td[data-column-key="material_code"]'));
        assert.equal(tooLongOk, false);
        assert.equal(lookupCalls, beforeCalls);
        // T-03a: 拖拽填充柄(seriesIncrement=true)时，box_no(allowSeries=true) 递增 BX-02，material_code 绝不递增成 M002
        tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('pointerdown', { button: 0 }));
        tbody.rows[1].querySelector('td[data-column-key="box_no"]').dispatchEvent(makeEvent('pointerdown', { button: 0, shiftKey: true }));
        const fillOk = await inst.fillSelection('down', true);
        assert.equal(fillOk, true);
        assert.equal(tbody.rows[1].querySelector('td[data-column-key="material_code"] input').value, 'M001');
        assert.equal(tbody.rows[1].querySelector('td[data-column-key="box_no"] input').value, 'BX-02');
        // T-03b: fillSelection 切仓竞态拦截
        tbody.rows[1].querySelector('td[data-column-key="material_code"] input').value = '';
        tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('pointerdown', { button: 0 }));
        tbody.rows[1].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('pointerdown', { button: 0, shiftKey: true }));
        const racingFill = inst.fillSelection('down', false);
        currentWh = 'W2';
        assert.equal(await racingFill, false);
        assert.equal(tbody.rows[1].querySelector('td[data-column-key="material_code"] input').value, '');
        // T-03c: 向下填充空数量拦截（numberRule='positive'）
        tbody.rows[0].querySelector('td[data-column-key="quantity"] input').value = '';
        tbody.rows[0].querySelector('td[data-column-key="quantity"]').dispatchEvent(makeEvent('pointerdown', { button: 0 }));
        tbody.rows[1].querySelector('td[data-column-key="quantity"]').dispatchEvent(makeEvent('pointerdown', { button: 0, shiftKey: true }));
        assert.equal(await inst.fillSelection('down', false), false);
        // T-04: 失焦/回车输入 =10-20 被正数规则拒绝，不得写入 -10
        const qtyInput = tbody.rows[0].querySelector('td[data-column-key="quantity"] input');
        qtyInput.value = '=10-20';
        qtyInput.dispatchEvent(makeEvent('focusout'));
        assert.equal(qtyInput.value, '=10-20');
        const enterEv = makeEvent('keydown', { key: 'Enter' });
        qtyInput.dispatchEvent(enterEv);
        assert.equal(enterEv.defaultPrevented, true);
        assert.equal(qtyInput.value, '=10-20');
        inst.destroy();
    }

    // 从入库页加载实际列定义与粘贴适配器，防止仅测试手工拼出的理想列序。
    {
        const source = require('node:fs').readFileSync(path.join(ROOT, 'app/static/js/pages/in-order-add.js'), 'utf8');
        const setup = source.slice(source.indexOf('const inCols = ['), source.indexOf('\n    }', source.indexOf('window.inOrderGridClipboard =')));
        const details = source.slice(source.indexOf('function receiptRowHasDetails('), source.indexOf('function findEmptyRow('));
        const codeInput = source.slice(source.indexOf('function handleMaterialCodeInput('), source.indexOf('const receiptSources ='));
        const table = makeElement('table', doc);
        table.id = 'materialTable';
        const body = makeElement('tbody', doc);
        body.id = 'materialTableBody';
        table.appendChild(body);
        doc.body.appendChild(table);
        const receiptPage = { businessType: '采购入库', pricesVisible: true };
        const win = {};
        const noop = () => {};
        let columns;
        const DocumentGrid = { ...Grid, attach(options) {
            columns = options.columns;
            return Grid.attach({ ...options, document: doc });
        }};
        const keys = ['material_code', 'brand', 'material_name', 'spec', 'unit', 'quantity', 'price'];
        function addNewRow() {
            const tr = makeElement('tr', doc);
            for (const key of keys) {
                const def = columns.find(c => c.key === key);
                const td = makeElement('td', doc);
                td.dataset.columnKey = key;
                const input = makeElement('input', doc);
                input.classList.add(def.selector.slice(1));
                input.readOnly = !!def.readonly;
                td.appendChild(input);
                tr.appendChild(td);
            }
            body.appendChild(tr);
            return tr;
        }
        let dropdowns = 0;
        let review;
        function showPurchasePasteReview(options) {
            review = options;
            return { update(errors) { options.errors = errors; }, close: options.onClose };
        }
        require('node:vm').runInNewContext(codeInput + details + setup, {
            window: win, document: doc, WMS: { DocumentGrid, showPurchasePasteReview }, receiptPage, isOtherIn: false,
            inOrderSubmitting: false, renumberRows: noop, addNewRow, calcAmount: noop,
            showDropdown() { dropdowns++; }, findMaterialByCode: code => code && { code }, clearMaterialFields: noop,
            captureReceiptRowMeta: noop, restoreReceiptRowMeta: noop,
            lookup: { lookupMaterials: async codes => new Map(codes.filter(k => k !== 'BAD').map(code => [code, { code }])) },
            fillMaterialFields(row, mat) {
                row.querySelector('.material-code').value = mat.code;
                row.querySelector('.material-price').value = '9.00';
            }
        });
        const inst = win.inOrderGridClipboard;
        const cell = (tr, key = 'material_code') => tr.querySelector('td[data-column-key="' + key + '"]');
        const values = tr => ['.material-code', '.material-qty', '.material-price'].map(s => tr.querySelector(s).value);
        const first = addNewRow();
        assert.equal(await inst.executePaste('WL001\t100\t2.50', cell(first)), true);
        assert.deepEqual(values(first), ['WL001', '100', '2.50']);
        assert.equal(inst.undo(), true);
        assert.deepEqual(values(first), ['', '', '']);
        assert.equal(dropdowns, 0, '撤销不能弹出物料下拉框拦截下一次 Ctrl+Y');
        assert.equal(inst.redo(), true);
        assert.deepEqual(values(first), ['WL001', '100', '2.50']);
        assert.equal(dropdowns, 0);
        assert.equal(await inst.executePaste('X\t10', cell(first)), false);
        const physical = addNewRow();
        assert.equal(await inst.executePaste('B\t品牌\t名称\t规格\t件\t2\t3.50', cell(physical)), true);
        assert.deepEqual(values(physical), ['B', '2', '3.50']);
        physical.remove();
        keys.splice(0, keys.length, 'price', 'material_code', 'material_name', 'quantity');
        const second = addNewRow();
        assert.equal(await inst.executePaste('数量\t单价\t编码\r\n2\t3.60\t001\r\n4\t5.80\t001', cell(second, 'quantity')), true);
        assert.deepEqual(values(second), ['001', '2', '3.60']);
        assert.deepEqual(values(body.rows[2]), ['001', '4', '5.80']);
        assert.equal(inst.getSelectionRect().c1, 0);
        assert.equal(inst.getSelectionRect().c2, 3);
        const empty = addNewRow();
        const last = addNewRow();
        assert.equal(await inst.executePaste('编码\t数量\n' + 'A\t1\n'.repeat(1001), cell(empty)), false);
        assert.match(toasts.at(-1).msg, /最多粘贴 1000 行/);
        for (const text of ['A\t1\nB\t-1', 'A\t1\nBAD\t2', 'A\t1\n\t2', 'A\t1\nB\t2\t3',
            '物料编码\t数量\t数量\nA\t2\t3', 'A\t1\t-2', '物料编码\t单价\nA\t1', 'A\t1\t2\t3']) {
            assert.equal(await inst.executePaste(text, cell(empty)), false, text);
            review?.onClose();
            review = null;
            assert.deepEqual(values(empty), ['', '', '']);
        }
        last.dataset.sourcePurchaseOrderItemId = '101';
        assert.equal(await inst.executePaste('A\t1\nB\t2', cell(empty)), false);
        assert.equal(last.dataset.sourcePurchaseOrderItemId, '101');
        last.dataset.sourcePurchaseOrderItemId = '';
        last.querySelector('.material-qty').disabled = true;
        assert.equal(await inst.executePaste('A\t1\nB\t2', cell(empty)), false);
        assert.deepEqual(values(empty), ['', '', '']);
        cell(empty, 'price').hidden = true;
        assert.equal(await inst.executePaste('A\t1\t5', cell(empty)), false);
        cell(empty, 'price').hidden = false;
        receiptPage.pricesVisible = false;
        assert.equal(await inst.executePaste('A\t1\t5', cell(empty)), false);
        assert.equal(await inst.executePaste('物料代码\t数量\nA\t1', cell(empty)), true);
        assert.deepEqual(values(empty), ['A', '1', '9.00']);
        assert.deepEqual(values(first), ['WL001', '100', '2.50']);
        receiptPage.pricesVisible = true;
        last.querySelector('.material-qty').disabled = false;
        review = null;
        const sourceText = '编码\t数量\t单价\nA\t1\t1\nBAD\t2\t2\nC\t0\t3\nD\t4\t4\nE\t5\t-1\nF\t6\t6';
        const start = body.rows.length;
        assert.equal(await inst.executePaste(sourceText, cell(last)), false);
        assert.ok(review, '采购入库混合错误应保留全部原始行供一次核对');
        assert.equal(review.text, sourceText);
        assert.equal(review.headerRows, 1);
        assert.equal(review.startRow, start);
        assert.equal(review.rows.length, 6);
        const problems = () => Array.from(review.errors, e => [e.row - start + 1, e.colIndex]).sort();
        assert.deepEqual(problems(), [[2, 0], [3, 1], [5, 2]]);
        assert.deepEqual(values(last), ['', '', '']);
        assert.equal(body.rows.length, start);
        const edits = Array.from(review.rows, r => [...r]);
        edits[2][1] = '3';
        edits[4][2] = '5';
        assert.equal(await review.retry(edits), false);
        assert.deepEqual(problems(), [[2, 0]]);
        assert.deepEqual(values(last), ['', '', '']);
        edits[1][0] = 'B';
        last.dataset.sourcePurchaseOrderItemId = '101';
        assert.equal(await review.retry(edits), false);
        assert.deepEqual(values(last), ['', '', '']);
        last.dataset.sourcePurchaseOrderItemId = '';
        receiptPage.pricesVisible = false;
        assert.equal(await review.retry(edits), false);
        assert.deepEqual(values(last), ['', '', '']);
        receiptPage.pricesVisible = true;
        assert.equal(await review.retry(edits), true);
        review.onClose();
        assert.equal(await review.retry(edits), false);
        assert.deepEqual(Array.from(body.rows).slice(start - 1).map(values), edits);
        assert.equal(inst.undo(), true);
        assert.equal(body.rows.length, start);
        assert.deepEqual(values(last), ['', '', '']);
        assert.equal(inst.redo(), true);
        assert.deepEqual(Array.from(body.rows).slice(start - 1).map(values), edits);
        inst.destroy();
        table.remove();
    }

    // 5) T-06：产品入库 5 列特例（跨只读 brand 列）报错精准高亮 & 成功粘贴精准框选至 quantity
    {
        const table = makeElement('table', doc);
        table.id = 't06Table';
        const tbody = makeElement('tbody', doc);
        tbody.id = 't06Body';
        table.appendChild(tbody);
        doc.body.appendChild(table);
        const colDefs = [
            { key: 'material_code', label: '物料编码' },
            { key: 'box_no', label: '箱体编号' },
            { key: 'brand', label: '品牌', readonly: true },
            { key: 'material_name', label: '物料名称' },
            { key: 'spec', label: '规格' },
            { key: 'unit', label: '单位' },
            { key: 'quantity', label: '数量', type: 'number', numberRule: 'positive' }
        ];
        function makeProdRow() {
            const tr = makeElement('tr', doc);
            colDefs.forEach(c => {
                const td = makeElement('td', doc);
                td.dataset.columnKey = c.key;
                const inp = makeElement('input', doc);
                if (c.readonly) inp.readOnly = true;
                td.appendChild(inp);
                tr.appendChild(td);
            });
            tbody.appendChild(tr);
            return tr;
        }
        makeProdRow();
        const inst = Grid.attach({
            document: doc, table, bodyId: 't06Body',
            columns: colDefs,
            resolvePasteColumns: (text, visibleCols, startIdx) => {
                if (visibleCols[startIdx]?.key !== 'box_no') return null;
                const rows = Grid.parseTsv(text);
                if (rows.every(r => r.length === 5)) {
                    return {
                        columns: ['box_no', 'material_name', 'spec', 'unit', 'quantity'].map(k => colDefs.find(c => c.key === k)),
                        startColIndex: 0
                    };
                }
                return null;
            }
        });
        // 第 5 列数量非法：必须高亮到 quantity 而不是 spec
        const badOk = await inst.executePaste('BX1\t配电柜\t800*600\t台\tabc', tbody.rows[0].querySelector('td[data-column-key="box_no"]'));
        assert.equal(badOk, false);
        assert.equal(tbody.rows[0].querySelector('td[data-column-key="quantity"]').classList.contains('doc-grid-cell-error'), true);
        assert.equal(tbody.rows[0].querySelector('td[data-column-key="spec"]').classList.contains('doc-grid-cell-error'), false);
        // 合法 5 列粘贴：选区必须从 box_no(1) 覆盖到 quantity(6)
        const goodOk = await inst.executePaste('BX1\t配电柜\t800*600\t台\t3', tbody.rows[0].querySelector('td[data-column-key="box_no"]'));
        assert.equal(goodOk, true);
        const rect = inst.getSelectionRect();
        assert.equal(rect.c1, 1);
        assert.equal(rect.c2, 6);
        inst.destroy();
    }

    // 6) T-07 & T-08 & T-09b & T-10：拖列换序、弹窗隐藏清状态栏、可排序表头与详情输入框隔离、空态行过滤、盘点 0 vs 空值全链路
    {
        // T-07a 拖列换序后按新视觉列序复制粘贴 + T-09b 编辑页 colSpan 空态行跳过
        const table = makeElement('table', doc);
        table.id = 't07Table';
        const tbody = makeElement('tbody', doc);
        tbody.id = 't07Body';
        table.appendChild(tbody);
        doc.body.appendChild(table);
        // 插入空态占位行（colSpan=3）验证被跳过
        const emptyTr = makeElement('tr', doc);
        const emptyTd = makeElement('td', doc); emptyTd.colSpan = 3; emptyTr.appendChild(emptyTd);
        tbody.appendChild(emptyTr);
        const tr = makeElement('tr', doc);
        const tdA = makeElement('td', doc); tdA.dataset.columnKey = 'col_a';
        const inpA = makeElement('input', doc); tdA.appendChild(inpA);
        const tdB = makeElement('td', doc); tdB.dataset.columnKey = 'col_b';
        const inpB = makeElement('input', doc); tdB.appendChild(inpB);
        // 模拟用户拖动列把 col_b 换到 col_a 前面
        tr.appendChild(tdB); tr.appendChild(tdA);
        tbody.appendChild(tr);
        const inst = Grid.attach({
            document: doc, table, bodyId: 't07Body',
            columns: [{ key: 'col_a', label: 'A' }, { key: 'col_b', label: 'B' }]
        });
        assert.equal(await inst.executePaste('先B\t后A', tdB), true);
        assert.equal(inpB.value, '先B');
        assert.equal(inpA.value, '后A');
        // T-07b 隐藏表格或清除选区后，状态栏消失且 document copy 不再复制旧选区
        assert.ok(doc.body.querySelector('.doc-grid-status-bar'));
        table.style.display = 'none';
        let copiedVal = null;
        doc.dispatchEvent(makeEvent('copy', { clipboardData: { setData: (_t, v) => { copiedVal = v; } } }));
        assert.equal(copiedVal, null);
        assert.equal(doc.body.querySelector('.doc-grid-status-bar'), null);
        inst.destroy();

        // T-08：可排序表头普通单击只排序不选列 + readonlyMode 聚焦 input 不框选 + 跳过「本次出库」列
        const roTable = makeElement('table', doc);
        roTable.id = 't08Table';
        const roHead = makeElement('thead', doc);
        const roHeadTr = makeElement('tr', doc);
        const thCode = makeElement('th', doc); thCode.textContent = '物料编码'; thCode.classList.add('cb-detail-sortable');
        const thQty = makeElement('th', doc); thQty.textContent = '订单数量';
        const thOut = makeElement('th', doc); thOut.textContent = '本次出库';
        roHeadTr.appendChild(thCode); roHeadTr.appendChild(thQty); roHeadTr.appendChild(thOut);
        roHead.appendChild(roHeadTr);
        const roBody = makeElement('tbody', doc);
        const roTr = makeElement('tr', doc);
        const roTd0 = makeElement('td', doc); roTd0.textContent = 'M001';
        const roTd1 = makeElement('td', doc); roTd1.textContent = '10';
        const roTd2 = makeElement('td', doc);
        const roOutInput = makeElement('input', doc); roOutInput.value = '5'; roTd2.appendChild(roOutInput);
        roTr.appendChild(roTd0); roTr.appendChild(roTd1); roTr.appendChild(roTd2);
        roBody.appendChild(roTr);
        roTable.appendChild(roHead); roTable.appendChild(roBody);
        doc.body.appendChild(roTable);
        const roInst = Grid.attachReadonly(roTable, { document: doc });
        // 可排序表头普通 click 不触发选列
        thCode.dispatchEvent(makeEvent('click', { shiftKey: false }));
        assert.equal(roInst.getSelectionRect(), null);
        // Shift+Click 可排序表头正常选整列
        thCode.dispatchEvent(makeEvent('click', { shiftKey: true }));
        assert.deepEqual(roInst.getSelectionRect(), { r1: 0, r2: 0, c1: 0, c2: 0, rows: 1, cols: 1 });
        roInst.clearSelection();
        // 聚焦动态输入控件「本次出库」不触发选区蓝框
        roOutInput.dispatchEvent(makeEvent('focusin'));
        assert.equal(roInst.getSelectionRect(), null);
        // 选中订单数量并整行校验：本次出库列已被跳过不进入 TSV
        roTd0.dispatchEvent(makeEvent('pointerdown', { button: 0 }));
        roTd1.dispatchEvent(makeEvent('pointerdown', { button: 0, shiftKey: true }));
        assert.equal(roInst.getSelectedTsv(), 'M001\t10');
        roInst.destroy();

        // T-10：盘点单空值 vs 0 值在粘贴、清空、Ctrl+D、撤销全链路中 dataset.counted 与多行合计完全一致
        const chkTable = makeElement('table', doc);
        chkTable.id = 't10Table';
        const chkBody = makeElement('tbody', doc);
        chkBody.id = 't10Body';
        chkTable.appendChild(chkBody);
        doc.body.appendChild(chkTable);
        function makeCheckRow(sysStock) {
            const tr = makeElement('tr', doc);
            tr.dataset.counted = 'false';
            const tdSys = makeElement('td', doc); tdSys.dataset.columnKey = 'system_stock';
            const inpSys = makeElement('input', doc); inpSys.readOnly = true; inpSys.value = sysStock; tdSys.appendChild(inpSys);
            const tdAct = makeElement('td', doc); tdAct.dataset.columnKey = 'actual_stock';
            const inpAct = makeElement('input', doc); inpAct.classList.add('actual-stock'); tdAct.appendChild(inpAct);
            const tdDiff = makeElement('td', doc); tdDiff.dataset.columnKey = 'diff';
            const inpDiff = makeElement('input', doc); inpDiff.readOnly = true; inpDiff.classList.add('line-diff'); tdDiff.appendChild(inpDiff);
            tr.appendChild(tdSys); tr.appendChild(tdAct); tr.appendChild(tdDiff);
            chkBody.appendChild(tr);
            return tr;
        }
        const cr0 = makeCheckRow('10');
        const cr1 = makeCheckRow('10');
        function recalcCheck() {
            const rows = chkBody.rows;
            const allCounted = rows.every(r => r.dataset.counted === 'true' && r.querySelector('.actual-stock').value !== '');
            if (!allCounted) {
                rows.forEach(r => { r.querySelector('.line-diff').value = ''; });
                return;
            }
            const sum = rows.reduce((s, r) => s + Number(r.querySelector('.actual-stock').value), 0);
            rows[0].querySelector('.line-diff').value = String(sum - 10);
        }
        const chkInst = Grid.attach({
            document: doc, table: chkTable, bodyId: 't10Body',
            columns: [
                { key: 'system_stock', label: '账面', readonly: true },
                { key: 'actual_stock', selector: '.actual-stock', label: '本行实盘', type: 'number', numberRule: 'stocktake_nullable', allowFormula: true },
                { key: 'diff', label: '差异', readonly: true }
            ],
            recalcTotal: recalcCheck
        });
        assert.equal(await chkInst.executePaste('0\r\n3', cr0.querySelector('td[data-column-key="actual_stock"]')), true);
        assert.equal(cr0.dataset.counted, 'true');
        assert.equal(cr1.dataset.counted, 'true');
        assert.equal(cr0.querySelector('.line-diff').value, '-7');
        // 清空两格 -> counted 均回 false、diff 置空
        assert.equal(chkInst.clearSelectedCells(), true);
        assert.equal(cr0.dataset.counted, 'false');
        assert.equal(cr1.dataset.counted, 'false');
        assert.equal(cr0.querySelector('.line-diff').value, '');
        // 撤销清空 -> counted 均恢复 true、diff 恢复 -7
        assert.equal(chkInst.undo(), true);
        assert.equal(cr0.dataset.counted, 'true');
        assert.equal(cr1.dataset.counted, 'true');
        assert.equal(cr0.querySelector('.line-diff').value, '-7');
        chkInst.destroy();
    }
}

async function runCodeQueryTests() {
    const vm = require('node:vm');
    const read = file => require('node:fs').readFileSync(path.join(ROOT, 'app/static/js', file), 'utf8');
    const calls = [];
    let failAt = 0;
    const ctx = vm.createContext({
        document: {querySelector: () => null}, URLSearchParams, FormData: class {}, Map,
        async fetch(url) {
            const {pathname, search, searchParams} = new URL(url, 'https://fixture.invalid');
            const codes = searchParams.getAll('code');
            const bytes = Buffer.byteLength(search.slice(1));
            calls.push({codes, bytes, searchParams});
            if (bytes > 2048) throw Error('查询参数过长 ' + bytes);
            if (calls.length === failAt) throw Error('模拟分批查询失败');
            const response = pathname === '/sales/availability'
                ? {items: Object.fromEntries(codes.map(code => [code, {available: 7}])), warehouse: '库存仓'}
                : {data: codes.map(code => ({code}))};
            return {ok: true, status: 200, json: async () => ({status: 'success', ...response})};
        }
    });
    ctx.window = ctx;
    vm.runInContext(read('api.js'), ctx);
    vm.runInContext(read('document-grid-clipboard.js'), ctx);
    const codes = Array.from({length: 200}, (_, i) => String(100000 + i));
    const materials = [];
    const lookup = ctx.WMS.DocumentGrid.createMaterialLookup({materials, getWarehouse: () => '库存仓'});
    await lookup.lookupMaterials(codes);
    assert.deepEqual(calls.map(c => c.bytes), [2041, 433]);
    assert.ok(calls.every(c => c.searchParams.get('warehouse') === '库存仓'));
    assert.deepEqual(materials.map(m => m.code), codes);

    calls.length = 0;
    const mixed = codes.map(code => '物料 &+%/' + code);
    const other = ctx.WMS.DocumentGrid.createMaterialLookup({getWarehouse: () => '二仓 & A', quantityOnly: true});
    const found = await other.lookupMaterials(mixed);
    assert.ok(calls.length > 2 && calls.every(c => c.searchParams.get('warehouse') === '二仓 & A'
        && c.searchParams.get('quantity_only') === '1'));
    assert.deepEqual(calls.flatMap(c => c.codes), mixed);
    assert.ok(mixed.every(code => found.get(code).code === code));

    calls.length = materials.length = 0;
    failAt = 2;
    await assert.rejects(lookup.lookupMaterials(codes), /模拟分批查询失败/);
    assert.equal(materials.length, 0);
    calls.length = 0;
    failAt = 3;
    await assert.rejects(lookup.lookupMaterials([...codes, '100200']), /模拟分批查询失败/);
    assert.equal(materials.length, 0);
    calls.length = failAt = 0;
    const many = Array.from({length: 5000}, (_, i) => String(100000 + i));
    await lookup.lookupMaterials(many);
    assert.deepEqual(materials.map(m => m.code), many);
    assert.ok(calls.every(c => c.codes.length <= 200 && c.bytes <= 2048));
    calls.length = 0;
    const exact = [...codes.slice(0, 166), 'A'.repeat(13)];
    await lookup.lookupMaterials(exact);
    assert.deepEqual(calls.map(c => c.bytes), [2048]);

    calls.length = 0;
    let toggle;
    const rows = [];
    const tbody = {rows, replaceChildren() { rows.length = 0; }, insertRow() {
        const row = [];
        rows.push(row);
        return {insertCell() { const cell = {}; row.push(cell); return cell; }};
    }};
    const panel = {open: true, dataset: {url: '/sales/availability', order: '12'},
        querySelector: s => s === 'table' ? {tBodies: [tbody]} : {},
        addEventListener: (name, fn) => { if (name === 'toggle') toggle = fn; }};
    ctx.clearTimeout = clearTimeout;
    ctx.document = {
        querySelector: s => s === '[data-sales-availability]' ? panel : {value: '3', addEventListener() {}},
        querySelectorAll: () => mixed.map(value => ({dataset: {}, value})),
        getElementById: () => null, addEventListener() {}
    };
    vm.runInContext(read('pages/sales-availability.js'), ctx);
    toggle();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(rows.map(row => row[0].textContent), mixed);
    assert.ok(calls.every(c => c.codes.length <= 100 && c.searchParams.get('warehouse_id') === '3'
        && c.searchParams.get('order_id') === '12'));
}


(async () => {
    runPureTests();
    await runCodeQueryTests();
    await runDomRuntimeTests();
    await runAuditRegressionTests();
    console.log('ALL document-grid-clipboard TESTS PASSED');
})().catch(err => {
    console.error(err);
    process.exit(1);
});
