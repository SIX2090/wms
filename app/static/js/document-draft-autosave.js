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

    function attach(config) {
        if (!config || config.readonly) return null;
        const doc = config.document || root.document;
        const storage = config.storage !== undefined ? config.storage : (function () {
            try { return root.localStorage; } catch (_e) { return null; }
        })();
        const form = typeof config.form === 'string' ? doc.getElementById(config.form) : config.form;
        if (!form) return null;
        const body = config.bodyId ? doc.getElementById(config.bodyId) : null;
        if (!body) return null;

        const scope = String(config.scope || '').trim();
        if (!scope) return null;
        const storageKey = STORAGE_PREFIX + scope;
        const ttlMs = config.ttlMs || DEFAULT_TTL_MS;
        const rowKeys = Array.isArray(config.rowKeys) ? config.rowKeys : [];

        if (form._wmsDocumentDraftInstance) {
            form._wmsDocumentDraftInstance.destroy();
        }

        let saveTimer = null;
        let restoring = false;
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

        function isHeaderControl(el) {
            if (!el || !el.tagName) return false;
            const tag = el.tagName.toUpperCase();
            if (tag !== 'INPUT' && tag !== 'SELECT' && tag !== 'TEXTAREA') return false;
            if (body.contains(el)) return false;
            if (el.disabled) return false;
            if (el.dataset && el.dataset.draftIgnore === '1') return false;
            const type = String(el.type || '').toLowerCase();
            if (type === 'file' || type === 'submit' || type === 'button' || type === 'reset' || type === 'password') return false;
            const key = el.id || el.name || '';
            if (!key || key === 'csrf_token' || key.toLowerCase().includes('csrf')) return false;
            return true;
        }

        function defaultCaptureHeader() {
            const header = {};
            const controls = form.querySelectorAll('input, select, textarea');
            controls.forEach(el => {
                if (!isHeaderControl(el)) return;
                const key = el.id ? ('#' + el.id) : ('[name="' + el.name + '"]');
                header[key] = el.type === 'checkbox' ? !!el.checked : String(el.value ?? '');
            });
            return header;
        }

        function defaultRestoreHeader(header) {
            if (!header || typeof header !== 'object') return;
            Object.keys(header).forEach(selector => {
                const el = selector.startsWith('#')
                    ? doc.getElementById(selector.slice(1))
                    : form.querySelector(selector);
                if (!isHeaderControl(el)) return;
                const val = header[selector];
                if (el.type === 'checkbox') {
                    el.checked = !!val;
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                } else {
                    el.value = String(val ?? '');
                    el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
                }
            });
        }

        function getCellControl(tr, colKey) {
            const td = tr.querySelector('td[data-column-key="' + colKey + '"]');
            if (!td) return null;
            return td.querySelector('input:not([type="hidden"]), select, textarea');
        }

        function defaultCaptureRows() {
            const out = [];
            Array.from(body.rows || []).forEach(tr => {
                if (tr.classList && tr.classList.contains('total-row')) return;
                const cells = Array.from(tr.cells || []);
                if (!cells.length || cells.some(c => (c.colSpan || 1) > 1)) return;
                const keys = rowKeys.length
                    ? rowKeys
                    : cells.map(c => c.dataset && c.dataset.columnKey).filter(k => k && k !== 'row_no' && k !== 'actions' && k !== 'select');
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
                    out.push(rowObj);
                }
            });
            return out;
        }

        function defaultRestoreRows(savedRows) {
            if (!Array.isArray(savedRows) || !savedRows.length) return;
            const createRow = config.createRow;
            while (body.rows.length < savedRows.length && typeof createRow === 'function') {
                createRow();
            }
            // AUD-025：恢复草稿时清理多余尾行（避免原本 5 行删剩 2 行后刷新恢复时第 3-5 行复活）
            while (body.rows.length > savedRows.length) {
                const extraRow = body.rows[body.rows.length - 1];
                if (!extraRow) break;
                extraRow.remove();
            }
            const currentRows = Array.from(body.rows || []);
            savedRows.forEach((rowObj, idx) => {
                const tr = currentRows[idx];
                if (!tr || !rowObj) return;
                if (rowObj.material_code && typeof config.restoreMaterialCode === 'function') {
                    config.restoreMaterialCode(tr, rowObj.material_code);
                }
                Object.keys(rowObj).forEach(k => {
                    if (k === 'rowMeta' || (k === 'material_code' && typeof config.restoreMaterialCode === 'function')) return;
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
                if (typeof config.recalcRow === 'function') config.recalcRow(tr);
            });
            if (typeof config.renumberRows === 'function') config.renumberRows();
            if (typeof config.recalcTotal === 'function') config.recalcTotal();
        }

        function captureDraft() {
            const header = typeof config.captureHeader === 'function' ? config.captureHeader() : defaultCaptureHeader();
            const rows = typeof config.captureRows === 'function' ? config.captureRows() : defaultCaptureRows();
            return { savedAt: Date.now(), scope, header, rows };
        }

        function persistNow() {
            if (restoring || clearedAfterSubmit) return false;
            const draft = captureDraft();
            if (!hasMeaningfulDraft(draft)) {
                safeStorageRemove(storage, storageKey);
                return false;
            }
            return safeStorageSet(storage, storageKey, draft);
        }

        function scheduleSave() {
            if (restoring || clearedAfterSubmit) return;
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
            clearedAfterSubmit = true;
            if (saveTimer) {
                clearTimeout(saveTimer);
                saveTimer = null;
            }
            safeStorageRemove(storage, storageKey);
            hideBanner();
        }

        function restore(draft) {
            if (!draft) return false;
            restoring = true;
            clearedAfterSubmit = false;
            try {
                if (typeof config.restoreHeader === 'function') config.restoreHeader(draft.header);
                else defaultRestoreHeader(draft.header);
                if (typeof config.restoreRows === 'function') config.restoreRows(draft.rows);
                else defaultRestoreRows(draft.rows);
                hideBanner();
                if (typeof root.showToast === 'function') {
                    root.showToast('已恢复 ' + (draft.rows ? draft.rows.length : 0) + ' 行未保存草稿，请核对后保存', 'success', 4000);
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
            restoreBtn.addEventListener('click', () => restore(draft));
            actions.appendChild(restoreBtn);

            const discardBtn = doc.createElement('button');
            discardBtn.type = 'button';
            discardBtn.className = 'btn btn-sm btn-outline-secondary wms-doc-draft-discard';
            discardBtn.textContent = '丢弃并清除';
            discardBtn.addEventListener('click', () => {
                safeStorageRemove(storage, storageKey);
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
        const existing = safeStorageGet(storage, storageKey);
        if (existing) {
            if (isDraftExpired(existing, Date.now(), ttlMs) || !hasMeaningfulDraft(existing)) {
                safeStorageRemove(storage, storageKey);
            } else {
                renderBanner(existing);
            }
        }

        on(form, 'input', () => {
            clearedAfterSubmit = false;
            userTouched = true;
            scheduleSave();
        });
        on(form, 'change', () => {
            clearedAfterSubmit = false;
            userTouched = true;
            scheduleSave();
        });
        if (typeof root.MutationObserver === 'function') {
            rowObserver = new root.MutationObserver(() => {
                if (restoring || clearedAfterSubmit || !userTouched || bannerEl) return;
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
            storageKey,
            isDirty: () => userTouched && !clearedAfterSubmit,
            saveNow: persistNow,
            scheduleSave,
            clear,
            restore: () => restore(safeStorageGet(storage, storageKey)),
            read: () => safeStorageGet(storage, storageKey),
            destroy() {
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
        attach
    };

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = api;
    }
    root.WMS = root.WMS || {};
    root.WMS.DocumentDraft = api;
})(typeof window !== 'undefined' ? window : globalThis);
