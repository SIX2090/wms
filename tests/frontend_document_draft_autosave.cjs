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

    // BUG-2027-01-02-642 只换包装不改数值时也需要保存。恢复来源以后才允许按原行校验包装。
    {
        const p = buildTestPage();
        const tr = p.tbody.rows[0];
        tr.querySelector('.material-code').value = 'RETRY';
        tr.querySelector('.material-qty').value = '2';
        tr.dataset.source = '42';
        const pack = {pack_id:'3', ratio:'12', key:'code=RETRY&source=42&purpose=return'};
        global.WMS.capturePackDraft = row => row.currentPack;
        global.WMS.restorePackDraft = (row, value) => {
            assert.equal(row.dataset.source, '42');
            row.currentPack = value;
        };
        const guard = draftMod.attach({document:p.doc, form:'testForm', bodyId:'testBody',
            scope:'return:pack', storage:makeStorage(),
            captureRowMeta: row => ({source:row.dataset.source}),
            restoreRowMeta: (row, meta) => {row.dataset.source = meta.source;}
        });
        tr.currentPack = pack;
        assert.equal(guard.saveNow(), true);
        assert.deepEqual(guard.read().rows[0].packDraft, pack);
        delete tr.currentPack;
        delete tr.dataset.source;
        assert.equal(guard.restore(), true);
        assert.deepEqual(tr.currentPack, pack);
        guard.destroy();
        delete global.WMS.capturePackDraft;
        delete global.WMS.restorePackDraft;
    }

    // 1. 纯函数校验
    assert.equal(draftMod.isDraftExpired({ savedAt: Date.now() - 8 * 86400 * 1000 }, Date.now()), true);
    assert.equal(draftMod.isDraftExpired({ savedAt: Date.now() - 60 * 1000 }, Date.now()), false);
    assert.equal(draftMod.hasMeaningfulDraft({ rows: [{ material_code: '', quantity: '0' }] }), false);
    assert.equal(draftMod.hasMeaningfulDraft({ rows: [{ material_code: 'M001', quantity: '2' }] }), true);

    // F36：仅翻单预选仓是初值。真实切回原默认仓、其他合成联动仍需防丢。
    for (const name of ['warehouse_id', 'from_warehouse', 'issue_warehouse_id']) {
        const page = buildTestPage();
        const wh = makeNode('select');
        wh.name = name;
        wh.value = '1';
        page.form.appendChild(wh);
        const draft = draftMod.attach({document:page.doc, form:page.form, bodyId:'testBody',
            scope:'warehouse:' + name, storage:makeStorage()});
        wh.value = '2';
        wh.dispatchEvent({type:'change', target:wh, bubbles:true, detail:{wmsWarehousePreset:true}});
        assert.equal(draft.isDirty(),false,name);
        assert.equal(draft.saveNow(),false,name);
        wh.value = '1';
        wh.dispatchEvent({type:'change', target:wh, bubbles:true, isTrusted:true});
        assert.equal(draft.isDirty(),true,name);
        wh.value = '2';
        wh.dispatchEvent(new Event('change',{bubbles:true}));
        assert.equal(draft.isDirty(),false,name);
        page.remark.value = '合成备注';
        page.remark.dispatchEvent(new Event('change',{bubbles:true}));
        assert.equal(draft.isDirty(),true,name);
        assert.equal(draft.saveNow(),true,name);
        assert.deepEqual(draft.read().header,{'#headerRemark':'合成备注'});
        draft.destroy();
    }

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

    // Header-only edits compare with server defaults, even if accessibility
    // adds a runtime ID after attach. Clearing the original value is a change.
    const onlyHeader = makeStorage();
    const headerPage = buildTestPage();
    headerPage.remark.id = '';
    headerPage.remark.value = 'server note';
    const h1 = draftMod.attach({document:headerPage.doc,form:headerPage.form,
        bodyId:'testBody',scope:'purchase:header-test',storage:onlyHeader});
    assert.equal(h1.saveNow(),false, 'untouched server header must not create a draft');
    headerPage.remark.id = 'wms-document-field-88';
    headerPage.remark.value = '';
    headerPage.remark.dispatchEvent(new Event('input', {bubbles:true}));
    assert.equal(h1.isDirty(),true);
    assert.equal(h1.saveNow(),true);
    assert.equal(h1.read().header['[name="remark"]'],'');
    assert.deepEqual(h1.read().rows,[]);
    headerPage.remark.value = 'server note';
    assert.equal(h1.isDirty(),false, 'return to server value is not dirty');
    assert.equal(h1.saveNow(),false, 'reverted edit must remove its stale draft');
    h1.destroy();

    // A same-browser note never appears under a different actor, role, route,
    // warehouse or stale revision. Read-only permission is still enforced.
    const guardedStorage = makeStorage();
    global.location = {pathname:'/purchase_order/7',search:'?mode=edit'};
    global.sessionStorage = makeStorage();
    Object.defineProperty(global,'crypto',{configurable:true,value:{getRandomValues(buffer){
        buffer.fill(991);return buffer;
    }}});
    const workspace = (owner,role,rev,warehouse) => {
        const page = buildTestPage();
        const id = makeNode('div');id.id='wmsDocumentPage';
        id.dataset.sheetOwner=owner;id.dataset.role=role;page.doc.appendChild(id);
        const native = page.doc.querySelector.bind(page.doc);
        page.doc.querySelector = selector => selector.startsWith('meta[') ? {content:rev} : native(selector);
        const f = page.form.querySelector.bind(page.form);
        page.form.querySelector = selector => selector==='[name="warehouse_id"]' ? {value:warehouse} : f(selector);
        const inst = draftMod.attach({document:page.doc,form:page.form,bodyId:'testBody',scope:'purchase:7',storage:guardedStorage});
        return [page,inst];
    };
    let [pw,dw]=workspace('7','warehouse','rev-a','A');
    pw.remark.value='isolated private note';
    assert.equal(dw.saveNow(),true);
    const originalKey=dw.storageKey;
    dw.destroy();
    for (const partial of [
        ['8','warehouse','rev-a','A'],['7','viewer','rev-a','A'],['7','warehouse','rev-a','B']
    ]) {
        [,dw]=workspace(...partial);
        assert.equal(dw.read(),null,'foreign context cannot restore draft');
        dw.destroy();
    }
    [,dw]=workspace('7','warehouse','rev-a','A');
    assert.equal(dw.read().header['#headerRemark'],'isolated private note');
    dw.destroy();
    [,dw]=workspace('7','warehouse','rev-b','A');
    assert.equal(dw.read(),null,'new server revision must reject the stale draft');
    assert.equal(guardedStorage.getItem(originalKey),null);
    dw.destroy();
    [,dw]=workspace('7','warehouse','','A');
    assert.equal(dw,null,'existing record without reliable revision cannot attach local recovery');

    // Specialised editors may keep validated business intent, never the
    // hidden field itself. Recovery dispatches it only to the owning adapter.
    const ownerAdapter = buildTestPage();
    let savedIntent = '';
    let recoveredIntent = '';
    const adapter = draftMod.attach({
        document:ownerAdapter.doc, form:ownerAdapter.form, headersOnly:true,
        scope:'specialised-adapter', storage:makeStorage(),
        captureHeaderExtras:() => ({trustedPickerIntent:savedIntent}),
        restoreHeaderExtras:payload => { recoveredIntent = payload.trustedPickerIntent; }
    });
    savedIntent='CODE-A';
    adapter.scheduleSave();
    assert.equal(adapter.saveNow(),true);
    savedIntent='';
    assert.equal(adapter.restore(),true);
    assert.equal(recoveredIntent,'CODE-A');
    adapter.destroy();

    // A new, source-backed form still has no existing server document revision.
    // The same origin ID with changed server-prefilled rows must not restore.
    global.location = {pathname:'/purchase_order/add',search:'?source_purchase_order_id=7'};
    const sourceBasisForm = quantity => {
        const page = buildTestPage();
        const sheet = makeNode('div');
        sheet.id='wmsDocumentPage';sheet.dataset.sheetOwner='7';sheet.dataset.role='warehouse';
        page.doc.appendChild(sheet);
        const row=page.tbody.rows[0];
        row.querySelector('.material-code').value='SOURCE';
        row.querySelector('.material-qty').value=String(quantity);
        const inst=draftMod.attach({document:page.doc,form:page.form,bodyId:'testBody',scope:'purchase:new',storage:guardedStorage});
        return [page,inst];
    };
    let [sourceBasisPage,sourceBasisDraft]=sourceBasisForm(2);
    sourceBasisPage.remark.value='my pending source-backed edit';
    assert.equal(sourceBasisDraft.saveNow(),true);
    const sourceBasisKey=sourceBasisDraft.storageKey;
    sourceBasisDraft.destroy();
    [,sourceBasisDraft]=sourceBasisForm(2);
    assert.equal(sourceBasisDraft.read().header['#headerRemark'],'my pending source-backed edit');
    sourceBasisDraft.destroy();
    [sourceBasisPage,sourceBasisDraft]=sourceBasisForm(3);
    assert.equal(sourceBasisDraft.read(),null,'same source identity, different initial rows must not restore');
    assert.equal(sourceBasisDraft.restore(),false);
    assert.equal(sourceBasisPage.tbody.rows[0].querySelector('.material-qty').value,'3');
    assert.ok(guardedStorage.getItem(sourceBasisKey),'old draft is not erased when a new source snapshot appears');
    sourceBasisDraft.destroy();

    // Row deletion as the first operation emits no form input/change event.
    // The MutationObserver must persist the remaining business row on its own.
    let changedRows;
    global.MutationObserver = class {
        constructor(fn) { changedRows = fn; }
        observe() {}
        disconnect() {}
    };
    const rowsStore = makeStorage();
    const setupRows = (scope = 'rows:order', storage = rowsStore) => {
        const page = buildTestPage();
        page.createRow();
        page.tbody.rows.forEach((row,index) => {
            row.dataset.originalLine = String(80 + index);
            row.querySelector('.material-code').value = 'MAT-' + index;
            row.querySelector('.material-qty').value = String(index + 2);
        });
        const instance = draftMod.attach({
            document:page.doc,form:page.form,bodyId:'testBody',scope,storage,
            createRow:page.createRow,
            captureRowMeta:row => ({id:row.dataset.originalLine}),
            restoreRowMeta:(row,meta) => { row.dataset.originalLine = meta.id; }
        });
        return [page,instance];
    };
    let [rowsPage, rowsDraft] = setupRows();
    const first = rowsPage.tbody.rows[0];
    first.remove();rowsPage.tbody.appendChild(first);changedRows();
    assert.equal(rowsDraft.isDirty(),false,'pure row reorder must not count as an edit');
    first.remove();changedRows();
    assert.equal(rowsDraft.isDirty(),true,'the first action may delete an existing row');
    await new Promise(resolve => setTimeout(resolve,450));
    assert.equal(rowsDraft.read().rows[0].rowMeta.id,'81','no form event or manual flush is required');
    rowsPage.tbody.appendChild(first);changedRows();
    await new Promise(resolve => setTimeout(resolve,450));
    assert.equal(rowsDraft.isDirty(),false);
    assert.equal(rowsDraft.read(),null,'a structural revert must clear the stale draft automatically');
    first.remove();changedRows();
    await new Promise(resolve => setTimeout(resolve,450));
    assert.equal(rowsDraft.read().rows[0].rowMeta.id,'81');
    rowsDraft.destroy();
    [rowsPage, rowsDraft] = setupRows();
    assert.equal(rowsDraft.restore(),true);
    assert.equal(rowsPage.tbody.rows.length,1);
    assert.equal(rowsPage.tbody.rows[0].dataset.originalLine,'81','restore must keep the surviving original line ID');
    assert.equal(rowsPage.tbody.rows[0].querySelector('.material-qty').value,'3');
    rowsDraft.clear();rowsDraft.destroy();
    delete global.MutationObserver;

    // Existing revisions can survive a price switch. Read the actual table scope
    // and exercise cross-layout and legacy recovery with the real storage adapter.
    const table = require('node:fs').readFileSync(path.join(ROOT, 'app/templates/document_table_form.html'), 'utf8');
    const scopeExpr = table.match(/window\.docTableDraftGuard\s*=\s*window\.WMS\.DocumentDraft\.attach\(\{\s*scope:\s*([\s\S]*?),\s*form:/);
    assert.ok(scopeExpr, 'table draft binding');
    const scopeFor = (docType, prices, docId) => require('node:vm').runInNewContext('(' + scopeExpr[1] + ')', {
        docType, docId, document:{getElementById:id => id === 'docTable' ? {dataset:{showPrices:String(prices)}} : null}
    });
    for (const docType of ['transfer', 'bom']) {
        for (const mode of [0, 1]) {
            for (const docId of ['new', '7']) {
                const storage = makeStorage();
                const scope = scopeFor(docType, mode, docId);
                const [legacy, old] = setupRows('doc_table:' + docType + ':' + docId, storage);
                legacy.tbody.rows[0].remove();
                if (docType === 'transfer') legacy.tbody.rows[0].dataset.originalLine = '';
                assert.equal(old.saveNow(), true);
                const prior = storage.getItem(old.storageKey);
                old.destroy();
                const [edited, draft] = setupRows(scope, storage);
                assert.equal(draft.restore(), false, docType + ' must reject older drafts');
                assert.equal(storage.getItem(old.storageKey), prior);
                edited.tbody.rows[0].remove();
                assert.equal(draft.saveNow(), true);
                const key = draft.storageKey;
                const saved = storage.getItem(key);
                draft.destroy();
                const [fresh, blocked] = setupRows(scopeFor(docType, 1 - mode, docId), storage);
                assert.equal(blocked.restore(), false, docType + ' must isolate price layouts');
                assert.equal(fresh.tbody.rows.length, 2);
                assert.equal(storage.getItem(key), saved);
                blocked.destroy();
                const [same, allowed] = setupRows(scopeFor(docType, mode, docId), storage);
                assert.equal(allowed.restore(), true);
                assert.equal(same.tbody.rows.length, 1);
                assert.equal(same.tbody.rows[0].dataset.originalLine, '81');
                assert.equal(same.tbody.rows[0].querySelector('.material-qty').value, '3');
                allowed.destroy();
            }
        }
    }
    for (const docType of ['check', 'requisition']) {
        for (const mode of [0, 1]) assert.equal(scopeFor(docType, mode, '7'), 'doc_table:' + docType + ':7');
    }

    // 2027-01-02 复核专项回归：历史单翻回空白单 / 保存并新增时，子页 DOMContentLoaded
    // 先挂载 DocumentDraft，随后父页 load / wms:sheet-changed 轮换 frameElement.dataset.wmsTabId。
    // 1) 未录入时必须撤除旧 tabId 的残留草稿提示条，录入内容写入新 tabId，刷新按新 tabId 100% 恢复；
    // 2) 若用户在轮换前已抢先输入，syncTabId() 必须将已录入内容无损迁移至新 tabId 并清理旧键。
    {
        const timingStorage = makeStorage();
        global.location = { pathname: '/out_order/add', search: '' };
        global.sessionStorage = makeStorage();
        const makeBlankDoc = tabId => {
            global.frameElement = { dataset: { wmsTabId: tabId } };
            const page = buildTestPage();
            const sheet = makeNode('div');
            sheet.id = 'wmsDocumentPage';
            sheet.dataset.sheetOwner = '7';
            sheet.dataset.role = 'warehouse';
            sheet.dataset.kind = '领料单';
            page.doc.appendChild(sheet);
            const inst = draftMod.attach({
                document: page.doc, form: page.form, bodyId: 'testBody',
                scope: 'out_order:new', storage: timingStorage
            });
            return [page, inst];
        };

        // 预设旧 tabId (tab-old) 存在一份未清理的历史空白草稿
        let [oldPage, oldDraft] = makeBlankDoc('tab-old');
        oldPage.remark.value = '旧空白单残留草稿';
        assert.equal(oldDraft.saveNow(), true);
        const oldKey = oldDraft.storageKey;
        oldDraft.destroy();

        // 模拟历史单翻回空白单：attach 时 frameElement 仍是 tab-old
        let [returnedPage, returnedDraft] = makeBlankDoc('tab-old');
        assert.ok(returnedPage.form.children.some(c => c.className && c.className.includes('wms-doc-draft-banner')),
            'attach 在旧 tabId 上会先看到旧草稿横幅');
        // 随后父页 syncDocument 在 load / wms:sheet-changed 轮换为 tab-new
        global.frameElement.dataset.wmsTabId = 'tab-new';
        assert.equal(typeof returnedDraft.syncTabId, 'function', 'DocumentDraft 实例必须暴露 syncTabId()');
        returnedDraft.syncTabId();
        assert.equal(returnedPage.form.children.some(c => c.className && c.className.includes('wms-doc-draft-banner')), false,
            '切换到新 tabId 后必须立即撤除旧 tabId 的误弹草稿横幅');
        assert.notEqual(returnedDraft.storageKey, oldKey, 'storageKey 必须动态跟随新 tabId');
        // 录入新内容并保存
        returnedPage.remark.value = '翻回空白单后的新录入';
        returnedPage.form.dispatchEvent({ type: 'input', target: returnedPage.remark });
        assert.equal(returnedDraft.saveNow(), true);
        const newKey = returnedDraft.storageKey;
        assert.notEqual(newKey, oldKey);
        returnedDraft.destroy();

        // 模拟 F5 刷新：父页以 tab-new 重建该空白标签，必须 100% 恢复刚录入内容
        let [reloadedPage, reloadedDraft] = makeBlankDoc('tab-new');
        assert.equal(reloadedDraft.read()?.header?.['#headerRemark'], '翻回空白单后的新录入',
            '刷新后必须按新 tabId 精准找到草稿，不得丢失');
        assert.equal(reloadedDraft.restore(), true);
        assert.equal(reloadedPage.remark.value, '翻回空白单后的新录入');
        reloadedDraft.destroy();

        // 场景2：用户在 DOMContentLoaded 与 load 之间抢先录入，syncTabId 必须无损迁移至新 tabId
        let [earlyPage, earlyDraft] = makeBlankDoc('tab-early-old');
        earlyPage.remark.value = '抢先录入内容';
        earlyPage.form.dispatchEvent({ type: 'input', target: earlyPage.remark });
        assert.equal(earlyDraft.saveNow(), true);
        const earlyOldKey = earlyDraft.storageKey;
        global.frameElement.dataset.wmsTabId = 'tab-early-new';
        earlyDraft.syncTabId();
        assert.equal(timingStorage.getItem(earlyOldKey), null, '抢先录入迁移后旧 tabId 键必须清理');
        assert.equal(earlyDraft.read()?.header?.['#headerRemark'], '抢先录入内容', '迁移后新 tabId 必须完整保留抢先录入');
        earlyDraft.destroy();
        let [, afterEarlyReload] = makeBlankDoc('tab-early-new');
        assert.equal(afterEarlyReload.read()?.header?.['#headerRemark'], '抢先录入内容',
            '抢先录入并刷新后必须按新 tabId 精准恢复');
        afterEarlyReload.destroy();

        // 场景3（2027-01-02 复核补口）：迁移写入新 tabId 失败（如浏览器存储空间满）时，
        // 必须保留旧键草稿不得提前删除；空间恢复后再次同步应能成功迁移并清理旧键。
        let failNewKeyWrite = false;
        const quotaBacking = makeStorage();
        const quotaStorage = {
            getItem: k => quotaBacking.getItem(k),
            removeItem: k => quotaBacking.removeItem(k),
            setItem(k, v) {
                if (failNewKeyWrite && k.includes('tab-quota-new')) {
                    const err = new Error('QuotaExceededError');
                    err.name = 'QuotaExceededError';
                    throw err;
                }
                return quotaBacking.setItem(k, v);
            }
        };
        global.frameElement = { dataset: { wmsTabId: 'tab-quota-old' } };
        const qPage = buildTestPage();
        const qSheet = makeNode('div');
        qSheet.id = 'wmsDocumentPage';
        qSheet.dataset.sheetOwner = '7';
        qSheet.dataset.role = 'warehouse';
        qSheet.dataset.kind = '领料单';
        qPage.doc.appendChild(qSheet);
        const qDraft = draftMod.attach({
            document: qPage.doc, form: qPage.form, bodyId: 'testBody',
            scope: 'out_order:new', storage: quotaStorage
        });
        qPage.remark.value = '极端配额满防丢草稿';
        qPage.form.dispatchEvent({ type: 'input', target: qPage.remark });
        assert.equal(qDraft.saveNow(), true);
        const quotaOldKey = qDraft.storageKey;
        assert.ok(quotaBacking.getItem(quotaOldKey), '前置：旧键应已有草稿');

        failNewKeyWrite = true;
        global.frameElement.dataset.wmsTabId = 'tab-quota-new';
        const returnedKeyOnFail = qDraft.syncTabId();
        assert.equal(returnedKeyOnFail, quotaOldKey, '新键写入失败时 currentStorageKey 必须保持旧键');
        assert.ok(quotaBacking.getItem(quotaOldKey), '新键写入失败时绝不得删除旧键草稿');

        // 存储空间恢复后，再次同步应成功写入新键并清理旧键
        failNewKeyWrite = false;
        const migratedKey = qDraft.syncTabId();
        assert.notEqual(migratedKey, quotaOldKey, '存储恢复后应成功迁移至新键');
        assert.equal(quotaBacking.getItem(quotaOldKey), null, '新键写入成功后旧键应被清理');
        assert.equal(qDraft.read()?.header?.['#headerRemark'], '极端配额满防丢草稿', '迁移后新键内容必须完整无损');
        qDraft.destroy();
        delete global.frameElement;
    }

    console.log('ALL document-draft-autosave TESTS PASSED');
})().catch(err => {
    console.error(err);
    process.exit(1);
});
