/* WMS 全单据统一本地草稿防丢组件（无侵入、零依赖、与 DocumentGrid 协同）
 *
 * 设计要点：
 * 1. 按单据作用域（scope = 模块 + 单据ID/new）隔离 localStorage，过期 7 天自动清理；
 * 2. 监听表单 input/change 防抖 400ms 落盘，关页 beforeunload/pagehide 同步补写；
 * 3. 页面打开时若检测到有效草稿，仅在表单顶部展示「恢复草稿 / 丢弃并清除」提示条，
 *    绝不静默覆盖当前表单；
 * 4. 表单提交成功后调用 clear() 立即清盘并置位 cleared 标志，彻底防止跳转前 beforeunload 写回；
 * 5. 纯 DOM createElement/textContent 构造提示条，零 innerHTML；隐私模式/配额满全 try/catch 静默降级。
 */
(function (root) {
    'use strict';

    const STORAGE_PREFIX = 'wms:doc_draft:v1:';
    const DEFAULT_TTL_MS = 7 * 24 * 60 * 60 * 1000;
    const DEBOUNCE_MS = 400;

    function isDraftExpired(draft, nowMs, ttlMs) {
        if (!draft || typeof draft !== 'object') return true;
        const ts = Number(draft.savedAt || 0);
        if (!Number.isFinite(ts) || ts <= 0) return true;
        const limit = Number.isFinite(ttlMs) && ttlMs > 0 ? ttlMs : DEFAULT_TTL_MS;
        return (nowMs - ts) > limit;
    }

    function hasMeaningfulDraft(draft) {
        if (!draft || typeof draft !== 'object') return false;
        if (typeof draft.rowsChanged === 'boolean') {
            return draft.rowsChanged || Object.keys(draft.header || {}).length > 0;
        }
        if (Array.isArray(draft.rows) && draft.rows.some(row => row && typeof row === 'object' && Object.values(row).some(v => {
            if (typeof v === 'boolean') return v;
            const s = String(v == null ? '' : v).trim();
            return s !== '' && s !== '0' && s !== '0.00';
        }))) {
            return true;
        }
        return false;
    }

    function formatSavedTime(ts) {
        const d = new Date(Number(ts || 0));
        if (!Number.isFinite(d.getTime())) return '';
        const pad = n => String(n).padStart(2, '0');
        return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' +
            pad(d.getHours()) + ':' + pad(d.getMinutes());
    }

    function safeStorageGet(storage, key) {
        if (!storage) return null;
        try {
            const raw = storage.getItem(key);
            if (!raw) return null;
            return JSON.parse(raw);
        } catch (_e) {
            return null;
        }
    }

    function safeStorageSet(storage, key, obj) {
        if (!storage) return false;
        try {
            storage.setItem(key, JSON.stringify(obj));
            return true;
        } catch (_e) {
            return false;
        }
    }

    function safeStorageRemove(storage, key) {
        if (!storage) return;
        try {
            storage.removeItem(key);
        } catch (_e) { /* 忽略隐私模式异常 */ }
    }

    function getFrameTabId() {
        try {
            return (root.frameElement && (root.frameElement.dataset?.wmsTabId || root.frameElement.wmsTabId)) || '';
        } catch (_) {
            return '';
        }
    }

    function pageScope(doc, form, scope, config = {}) {
        const page = doc.getElementById('wmsDocumentPage');
        if (!page?.dataset?.sheetOwner || !page.dataset.role || !root.location) return null;
        const params = new URLSearchParams(root.location.search);
        const path = root.location.pathname;
        const existing = /\/\d+(?:\/(?:edit|amend))?\/?$/.test(path) || /^\d+$/.test(params.get('order_id') || '');
        const revision = doc.querySelector('meta[name="document-revision"]')?.content ||
            form?.dataset?.version || form?.querySelector('input[name="revision"]')?.value ||
            config.revision || '';
        if (existing && !revision) return null;
        // Address, business subtype and exact server revision are distinct from
        // toolbar/search preferences. Do not persist raw query text or CSRF.
        const origin = ['type','business_type','warehouse_id','from_warehouse','supplier_id','order_id',
            'source_id','shipment_id','sales_id','source_purchase_order_id','source_sales_order_id',
            'stock_warehouse_id','subcontract_order_id','work_order_id','quote_id','customer_id','bom_id','mode'];
        const source = origin.flatMap(k => params.getAll(k).filter(val => /^[a-z0-9_-]{1,60}$/i.test(val)).map(val => [k,val]));
        // A single random page-family identity per top-level browser tab plus the
        // desktop workspace tab's own wmsTabId prevents two concurrently opened
        // blank documents in the same window from sharing or overwriting a draft.
        let tabContext = '';
        try {
            const session = root.sessionStorage;
            const name = 'wms:doc_draft:tab';
            tabContext = session.getItem(name);
            if (!tabContext) {
                tabContext = Array.from(root.crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16)).join('-');
                session.setItem(name, tabContext);
            }
        } catch (_) { return null; }
        const sourceFields = ['warehouse_id','from_warehouse','issue_warehouse_id','business_type',
            'source_purchase_order_id','source_sales_order_id','source_id'].map(name =>
            form?.querySelector('[name="' + name + '"]')?.value || '');
        const keyForTabId = tabId => {
            const scoped = tabId ? tabContext + ':' + tabId : tabContext;
            return JSON.stringify([page.dataset.sheetOwner,page.dataset.role,scoped,path,scope,page.dataset.kind || '',source,sourceFields]);
        };
        return {
            key: keyForTabId(getFrameTabId()),
            keyForTabId,
            revision,existing
        };
    }

    function attach(config) {
        if (!config || config.readonly) return null;
        const doc = config.document || root.document;
        const storage = config.storage !== undefined ? config.storage : (function () {
            try { return root.localStorage; } catch (_e) { return null; }
        })();
        const form = typeof config.form === 'string' ? doc.getElementById(config.form) : config.form;
        if (!form) return null;
        const body = config.bodyId ? doc.getElementById(config.bodyId) : null;
        if (!body && !config.headersOnly) return null;

        const scope = String(config.scope || '').trim();
        if (!scope) return null;
        const page = doc.getElementById('wmsDocumentPage');
        const context = pageScope(doc, form, scope, config);
        // Unversioned existing workspaces fail closed: native leave protection
        // stays active, but no unverified draft can populate server fields.
        if (page && !context) return null;
        let currentStorageKey = STORAGE_PREFIX + (context ? 'context:' + context.key : scope);
        const resolveStorageKey = () => context
            ? STORAGE_PREFIX + 'context:' + context.keyForTabId(getFrameTabId())
            : currentStorageKey;
        const ttlMs = config.ttlMs || DEFAULT_TTL_MS;
        const rowKeys = Array.isArray(config.rowKeys) ? config.rowKeys : [];

        if (form._wmsDocumentDraftInstance) {
            form._wmsDocumentDraftInstance.destroy();
        }

        let saveTimer = null;
        let restoring = false;
        let preparing = false;
        let edits = 0;
        let clearedAfterSubmit = false;
        let userTouched = false;
        let bannerEl = null;
        let rowObserver = null;
        const listeners = [];

        function on(target, type, fn, opts) {
            if (!target || typeof target.addEventListener !== 'function') return;
            target.addEventListener(type, fn, opts);
            listeners.push({ target, type, fn, opts });
        }

        function configuredDate(el) {
            return (config.dateFields || []).includes(el.name || el.id || '') &&
                (el.type === 'date' || el.type === 'hidden' || !!el._flatpickr);
        }

        function isHeaderControl(el) {
            if (!el || !el.tagName) return false;
            const tag = el.tagName.toUpperCase();
            if (tag !== 'INPUT' && tag !== 'SELECT' && tag !== 'TEXTAREA') return false;
            if (body?.contains(el)) return false;
            if (el.disabled || el.readOnly || (config.headerFilter && !config.headerFilter(el))) return false;
            if (el.dataset && el.dataset.draftIgnore === '1') return false;
            const type = String(el.type || '').toLowerCase();
            if (['file','submit','button','reset','password','radio'].includes(type) ||
                (type === 'hidden' && !configuredDate(el))) return false;
            const key = el.id || el.name || '';
            if (!key || /^(__proto__|constructor|prototype)$/i.test(key) ||
                /csrf|token|password|revision/i.test(key)) return false;
            return true;
        }

        function headerKey(el) {
            // The accessibility decorator may assign a generated ID after a
            // sheet is mounted. The named business field does not change.
            return el.id && !el.id.startsWith('wms-document-field-') ? '#' + el.id :
                (el.name ? '[name="' + el.name + '"]' : '');
        }

        function defaultCaptureHeader() {
            const header = Object.create(null);
            const controls = form.querySelectorAll('input, select, textarea');
            controls.forEach(el => {
                if (!isHeaderControl(el)) return;
                const key = headerKey(el);
                if (!key) return;
                header[key] = el.type === 'checkbox' ? !!el.checked : String(el.value ?? '');
            });
            if (typeof config.captureHeaderExtras === 'function') Object.assign(header,config.captureHeaderExtras());
            return header;
        }

        function defaultRestoreHeader(header) {
            if (!header || typeof header !== 'object') return;
            Object.keys(header).forEach(selector => {
                const el = Array.from(form.querySelectorAll('input, select, textarea')).find(field =>
                    headerKey(field) === selector);
                if (!isHeaderControl(el)) return;
                const val = header[selector];
                if (configuredDate(el) && el._flatpickr) {
                    if (val === '' || /^\d{4}-\d{2}-\d{2}$/.test(String(val))) el._flatpickr.setDate(val, true, 'Y-m-d');
                } else if (el.tagName === 'SELECT' && !Array.from(el.options).some(option => option.value === String(val) && !option.disabled)) {
                    return;
                } else if (el.type === 'checkbox') {
                    el.checked = !!val;
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                } else {
                    el.value = String(val ?? '');
                    el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
                }
            });
            if (typeof config.restoreHeaderExtras === 'function') config.restoreHeaderExtras(header);
        }

        function getCellControl(tr, colKey) {
            const td = tr.querySelector('td[data-column-key="' + colKey + '"]');
            if (!td) return null;
            return td.querySelector('input:not([type="hidden"]), select, textarea');
        }

        function defaultCaptureRows() {
            const out = [];
            Array.from(body?.rows || []).forEach(tr => {
                if (tr.classList && tr.classList.contains('total-row')) return;
                const cells = Array.from(tr.cells || []);
                if (!cells.length || cells.some(c => (c.colSpan || 1) > 1)) return;
                const keys = rowKeys.length
                    ? rowKeys
                    : cells.map(c => c.dataset && c.dataset.columnKey)
                        .filter(k => k && !['row_no','actions','select','chk','selection'].includes(k)).sort();
                const rowObj = {};
                let meaningful = false;
                keys.forEach(k => {
                    const ctrl = getCellControl(tr, k);
                    if (!ctrl || ctrl.readOnly || ctrl.disabled) return;
                    const val = ctrl.type === 'checkbox' ? !!ctrl.checked : String(ctrl.value ?? '');
                    rowObj[k] = val;
                    if (typeof val === 'boolean') {
                        if (val) meaningful = true;
                    } else if (val.trim() !== '' && val.trim() !== '0' && val.trim() !== '0.00') {
                        meaningful = true;
                    }
                });
                if (meaningful) {
                    if (typeof config.captureRowMeta === 'function') rowObj.rowMeta = config.captureRowMeta(tr);
                    const pack = root.WMS?.capturePackDraft?.(tr);
                    if (pack) rowObj.packDraft = pack;
                    out.push(rowObj);
                }
            });
            return out;
        }

        function defaultRestoreRows(savedRows) {
            if (!body || !Array.isArray(savedRows)) return;
            // Stock grids already support deferred ordering and totals. Keep the
            // controls attached while dispatching their normal business events.
            const table = config.batchRestore && savedRows.length > 1 && body.closest?.('table');
            if (table?.dataset && typeof config.createRow === 'function') {
                const previous = table.dataset.detailSortSuspend;
                const batch = { blank: null };
                table.dataset.detailSortSuspend = '1';
                try {
                    restoreRowValues(savedRows, () => config.createRow(true, batch));
                } finally {
                    if (previous === undefined) delete table.dataset.detailSortSuspend;
                    else table.dataset.detailSortSuspend = previous;
                }
            } else {
                restoreRowValues(savedRows, config.createRow);
            }
            if (typeof config.renumberRows === 'function') config.renumberRows();
            if (typeof config.recalcTotal === 'function') config.recalcTotal();
        }

        function restoreRowValues(savedRows, createRow) {
            while (body.rows.length < savedRows.length && typeof createRow === 'function') {
                const before = body.rows.length;
                createRow();
                if (body.rows.length === before) break;
            }
            // AUD-025：恢复草稿时清理多余尾行（避免原本 5 行删剩 2 行后刷新恢复时第 3-5 行复活）
            const rowFloor = savedRows.length || 1;
            while (body.rows.length > rowFloor) {
                const extraRow = body.rows[body.rows.length - 1];
                if (!extraRow) break;
                extraRow.remove();
            }
            const currentRows = Array.from(body.rows || []);
            if (!savedRows.length && currentRows[0]) {
                currentRows[0].remove();
                if (typeof createRow === 'function') createRow();
            }
            savedRows.forEach((rowObj, idx) => {
                const tr = currentRows[idx];
                if (!tr || !rowObj) return;
                if (rowObj.material_code && typeof config.restoreMaterialCode === 'function') {
                    config.restoreMaterialCode(tr, rowObj.material_code);
                }
                Object.keys(rowObj).forEach(k => {
                    if (k === 'rowMeta' || k === 'packDraft' || (k === 'material_code' && typeof config.restoreMaterialCode === 'function')) return;
                    const ctrl = getCellControl(tr, k);
                    if (!ctrl || ctrl.readOnly || ctrl.disabled) return;
                    const val = rowObj[k];
                    if (ctrl.type === 'checkbox') {
                        ctrl.checked = !!val;
                        ctrl.dispatchEvent(new Event('change', { bubbles: true }));
                        ctrl.dispatchEvent(new Event('input', { bubbles: true }));
                    } else if (ctrl.tagName === 'SELECT') {
                        ctrl.value = String(val ?? '');
                        ctrl.dispatchEvent(new Event('change', { bubbles: true }));
                    } else {
                        ctrl.value = String(val ?? '');
                        if (k === 'actual_stock' && tr.dataset) tr.dataset.counted = String(ctrl.value !== '');
                        ctrl.dispatchEvent(new Event('input', { bubbles: true }));
                    }
                });
                if (typeof config.restoreRowMeta === 'function') config.restoreRowMeta(tr, rowObj.rowMeta);
                root.WMS?.restorePackDraft?.(tr, rowObj.packDraft);
                if (typeof config.recalcRow === 'function') config.recalcRow(tr);
            });
        }

        const captureHeader = config.captureHeader || defaultCaptureHeader;
        const captureRows = config.headersOnly ? () => [] : (config.captureRows || defaultCaptureRows);
        // Column rearrangement and visual table sorting are not data edits.
        // Retain original row order in the draft; sort only its comparison.
        const rowSignature = rows => rows.map(row => JSON.stringify(row)).sort().join('\u001e');
        let initialHeader = captureHeader();
        let initialRows = rowSignature(captureRows());
        // A source may be amended without its ID or the create URL changing.
        // Existing documents already use the explicit server revision.
        const sourceBasis = context && !context.existing && !config.headersOnly ? initialRows : null;
        let warnedSourceChange = false;
        function matchesCurrentSource(draft) {
            if (sourceBasis === null || draft.sourceBasis === sourceBasis) return true;
            if (!warnedSourceChange && typeof root.showToast === 'function') {
                warnedSourceChange = true;
                root.showToast('来源明细已变化，未恢复旧草稿。请核对当前明细后继续。', 'warning', 9000);
            }
            return false;
        }
        function captureDraft() {
            const values = captureHeader();
            const header = Object.fromEntries(Object.entries(values).filter(([field,value]) =>
                Object.hasOwn(initialHeader,field) && initialHeader[field] !== value));
            // 委外来源变更会联动仓库。手选回初始仓也必须保存，先恢复来源，再恢复实际仓。
            if (Object.hasOwn(header, '#subcontract_order_id')) {
                const wh = scope === 'subcontract_issue:new' ? '#issueWarehouse' :
                    scope === 'subcontract_receive:new' ? '#receiveWarehouse' : null;
                if (wh && Object.hasOwn(values, wh)) {
                    delete header[wh];
                    header[wh] = values[wh];
                }
            }
            const rows = captureRows();
            const rowsChanged = !config.headersOnly && rowSignature(rows) !== initialRows;
            // New forms can be generated from more than a URL (defaults and
            // prefilled source). Never restore into changed initial row data.
            return {savedAt:Date.now(),scope,header,rows,rowsChanged,revision:context?.revision || '',sourceBasis};
        }

        function readDraftForKey(key) {
            const value = safeStorageGet(storage, key);
            if (value && context && (value.scope !== scope || value.revision !== context.revision)) {
                safeStorageRemove(storage, key);
                return null;
            }
            return value && matchesCurrentSource(value) ? value : null;
        }

        function syncTabId() {
            const nextKey = resolveStorageKey();
            if (nextKey === currentStorageKey) return currentStorageKey;
            const prevKey = currentStorageKey;
            if (userTouched && !clearedAfterSubmit) {
                const draft = captureDraft();
                if (hasMeaningfulDraft(draft)) {
                    // 先写入新键，确认写入成功后再清理旧键；若存储空间不足写入失败则保留旧键防止草稿丢失。
                    if (!safeStorageSet(storage, nextKey, draft)) return prevKey;
                    safeStorageRemove(storage, prevKey);
                    currentStorageKey = nextKey;
                } else {
                    safeStorageRemove(storage, prevKey);
                    currentStorageKey = nextKey;
                }
            } else {
                currentStorageKey = nextKey;
                hideBanner();
                const fresh = readDraftForKey(currentStorageKey);
                if (fresh) {
                    if (isDraftExpired(fresh, Date.now(), ttlMs) || !hasMeaningfulDraft(fresh)) {
                        safeStorageRemove(storage, currentStorageKey);
                    } else {
                        renderBanner(fresh);
                    }
                }
            }
            return currentStorageKey;
        }

        function readDraft() {
            return readDraftForKey(syncTabId());
        }

        function persistNow() {
            if (restoring || clearedAfterSubmit) return false;
            const key = syncTabId();
            // Do not overwrite an unresolved recovery decision with pristine data.
            if (bannerEl && !userTouched) return false;
            const draft = captureDraft();
            if (!hasMeaningfulDraft(draft)) {
                safeStorageRemove(storage, key);
                return false;
            }
            return safeStorageSet(storage, key, draft);
        }

        function scheduleSave() {
            if (restoring || clearedAfterSubmit) return;
            edits++;
            if (saveTimer) clearTimeout(saveTimer);
            saveTimer = setTimeout(() => {
                saveTimer = null;
                persistNow();
            }, DEBOUNCE_MS);
        }

        function hideBanner() {
            if (bannerEl && bannerEl.parentNode) bannerEl.remove();
            bannerEl = null;
        }

        function clear() {
            edits++;
            clearedAfterSubmit = true;
            userTouched = false;
            initialHeader = captureHeader();
            initialRows = rowSignature(captureRows());
            if (saveTimer) {
                clearTimeout(saveTimer);
                saveTimer = null;
            }
            safeStorageRemove(storage, syncTabId());
            hideBanner();
        }

        function restore(draft) {
            if (!draft || (context && draft.revision !== context.revision) || !matchesCurrentSource(draft)) return false;
            if (preparing) return false;
            if (draft.rows?.some?.(line => line?.packDraft) && !root.WMS?.restorePackDraft) {
                root.showToast?.('包装功能未加载，请刷新页面后恢复草稿', 'warning');
                return false;
            }
            const grid = body?.closest?.('table')?._wmsDocumentGridInstance;
            const pending = draft.rowsChanged !== false && !config.headersOnly && Array.isArray(draft.rows)
                ? grid?.prepareDraftRows?.(draft.rows) : null;
            if (!pending) return applyDraft(draft);
            // 查询结束前不改表单。期间改仓、输入、清除、切单或关闭均使本次恢复失效。
            const generation = edits;
            preparing = true;
            const button = bannerEl?.querySelector?.('.wms-doc-draft-restore');
            if (button) button.disabled = true;
            return pending.then(valid => {
                if (generation !== edits || form._wmsDocumentDraftInstance !== instance) return false;
                if (!valid || !matchesCurrentSource(draft)) {
                    root.showToast?.('请核对仓库及当前明细后再恢复草稿。', 'warning');
                    return false;
                }
                return applyDraft(draft);
            }, () => {
                if (generation === edits) root.showToast?.('物料查询未完成，已保留原草稿，请稍后重试。', 'warning');
                return false;
            }).finally(() => {
                preparing = false;
                if (button) button.disabled = false;
            });
        }

        function applyDraft(draft) {
            if (scope === 'subcontract_issue:new' || scope === 'subcontract_receive:new') {
                const key = scope === 'subcontract_issue:new' ? 'issueWarehouse' : 'receiveWarehouse';
                const saved = draft.header?.['#' + key];
                const field = doc.getElementById(key);
                if (saved && field && !Array.from(field.options).some(o => !o.disabled && o.value === saved)) {
                    root.showToast?.('原草稿仓库已不可用，请重新核对仓库。', 'warning');
                    return false;
                }
            }
            restoring = true;
            clearedAfterSubmit = false;
            try {
                if (typeof config.restoreHeader === 'function') config.restoreHeader(draft.header);
                else defaultRestoreHeader(draft.header);
                if (draft.rowsChanged !== false && !config.headersOnly) {
                    if (typeof config.restoreRows === 'function') config.restoreRows(draft.rows);
                    else defaultRestoreRows(draft.rows);
                }
                hideBanner();
                if (typeof root.showToast === 'function') {
                    root.showToast('已恢复未保存草稿，请核对后保存', 'success', 4000);
                }
                userTouched = true;
                return true;
            } finally {
                restoring = false;
            }
        }

        function renderBanner(draft) {
            hideBanner();
            const banner = doc.createElement('div');
            banner.className = 'alert alert-warning d-flex align-items-center flex-wrap gap-2 py-2 px-3 mb-2 wms-doc-draft-banner';
            banner.setAttribute('role', 'status');

            const text = doc.createElement('span');
            text.className = 'small';
            const when = formatSavedTime(draft.savedAt);
            const rowCount = Array.isArray(draft.rows) ? draft.rows.length : 0;
            text.textContent = '检测到本单有未保存的本地草稿（' + rowCount + ' 行明细' + (when ? '，保存于 ' + when : '') + '），是否恢复？';
            banner.appendChild(text);

            const actions = doc.createElement('div');
            actions.className = 'ms-auto d-flex gap-2';

            const restoreBtn = doc.createElement('button');
            restoreBtn.type = 'button';
            restoreBtn.className = 'btn btn-sm btn-warning wms-doc-draft-restore';
            restoreBtn.textContent = '恢复草稿';
            restoreBtn.addEventListener('click', () => {
                if (userTouched && hasMeaningfulDraft(captureDraft()) &&
                    !root.confirm('恢复先前草稿会替换当前未保存输入。确定恢复？')) return;
                restore(draft);
            });
            actions.appendChild(restoreBtn);

            const discardBtn = doc.createElement('button');
            discardBtn.type = 'button';
            discardBtn.className = 'btn btn-sm btn-outline-secondary wms-doc-draft-discard';
            discardBtn.textContent = '丢弃并清除';
            discardBtn.addEventListener('click', () => {
                edits++;
                safeStorageRemove(storage, syncTabId());
                hideBanner();
                if (typeof root.showToast === 'function') {
                    root.showToast('本地草稿已清除', 'info', 2200);
                }
            });
            actions.appendChild(discardBtn);

            banner.appendChild(actions);
            const mountTarget = (config.bannerTarget && typeof config.bannerTarget === 'string'
                ? doc.getElementById(config.bannerTarget) : config.bannerTarget) || form;
            if (mountTarget.firstChild) mountTarget.insertBefore(banner, mountTarget.firstChild);
            else mountTarget.appendChild(banner);
            bannerEl = banner;
        }

        // 启动时检测是否存在未过期草稿
        const existing = readDraft();
        if (existing) {
            if (isDraftExpired(existing, Date.now(), ttlMs) || !hasMeaningfulDraft(existing)) {
                safeStorageRemove(storage, currentStorageKey);
            } else {
                renderBanner(existing);
            }
        }

        on(form, 'input', () => {
            clearedAfterSubmit = false;
            userTouched = true;
            scheduleSave();
        });
        on(form, 'change', event => {
            // The navigator applies a validated URL default after some forms attach.
            // Keep other edits and any unresolved recovery banner intact.
            const field = event.target;
            if (!event.isTrusted && event.detail?.wmsWarehousePreset && !context?.existing &&
                field?.tagName === 'SELECT' && ['warehouse_id','from_warehouse','issue_warehouse_id'].includes(field.name) &&
                isHeaderControl(field)) {
                const key = headerKey(field);
                if (Object.hasOwn(initialHeader, key)) initialHeader[key] = field.value;
                return;
            }
            clearedAfterSubmit = false;
            userTouched = true;
            scheduleSave();
        });
        if (body && typeof root.MutationObserver === 'function') {
            rowObserver = new root.MutationObserver(() => {
                if (restoring || clearedAfterSubmit) return;
                const ownerTable = body.closest?.('table');
                if (ownerTable && (ownerTable._wmsBulkMutating || ownerTable.dataset?.detailSortSuspend === '1')) return;
                // Reverting an already captured structural edit must cancel
                // its stale recovery value, not look like a first neutral paint.
                if (!userTouched && rowSignature(captureRows()) === initialRows) return;
                userTouched = true;
                scheduleSave();
            });
            try {
                rowObserver.observe(body, { childList: true });
            } catch (_e) {
                rowObserver = null;
            }
        }
        const flushOnUnload = () => {
            if (!userTouched || clearedAfterSubmit) return;
            if (saveTimer) {
                clearTimeout(saveTimer);
                saveTimer = null;
                persistNow();
            }
        };
        on(root, 'beforeunload', flushOnUnload);
        on(root, 'pagehide', flushOnUnload);

        const instance = {
            get storageKey() { return syncTabId(); },
            syncTabId,
            tracksRows: !config.headersOnly,
            isDirty: () => userTouched && !clearedAfterSubmit && hasMeaningfulDraft(captureDraft()),
            saveNow: persistNow,
            scheduleSave() {
                userTouched = true;
                scheduleSave();
            },
            clear,
            restore: () => restore(readDraft()),
            read: readDraft,
            destroy() {
                edits++;
                if (saveTimer) {
                    clearTimeout(saveTimer);
                    saveTimer = null;
                }
                if (rowObserver) {
                    rowObserver.disconnect();
                    rowObserver = null;
                }
                listeners.forEach(({ target, type, fn, opts }) => target.removeEventListener(type, fn, opts));
                listeners.length = 0;
                hideBanner();
                delete form._wmsDocumentDraftInstance;
            }
        };
        form._wmsDocumentDraftInstance = instance;
        root.WMS = root.WMS || {};
        root.WMS.activeDocumentDraft = instance;
        return instance;
    }

    const api = {
        STORAGE_PREFIX,
        DEFAULT_TTL_MS,
        isDraftExpired,
        hasMeaningfulDraft,
        formatSavedTime,
        pageScope,
        attach
    };

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = api;
    }
    root.WMS = root.WMS || {};
    root.WMS.DocumentDraft = api;
})(typeof window !== 'undefined' ? window : globalThis);
