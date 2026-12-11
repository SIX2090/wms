'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const draftMod = require(path.join(ROOT, 'app/static/js/document-draft-autosave.js'));

function makeStorage(failWrite = false) {
    const map = new Map();
    return {
        getItem: k => (map.has(k) ? map.get(k) : null),
        setItem: (k, v) => {
            if (failWrite) throw new Error('QuotaExceededError');
            map.set(k, String(v));
        },
        removeItem: k => map.delete(k),
        _map: map
    };
}

function makeNode(tag) {
    const listeners = new Map();
    const attrs = new Map();
    const node = {
        tagName: tag.toUpperCase(),
        id: '',
        name: '',
        type: 'text',
        value: '',
        checked: false,
        readOnly: false,
        disabled: false,
        className: '',
        textContent: '',
        dataset: {},
        parentNode: null,
        children: [],
        get firstChild() { return node.children[0] || null; },
        get rows() { return node.children.filter(c => c.tagName === 'TR'); },
        get cells() { return node.children.filter(c => c.tagName === 'TD' || c.tagName === 'TH'); },
        setAttribute(k, v) { attrs.set(k, v); },
        getAttribute(k) { return attrs.get(k); },
        appendChild(ch) { ch.parentNode = node; node.children.push(ch); return ch; },
        insertBefore(ch, ref) {
            ch.parentNode = node;
            const i = node.children.indexOf(ref);
            if (i < 0) node.children.push(ch);
            else node.children.splice(i, 0, ch);
            return ch;
        },
        remove() {
            if (!node.parentNode) return;
            const i = node.parentNode.children.indexOf(node);
            if (i >= 0) node.parentNode.children.splice(i, 1);
            node.parentNode = null;
        },
        contains(t) {
            let cur = t;
            while (cur) { if (cur === node) return true; cur = cur.parentNode; }
            return false;
        },
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(fn);
        },
        removeEventListener(type, fn) {
            const arr = listeners.get(type);
            if (!arr) return;
            const i = arr.indexOf(fn);
            if (i >= 0) arr.splice(i, 1);
        },
        dispatchEvent(ev) {
            let cur = node;
            while (cur) {
                const fns = cur._listeners.get(ev.type) || [];
                fns.forEach(fn => fn(ev));
                if (!ev.bubbles) break;
                cur = cur.parentNode;
            }
        },
        querySelectorAll(sel) {
            const parts = sel.split(',').map(s => s.trim());
            const out = [];
            (function walk(n) {
                for (const ch of n.children) {
                    const hit = parts.some(p => {
                        const mKey = p.match(/^td\[data-column-key="([^"]+)"\]$/);
                        if (mKey) return ch.tagName === 'TD' && ch.dataset.columnKey === mKey[1];
                        const mName = p.match(/^\[name="([^"]+)"\]$/);
                        if (mName) return ch.name === mName[1];
                        if (p === 'input:not([type="hidden"])') return ch.tagName === 'INPUT' && ch.type !== 'hidden';
                        if (p.startsWith('.')) return String(ch.className || '').split(/\s+/).includes(p.slice(1));
                        return ch.tagName === p.toUpperCase();
                    });
                    if (hit) out.push(ch);
                    walk(ch);
                }
            })(node);
            return out;
        },
        querySelector(sel) { return node.querySelectorAll(sel)[0] || null; },
        _listeners: listeners
    };
    return node;
}

function buildTestPage() {
    const doc = makeNode('document');
    doc.createElement = tag => makeNode(tag);
    doc.getElementById = id => {
        let found = null;
        (function walk(n) {
            for (const ch of n.children) {
                if (ch.id === id) { found = ch; return; }
                walk(ch);
                if (found) return;
            }
        })(doc);
        return found;
    };
    const form = makeNode('form'); form.id = 'testForm';
    const remark = makeNode('input'); remark.id = 'headerRemark'; remark.name = 'remark';
    const csrf = makeNode('input'); csrf.name = 'csrf_token'; csrf.value = 'SECRET_CSRF';
    const tbody = makeNode('tbody'); tbody.id = 'testBody';
    form.appendChild(remark);
    form.appendChild(csrf);
    form.appendChild(tbody);
    doc.appendChild(form);

    function createRow() {
        const tr = makeNode('tr');
        const tdCode = makeNode('td'); tdCode.dataset.columnKey = 'material_code';
        const inpCode = makeNode('input'); inpCode.className = 'material-code'; tdCode.appendChild(inpCode);
        const tdQty = makeNode('td'); tdQty.dataset.columnKey = 'quantity';
        const inpQty = makeNode('input'); inpQty.className = 'material-qty'; tdQty.appendChild(inpQty);
        tr.appendChild(tdCode); tr.appendChild(tdQty);
        tbody.appendChild(tr);
        return tr;
    }
    createRow();
    return { doc, form, remark, tbody, createRow };
}

(async () => {
    global.Event = function Event(type, opts) { return { type, bubbles: !!(opts && opts.bubbles) }; };
    global.showToast = () => {};

    // 1. 纯函数校验
    assert.equal(draftMod.isDraftExpired({ savedAt: Date.now() - 8 * 86400 * 1000 }, Date.now()), true);
    assert.equal(draftMod.isDraftExpired({ savedAt: Date.now() - 60 * 1000 }, Date.now()), false);
    assert.equal(draftMod.hasMeaningfulDraft({ rows: [{ material_code: '', quantity: '0' }] }), false);
    assert.equal(draftMod.hasMeaningfulDraft({ rows: [{ material_code: 'M001', quantity: '2' }] }), true);

    // 2. 只读表单不挂载
    const pRo = buildTestPage();
    assert.equal(draftMod.attach({ document: pRo.doc, form: 'testForm', bodyId: 'testBody', scope: 'ro:1', readonly: true, storage: makeStorage() }), null);

    // 3. 自动保存（跳过 csrf_token）、重开弹提示条、点击恢复精确还原、提交 clear() 防 beforeunload 写回
    const storage = makeStorage();
    const p1 = buildTestPage();
    const d1 = draftMod.attach({
        document: p1.doc, form: 'testForm', bodyId: 'testBody', scope: 'sales:new', storage,
        createRow: p1.createRow
    });
    p1.remark.value = '加急发货';
    p1.tbody.rows[0].querySelector('.material-code').value = 'M001';
    p1.tbody.rows[0].querySelector('.material-qty').value = '8';
    const r2 = p1.createRow();
    r2.querySelector('.material-code').value = 'M002';
    r2.querySelector('.material-qty').value = '3.5';
    assert.equal(d1.saveNow(), true);
    const saved = d1.read();
    assert.equal(saved.rows.length, 2);
    assert.equal(saved.header['#headerRemark'], '加急发货');
    assert.equal(saved.header['[name="csrf_token"]'], undefined);
    d1.destroy();

    // 模拟刷新页面重新打开：检测到草稿 -> 顶部出现提示条 -> 点恢复草稿
    const p2 = buildTestPage();
    let restoredCodes = [];
    let recalcCount = 0;
    const d2 = draftMod.attach({
        document: p2.doc, form: 'testForm', bodyId: 'testBody', scope: 'sales:new', storage,
        createRow: p2.createRow,
        restoreMaterialCode: (tr, code) => {
            restoredCodes.push(code);
            tr.querySelector('.material-code').value = code;
        },
        recalcTotal: () => { recalcCount++; }
    });
    const banner = p2.form.querySelector('.wms-doc-draft-banner');
    assert.ok(banner, '检测到有效草稿应显示提示条');
    banner.querySelector('.wms-doc-draft-restore').dispatchEvent({ type: 'click', bubbles: false });
    assert.equal(p2.remark.value, '加急发货');
    assert.equal(p2.tbody.rows.length, 2);
    assert.deepEqual(restoredCodes, ['M001', 'M002']);
    assert.equal(p2.tbody.rows[1].querySelector('.material-qty').value, '3.5');
    assert.equal(recalcCount, 1);

    // 模拟提交成功后 clear()：即使立即触发 beforeunload 也绝不把草稿写回
    d2.scheduleSave();
    d2.clear();
    assert.equal(d2.read(), null);
    assert.equal(d2.saveNow(), false);
    assert.equal(d2.read(), null);
    d2.destroy();

    // 4. 过期草稿打开即自动清理不弹提示条
    const expStorage = makeStorage();
    expStorage.setItem(draftMod.STORAGE_PREFIX + 'sales:old', JSON.stringify({
        savedAt: Date.now() - 10 * 86400 * 1000,
        rows: [{ material_code: 'OLD', quantity: '1' }]
    }));
    const p3 = buildTestPage();
    const d3 = draftMod.attach({ document: p3.doc, form: 'testForm', bodyId: 'testBody', scope: 'sales:old', storage: expStorage });
    assert.equal(p3.form.querySelector('.wms-doc-draft-banner'), null);
    assert.equal(expStorage.getItem(draftMod.STORAGE_PREFIX + 'sales:old'), null);
    d3.destroy();

    // 5. 存储配额异常静默降级不崩溃
    const failStorage = makeStorage(true);
    const p4 = buildTestPage();
    const d4 = draftMod.attach({ document: p4.doc, form: 'testForm', bodyId: 'testBody', scope: 'sales:quota', storage: failStorage });
    p4.tbody.rows[0].querySelector('.material-code').value = 'M001';
    assert.equal(d4.saveNow(), false);
    d4.destroy();

    // 恢复不得覆盖服务器绑定的单号，来源行要随本地明细一起恢复。
    const sourcePage = buildTestPage();
    const identity = makeNode('input');
    identity.name = 'order_id';
    identity.value = '42';
    identity.dataset.draftIgnore = '1';
    sourcePage.form.appendChild(identity);
    const scopedStorage = makeStorage();
    const sourceConfig = {
        document: sourcePage.doc, form: 'testForm', bodyId: 'testBody',
        scope: 'in_order:采购入库:42', storage: scopedStorage,
        captureRowMeta: row => ({ source: row.dataset.source }),
        restoreRowMeta: (row, meta) => { row.dataset.source = meta.source; }
    };
    const sourceDraft = draftMod.attach(sourceConfig);
    const sourceRow = sourcePage.tbody.rows[0];
    assert.equal(sourceDraft.isDirty(), false);
    sourceRow.dataset.source = 'po-line-88';
    sourceRow.querySelector('.material-code').value = 'M003';
    sourcePage.remark.dispatchEvent(new Event('input', { bubbles: true }));
    assert.equal(sourceDraft.isDirty(), true);
    assert.equal(sourceDraft.saveNow(), true);
    const raw = sourceDraft.read();
    assert.equal(raw.header['[name="order_id"]'], undefined);
    raw.header['[name="order_id"]'] = 'legacy-wrong-id';
    scopedStorage.setItem(draftMod.STORAGE_PREFIX + sourceConfig.scope, JSON.stringify(raw));
    sourceRow.dataset.source = '';
    assert.equal(sourceDraft.restore(), true);
    assert.equal(sourceRow.dataset.source, 'po-line-88');
    assert.equal(identity.value, '42');
    sourceDraft.clear();
    assert.equal(sourceDraft.isDirty(), false);
    sourceDraft.destroy();

    console.log('ALL document-draft-autosave TESTS PASSED');
})().catch(err => {
    console.error(err);
    process.exit(1);
});
