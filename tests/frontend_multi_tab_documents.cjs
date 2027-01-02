'use strict';
// 全系统单据多标签打开机制回归测试（运行真实生产源码：app.js / document-workspace.js / document-browse.js / document-return.js / document-draft-autosave.js）
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');

const ROOT = path.resolve(__dirname, '..');
const readJs = name => fs.readFileSync(path.join(ROOT, 'app/static/js', name), 'utf8').replace(/\r\n/g, '\n');

const appSrc = readJs('app.js');
const workspaceSrc = readJs('document-workspace.js');
const browseSrc = readJs('document-browse.js');
const returnSrc = readJs('document-return.js');
const draftSrc = readJs('document-draft-autosave.js');

const tabsStart = appSrc.indexOf('window.WmsTabs = (function()');
const tabsEnd = appSrc.indexOf('// 下拉框刷新', tabsStart);
assert(tabsStart >= 0 && tabsEnd > tabsStart, 'WmsTabs block exists');
const mobileStart = appSrc.indexOf('function isMobileViewport()');
const mobileEnd = appSrc.indexOf('\n}', mobileStart) + 2;
assert(mobileStart >= 0 && mobileEnd > mobileStart, 'isMobileViewport exists');
const tabsScript = appSrc.slice(mobileStart, mobileEnd) + '\n' + appSrc.slice(tabsStart, tabsEnd);

function extractAppFn(name) {
    const start = appSrc.indexOf('function ' + name + '(');
    assert(start >= 0, 'function exists: ' + name);
    const end = appSrc.indexOf('\nfunction ', start + 10);
    return appSrc.slice(start, end < 0 ? undefined : end);
}

class FakeElement {
    constructor(tag = 'div', id = '') {
        this.tagName = tag.toUpperCase();
        this.id = id;
        this.children = [];
        this.dataset = {};
        this.attrs = id ? { id } : {};
        this.classes = new Set();
        this.classList = {
            add: (...xs) => xs.forEach(x => this.classes.add(x)),
            remove: (...xs) => xs.forEach(x => this.classes.delete(x)),
            toggle: (x, on) => (on === undefined ? (this.classes.has(x) ? this.classes.delete(x) : this.classes.add(x)) : (on ? this.classes.add(x) : this.classes.delete(x))),
            contains: x => this.classes.has(x),
        };
        this.listeners = {};
        this.style = {};
        this.textContent = '';
        this.innerHTML = '';
        this.title = '';
        this.hidden = false;
        this.disabled = false;
        this.value = '';
        this.isConnected = true;
    }
    setAttribute(k, v) {
        this.attrs[k] = String(v);
        this[k] = String(v);
        if (k === 'class') this.classes = new Set(String(v).split(/\s+/).filter(Boolean));
        if (k.startsWith('data-')) {
            const prop = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
            this.dataset[prop] = String(v);
        }
    }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); }
    addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
    removeEventListener(name, fn) { this.listeners[name] = (this.listeners[name] || []).filter(x => x !== fn); }
    dispatchEvent(event) {
        const ev = typeof event === 'string' ? { type: event } : event;
        ev.target ||= this;
        ev.preventDefault ||= function () { this.defaultPrevented = true; };
        ev.stopPropagation ||= function () {};
        for (const fn of (this.listeners[ev.type] || []).slice()) fn(ev);
        return !ev.defaultPrevented;
    }
    appendChild(el) {
        el.parentNode = this;
        el.isConnected = true;
        this.children.push(el);
        return el;
    }
    append(...els) { els.forEach(el => this.appendChild(el)); }
    contains(el) { return el === this || this.children.some(c => c.contains(el)); }
    focus() { this.focused = true; }
    scrollIntoView() { this.scrolled = true; }
    remove() {
        this.isConnected = false;
        if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(c => c !== this);
    }
    querySelector(sel) {
        if (sel === '.tab-title') return this._titleEl || (this._titleEl = new FakeElement('span'));
        if (sel === '.tab-close') return this._closeEl || (this._closeEl = new FakeElement('button'));
        return null;
    }
    querySelectorAll() { return []; }
    closest() { return null; }
}

function makeShell(storage = {}, session = {}, owner = '1', currentPath = '/') {
    const tabBar = new FakeElement('div', 'tabBar');
    tabBar.dataset.tabOwner = owner;
    const tabFrameWrap = new FakeElement('div', 'tabFrameWrap');
    const nodes = { tabBar, tabFrameWrap };
    const toasts = [];
    const confirms = [];
    let confirmAnswer = true;
    const location = new URL(currentPath, 'https://wms.test');
    const windowObj = {
        matchMedia: () => ({ matches: false }),
        addEventListener() {},
        location,
        crypto: {
            getRandomValues: arr => crypto.randomFillSync(arr),
            randomUUID: () => crypto.randomUUID(),
        },
        sessionStorage: {
            getItem: k => Object.prototype.hasOwnProperty.call(session, k) ? session[k] : null,
            setItem: (k, v) => { session[k] = String(v); },
            removeItem: k => { delete session[k]; },
        },
        performance: { getEntriesByType: () => [{ type: 'navigate' }] },
    };
    const ctx = {
        window: windowObj,
        location,
        history: { state: {}, replaceState(s) { this.state = s; } },
        URL,
        URLSearchParams,
        Map,
        Set,
        Array,
        JSON,
        Promise,
        Event: class { constructor(type) { this.type = type; } },
        crypto: windowObj.crypto,
        setTimeout: fn => fn(),
        clearTimeout() {},
        showToast: (msg, level) => toasts.push({ msg, level }),
        confirmDialog: async msg => { confirms.push(msg); return confirmAnswer; },
        localStorage: {
            getItem: k => Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null,
            setItem: (k, v) => { storage[k] = String(v); },
            removeItem: k => { delete storage[k]; },
        },
        document: {
            getElementById: id => nodes[id] || null,
            querySelectorAll: () => [],
            querySelector: () => null,
            createElement: tag => new FakeElement(tag),
            addEventListener() {},
        },
    };
    windowObj.top = windowObj;
    windowObj.parent = windowObj;
    windowObj.document = ctx.document;
    windowObj.localStorage = ctx.localStorage;
    windowObj.history = ctx.history;
    ctx.WMS_ACTION_MODULES = {
        in_order: { listUrl: '/in_order', addUrl: '/in_order/add', detailUrl: '/in_order/{id}', navigator: true },
        out_order: { listUrl: '/out_order', addUrl: '/out_order/add', detailUrl: '/out_order/{id}', navigator: true },
        transfer: { listUrl: '/transfer', addUrl: '/transfer/add', detailUrl: '/transfer/{id}', navigator: true },
        purchase_order: { listUrl: '/purchase_order', addUrl: '/purchase_order/add', detailUrl: '/purchase_order/{id}', navigator: true },
        sales: { listUrl: '/sales', addUrl: '/sales/add', detailUrl: '/sales/{id}', navigator: true },
        work_order: { listUrl: '/work_order', addUrl: '/work_order/add', detailUrl: '/work_order/{id}', navigator: true },
        opening_stock: { listUrl: '/opening_stock', addUrl: '/opening_stock/add', detailUrl: '/opening_stock/{id}', navigator: true },
    };
    vm.runInNewContext(tabsScript, ctx);
    vm.runInNewContext(workspaceSrc, ctx);
    vm.runInNewContext(returnSrc, ctx);
    return {
        tabs: windowObj.WmsTabs,
        workspace: windowObj.WmsWorkspace,
        tabBar,
        tabFrameWrap,
        toasts,
        confirms,
        setConfirmAnswer(v) { confirmAnswer = v; },
        storage,
        session,
        window: windowObj,
        ctx,
        titles() { return tabBar.children.map(b => b.querySelector('.tab-title').textContent); },
        frames() { return tabFrameWrap.children; },
    };
}

function attachFrameDoc(frame, url, title, opts = {}) {
    const u = new URL(url, 'https://wms.test');
    const listeners = {};
    const doc = {
        title,
        readyState: 'complete',
        location: u,
        addEventListener(name, fn) { (listeners[name] ||= []).push(fn); },
        getElementById(id) {
            if (id === 'wmsDocumentPage' && opts.page !== false) {
                return { dataset: { kind: opts.kind || '领料单', number: opts.number || '', status: opts.status || 'pending', sheetOwner: opts.owner || '1', role: opts.role || 'admin' } };
            }
            if (id === 'wmsDocumentMenu' && opts.menuUrl) return { content: opts.menuUrl };
            return null;
        },
        querySelector() { return null; },
    };
    frame.contentDocument = doc;
    frame.contentWindow = {
        location: u,
        document: doc,
        WmsWorkspace: opts.workspace || undefined,
        WmsDocumentBrowse: opts.browse || {
            key: opts.key || 'out_order',
            hasUnsavedChanges: () => !!opts.dirty,
            isBusy: () => false,
            discard() { opts.dirty = false; opts.discarded = true; },
        },
    };
    if (opts.fireLoad !== false) {
        frame.dispatchEvent({ type: 'load' });
    }
    return { listeners, doc };
}

const failures = [];
async function check(name, fn) {
    try {
        await fn();
    } catch (err) {
        failures.push({ name, message: err.message });
    }
}

(async () => {
    // 1. 场景一：连续打开 10 张不同历史领料单，全部独立保留；重复打开同一张直接激活；不同业务相同 ID 独立保留
    await check('scenario1-ten-history-docs-and-dedupe-and-cross-module-id', () => {
        const shell = makeShell();
        const openedFrames = [];
        for (let i = 1; i <= 10; i++) {
            shell.tabs.open('/out_order/' + (100 + i), '领料单 · CK202610' + String(i).padStart(2, '0'));
            const f = shell.tabs.getActiveFrame();
            attachFrameDoc(f, '/out_order/' + (100 + i) + '?embedded=1', '查看 · 领料单 · CK202610' + String(i).padStart(2, '0'), { number: 'CK202610' + String(i).padStart(2, '0') });
            openedFrames.push(f);
        }
        assert.equal(shell.frames().length, 10, '10张不同历史领料单必须全部独立保留');
        assert.strictEqual(shell.tabs.getActiveFrame(), openedFrames[9], '最新打开的第10张应处于激活态');

        // 切回第1张，再重复打开第2张（带不同查询参数/旧编辑地址），必须直接激活原标签，不重复创建
        shell.tabs.activate(shell.tabs.getActiveContext().key);
        shell.tabs.open('/out_order/101', '领料单A');
        assert.strictEqual(shell.tabs.getActiveFrame(), openedFrames[0]);
        shell.tabs.open('/out_order/102?from_list=%2Fout_order%3Fdate_start%3D2026-10-22', '领料单B');
        assert.strictEqual(shell.tabs.getActiveFrame(), openedFrames[1]);
        shell.tabs.open('/out_order/add?order_id=102', '领料单B旧编辑地址');
        assert.strictEqual(shell.tabs.getActiveFrame(), openedFrames[1]);
        assert.equal(shell.frames().length, 10, '重复打开同一单号不得创建重复标签');

        // 相同 ID 但不同业务模块（in_order:101, transfer:101, purchase_order:101）独立保留
        shell.tabs.open('/in_order/101', '采购入库 · RK101');
        shell.tabs.open('/transfer/101', '调拨单 · DB101');
        shell.tabs.open('/purchase_order/101', '采购订单 · PO101');
        assert.equal(shell.frames().length, 13, '相同ID不同业务模块必须独立打开');
    });

    // 2. 场景二：连续点击普通领料菜单开多张空白单，互不覆盖、序号区分、未保存内容与本地草稿完全隔离
    await check('scenario2-multiple-blank-sheets-and-draft-isolation', () => {
        const shell = makeShell();
        // 第1次点普通领料菜单
        shell.tabs.open('/out_order/add', '普通领料（纸单）', 'menu');
        const frameA = shell.tabs.getActiveFrame();
        const stateA = { dirty: true };
        attachFrameDoc(frameA, '/out_order/add?embedded=1', '新增 · 领料单', {
            kind: '领料单',
            workspace: { keepsMenu: () => true },
            browse: { key: 'out_order', hasUnsavedChanges: () => stateA.dirty, isBusy: () => false, discard() { stateA.dirty = false; } },
        });
        assert.equal(shell.frames().length, 1);

        // 第2次点普通领料菜单：必须独立打开新空白单 B，绝不复用到 A
        shell.tabs.open('/out_order/add', '普通领料（纸单）', 'menu');
        assert.equal(shell.frames().length, 2, '再次点击普通领料菜单必须新开空白单B，不能停在A');
        const frameB = shell.tabs.getActiveFrame();
        assert.notStrictEqual(frameB, frameA, 'B必须拥有独立iframe');
        attachFrameDoc(frameB, '/out_order/add?embedded=1', '新增 · 领料单', { kind: '领料单', workspace: { keepsMenu: () => true } });

        // 第3次点击（不带 menu intent，模拟工具栏新增）开空白单 C
        shell.tabs.open('/out_order/add', '新增 · 领料单');
        assert.equal(shell.frames().length, 3, '工具栏新增必须同样支持独立新开空白单C');
        const frameC = shell.tabs.getActiveFrame();
        attachFrameDoc(frameC, '/out_order/add?embedded=1', '新增 · 领料单', { kind: '领料单', workspace: { keepsMenu: () => true } });

        // 标签标题必须直观区分 ①②③
        const titles = shell.titles();
        assert.match(titles[0], /①/, '第1张空白单应有①标识，实际：' + titles[0]);
        assert.match(titles[1], /②/, '第2张空白单应有②标识，实际：' + titles[1]);
        assert.match(titles[2], /③/, '第3张空白单应有③标识，实际：' + titles[2]);

        // 三张新单必须拥有各自唯一的临时身份（不得拼入 URL）
        assert.equal(frameA.src, '/out_order/add?embedded=1', '不得通过时间戳拼接URL绕过');
        assert.equal(frameB.src, '/out_order/add?embedded=1', '不得通过时间戳拼接URL绕过');
        assert.ok(frameA.dataset.wmsTabId && frameB.dataset.wmsTabId && frameC.dataset.wmsTabId, '每张新单必须分配独立wmsTabId');
        assert.equal(new Set([frameA.dataset.wmsTabId, frameB.dataset.wmsTabId, frameC.dataset.wmsTabId]).size, 3, '每张新单临时身份必须唯一');

        // 验证真实 document-draft-autosave.js 的 pageScope 为 A、B、C 生成完全隔离的本地草稿 key
        const sharedSession = {};
        function scopeFor(frame) {
            const draftCtx = {
                URLSearchParams,
                JSON,
                crypto: { getRandomValues: arr => crypto.randomFillSync(arr) },
                location: new URL('/out_order/add?embedded=1', 'https://wms.test'),
                frameElement: frame,
                sessionStorage: {
                    getItem: k => Object.prototype.hasOwnProperty.call(sharedSession, k) ? sharedSession[k] : null,
                    setItem: (k, v) => { sharedSession[k] = String(v); },
                },
                document: {
                    getElementById: id => id === 'wmsDocumentPage' ? { dataset: { sheetOwner: '1', role: 'admin', kind: '领料单' } } : null,
                    querySelector: () => null,
                },
            };
            draftCtx.window = draftCtx;
            vm.runInNewContext(draftSrc, draftCtx);
            return draftCtx.WMS.DocumentDraft.pageScope(draftCtx.document, { querySelector: () => null }, 'out_order:new');
        }
        const keyA = scopeFor(frameA).key;
        const keyB = scopeFor(frameB).key;
        const keyC = scopeFor(frameC).key;
        assert.equal(new Set([keyA, keyB, keyC]).size, 3, '同类型三张未保存空白单的本地草稿作用域key必须完全隔离');

        // 新单 B 保存成功后，转为真实单据身份 out_order:502，再次打开 /out_order/502 应激活 B
        frameB.contentWindow.location = new URL('/out_order/502?embedded=1', 'https://wms.test');
        frameB.contentDocument.title = '查看 · 领料单 · CK20270102502';
        frameB.dispatchEvent({ type: 'wms:sheet-changed' });
        assert.equal(shell.frames().length, 3);
        shell.tabs.open('/out_order/502', 'CK20270102502');
        assert.strictEqual(shell.tabs.getActiveFrame(), frameB, '保存转换后再次打开该单号必须激活原标签');
        assert.equal(shell.frames().length, 3);
    });

    // 3. 场景五：打开已完成或只读单据后，再点对应业务菜单，必须新开空白单，原已完成单完整保留
    await check('scenario5-completed-doc-then-menu-opens-new-blank', () => {
        const shell = makeShell();
        shell.tabs.open('/out_order/301', '领料单 · CK301');
        const completedFrame = shell.tabs.getActiveFrame();
        attachFrameDoc(completedFrame, '/out_order/301?embedded=1', '查看 · 领料单 · CK301', {
            kind: '领料单',
            status: 'completed',
            number: 'CK301',
            workspace: { keepsMenu: () => true },
        });
        // 再点普通领料菜单
        shell.tabs.open('/out_order/add', '普通领料（纸单）', 'menu');
        assert.equal(shell.frames().length, 2, '在已完成单据下再点业务菜单必须新开空白单，不得停在已完成单');
        assert.notStrictEqual(shell.tabs.getActiveFrame(), completedFrame);
        assert.equal(completedFrame.isConnected, true, '原已完成单据必须继续保留');
    });

    // 4. 场景三 & 场景四：查找单据在独立标签打开 + 跨日期查询范围显示与扩大范围（严守仓库与业务类型权限）
    await check('scenario3-and-4-search-opens-independent-tab-and-broaden-scope', async () => {
        const openedInParent = [];
        const requests = [];
        const replaced = [];
        const location = new URL('/out_order/101?embedded=1&from_list=' + encodeURIComponent('/out_order?date_start=2026-10-21&date_end=2026-10-21&warehouse_id=2'), 'https://wms.test');
        location.replace = url => replaced.push(url);
        const browseBox = {
            URL,
            URLSearchParams,
            location,
            history: { state: {}, replaceState() {} },
            addEventListener() {},
            frameElement: {},
            parent: {
                isMobileViewport: () => false,
                WmsTabs: {
                    open: (url, title) => { openedInParent.push({ url, title, via: 'open' }); return true; },
                    openFrom: (url, title) => { openedInParent.push({ url, title, via: 'openFrom' }); return true; },
                    activateOther: () => false,
                },
            },
            document: {
                referrer: '',
                querySelector: sel => sel === '#wmsDocumentPage' ? { dataset: { kind: '领料单', number: 'CK1021', status: 'completed' } } : null,
                querySelectorAll: () => [],
                getElementById: () => null,
                addEventListener() {},
            },
            WMS_ACTION_MODULES: {
                out_order: { navigator: true, listUrl: '/out_order', addUrl: '/out_order/add', detailUrl: '/out_order/{id}' },
            },
            getDocumentBusinessType: () => '领料单',
            getDocumentDetailUrl: (mod, id, row) => row?.url || mod.listUrl + '/' + id,
            preserveEmbeddedUrl: url => url,
        };
        browseBox.window = browseBox;
        vm.runInNewContext(workspaceSrc, browseBox);
        vm.runInNewContext(browseSrc, browseBox);

        // 验证范围信息包含 2026-10-21 日期限制
        assert.equal(typeof browseBox.WmsDocumentBrowse.searchScopeInfo, 'function', 'WmsDocumentBrowse 必须提供 searchScopeInfo');
        const info = browseBox.WmsDocumentBrowse.searchScopeInfo();
        assert.equal(info.hasListFilters, true, '必须识别到继承了原列表筛选');
        assert.match(info.label, /2026-10-21/, '必须明确展示原列表日期范围');

        // 原始范围查询带 nav_list=1 和 date_start/date_end
        const narrowUrl = new URL(browseBox.WmsDocumentBrowse.query('CK1022', 1), 'https://wms.test');
        assert.equal(narrowUrl.searchParams.get('nav_list'), '1');
        assert.equal(narrowUrl.searchParams.get('date_start'), '2026-10-21');

        // 扩大查询范围：清除日期/列表筛选，但严守业务类型（领料单）与仓库（warehouse_id=2）
        const broadUrl = new URL(browseBox.WmsDocumentBrowse.query('CK1022', 1, { broaden: true }), 'https://wms.test');
        assert.equal(broadUrl.searchParams.get('nav_list'), null, '扩大范围后不得再带原列表窄过滤');
        assert.equal(broadUrl.searchParams.get('date_start'), null, '扩大范围后必须清除日期限制');
        assert.equal(broadUrl.searchParams.get('nav_scope'), '1', '扩大范围走业务授权作用域');
        assert.equal(broadUrl.searchParams.get('business_type'), '领料单', '扩大范围不得突破业务类型');
        assert.equal(broadUrl.searchParams.get('warehouse_id'), '2', '扩大范围不得突破仓库限制');

        // 从查找单据弹窗选中 B 单（row 参数存在）：必须走独立标签打开，不得原位替换当前单据 A！
        browseBox.WmsDocumentBrowse.open(102, { id: 102, no: 'CK1022', url: '/out_order/102' }, 'CK1022', { broaden: true });
        assert.equal(replaced.length, 0, '查找单据选中B单不得原位替换A单');
        assert.equal(openedInParent.length, 1, '查找单据选中B单必须在独立标签打开');
        const openedUrl = new URL(openedInParent[0].url, 'https://wms.test');
        assert.equal(openedUrl.pathname, '/out_order/102');
        assert.equal(openedUrl.searchParams.get('from_list'), null, '扩大范围查到的跨日期单据不得继承A单的10月21日from_list');

        // 上下翻单（无 row 且非搜索）：仍可在未打开于其他标签时原位翻单
        browseBox.WmsDocumentBrowse.open(103);
        assert.equal(replaced.length, 1, '上下翻单在目标单未开于其他标签时正常在当前标签翻单');
    });

    // 5. 刷新恢复不得合并多张相同 URL 空白新单，且跨账号严格隔离
    await check('refresh-restore-preserves-multiple-blank-tabs-and-account-isolation', () => {
        const storage = {};
        const session = {};
        const first = makeShell(storage, session, '10', '/');
        first.tabs.open('/out_order/add', '普通领料（纸单）', 'menu');
        const f1 = first.tabs.getActiveFrame();
        attachFrameDoc(f1, '/out_order/add?embedded=1', '新增 · 领料单', { kind: '领料单' });
        first.tabs.open('/out_order/add', '普通领料（纸单）', 'menu');
        const f2 = first.tabs.getActiveFrame();
        attachFrameDoc(f2, '/out_order/add?embedded=1', '新增 · 领料单', { kind: '领料单' });
        first.tabs.open('/out_order/101', '领料单 · CK101');
        const f3 = first.tabs.getActiveFrame();
        attachFrameDoc(f3, '/out_order/101?embedded=1', '查看 · 领料单 · CK101', { kind: '领料单', number: 'CK101' });
        // 选中第2张空白单后执行 F5 刷新
        const key2 = [...first.tabBar.children][1];
        key2.dispatchEvent({ type: 'click' });
        assert.strictEqual(first.tabs.getActiveFrame(), f2);
        const tabIdsBefore = [f1.dataset.wmsTabId, f2.dataset.wmsTabId];

        const reloaded = makeShell(storage, session, '10', '/');
        reloaded.window.performance = { getEntriesByType: () => [{ type: 'reload' }] };
        reloaded.tabs.restore();
        assert.equal(reloaded.frames().length, 3, 'F5刷新后必须保留2张空白新单+1张历史单，不得合并同URL空白单');
        assert.deepEqual(
            [reloaded.frames()[0].dataset.wmsTabId, reloaded.frames()[1].dataset.wmsTabId],
            tabIdsBefore,
            'F5刷新后各空白单必须保留原wmsTabId以匹配各自本地草稿'
        );
        assert.strictEqual(reloaded.tabs.getActiveFrame(), reloaded.frames()[1], 'F5刷新后必须精确恢复原激活的第2张空白单');

        // 切换不同账号（owner=20）：绝不恢复账号10的任何标签
        const otherAccount = makeShell(storage, session, '20', '/');
        otherAccount.window.performance = { getEntriesByType: () => [{ type: 'reload' }] };
        otherAccount.tabs.restore();
        assert.equal(otherAccount.frames().length, 1, '不同账号之间不得串用标签');
        assert.equal(otherAccount.tabs.getActiveContext().url, '/');
    });

    // 6. 快速点击与后台慢响应不得抢占当前标签；达 15 标签上限明确提示且不关闭原标签
    await check('slow-background-load-and-capacity-15-guard', () => {
        const shell = makeShell();
        shell.tabs.open('/out_order/add', '普通领料（纸单）', 'menu');
        const slowA = shell.tabs.getActiveFrame();
        shell.tabs.open('/out_order/105', '领料单 · CK105');
        const fastB = shell.tabs.getActiveFrame();
        attachFrameDoc(fastB, '/out_order/105?embedded=1', '查看 · 领料单 · CK105', { number: 'CK105' });
        assert.strictEqual(shell.tabs.getActiveFrame(), fastB);

        // 慢响应 A 后到达 load：不得抢占当前激活的 B
        attachFrameDoc(slowA, '/out_order/add?embedded=1', '新增 · 领料单', { kind: '领料单' });
        assert.strictEqual(shell.tabs.getActiveFrame(), fastB, '后台慢加载完成不得抢占当前激活标签');

        // 打开至 15 个标签上限
        for (let i = 1; i <= 13; i++) {
            shell.tabs.open('/out_order/' + (200 + i), '领料单 ' + i);
        }
        assert.equal(shell.frames().length, 15);
        const activeAt15 = shell.tabs.getActiveFrame();
        const result = shell.tabs.open('/out_order/add', '第16张空白单', 'menu');
        assert.equal(result, false, '达15个上限时必须拒绝继续新开');
        assert.equal(shell.frames().length, 15, '禁止自动关闭或替换其他单据');
        assert.strictEqual(shell.tabs.getActiveFrame(), activeAt15);
        assert(shell.toasts.some(t => /15/.test(t.msg)), '必须明确提示已达15个标签上限');
    });

    // 7. 历史单翻回空白单 / 保存并新增后再录入并 F5 刷新：草稿身份与恢复必须零时序竞态
    await check('history-to-blank-turn-or-save-and-new-draft-sync', () => {
        const storage = {};
        const session = {};
        const shell = makeShell(storage, session, '10', '/');
        shell.tabs.open('/out_order/101', '领料单 · CK101');
        const frame = shell.tabs.getActiveFrame();
        attachFrameDoc(frame, '/out_order/101?embedded=1', '查看 · 领料单 · CK101', { kind: '领料单', number: 'CK101' });
        const historyTabId = frame.dataset.wmsTabId;
        assert.ok(historyTabId);

        // 模拟在历史单标签上翻回空白单或「保存并新增」：子页先以旧 tabId 挂好草稿，随后触发 wms:sheet-changed / load
        let syncedIds = [];
        frame.contentWindow.location.href = 'https://wms.test/out_order/add?embedded=1';
        frame.contentDocument.title = '新增 · 领料单 · OU27010099';
        frame.contentWindow.WMS = {
            activeDocumentDraft: {
                syncTabId() { syncedIds.push(frame.dataset.wmsTabId); }
            }
        };
        frame.dispatchEvent({ type: 'wms:sheet-changed' });
        const newBlankTabId = frame.dataset.wmsTabId;
        assert.notEqual(newBlankTabId, historyTabId, '历史单回到空白单必须轮换全新 wmsTabId');
        assert.deepEqual(syncedIds, [newBlankTabId], '轮换 wmsTabId 后必须立即回调子页 activeDocumentDraft.syncTabId() 同步新身份');

        // 校验持久化与 F5 恢复后 wmsTabId 与新空白单完全一致
        const reloaded = makeShell(storage, session, '10', '/');
        reloaded.window.performance = { getEntriesByType: () => [{ type: 'reload' }] };
        reloaded.tabs.restore();
        assert.equal(reloaded.frames().length, 1);
        assert.equal(reloaded.frames()[0].dataset.wmsTabId, newBlankTabId, 'F5 刷新恢复的 wmsTabId 必须与草稿同步后的新身份完全一致');
    });

    if (failures.length) {
        console.log(JSON.stringify({ status: 'failed', failures }, null, 2));
        process.exit(1);
    }
    console.log(JSON.stringify({ status: 'passed', count: 7 }));
})();
