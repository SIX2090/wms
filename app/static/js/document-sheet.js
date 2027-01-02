/* One document per tab. Keep the form, fields container and line grid alive.
 * Server-rendered controls retain the business route's permissions and revision.
 */
(function () {
    'use strict';
    let life = new AbortController();
    let ready = null;
    let replacing = false;
    const modules = new Set();
    const reload = /\/(?:pages\/(?:in-order-add|in-order-draft|in-order-product|out-order-add|out-order-recipient|other-order-toolbar|after-sale-out-add|opening-stock|sales-order-shared|sales-quote|sales-return|sales-shipment|sales-availability|sales-batch-dialog|project-bom-operations)|subcontract-bom-issue|subcontract-material-selection|product-receipt-detail|product-receipt-contract|material-pack|material-control|quantity-summary)\.js$/;
    const get = (id, root = document) => root.querySelector('#' + id);

    function setTitle(title) {
        document.title = title;
        document.querySelectorAll('.mobile-topbar-title small, .h5-app-page-title').forEach(label => {
            label.textContent = title.replace(/^WMS · /, '');
        });
    }

    function listen(target, name, handler, options) {
        if (name === 'DOMContentLoaded' && ready) {
            ready.push(handler);
            return;
        }
        const opts = typeof options === 'boolean' ? {capture:options} : options;
        target.addEventListener(name,handler,{...opts,signal:life.signal});
    }
    // Standalone controllers can use the native target when there is no sheet.
    function events(target) {
        return {addEventListener: (...args) => listen(target, ...args)};
    }
    // A full navigation exposes header fields before the page controllers load.
    const earlyEdits = new Set();
    if (document.readyState === 'loading') {
        const remember = event => {
            if (event.isTrusted && event.target.closest?.('#wmsDocumentBody')) earlyEdits.add(event.target);
        };
        listen(document, 'input', remember, true);
        listen(document, 'change', remember, true);
        // The Back link is usable before document-browse can ask about edits.
        // Coalesce early clicks and let the mounted controller own confirmation.
        let pendingBack = null;
        const deferBack = event => {
            if (!earlyEdits.size || window.WmsDocumentBrowse || event.defaultPrevented ||
                event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            const link = event.target.closest?.('a[data-wms-back]');
            if (!link) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            pendingBack = link;
        };
        listen(document, 'click', deferBack, true);
        listen(document, 'DOMContentLoaded', () => {
            document.removeEventListener('click', deferBack, true);
            if (pendingBack?.isConnected && window.WmsDocumentBrowse?.hasUnsavedChanges()) pendingBack.click();
            pendingBack = null;
        }, {once:true});
        listen(window, 'load', () => {
            document.removeEventListener('input', remember, true);
            document.removeEventListener('change', remember, true);
        }, {once:true});
        life.signal.addEventListener('abort', () => earlyEdits.clear(), {once:true});
    }
    const activeIntervals = new Set();
    const activeTimeouts = new Set();
    const activeChannels = new Set();
    function interval(fn, delay) {
        const id = setInterval(fn, delay);
        activeIntervals.add(id);
        return id;
    }
    function clearManagedInterval(id) {
        if (id == null) return;
        clearInterval(id);
        activeIntervals.delete(id);
    }
    function timeout(fn, delay) {
        const id = setTimeout(() => {
            activeTimeouts.delete(id);
            fn();
        }, delay);
        activeTimeouts.add(id);
        return id;
    }
    function clearManagedTimeout(id) {
        if (id == null) return;
        clearTimeout(id);
        activeTimeouts.delete(id);
    }
    function channel(name) {
        if (typeof BroadcastChannel === 'undefined') return null;
        const bc = new BroadcastChannel(name);
        activeChannels.add(bc);
        return bc;
    }
    function attributes(old, fresh) {
        for (const attr of Array.from(old.attributes)) old.removeAttribute(attr.name);
        for (const attr of fresh.attributes) old.setAttribute(attr.name,attr.value);
    }
    function retain(old, fresh) {
        if (!old || !fresh || old.tagName !== fresh.tagName) return;
        old.onsubmit = null;
        // The table survives, but the old controller closes over the header
        // and rows being replaced. The new sheet must bind its current grid.
        if (old.tagName === 'TABLE') delete old._wmsDetailColumnController;
        attributes(old, fresh);
        old.replaceChildren(...fresh.childNodes);
        fresh.replaceWith(old);
    }
    function between(from, to, root) {
        const nodes = [];
        for (let n=get(from,root)?.nextElementSibling; n && n.id !== to; n=n.nextElementSibling) nodes.push(n);
        return nodes;
    }

    // Only start controllers explicitly marked by a matching server response.
    // Never evaluate user-entered HTML, scripts in a table cell, or a login page.
    function controller(node, token) {
        if (node.type === 'application/json') return false;
        const mark = node.previousSibling;
        return mark?.nodeType === Node.COMMENT_NODE && mark.data === 'controller:' + token;
    }
    function library(src,source) {
        const url = new URL(src,location.href);
        if (url.origin !== location.origin || !/^\/static\/(js|cdn)\//.test(url.pathname)) throw Error('无效的单据组件');
        const listController = /\/(?:pages\/(?:document-list-scroll|document-form-accessibility|receipt-batch|in-order-list|out-order-list|after-sale-out-list|document-list-actions|kye-[a-z-]+|shipment-receipts|project-bom|project-bom-workbench)|requisition-bom)\.js$/;
        if (modules.has(url.pathname) && !reload.test(url.pathname) && !listController.test(url.pathname)) return;
        return new Promise((resolve,reject) => {
            const script = document.createElement('script');
            Object.assign(script.dataset,source.dataset);
            script.src = url.href;
            script.onload = () => { modules.add(url.pathname); script.remove(); resolve(); };
            script.onerror = () => { script.remove(); reject(Error('单据组件加载失败，请刷新重试')); };
            document.head.append(script);
        });
    }
    async function start(scripts) {
        for (const script of scripts) {
            if (script.src) {
                await library(script.getAttribute('src'),script);
            } else {
                const node = document.createElement('script');
                // A fresh lexical scope for each set of page constants.
                node.textContent = '{\n' + script.textContent + '\n}';
                document.head.append(node);
                node.remove();
            }
        }
    }
    function unload(body) {
        life.abort();
        for (const id of activeIntervals) clearInterval(id);
        activeIntervals.clear();
        for (const id of activeTimeouts) clearTimeout(id);
        activeTimeouts.clear();
        for (const bc of activeChannels) {
            try { bc.close(); } catch (_e) { /* 忽略已关闭广播通道 */ }
        }
        activeChannels.clear();
        document.getElementById('excelImportModal')?.remove();
        window.wmsExcelImportExport = null;
        window.inOrderColumnController = null;
        window.outOrderColumnController = null;
        window.salesOrderColumnController = null;
        window.inOrderGridClipboard?.destroy?.();
        window.inOrderGridClipboard = null;
        window.outOrderGridClipboard?.destroy?.();
        window.outOrderGridClipboard = null;
        window.salesOrderDocumentGrid?.destroy?.();
        window.salesOrderDocumentGrid = null;
        window.afterSaleOutDocumentGrid?.destroy?.();
        window.afterSaleOutDocumentGrid = null;
        window.afterSaleOutColumnController = null;
        window.afterSaleOutDraftGuard = null;
        window.inOrderDraftGuard = null;
        window.salesOrderDraftGuard = null;
        window.salesOrderEditDraftGuard = null;
        life = new AbortController();
        window.WMS.activeDocumentDraft?.destroy?.();
        delete window.WMS.activeDocumentDraft;
        delete window.WMS.capturePackDraft;
        delete window.WMS.restorePackDraft;
        delete window.WMS.packInput;
        body.querySelectorAll('input').forEach(input => input._flatpickr?.destroy());
        body.querySelectorAll('.modal').forEach(modal => window.bootstrap?.Modal.getInstance(modal)?.dispose());
        document.querySelectorAll('#cbGlobalActionBar,#cbDocumentSearchModal').forEach(el => el.remove());
        between('sheetModules','sheetModulesEnd',document).forEach(el=>el.remove());
        between('sheetStyles','sheetStylesEnd',document).forEach(el=>el.remove());
    }

    async function turn(destination, key, beforeCommit, beforeReload) {
        const url = new URL(destination,location.origin);
        if (url.origin !== location.origin) throw Error('无效的单据地址');
        const token = Array.from(crypto.getRandomValues(new Uint32Array(4)), n=>n.toString(16)).join('');
        const response = await WMS.api.getResponse(url.pathname + url.search,{
            cache:'no-store', headers:{'X-WMS-Sheet':token,Accept:'text/html'}
        });
        const received = response.url && new URL(response.url);
        if (response.ok === false || response.redirected ||
            (received && (received.origin !== url.origin || received.pathname !== url.pathname || received.search !== url.search)) ||
            !response.headers.get('content-type')?.includes('text/html')) {
            throw Error('单据状态或登录信息已变化，请刷新后重试');
        }
        const strictShell = !!document.querySelector('script[src*="/js/pages/material-shell-actions.js"]');
        const strictTarget = /\bscript-src-attr\s+'none'/i.test(response.headers.get('Content-Security-Policy') || '');
        const html = await response.text();
        // Chromium checks event attributes during parsing, before the reload.
        // Only the throwaway validation copy has its handler names neutralised.
        // This is not a sanitizer: never mount it or run its controllers.
        const preview = strictShell && !strictTarget
            ? html.replace(/([\t\n\f\r ])on(?=[a-z]+\s*=)/gi, '$1data-wms-preview-on')
            : html;
        const doc = new DOMParser().parseFromString(preview,'text/html');
        const page = get('wmsDocumentPage') || get('wmsLookupPage');
        const incoming = get('wmsDocumentPage',doc) || get('wmsLookupPage',doc);
        const body = get('wmsDocumentBody') || get('wmsLookupBody');
        const fresh = get('wmsDocumentBody',doc) || get('wmsLookupBody',doc);
        const lookup = incoming?.id === 'wmsLookupPage';
        if (!fresh || !incoming || incoming.dataset.sheetToken !== token || !incoming.dataset.sheetOwner ||
            incoming.dataset.sheetOwner !== page.dataset.sheetOwner || incoming.dataset.role !== page.dataset.role ||
            !get('sheetModulesEnd',doc)) throw Error('无法载入当前账号的单据，请重新登录或刷新');
        const scripts = Array.from(doc.scripts).filter(s => controller(s,token));
        const extras = between('sheetModules','sheetModulesEnd',doc);
        for (const script of doc.scripts) {
            if (script.type !== 'application/json' && (fresh.contains(script) || extras.includes(script)) &&
                !scripts.includes(script)) throw Error('单据组件版本已变化，请刷新');
        }
        const revision = 'meta[name="document-revision"]';
        const nextRevision = doc.querySelector(revision);
        if (!nextRevision) throw Error('缺少单据版本，已保留原单');
        // A DOM swap keeps the old document's CSP. Cross the strict material
        // shell boundary in this same tab only after all sheet checks pass.
        // Sheet fragments omit the shell assets, but retain the CSP headers.
        if (strictShell !== strictTarget) {
            beforeCommit();
            unload(body);
            // The previous controls have lost their listeners. replaceState
            // publishes the destination before the replacement document arrives.
            replacing = true;
            page.inert = body.inert = true;
            page.setAttribute('aria-busy','true');
            history.replaceState(history.state,'',url.pathname + url.search + url.hash);
            beforeReload?.();
            window.WmsDocumentReturn?.changed?.();
            location.reload();
            return true;
        }
        const current = document.querySelector(revision);
        document.querySelectorAll('script[src]').forEach(s=>modules.add(new URL(s.src).pathname));
        if (!lookup) prepare(fresh, key, incoming);
        fresh.dataset.sheet = key;
        const kind = (header,section) => header.dataset.kind || section.querySelector('[name="business_type"]')?.value || '';
        const same = !lookup && (!body.dataset.sheet || body.dataset.sheet === key) &&
            (!['in_order','out_order'].includes(key) || kind(page,body) === kind(incoming,fresh)) &&
            page.id !== 'wmsLookupPage';
        beforeCommit();
        unload(body);
        window.WmsDocumentBrowse = null;
        window.WmsLookupGuard = null;
        attributes(current,nextRevision);
        get('wmsDocumentMenu')?.remove();
        const menu = get('wmsDocumentMenu',doc);
        if (menu) document.head.append(menu);
        for (const node of between('sheetStyles','sheetStylesEnd',doc)) get('sheetStylesEnd').before(node);
        for (const node of extras) if (node.matches('script[type="application/json"]')) get('sheetModulesEnd').before(node);
        for (const node of scripts) node.remove();
        document.body.className = doc.body.className;
        document.body.toggleAttribute?.('data-wms-field-settings-adapter-only',
            !!fresh.querySelector('[data-wms-field-settings-adapter-only]'));
        document.documentElement.dataset.batchManagement = doc.documentElement.dataset.batchManagement;
        const bar = page.querySelector('.wms-turn-bar');
        const position = get('wmsTurnPosition');
        if (same && bar && position) {
            position.dataset.rebind = '1';
            position.textContent = '正在载入';
            incoming.querySelector('.wms-turn-bar').replaceWith(bar);
        }
        delete incoming.dataset.sheetToken;
        attributes(page,incoming);
        page.replaceChildren(...incoming.childNodes);
        page.inert = true;
        if (same) for (const selector of ['[data-sheet-fields]','[data-sheet-lines]','[data-sheet-form]']) {
            retain(body.querySelector(selector),fresh.querySelector(selector));
        }
        attributes(body,fresh);
        body.replaceChildren(...fresh.childNodes);
        body.inert = true;
        history.replaceState(history.state,'',url.pathname + url.search);
        if (doc.title) setTitle(doc.title);
        window.WmsDocumentReturn?.changed?.();
        ready = [];
        try {
            const required = Array.from(doc.scripts).filter(s=>s.src &&
                /\/(?:quick-select|list-cache|quantity-summary|flatpickr\.min|flatpickr-dates)\.js$/.test(new URL(s.src).pathname));
            await start(required);
            await start(scripts);
            initDocumentEntryMode();
            insertGlobalActionBar();
            window.WmsRefreshDropdowns?.();
            body.querySelectorAll('table[data-detail-sort]').forEach(setupDetailRowSorting);
            for (const run of ready) run.call(document,new Event('DOMContentLoaded'));
            window.initFlatpickrDates?.(body);
            window.WmsFieldSettings?.refresh();
            window.WmsFillDown?.refresh?.();
            if (!lookup || key.startsWith('subcontract')) window.WmsMountDocument();
            document.dispatchEvent?.(new Event('wms:sheet-changed'));
            window.frameElement?.dispatchEvent(new Event('wms:sheet-changed'));
            body.scrollTop = 0;
            window.scrollTo(0,0);
        } finally {
            ready = null;
            body.inert = page.inert = false;
        }
        return true;
    }
    // Bind authorised controls and read-only values to the same field positions.
    const fieldOrder = {
        out_order:'单据编号 日期 业务类型 领料部门 客户/领用单位 客户 供应商 领料人 经办人 退货人 仓库 库位 用途 合同编号 工程名称 备注',
        in_order:'单据编号 日期 入库来源 供应商 客户 仓库 库位 备注',
        purchase_order:'单据编号 采购日期 供应商 预计到货 备注',
        purchase_request:'单据编号 申请日期 申请人 申请部门 紧急程度 期望到货 申请原因 备注',
        after_sale_out:'单据编号 日期 客户名称 联系人 联系电话 仓库 库位 售后原因 原销售订单 原销售出库 责任归属 备注',
        sales:'单据编号 订单日期 客户 交货日期 发货仓库 业务员 项目号 币别 结算方式 备注',
        subcontract:'单据编号 委外日期 仓库 加工厂商 联系人 联系电话 交货期限 备注',
        subcontract_issue:'发料单号 发料日期 委外加工单 仓库 加工厂商 库位 备注',
        subcontract_receive:'收货单号 收货日期 委外加工单 仓库 加工厂商 库位 备注'
    };
    function fieldKey(label) {
        const text = (label.dataset.wmsFieldOriginalLabel || label.textContent).replace(/[：:*\s]/g,'').replace('（可选）','');
        return ({采购单号:'单据编号',订单编号:'单据编号',出库日期:'日期',入库日期:'日期',
            期望到货日期:'期望到货',原销售出库单:'原销售出库'})[text] || text;
    }

    const lineOrder = {
        in_order:'序号 物料编码 存放库位 箱体编号 品牌 物料名称 规格 单位 数量 单价 金额 当前库存 批次号 有效期 客供 合同编号 工程名称 备注 原销售订单',
        out_order:'序号 物料编码 箱体编号 品牌 物料名称 规格 单位 数量 单价 金额 当前库存 合同编号 工程名称 备注',
        purchase_order:'序号 物料编码 物料名称 规格 单位 数量 单价 金额 合同编号 工程名称 备注',
        purchase_request:'序号 物料编码 物料名称 规格 单位 当前库存 数量 预估单价 预估金额 推荐供应商 合同编号 工程名称 备注',
        sales:'序号 物料编码 物料名称 规格 单位 数量 含税单价 税率 未税金额 税额 含税金额 批次号 序列号 合同编号 工程名称 备注',
        after_sale_out:'序号 物料编码 品牌 物料名称 规格 单位 当前库存 数量 单价 金额 备注'
    };
    function columns(grid,key,page,body) {
        const head = grid.tHead?.rows[0];
        if (!head || !lineOrder[key] || grid.id !== 'materialTable') return;
        const kind = page.dataset.kind || grid.dataset.businessType || body.querySelector('[name="business_type"]')?.value || '';
        grid.dataset.sheetColumns = key + ':' + kind;
        const order = lineOrder[key].split(' ');
        const headers = Array.from(head.cells);
        headers.forEach((cell,i) => {
            const text = cell.textContent.trim();
            const name = ({'序':'序号','采购数量':'数量','订单数量':'数量','原退箱体编号':'箱体编号'})[text] || text;
            if (order.includes(name) && !headers.some(h => h.dataset.sheetColumn === name)) cell.dataset.sheetColumn = name;
        });
    }

    // Store preferences by business type and logical field, independently of
    // the backend's column keys for entry, posting history and linked documents.
    function preferences(table,state,write,withMissingColumns) {
        if (!table.dataset.sheetColumns) return state;
        const key = 'wms:sheet:fields:' + table.dataset.sheetColumns;
        const name = globalThis.wmsPreferenceStorageKey?.(key,table) || key;
        const ids = new Map();
        for (const th of table.tHead.rows[0].cells) {
            if (th.dataset.sheetColumn) ids.set(th.dataset.columnKey,th.dataset.sheetColumn);
        }
        if (write) {
            const shared = {order:[],hidden:[],labels:{}};
            for (const id of state.order) {
                const field = ids.get(id);
                if (!field) continue;
                shared.order.push(field);
                if (state.hidden.includes(id)) shared.hidden.push(field);
                if (state.labels[id]) shared.labels[field] = state.labels[id];
            }
            // 与单页设置一致，跨录入和查看共享时也要保留本页未渲染的列。
            let saved = shared;
            if (withMissingColumns) {
                try {
                    saved = withMissingColumns(shared,JSON.parse(localStorage.getItem(name) || 'null'));
                } catch (e) { /* 旧设置损坏时以当前设置覆盖。 */ }
            }
            localStorage.setItem(name,JSON.stringify(saved));
            return state;
        }
        const shared = JSON.parse(localStorage.getItem(name) || 'null');
        if (!Array.isArray(shared?.order) || !Array.isArray(shared.hidden)) return state;
        const byName = new Map(Array.from(ids,([k,v])=>[v,k]));
        const sorted = [...new Set(shared.order.map(field=>byName.get(field)).filter(Boolean))];
        // 旧版跨页面布局没有档案库位，首次显示时跟随物料编码，之后尊重用户的列序。
        if (ids.get('storage_location') === '存放库位' && !sorted.includes('storage_location') && sorted.includes('material_code')) {
            sorted.splice(sorted.indexOf('material_code') + 1, 0, 'storage_location');
        }
        const rest = state.order.filter(k=>!sorted.includes(k));
        state.order = sorted.concat(rest);
        for (const id of sorted) {
            const field = ids.get(id);
            state.hidden = state.hidden.filter(k=>k!==id);
            if (shared.hidden.includes(field) && field !== '序号') state.hidden.push(id);
            if (typeof shared.labels?.[field] === 'string') state.labels[id] = shared.labels[field];
            else delete state.labels[id];
        }
        return state;
    }

    function prepare(body, key, page) {
        const existing = page.dataset.layout === 'view';
        const form = body.querySelector('#addForm,#editForm,#purchaseOrderForm,#docForm,#adjustmentForm,#sales-quote-form,' +
            '#shipmentForm,#workOrderForm,.opening-doc,[data-sheet-form]');
        const fields = body.querySelector('[data-sheet-fields]') || form?.querySelector('.row');
        let grid = body.querySelector('[data-sheet-lines]') || body.querySelector('#materialTable,#docTable,#adjustmentTable,#openingGrid,#openingStockReadTable,#mrpRequirements');
        if (!grid) grid = body.querySelector('#itemTable,#productTable') || form?.querySelector('table');
        if (form) form.dataset.sheetForm = '';
        if (grid) {
            grid.dataset.sheetLines = '';
            columns(grid,key,page,body);
        }
        if (!fields) return;
        fields.dataset.sheetFields = '';
        if (!fieldOrder[key]) return;
        fields.classList.add('sheet-fields');
        const order = fieldOrder[key].split(' ');
        for (const item of Array.from(fields.children)) {
            const label = item.querySelector('.info-label,label,strong');
            if (!label) continue;
            const name = fieldKey(label);
            item.dataset.sheetField = name;
            const index = order.indexOf(name);
            item.style.order = index < 0 ? order.length : index;
            if (existing && !item.querySelector('input,select,textarea')) {
                let value = item.querySelector('.info-value');
                if (!value) {
                    value = document.createElement('div');
                    while (label.nextSibling) value.append(label.nextSibling);
                    item.append(value);
                }
                label.textContent = name;
                label.className = 'form-label';
                value.classList.add('sheet-value');
                if (value.childElementCount === 0) value.textContent = value.textContent.trim();
                else {
                    if (value.firstChild?.nodeType === Node.TEXT_NODE) value.firstChild.data = value.firstChild.data.trimStart();
                    if (value.lastChild?.nodeType === Node.TEXT_NODE) value.lastChild.data = value.lastChild.data.trimEnd();
                }
            }
        }
    }

    function bind(key) {
        const body = get('wmsDocumentBody');
        if (body && !body.hasAttribute('data-sheet')) {
            prepare(body,key,get('wmsDocumentPage'));
            body.dataset.sheet = key;
        }
    }
    let writes = 0;
    function beginWrite() {
        writes++;
        return () => { writes--; };
    }
    window.WmsSheet = {events,listen,earlyEdits,interval,clearInterval:clearManagedInterval,
        timeout,clearTimeout:clearManagedTimeout,channel,bind,turn,preferences,beginWrite,setTitle,
        get replacing(){return replacing;},
        get writing(){return writes > 0;},get signal(){return life.signal;}};
})();
