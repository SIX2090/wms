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
        isConnected: true,
        textContent: '',
        innerHTML: '',
        classList: {
            add: (...c) => c.forEach(x => classes.add(x)),
            remove: (...c) => c.forEach(x => classes.delete(x)),
            contains: c => classes.has(c)
        },
        appendChild(child) {
            child.parentNode = el;
            el.children.push(child);
            return child;
        },
        insertBefore(child, ref) {
            child.parentNode = el;
            const idx = el.children.indexOf(ref);
            if (idx < 0) el.children.push(child);
            else el.children.splice(idx, 0, child);
            return child;
        },
        remove() {
            if (!el.parentNode) return;
            const idx = el.parentNode.children.indexOf(el);
            if (idx >= 0) el.parentNode.children.splice(idx, 1);
            el.parentNode = null;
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
            function walk(node) {
                for (const ch of node.children) {
                    if (matchesAny(ch, parts)) out.push(ch);
                    walk(ch);
                }
            }
            walk(el);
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

    // G. 右键菜单防双弹冒泡 + 委托调用原单据新增行/插入行/复制行/删除行回调
    const rowActionCalls = [];
    const ctxInstance = grid.attach({
        document: doc,
        table,
        bodyId: 'testBody',
        columns: [
            { key: 'material_code', selector: '.material-code', label: '物料编码' },
            { key: 'quantity', selector: '.material-qty', label: '数量' }
        ],
        rowActions: {
            add: () => rowActionCalls.push('add'),
            insert: () => rowActionCalls.push('insert'),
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
    const menuBtns = doc.body.querySelectorAll('.doc-grid-context-item');
    const clickLabel = label => {
        const btn = menuBtns.find(b => b.innerHTML.includes(label));
        assert.ok(btn, '右键菜单应保留：' + label);
        btn.dispatchEvent(makeEvent('click'));
    };
    clickLabel('新增行');
    tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('contextmenu', { clientX: 20, clientY: 20 }));
    doc.body.querySelectorAll('.doc-grid-context-item').find(b => b.innerHTML.includes('插入行')).dispatchEvent(makeEvent('click'));
    tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('contextmenu', { clientX: 20, clientY: 20 }));
    doc.body.querySelectorAll('.doc-grid-context-item').find(b => b.innerHTML.includes('复制行')).dispatchEvent(makeEvent('click'));
    tbody.rows[0].querySelector('td[data-column-key="material_code"]').dispatchEvent(makeEvent('contextmenu', { clientX: 20, clientY: 20 }));
    doc.body.querySelectorAll('.doc-grid-context-item').find(b => b.innerHTML.includes('删除行')).dispatchEvent(makeEvent('click'));
    assert.deepEqual(rowActionCalls, ['add', 'insert', 'copy', 'remove']);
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

(async () => {
    runPureTests();
    await runDomRuntimeTests();
    console.log('ALL document-grid-clipboard TESTS PASSED');
})().catch(err => {
    console.error(err);
    process.exit(1);
});
