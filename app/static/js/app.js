// 全局确认框队列
let confirmResolver = null;
let confirmQueue = [];
let activeConfirm = null;
// Flatpickr keeps a visible field and calendar state beside its hidden form value.
function setWmsDateInputValue(input, value) {
    if (!input) return;
    const date = value == null ? '' : String(value);
    if (input._flatpickr) {
        if (date) input._flatpickr.setDate(date, false, 'Y-m-d');
        else input._flatpickr.clear(false);
    } else {
        input.value = date;
    }
}
// Master-data editors share one record at a time, including delayed detail reads.
function isWmsMasterEditPending() {
    var modal = document.getElementById('editModal');
    return !!(modal && modal._wmsMasterEditor && modal._wmsMasterEditor.pending);
}
function loadWmsMasterEditor(kind, id, applyRecord) {
    var modal = document.getElementById('editModal');
    var form = document.getElementById('editForm');
    var recordId = Number(id);
    if (!modal || !form || !modal.isConnected || !form.isConnected) return Promise.resolve(false);
    if (!['customer', 'supplier', 'unit', 'contract', 'employee', 'warehouse', 'department', 'category', 'material'].includes(kind) ||
            !Number.isSafeInteger(recordId) || recordId <= 0) {
        showToast('获取数据失败：记录编号无效', 'danger', 3600);
        return Promise.resolve(false);
    }
    var state = modal._wmsMasterEditor;
    if (!state || state.form !== form) {
        if (state && state.cancel) state.cancel();
        state = { form: form, version: 0, pending: false, recordId: null, controls: null };
        modal._wmsMasterEditor = state;
        state.cancel = cancel;
        modal.addEventListener('hide.bs.modal', cancel);
        document.addEventListener('show.bs.modal', function(event) {
            if (event.target && ['addModal', 'importModal'].includes(event.target.id)) cancel();
        });
        form.addEventListener('submit', function(event) {
            if (state.pending && modal._wmsMasterEditor === state) {
                event.preventDefault();
                event.stopImmediatePropagation();
            }
        }, true);
    }
    function restore() {
        if (state.controls) {
            state.controls.forEach(function(item) { item.node.disabled = item.disabled; });
            state.controls = null;
            if (state.ariaBusy === null) modal.removeAttribute('aria-busy');
            else modal.setAttribute('aria-busy', state.ariaBusy);
        }
        state.pending = false;
    }
    function cancel() {
        if (modal._wmsMasterEditor !== state) return;
        state.version += 1;
        state.recordId = null;
        restore();
    }
    state.version += 1;
    state.pending = true;
    state.recordId = null;
    var version = state.version;
    if (!state.controls) {
        state.ariaBusy = modal.getAttribute('aria-busy');
        state.controls = Array.from(modal.querySelectorAll('input, select, textarea, button'))
            .filter(function(node) { return node.getAttribute('data-bs-dismiss') !== 'modal'; })
            .map(function(node) { return { node: node, disabled: node.disabled }; });
        state.controls.forEach(function(item) { item.node.disabled = true; });
        modal.setAttribute('aria-busy', 'true');
    }
    function current() {
        return modal._wmsMasterEditor === state && state.version === version && modal.isConnected && form.isConnected &&
            document.getElementById('editModal') === modal && document.getElementById('editForm') === form;
    }
    return WMS.api.getRaw('/' + kind + '/' + recordId).then(function(response) {
        if (!current()) return false;
        var record = response && response[kind];
        if (!response || response.status !== 'success' || !record || typeof record !== 'object' || Array.isArray(record) ||
                !['number', 'string'].includes(typeof record.id) || Number(record.id) !== recordId) {
            throw new Error((response && response.msg) || '返回的记录无效，请重试');
        }
        restore();
        state.recordId = String(recordId);
        applyRecord(record);
        return true;
    }).catch(function(error) {
        if (current()) {
            restore();
            state.recordId = null;
            showToast('获取数据失败：' + ((error && error.message) || '请稍后重试'), 'danger', 3600);
        }
        return false;
    }).finally(function() {
        if (modal._wmsMasterEditor === state && state.version === version) restore();
    });
}
// Toast 图标映射
function getToastIcon(type) {
    const icons = {
        success: 'bi-check-circle-fill',
        danger: 'bi-x-circle-fill',
        warning: 'bi-exclamation-triangle-fill',
        info: 'bi-info-circle-fill',
        secondary: 'bi-bell-fill'
    };
    return icons[type] || icons.info;
}
// Toast 通知
function toast(message, type, duration) {
    type = type || 'info';
    duration = duration || 2600;
    const stack = document.getElementById('cbToastStack');
    if (!stack) {
        alert(message); // allow-alert: cbToastStack 容器未渲染时的终极 fallback
        return;
    }
    const item = document.createElement('div');
    item.className = 'cb-toast cb-toast-' + type;
    // XSS 防护：使用 DOM API 构建，message 通过 textContent 设置，避免 innerHTML 注入
    item.innerHTML =
        '<div class="cb-toast-icon"><i class="bi ' + getToastIcon(type) + '"></i></div>' +
        '<div class="cb-toast-body"></div>' +
        '<button type="button" class="cb-toast-close" aria-label="关闭"><i class="bi bi-x-lg"></i></button>';
    // 消息内容通过 textContent 写入，确保任何字符串都被当作纯文本渲染
    var bodyNode = item.querySelector('.cb-toast-body');
    if (bodyNode) {
        bodyNode.textContent = message == null ? '' : String(message);
    }
    const remove = function() {
        item.classList.remove('show');
        setTimeout(function() { item.remove(); }, 220);
    };
    item.querySelector('.cb-toast-close').addEventListener('click', remove);
    stack.appendChild(item);
    requestAnimationFrame(function() { item.classList.add('show'); });
    if (duration > 0) {
        setTimeout(remove, duration);
    }
}
// 确认对话框
function confirmDialog(message, options) {
    options = options || {};
    const overlay = document.getElementById('cbConfirmOverlay');
    const titleNode = document.getElementById('cbConfirmTitle');
    const messageNode = document.getElementById('cbConfirmMessage');
    const okBtn = document.getElementById('cbConfirmOk');
    const cancelBtn = document.getElementById('cbConfirmCancel');

    if (!overlay || !titleNode || !messageNode || !okBtn || !cancelBtn ||
            (options.input && !document.getElementById('cbPromptInput'))) {
        if (options.alertOnly) {
            if (typeof toast === 'function') toast(message, options.type || 'info', 4000);
            return Promise.resolve(true);
        }
        return Promise.resolve(options.input ? window.prompt(message, options.defaultValue || '') : window.confirm(message));
    }

    return new Promise(function(resolve) {
        confirmQueue.push({
            message: message,
            options: options,
            previousFocus: options.returnFocus || (activeConfirm ? activeConfirm.previousFocus : document.activeElement),
            resolve: resolve
        });
        showNextConfirm();
    });
}

function showNextConfirm() {
    if (activeConfirm || !confirmQueue.length) {
        return;
    }

    const overlay = document.getElementById('cbConfirmOverlay');
    const titleNode = document.getElementById('cbConfirmTitle');
    const messageNode = document.getElementById('cbConfirmMessage');
    const okBtn = document.getElementById('cbConfirmOk');
    const cancelBtn = document.getElementById('cbConfirmCancel');

    if (!overlay || !titleNode || !messageNode || !okBtn || !cancelBtn) {
        const next = confirmQueue.shift();
        next.resolve(next.options.input ? window.prompt(next.message, next.options.defaultValue || '') : window.confirm(next.message));
        showNextConfirm();
        return;
    }

    activeConfirm = confirmQueue.shift();
    const message = activeConfirm.message;
    const options = activeConfirm.options || {};
    titleNode.textContent = options.title || (options.alertOnly ? '提示信息' : '请确认操作');
    messageNode.textContent = message;
    if (messageNode.style) messageNode.style.whiteSpace = 'pre-line';
    okBtn.textContent = options.okText || (options.alertOnly ? '我知道了' : '确认');
    cancelBtn.textContent = options.cancelText || '取消';
    cancelBtn.hidden = !!options.alertOnly;
    const field = document.getElementById('cbPromptField');
    const input = document.getElementById('cbPromptInput');
    if (field) field.hidden = !options.input;
    if (input) input.value = options.defaultValue == null ? '' : String(options.defaultValue);
    overlay.classList.add('show');
    overlay.setAttribute('aria-hidden', 'false');
    confirmResolver = activeConfirm.resolve;
    // Default to cancellation for destructive confirmations; prompts focus their input; alertOnly focuses ok.
    (options.input && input ? input : (options.alertOnly ? okBtn : cancelBtn)).focus();
}

function resolveConfirm(result) {
    if (!activeConfirm) return;
    const current = activeConfirm;
    const overlay = document.getElementById('cbConfirmOverlay');
    const input = document.getElementById('cbPromptInput');
    const value = current.options.input ? (result ? input.value : null) : result;
    if (overlay) {
        overlay.classList.remove('show');
        overlay.setAttribute('aria-hidden', 'true');
    }
    if (confirmResolver) {
        confirmResolver(value);
        confirmResolver = null;
    }
    activeConfirm = null;
    // Allow action promises to restore disabled buttons before returning focus.
    setTimeout(function() {
        showNextConfirm();
        if (!activeConfirm && current.previousFocus && current.previousFocus.isConnected) current.previousFocus.focus();
    }, 0);
}

function promptDialog(message, options) {
    return confirmDialog(message, Object.assign({}, options, {input: true}));
}

function alertDialog(message, options) {
    return confirmDialog(message, Object.assign({}, options, {alertOnly: true}));
}

function initDialogEvents() {
    const overlay = document.getElementById('cbConfirmOverlay');
    if (!overlay || overlay.dataset.dialogBound) return;
    overlay.dataset.dialogBound = '1';
    document.getElementById('cbConfirmOk').addEventListener('click', function() { resolveConfirm(true); });
    document.getElementById('cbConfirmCancel').addEventListener('click', function() { resolveConfirm(false); });
    overlay.addEventListener('click', function(event) {
        if (event.target === overlay) resolveConfirm(false);
    });
    document.addEventListener('keydown', function(event) {
        if (!activeConfirm) return;
        // Capture before page shortcuts, so Esc cannot navigate away behind the dialog.
        event.stopImmediatePropagation();
        if (event.key === 'Escape') {
            event.preventDefault();
            resolveConfirm(false);
        } else if (event.key === 'Enter' && !event.isComposing && activeConfirm.options.input &&
                document.activeElement === document.getElementById('cbPromptInput')) {
            event.preventDefault();
            resolveConfirm(true);
        } else if (event.key === 'Tab') {
            const controls = activeConfirm.options.input ?
                [document.getElementById('cbPromptInput'), document.getElementById('cbConfirmCancel'), document.getElementById('cbConfirmOk')] :
                [document.getElementById('cbConfirmCancel'), document.getElementById('cbConfirmOk')];
            const index = controls.indexOf(document.activeElement);
            if (index < 0 || (!event.shiftKey && index === controls.length - 1) || (event.shiftKey && index === 0)) {
                event.preventDefault();
                controls[event.shiftKey ? controls.length - 1 : 0].focus();
            }
        }
    }, true);
}

window.WMS = window.WMS || {};
window.WMS.confirm = confirmDialog;
window.WMS.prompt = promptDialog;
window.WMS.alert = alertDialog;

// 按钮防连点 Loading 态与声明式 data-wms-confirm 拦截已拆分至 static/js/print-and-import-guards.js

// 兼容旧接口
function showToast(message, type, duration) {
    toast(message, type, duration);
}
function showConfirm(message, options) {
    return confirmDialog(message, options);
}
function showPrompt(message, options) {
    return promptDialog(message, options);
}
function showAlert(message, options) {
    return alertDialog(message, options);
}

// 嵌入参数处理：iframe 内页面不得再次创建标签工作区。
function isWmsEmbeddedPage() {
    return document.body.classList.contains('embedded-page') ||
        window.self !== window.top ||
        new URLSearchParams(window.location.search).get('embedded') === '1';
}

if (window.self !== window.top && document.body) {
    document.body.classList.add('embedded-page');
}

function withEmbeddedParam(url) {
    try {
        const parsed = new URL(url, window.location.origin);
        parsed.searchParams.set('embedded', '1');
        return parsed.toString();
    } catch (e) {
        return url;
    }
}

function isMobileViewport() {
    return window.matchMedia && window.matchMedia('(max-width: 768px)').matches;
}

function closeMobileSidebar() {
    document.body.classList.remove('mobile-sidebar-open');
    var toggle = document.getElementById('mobileMenuToggle');
    if (toggle) toggle.setAttribute('aria-expanded', 'false');
}

function toggleMobileSidebar() {
    var shouldOpen = !document.body.classList.contains('mobile-sidebar-open');
    document.body.classList.toggle('mobile-sidebar-open', shouldOpen);
    var toggle = document.getElementById('mobileMenuToggle');
    if (toggle) toggle.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
    if (shouldOpen && typeof closeModuleMenus === 'function') closeModuleMenus();
}

// 子菜单切换
function toggleSubmenu(toggleEl) {
    var submenu = toggleEl.nextElementSibling;
    if (!submenu || !submenu.classList.contains('submenu-list')) return;
    var isOpen = submenu.classList.contains('open');
    if (isOpen) {
        submenu.classList.remove('open');
        toggleEl.setAttribute('aria-expanded', 'false');
    } else {
        submenu.classList.add('open');
        toggleEl.setAttribute('aria-expanded', 'true');
    }
}

// 多开菜单支持
function enableMultiOpenMenus() {
    // An iframe page belongs to the parent tab workspace. It must keep normal
    // in-frame navigation and must never create a second tab workspace.
    if (document.body.classList.contains('embedded-page')) return;
    if (isWmsEmbeddedPage()) return;

    const menuLinks = document.querySelectorAll('.sidebar a[href], .sidebar .dropdown-item[href]');
    menuLinks.forEach(function(link) {
        const href = link.getAttribute('href');
        // Account actions targeting the whole window must not become workspace tabs.
        if (!href || href === '#' || href.startsWith('javascript:') || link.getAttribute('target') === '_top' || link.dataset.multiOpenReady === 'true') {
            return;
        }

        link.dataset.multiOpenReady = 'true';
        link.classList.add('menu-multi-open');
        link.setAttribute('title', '左键正常打开；Ctrl/中键可同时新开标签页');

        const hasIcon = !!link.querySelector('i');
        const linkContent = link.innerHTML;
        link.innerHTML =
            '<span class="menu-link-main">' + linkContent + '</span>' +
            '<span class="menu-link-open-btn" role="button" tabindex="0" aria-label="新开页面" title="新开页面">' +
            '<i class="bi bi-box-arrow-up-right"></i></span>';

        const openBtn = link.querySelector('.menu-link-open-btn');
        if (hasIcon) {
            openBtn.classList.add('with-icon');
        }

        openBtn.addEventListener('click', function(event) {
            event.preventDefault();
            event.stopPropagation();
            window.open(href, '_blank', 'noopener');
        });

        openBtn.addEventListener('keydown', function(event) {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                window.open(href, '_blank', 'noopener');
            }
        });

        link.addEventListener('auxclick', function(event) {
            if (event.button === 1) {
                window.open(href, '_blank', 'noopener');
            }
        });

        link.addEventListener('click', function(event) {
            if (isMobileViewport()) {
                closeMobileSidebar();
                return;
            }
            if (window.WmsTabs && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
                event.preventDefault();
                const workspace = window.WmsWorkspace;
                const menu = workspace?.match(href) && !link.hasAttribute('data-document-new') &&
                    !link.hasAttribute('data-document-lookup');
                const title = link.textContent.trim();
                if (menu) window.WmsTabs.open(href, title, 'menu');
                else window.WmsTabs.open(href, title);
                return;
            }
            if (event.ctrlKey || event.metaKey) {
                event.preventDefault();
                window.open(href, '_blank', 'noopener');
            }
        });
    });
}

// Apply the server-authorized creation target to native, mobile and tab clicks alike.
// Keep the original list address for highlighting details and historical links.
function prepareDocumentMenus() {
    document.querySelectorAll('.sidebar a[data-document-create]').forEach(link => {
        if (link.dataset.documentList) return;
        link.dataset.documentList = link.getAttribute('href');
        link.setAttribute('href', link.dataset.documentCreate);
    });
}

// 标签页管理
window.WmsTabs = (function() {
    const tabs = new Map();
    let activeKey = '';
    let activation = 0;

    function normalizeUrl(url) {
        const parsed = new URL(url, window.location.origin);
        parsed.searchParams.delete('embedded');
        if (parsed.pathname === '/' && parsed.searchParams.get('desktop') === '1') parsed.searchParams.delete('desktop');
        const query = parsed.searchParams.toString();
        return parsed.pathname + (query ? '?' + query : '') + (parsed.hash || '');
    }

    function embeddedUrl(url) {
        try {
            const parsed = new URL(url, window.location.origin);
            parsed.searchParams.set('embedded', '1');
            return parsed.pathname + parsed.search + parsed.hash;
        } catch (e) {
            return url;
        }
    }

    function makeKey(url) {
        return normalizeUrl(url).replace(/[^a-zA-Z0-9_-]+/g, '_') || 'home';
    }

    function searchParamsMatch(linkSearch, targetSearch) {
        // 链接的每个查询参数都出现在当前页面 URL 中且值相等即视为匹配
        //（容忍代理注入的额外参数，如 ?_port=8080）
        const linkParams = new URLSearchParams(linkSearch);
        const targetParams = new URLSearchParams(targetSearch);
        let matched = true;
        linkParams.forEach(function(value, key) {
            if (targetParams.get(key) !== value) matched = false;
        });
        return matched;
    }

    function updateActiveMenu(url) {
        let target;
        try {
            target = new URL(url, window.location.origin);
        } catch (e) {
            return;
        }
        const targetPath = target.pathname;
        const targetSearch = target.search || '';
        let best = null;
        let bestScore = -1;
        document.querySelectorAll('.sidebar .nav-link, .sidebar .flyout-link').forEach(function(link) {
            link.classList.remove('active');
            if (link.closest('.legacy-menu')) return; // 旧版隐藏菜单不参与高亮
            const href = link.dataset?.documentList || link.getAttribute('href');
            if (!href || href.startsWith('javascript:')) return;
            let info;
            try {
                info = new URL(href, window.location.origin);
            } catch (e) {
                return;
            }
            const linkPath = info.pathname;
            const linkSearch = info.search || '';
            if (info.hash && (linkPath !== targetPath || info.hash !== target.hash)) return;
            let score = -1;
            if (linkPath === targetPath && linkSearch && searchParamsMatch(linkSearch, targetSearch)) {
                score = 100 + linkPath.length; // 路径匹配且链接查询串是当前页面的子集（如 /in_order?type=purchase_in）
            } else if (linkPath === targetPath && !linkSearch) {
                score = 50 + linkPath.length; // 纯路径匹配
            } else if (linkPath !== '/' && targetPath.indexOf(linkPath + '/') === 0) {
                score = 10 + linkPath.length; // 前缀匹配（详情/编辑页高亮列表菜单）
            }
            if (score >= 0 && info.hash) score += 100;
            if (score > bestScore) {
                best = link;
                bestScore = score;
            }
        });
        if (best) best.classList.add('active');
        document.querySelectorAll('.module-menu').forEach(function(menu) {
            const hasActive = !!menu.querySelector('.flyout-link.active');
            const toggle = menu.querySelector('.module-toggle');
            if (toggle) toggle.classList.toggle('active', hasActive);
        });
    }

    function persistTabs() {
        const data = Array.from(tabs.values()).map(function(tab) {
            const item = { key: tab.key, url: tab.url, title: tab.title };
            if (tab.tabId) item.tabId = tab.tabId;
            if (tab.isBlank) {
                item.isBlank = true;
                if (tab.blankGroup) item.blankGroup = tab.blankGroup;
                if (tab.draftSeq) item.draftSeq = tab.draftSeq;
                if (tab.baseTitle) item.baseTitle = tab.baseTitle;
            }
            return item;
        });
        const state = JSON.stringify({owner:document.getElementById('tabBar')?.dataset?.tabOwner,
            activeKey, activeUrl:tabs.get(activeKey)?.url, tabs:data});
        // Another browser tab (including Ctrl+click) must not replace this window's F5 state.
        try { window.sessionStorage?.setItem('wms_open_tabs',state); } catch (_) { /* Storage unavailable. */ }
        try { localStorage.setItem('wms_open_tabs',state); } catch (_) { /* Keep the live tabs usable. */ }
    }

    function activate(key) {
        if (!tabs.has(key)) return;
        const returning = activeKey !== key && tabs.get(key).openedBefore;
        activeKey = key;
        tabs.forEach(function(tab, tabKey) {
            const active = tabKey === key;
            tab.button.classList.toggle('active', active);
            tab.trigger.setAttribute('aria-selected', String(active));
            tab.trigger.tabIndex = active ? 0 : -1;
            tab.frame.classList.toggle('active', active);
        });
        const activeTab = tabs.get(key);
        activeTab.lastActive = ++activation;
        activeTab.openedBefore = true;
        activeTab.button.scrollIntoView?.({block: 'nearest', inline: 'nearest'});
        if (returning && !tabIsDirty(activeTab) && !window.WmsWorkspace?.match(activeTab.url)) {
            const win = activeTab.frame.contentWindow;
            const doc = activeTab.frame.contentDocument;
            const lists = ['/', '/work_order', '/sales', '/purchase_order', '/purchase_request',
                '/in_order', '/out_order', '/requisition', '/sales/dashboard'];
            if (doc && doc.readyState === 'complete' && doc.location.pathname === '/sales/outbound_selection')
                win.dispatchEvent(new win.Event('wms:refresh-selection'));
            else if (doc && doc.readyState === 'complete' && lists.includes(doc.location.pathname) &&
                !doc.querySelector('input:checked, .modal.show, [contenteditable=true]')) win.location.reload();
        }
        updateActiveMenu(activeTab.menuUrl || activeTab.url);
        persistTabs();
    }
    function getActiveContext() {
        const tab = tabs.get(activeKey);
        return tab ? { key: tab.key, url: tab.url, title: tab.title } : null;
    }
    function removeTab(key) {
        const tab = tabs.get(key);
        if (!tab) return;
        const closedGroup = tab.isBlank ? tab.blankGroup : '';
        const restoreFocus = tab.button.contains(document.activeElement);
        const keys = Array.from(tabs.keys());
        const index = keys.indexOf(key);
        tab.button.remove();
        tab.frame.remove();
        tabs.delete(key);
        if (closedGroup) refreshBlankGroupLabels(closedGroup);
        if (activeKey === key) {
            const nextKey = keys[index + 1] || keys[index - 1] || '';
            if (nextKey) {
                activate(nextKey);
            } else {
                activeKey = '';
                persistTabs();
            }
        } else {
            persistTabs();
        }
        if (restoreFocus) {
            if (tabs.has(activeKey)) tabs.get(activeKey).trigger.focus();
            else document.getElementById('tabBar').focus();
        }
    }
    function tabIsDirty(tab) {
        try {
            const win = tab.frame.contentWindow;
            if (win.WmsLookupGuard) return win.WmsLookupGuard.busy() || win.WmsLookupGuard.dirty();
            const pageState = win.WmsDocumentBrowse?.hasUnsavedChanges?.() ??
                win.WmsPageHasUnsavedChanges?.();
            if (typeof pageState === 'boolean') return pageState;
            return tab.dirty || !!win.WMS?.activeDocumentDraft?.isDirty?.() ||
                !!tab.frame.contentDocument?.querySelector('#addForm[data-modified="true"]');
        } catch (_) {
            return tab.dirty;
        }
    }
    function confirmClose(keys) {
        const openKeys = keys.filter(function(key) { return tabs.has(key); });
        const openTabs = openKeys.map(key => tabs.get(key));
        if (openTabs.some(tab => {
            try {
                const win = tab.frame.contentWindow;
                return win.WmsDocumentBrowse?.isBusy?.() || win.WmsLookupGuard?.busy() || win.WmsSheet?.writing;
            } catch (_) { return false; }
        })) {
            showToast('请等待当前操作完成后再关闭页面。','warning');
            return;
        }
        const dirtyTabs = openTabs.filter(tabIsDirty);
        if (dirtyTabs.length) {
            const discardOnly = dirtyTabs.every(tab => {
                try {
                    const win = tab.frame.contentWindow;
                    return win.WmsDocumentBrowse?.hasUnsavedChanges?.() === true ||
                        win.WmsPageHasUnsavedChanges?.() === true;
                }
                catch (_) { return false; }
            });
            return confirmDialog('要关闭的页面有未保存的修改。', {
                okText: discardOnly ? '放弃修改' : '关闭页面',
                cancelText: '继续编辑'
            }).then(function(confirmed) {
                if (confirmed) openKeys.forEach(key => {
                    try { tabs.get(key)?.frame.contentWindow.WmsDocumentBrowse?.discard?.(); } catch (_) {}
                    removeTab(key);
                });
            });
        }
        openKeys.forEach(removeTab);
    }
    function close(key) {
        return confirmClose([key]);
    }
    // A top-level refresh/close can remove every iframe without running an
    // in-app tab action. Cover inactive dirty tabs as well as the active one.
    window.addEventListener('beforeunload', event => {
        if (!Array.from(tabs.values()).some(tabIsDirty)) return;
        event.preventDefault();
        event.returnValue = true;
    });

    // BUG-2026-07-28-015 修复：限制最大 Tab 数
    const MAX_TABS = 15;
    let tabIdCounter = 0;

    function createTabId() {
        try {
            if (window.crypto?.randomUUID) return window.crypto.randomUUID();
            if (window.crypto?.getRandomValues) {
                return Array.from(window.crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16)).join('-');
            }
        } catch (_) { /* 降级使用本地递增与随机串 */ }
        tabIdCounter += 1;
        return 'tab-' + tabIdCounter + '-' + Math.random().toString(36).slice(2, 10);
    }

    function documentId(url) {
        return window.WmsWorkspace?.documentId?.(url) || '';
    }

    function isBlankEntry(url) {
        return !!window.WmsWorkspace?.isEntry?.(url);
    }

    function getBlankGroup(url) {
        if (!isBlankEntry(url)) return '';
        return window.WmsWorkspace?.blankGroup?.(url) || (window.WmsWorkspace?.match?.(url) || normalizeUrl(url));
    }

    function circledIndex(n) {
        const glyphs = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳';
        return n >= 1 && n <= glyphs.length ? glyphs[n - 1] : '(' + n + ')';
    }

    function stripSeqSuffix(title) {
        return String(title || '').replace(/[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳]|\(\d+\)$/, '').trim();
    }

    function formatBlankBaseTitle(rawTitle) {
        const stripped = stripSeqSuffix(rawTitle);
        // 空白新单去掉尚未落库的预览单号（如「新增 · 领料单 · OU27010001」→「新增领料单」），
        // 既避免截断多开序号 ①②，也避免未保存前误导单号重复。
        const parts = stripped.split(/\s*·\s*/).filter(Boolean);
        if (parts.length >= 2 && parts[0] === '新增') {
            return '新增' + parts[1];
        }
        return stripped || '新增单据';
    }

    function allocateDraftSeq(group, preferred) {
        const used = new Set();
        tabs.forEach(tab => {
            if (tab.isBlank && tab.blankGroup === group && tab.draftSeq > 0) used.add(tab.draftSeq);
        });
        if (preferred && Number.isInteger(preferred) && preferred > 0 && !used.has(preferred)) return preferred;
        let seq = 1;
        while (used.has(seq)) seq += 1;
        return seq;
    }

    function applyTabDisplayTitle(tab, displayTitle) {
        tab.title = displayTitle;
        tab.trigger.textContent = displayTitle;
        tab.button.title = displayTitle;
        tab.frame.title = displayTitle;
        tab.closeButton?.setAttribute?.('aria-label', '关闭 ' + displayTitle);
    }

    function refreshBlankGroupLabels(group) {
        if (!group) return;
        const members = Array.from(tabs.values()).filter(t => t.isBlank && t.blankGroup === group);
        const showSeq = members.length > 1 || members.some(t => t.draftSeq > 1);
        for (const tab of members) {
            const base = stripSeqSuffix(tab.baseTitle || tab.title || '新增单据');
            const label = showSeq ? (base + circledIndex(tab.draftSeq || 1)) : base;
            applyTabDisplayTitle(tab, label);
        }
    }

    function findTab(url) {
        const normalized = normalizeUrl(url);
        const id = documentId(normalized);
        if (id) {
            return Array.from(tabs.values()).find(tab =>
                documentId(tab.url) === id || tab.frame.wmsTurningTo === id
            );
        }
        // 同类型未保存空白新单必须独立多开，不得按 URL 去重合并。
        if (isBlankEntry(normalized)) return undefined;
        return Array.from(tabs.values()).find(tab => !tab.isBlank && tab.url === normalized);
    }

    // A turn owns both its old form and its pending destination until it succeeds or fails.
    function activateOther(url, frame) {
        const found = findTab(url);
        if (!found || found.frame === frame) return false;
        if (tabs.get(activeKey)?.frame === frame && !turnInProgress(found)) activate(found.key);
        return true;
    }
    function turnInProgress(tab) {
        if (!tab.frame.wmsTurningTo) return false;
        showToast('这张单据正在切换，请稍后再打开。','warning');
        return true;
    }

    function open(url, title, intent, options) {
        // 窄屏隐藏了桌面标签容器。保留单据参数，在当前可见页面打开。
        if (isMobileViewport()) {
            window.location.href = normalizeUrl(url);
            return;
        }
        const tabBar = document.getElementById('tabBar');
        const frameWrap = document.getElementById('tabFrameWrap');
        if (!tabBar || !frameWrap) {
            window.location.href = url;
            return;
        }

        const normalizedUrl = normalizeUrl(url);
        const restoring = !!options?.restore;
        const existingTab = restoring ? null : findTab(normalizedUrl);
        if (existingTab) {
            if (turnInProgress(existingTab)) return false;
            activate(existingTab.key);
            return;
        }
        if (tabs.size >= MAX_TABS) {
            showToast('已打开 ' + MAX_TABS + ' 个页面，请先关闭一个页面后再打开。', 'warning');
            return false;
        }
        const blank = Boolean(options?.isBlank ?? isBlankEntry(normalizedUrl));
        const blankGroup = blank ? (options?.blankGroup || getBlankGroup(normalizedUrl)) : '';
        const draftSeq = blank ? allocateDraftSeq(blankGroup, options?.draftSeq) : 0;
        const tabId = (options?.tabId && typeof options.tabId === 'string') ? options.tabId : createTabId();

        let key = (restoring && options?.key && typeof options.key === 'string' && !tabs.has(options.key))
            ? options.key
            : makeKey(normalizedUrl);
        if (blank && tabs.has(key)) {
            let suffix = draftSeq || 2;
            while (tabs.has(key + '_' + suffix)) suffix += 1;
            key = key + '_' + suffix;
        }
        while (tabs.has(key)) key += '_new';

        const baseTitle = stripSeqSuffix((title || normalizedUrl || '页面').replace(/\s+/g, ' ').trim()) || '页面';
        const tabTitle = baseTitle;
        const button = document.createElement('div');
        button.className = 'tab-item';
        button.setAttribute('role', 'presentation');
        const safeTabTitle = (typeof escapeHtml === 'function')
            ? escapeHtml(tabTitle)
            : String(tabTitle == null ? '' : tabTitle)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#39;');
        button.innerHTML =
            '<span class="tab-title" role="tab">' + safeTabTitle + '</span>' +
            '<button type="button" class="tab-close" aria-label="关闭"><i class="bi bi-x"></i></button>';
        const trigger = button.querySelector('.tab-title');
        const closeButton = button.querySelector('.tab-close');
        closeButton.setAttribute('aria-label', '关闭 ' + tabTitle);

        const frame = document.createElement('iframe');
        frame.className = 'tab-frame';
        frame.id = 'wms-tab-frame-' + key;
        if (frame.dataset) frame.dataset.wmsTabId = tabId;
        else frame.wmsTabId = tabId;
        frame.title = tabTitle;
        frame.src = embeddedUrl(normalizedUrl);
        trigger.setAttribute('aria-controls', frame.id);

        button.addEventListener('click', function(event) {
            if (event.target.closest('.tab-close')) return;
            activate(key);
        });
        trigger.addEventListener('keydown', function(event) {
            const keys = Array.from(tabs.keys());
            const index = keys.indexOf(key);
            let nextKey;
            switch (event.key) {
                case 'ArrowLeft': nextKey = keys[(index + keys.length - 1) % keys.length]; break;
                case 'ArrowRight': nextKey = keys[(index + 1) % keys.length]; break;
                case 'Home': nextKey = keys[0]; break;
                case 'End': nextKey = keys[keys.length - 1]; break;
                case 'Enter':
                case ' ': nextKey = key; break;
                default: return;
            }
            event.preventDefault();
            activate(nextKey);
            tabs.get(nextKey).trigger.focus();
        });
        closeButton.addEventListener('click', function(event) {
            event.preventDefault();
            event.stopPropagation();
            close(key);
        });

        const tabRecord = {
            key: key,
            tabId: tabId,
            url: normalizedUrl,
            title: tabTitle,
            baseTitle: baseTitle,
            isBlank: blank,
            blankGroup: blankGroup,
            draftSeq: draftSeq,
            button: button,
            trigger: trigger,
            closeButton: closeButton,
            frame: frame,
            dirty: false
        };
        tabs.set(key, tabRecord);
        if (blank && blankGroup) refreshBlankGroupLabels(blankGroup);
        function syncDocument(event) {
            try {
                const tab = tabs.get(key);
                const frameTitle = frame.contentDocument && frame.contentDocument.title;
                if (!tab || tab.frame !== frame) return;
                delete frame.wmsTurningTo;
                tab.dirty = false;
                const previousBlank = tab.isBlank;
                const previousGroup = tab.blankGroup;
                const trackEdit = function(event) {
                    const field = event.target.closest?.('input, select, textarea, [contenteditable="true"]');
                    if (!field || field.closest?.('#cbDocumentSearchModal')?.id === 'cbDocumentSearchModal' || (!event.isTrusted && !field._flatpickr)) return;
                    if (!field.form && field.matches('[type="checkbox"], [type="radio"]')) return;
                    if (field.matches('[type="hidden"], [readonly]') && !field._flatpickr) return;
                    const form = field.closest('form');
                    const method = form?.getAttribute('method')?.toLowerCase();
                    if (method === 'get' || (!method && form?.id === 'filterForm')) return;
                    tab.dirty = true;
                };
                if (event?.type !== 'wms:sheet-changed') {
                    frame.contentDocument?.addEventListener('input', trackEdit, true);
                    frame.contentDocument?.addEventListener('change', trackEdit, true);
                }
                try {
                    const loadedHref = frame.contentWindow?.location?.href;
                    if (loadedHref) {
                        const loadedUrl = new URL(loadedHref, window.location.origin);
                        if (loadedUrl.origin === window.location.origin) {
                            tab.url = normalizeUrl(loadedUrl.href);
                            // Shared detail URLs do not encode the loaded document's business type.
                            const documentMenu = frame.contentDocument?.getElementById('wmsDocumentMenu');
                            tab.menuUrl = documentMenu?.content || '';
                        }
                    }
                } catch (error) { /* 地址暂不可读时仍保存标题，并保留上次同源地址。 */ }
                const nowDocId = documentId(tab.url);
                const nowBlank = !nowDocId && isBlankEntry(tab.url);
                const cleanedTitle = frameTitle ? frameTitle.replace(/\s+/g, ' ').trim() : '';
                if (nowBlank) {
                    const nextGroup = getBlankGroup(tab.url);
                    if (!previousBlank) {
                        // 从已保存单据执行「保存并新增」回到空白单时，刷新独立草稿身份，避免残留旧单草稿。
                        tab.tabId = createTabId();
                        if (frame.dataset) frame.dataset.wmsTabId = tab.tabId;
                        else frame.wmsTabId = tab.tabId;
                    }
                    tab.isBlank = true;
                    if (previousGroup && previousGroup !== nextGroup) {
                        tab.blankGroup = nextGroup;
                        tab.draftSeq = allocateDraftSeq(nextGroup);
                        refreshBlankGroupLabels(previousGroup);
                    } else {
                        tab.blankGroup = nextGroup;
                        if (!tab.draftSeq) tab.draftSeq = allocateDraftSeq(nextGroup);
                    }
                    if (cleanedTitle) tab.baseTitle = formatBlankBaseTitle(cleanedTitle);
                    refreshBlankGroupLabels(tab.blankGroup);
                } else {
                    tab.isBlank = false;
                    tab.blankGroup = '';
                    tab.draftSeq = 0;
                    if (previousBlank && previousGroup) refreshBlankGroupLabels(previousGroup);
                    if (cleanedTitle) {
                        // 已保存单据标签优先清晰展示单据类型与单号（去掉冗长「查看 · 」前缀）。
                        const display = nowDocId ? cleanedTitle.replace(/^查看\s*·\s*/, '') : cleanedTitle;
                        tab.baseTitle = display;
                        applyTabDisplayTitle(tab, display);
                    }
                }
                if (activeKey === key) {
                    updateActiveMenu(tab.menuUrl || tab.url);
                    tab.button.scrollIntoView?.({block: 'nearest', inline: 'nearest'});
                }
                persistTabs();
            } catch (error) { /* 非同源页面保留原页签标题。 */ }
        }
        frame.addEventListener('load',syncDocument);
        frame.addEventListener('wms:sheet-changed',syncDocument);
        tabBar.appendChild(button);
        frameWrap.appendChild(frame);
        activate(key);
    }

    function clearDirty(targetWindow) {
        tabs.forEach(function(tab) { if (!targetWindow || (tab.frame && tab.frame.contentWindow === targetWindow)) tab.dirty = false; });
    }
    function restore() {
        if (isMobileViewport() || !document.getElementById('tabBar')) return;
        const currentUrl = window.location.pathname + window.location.search + window.location.hash;
        const currentTitle = (window.location.pathname === '/' ? '首页' : document.title) || '页面';
        const reload = window.performance?.getEntriesByType?.('navigation')[0]?.type === 'reload';
        // A direct document link (including Ctrl+click) must not inherit a full workspace.
        if (!reload && documentId(currentUrl)) {
            open(currentUrl,currentTitle);
            return;
        }
        let restored = null;
        try {
            restored = JSON.parse((reload && window.sessionStorage?.getItem('wms_open_tabs')) ||
                localStorage.getItem('wms_open_tabs') || 'null');
        } catch (error) { restored = null; }
        if (restored && restored.owner !== document.getElementById('tabBar').dataset?.tabOwner) restored = null;
        const savedTabs = Array.isArray(restored && restored.tabs) ? restored.tabs : [];
        if (!reload && savedTabs.length >= MAX_TABS && currentUrl !== '/' &&
            !savedTabs.some(tab => tab?.url === currentUrl)) {
            open(currentUrl,currentTitle);
            return;
        }
        const priorActiveKey = restored?.activeKey || '';
        const priorActive = restored?.activeUrl || savedTabs.find(tab => tab?.key === priorActiveKey)?.url;
        for (const saved of savedTabs.slice(0, MAX_TABS)) {
            if (!saved || typeof saved.url !== 'string' || !saved.url.startsWith('/') || !saved.title) continue;
            if (/^\/[\/\\]/.test(saved.url)) continue;
            const url = new URL(saved.url,window.location.origin);
            // Resume a live report on F5, but never reopen the hidden progress entry on a fresh visit.
            if (url.origin === window.location.origin && (reload || url.pathname !== '/contract/progress')) {
                const isBlankSaved = Boolean(saved.isBlank || isBlankEntry(saved.url));
                open(saved.url, saved.baseTitle || saved.title, 'restore', {
                    restore: true,
                    key: saved.key,
                    tabId: saved.tabId,
                    isBlank: isBlankSaved,
                    blankGroup: saved.blankGroup,
                    draftSeq: saved.draftSeq
                });
            }
        }
        const activeByKey = priorActiveKey && tabs.get(priorActiveKey);
        const active = activeByKey || (priorActive && findTab(priorActive));
        if (reload && active) activate(active.key);
        else open(currentUrl, currentTitle);
    }

    // BUG-2026-07-28-015 修复：关闭其他/全部关闭
    function closeOthers(keepKey) {
        return confirmClose(Array.from(tabs.keys()).filter(function(key) { return key !== keepKey; }));
    }

    function closeAll() {
        return confirmClose(Array.from(tabs.keys()));
    }

    // BUG-2026-07-28-015 修复：右键菜单
    function showContextMenu(x, y, key) {
        const existing = document.getElementById('wmsTabContextMenu');
        if (existing) existing.remove();
        const menu = document.createElement('div');
        menu.id = 'wmsTabContextMenu';
        menu.style.cssText = 'position:fixed;left:' + x + 'px;top:' + y + 'px;z-index:99999;' +
            'background:#fff;border:1px solid #d0d7de;border-radius:6px;padding:4px 0;' +
            'box-shadow:0 4px 12px rgba(0,0,0,.15);min-width:140px;font-size:13px;';
        const items = [
            { label: '关闭当前', action: function() { close(key); } },
            { label: '关闭其他', action: function() { closeOthers(key); } },
            { label: '全部关闭', action: function() { closeAll(); } },
        ];
        items.forEach(function(item) {
            const div = document.createElement('div');
            div.textContent = item.label;
            div.style.cssText = 'padding:6px 14px;cursor:pointer;color:#1f2937;';
            div.addEventListener('mouseenter', function() { div.style.background = '#f1f5f9'; });
            div.addEventListener('mouseleave', function() { div.style.background = 'transparent'; });
            div.addEventListener('click', function() { menu.remove(); item.action(); });
            menu.appendChild(div);
        });
        document.body.appendChild(menu);
        const closeHandler = function(e) {
            if (!menu.contains(e.target)) {
                menu.remove();
                document.removeEventListener('click', closeHandler);
            }
        };
        setTimeout(function() { document.addEventListener('click', closeHandler); }, 0);
    }

    function bindContextMenu() {
        document.querySelectorAll('.tab-item').forEach(function(el) {
            if (el.dataset.ctxBound) return;
            el.dataset.ctxBound = '1';
            el.addEventListener('contextmenu', function(e) {
                e.preventDefault();
                // PC-P1-13：直接按 tab 顺序索引对应 key，移除未转义标题的无效 querySelector
                const idx = Array.from(el.parentNode.children).indexOf(el);
                let foundKey = '';
                let i = 0;
                tabs.forEach(function(t, k) {
                    if (i === idx) foundKey = k;
                    i++;
                });
                if (foundKey) showContextMenu(e.clientX, e.clientY, foundKey);
            });
        });
    }

    // 拦截 open 让每次新开 tab 重新绑定
    const _origOpen = open;
    function openWithCtx(url, title, intent, options) {
        const target = new URL(url,window.location.origin);
        // A reused numeric ID does not prove that a binding or its allocations
        // are still valid. Check the original receipt without reloading the editor.
        if (!options?.restore && !isMobileViewport() && documentId(url) &&
            (target.searchParams.has('from_result') || target.searchParams.has('from_push'))) {
            const existing = findTab(url);
            if (existing) {
                const at = ++activation;
                target.searchParams.set('embedded','1');
                return WMS.api.getResponse(target.pathname + target.search,{cache:'no-store'}).then(async response=>{
                    if (!response.ok || response.redirected || !response.headers.get('content-type')?.includes('text/html'))
                        throw Error();
                    const template = document.createElement('template');
                    template.innerHTML = await response.text();
                    if (activation !== at || findTab(url) !== existing) return false;
                    const page = existing.frame.contentDocument?.getElementById('wmsDocumentPage');
                    const incoming = template.content.getElementById('wmsDocumentPage');
                    if (!page || !incoming || ['sheetOwner','role','number'].some(k=>page.dataset[k] !== incoming.dataset[k]))
                        throw Error();
                    return _origOpen(url,title,intent,options);
                }).catch(()=>{
                    if (activation === at) showToast('原单据已变化或无法核实，请从来源单重新核对。','warning');
                    return false;
                });
            }
        }
        const result = _origOpen(url, title, intent, options);
        setTimeout(bindContextMenu, 0);
        return result;
    }

    return {
        open: openWithCtx,
        activateOther,
        getActiveFrame: () => tabs.get(activeKey)?.frame,
        close: close,
        closeOthers: closeOthers,
        closeAll: closeAll,
        activate: activate,
        restore: restore,
        clearDirty: clearDirty,
        getActiveContext: getActiveContext,
        updateActiveMenu: updateActiveMenu,
        MAX: MAX_TABS
    };
})();

// 下拉框刷新
window.WmsRefreshDropdowns = function(selectors) {
    return Promise.all([
        {url: '/api/categories', selector: 'select[name="category_id"]:not([data-category-tree])'},
        {url: '/api/units', selector: 'select[name="unit_id"]'},
        {url: '/api/suppliers', selector: 'select[name="supplier_id"]'}
    ].map(function(group) {
        return WMS.selectOptions.refresh({
            url: group.url,
            targets: Array.from(document.querySelectorAll(group.selector)).map(function(select) {
                return {select: select, placeholder: '请选择'};
            })
        }).catch(function() { return false; });
    }));
};

// BUG-2026-10-25-009: retain schema defaults before any saved order/name is applied.
function rememberWmsColumnDefaults(table, headers) {
    var nextIndex = headers.reduce(function(next, th) {
        var value = th.dataset.wmsDefaultColumnIndex;
        var index = Number(value);
        return value !== undefined && value !== '' && Number.isInteger(index) && index >= 0 ? Math.max(next, index + 1) : next;
    }, 0);
    headers.forEach(function(th) {
        var value = th.dataset.wmsDefaultColumnIndex;
        if (value === undefined || value === '' || !Number.isInteger(Number(value)) || Number(value) < 0) {
            th.dataset.wmsDefaultColumnIndex = String(nextIndex++);
        }
        if (th.dataset.defaultLabel === undefined) {
            th.dataset.defaultLabel = Array.from(th.childNodes).filter(function(node) { return node.nodeType === 3; }).map(function(node) { return node.textContent; }).join('').trim();
        }
    });
}

// Keep existing keys for unrelated screens; document and document-list
// layouts belong to the signed-in user and current role on this browser.
function wmsPreferenceStorageKey(key, table) {
    const actor = document.querySelector('meta[name=wms-preference-actor]');
    if (!actor?.content || !actor.dataset.role) return key;
    if (table?.dataset?.personalLayoutScope !== 'material' && !table?.closest?.('#wmsDocumentBody') && !document.querySelector('form[data-wms-query-presets]')) return key;
    return 'wms:personal-layout:' + JSON.stringify([actor.content,actor.dataset.role,key]);
}

// setupResizableTable 已拆分至 static/js/table-enhancements.js

// 动态明细表字段位置和列宽控制
function setupDynamicDetailColumnControls(config) {
    config = config || {};
    const table = typeof config.tableSelector === 'string'
        ? document.querySelector(config.tableSelector)
        : config.tableSelector;
    if (!table || table.dataset.dynamicDetailColumnsReady === 'true') return null;

    const headerRow = table.querySelector('thead tr');
    if (!headerRow) return null;

    table.dataset.dynamicDetailColumnsReady = 'true';
    table.dataset.colResizeReady = 'true';
    table.classList.add('wms-detail-column-table');

    const ownKey = key => globalThis.wmsPreferenceStorageKey?.(key,table) || key;
    const priorOrderKey = ownKey(config.orderKey || 'wms_detail_column_order_' + (table.id || window.location.pathname));
    const priorWidthKey = ownKey(config.widthKey || 'wms_detail_column_widths_' + (table.id || window.location.pathname));
    // 同一账号、角色和业务类型的出入库查看、录入与编辑共用拖动结果。
    // 首次未设置时仍读各自原来的键，其他表格和旧设置不改写。
    const sheet = table.dataset.sheetColumns;
    const shared = /^(in_order|out_order):./.test(sheet || '');
    const orderKey = shared ? ownKey('wms:sheet:order:' + sheet) : priorOrderKey;
    const widthKey = shared ? ownKey('wms:sheet:widths:' + sheet) : priorWidthKey;
    const lockedColumns = new Set(config.lockedColumns || []);
    const minWidths = config.minWidths || {};
    // 其他入库查看多一列标签。统一业务列初始宽度，避免余宽按不同列数分摊。
    const receiptDefaults = sheet === 'in_order:其他入库' ? {
        row_no: 50, material_code: 128, storage_location: 92, brand: 90, material_name: 145,
        spec: 100, unit: 60, quantity: 86, stock: 90, price: 85, amount: 100, batch_no: 110,
        expiry_date: 120, is_customer_supplied: 72, contract_no: 110, project_name: 112,
        remark: 120, colSourcePo: 112, colSourceQty: 90, colSourcePushed: 80,
        colSourceCompleted: 80, colSourceStatus: 90, label: 70, action: 92, actions: 92
    } : null;
    // 只在手动定宽时采用两套表头中较大的下限。初次打开和恢复默认保持原布局。
    const sharedMinimums = shared ? {
        row_no: 50, material_code: 120, material_name: 140, brand: 90, stock: 90,
        spec: 80, price: 80, amount: 90, quantity: 80, expiry_date: 80,
        contract_no: 100, project_name: 100, remark: 100,
        box_no: sheet.startsWith('in_order:') ? 160 : 140
    } : {};
    const defaultHeaderCells = Array.from(headerRow.children);
    const initialOrder = defaultHeaderCells.map(function(cell, index) {
        const key = cell.dataset.columnKey || 'column_' + index;
        cell.dataset.columnKey = key;
        return key;
    });
    rememberWmsColumnDefaults(table, defaultHeaderCells);
    const defaultOrder = defaultHeaderCells.slice().sort(function(a, b) {
        return Number(a.dataset.wmsDefaultColumnIndex) - Number(b.dataset.wmsDefaultColumnIndex);
    }).map(function(cell) { return cell.dataset.columnKey; });
    const initialWidths = {};
    defaultHeaderCells.forEach(function(cell) {
        initialWidths[cell.dataset.columnKey] = cell.style.width || '';
    });

    const readJson = function(key, fallback) {
        try {
            let raw = localStorage.getItem(key);
            if (raw === null && shared && key === orderKey) raw = localStorage.getItem(priorOrderKey);
            if (raw === null && shared && key === widthKey) raw = localStorage.getItem(priorWidthKey);
            if (raw === null && key === orderKey && config.legacyOrderKey && key !== config.legacyOrderKey) raw = localStorage.getItem(config.legacyOrderKey);
            if (raw === null && key === widthKey && config.legacyWidthKey && key !== config.legacyWidthKey) raw = localStorage.getItem(config.legacyWidthKey);
            const value = JSON.parse(raw || 'null');
            return value == null ? fallback : value;
        } catch (error) {
            return fallback;
        }
    };

    // The page controller may initialize before or after the shared field dialog.
    // Keep existing shared preferences when there is no independent drag order.
    const sharedState = table.dataset?.disableFieldSettings === 'true'
        ? null
        : readJson(ownKey('wms:field-settings:v3:' + (table.dataset?.fieldSettingsKey || window.location.pathname + ':' + (table.id || 'document-grid'))), null);
    const fallbackOrder = sharedState && Array.isArray(sharedState.order) ? sharedState.order : initialOrder;

    const getMinWidth = function(cellOrKey) {
        const key = typeof cellOrKey === 'string' ? cellOrKey : (cellOrKey && cellOrKey.dataset.columnKey);
        const cell = typeof cellOrKey === 'string'
            ? table.querySelector('thead th[data-column-key="' + CSS.escape(cellOrKey) + '"]')
            : cellOrKey;
        if (minWidths[key]) return minWidths[key];
        if (cell && cell.classList.contains('action-col')) return 92;
        if (cell && cell.classList.contains('row-num')) return 42;
        if (key === 'actions') return 92;
        if (key === 'row_no') return 42;
        return config.minWidth || 60;
    };

    const normalizeOrder = function(order) {
        const input = Array.isArray(order) ? order : [];
        const valid = input.filter(function(key, index) {
            return defaultOrder.indexOf(key) !== -1 && input.indexOf(key) === index;
        });
        const movableDefaults = defaultOrder.filter(function(key) { return !lockedColumns.has(key); });
        const movable = valid.filter(function(key) { return !lockedColumns.has(key); });
        movableDefaults.forEach(function(key) {
            if (movable.indexOf(key) === -1) movable.push(key);
        });
        const movableQueue = movable.slice();
        return defaultOrder.map(function(key) {
            return lockedColumns.has(key) ? key : movableQueue.shift();
        }).filter(Boolean);
    };

    const readOrder = function() {
        const saved = readJson(orderKey, null);
        return normalizeOrder(Array.isArray(saved) ? saved : fallbackOrder);
    };

    const getCurrentOrder = function() {
        return Array.from(headerRow.children).map(function(cell) {
            return cell.dataset.columnKey;
        }).filter(Boolean);
    };

    const saveOrder = function(order) {
        let next = normalizeOrder(order);
        if (shared && globalThis.WmsFieldSettings?.withMissingColumns) {
            const previous = {order: readJson(orderKey, null)};
            next = globalThis.WmsFieldSettings.withMissingColumns({order: next, hidden: [], labels: {}}, previous).order;
        }
        localStorage.setItem(orderKey, JSON.stringify(next));
    };

    const reorderRow = function(row, order) {
        if (!row) return;
        const cells = Array.from(row.children);
        const byKey = new Map();
        cells.forEach(function(cell) {
            const key = cell.dataset.columnKey;
            if (key) byKey.set(key, cell);
        });
        if (!byKey.size) return;
        const sortedCells = order.map(key => byKey.get(key)).filter(Boolean);
        cells.forEach(function(cell) {
            const key = cell.dataset.columnKey;
            if (!key || order.indexOf(key) === -1) {
                sortedCells.push(cell);
            }
        });
        // Moving an already ordered cell can blur its active input.
        if (sortedCells.length === cells.length && sortedCells.every((cell, index) => cell === cells[index])) return;
        const frag = document.createDocumentFragment();
        sortedCells.forEach(cell => frag.appendChild(cell));
        row.appendChild(frag);
    };

    const syncFooterLabel = function() {
        const footerRow = table.querySelector('tfoot tr[data-total-row="true"]');
        if (!footerRow || !Array.from(footerRow.children).some(cell => cell.dataset.columnKey === 'amount')) return;
        // 保留栏目设置已绑定的标题节点。不可把用户输入的别名作为 HTML 解析。
        const savedCaption = footerRow.querySelector?.('[data-total-label-cell] strong[data-wms-caption-text]');
        const labelHtml = footerRow.dataset.totalLabel || '<strong>合计：</strong>';
        Array.from(footerRow.children).forEach(function(cell) {
            if (cell.dataset.totalLabelCell === 'true') {
                cell.innerHTML = '';
                cell.classList.remove('text-end');
                delete cell.dataset.totalLabelCell;
            }
        });
        const cells = Array.from(footerRow.children);
        const amountIndex = cells.findIndex(function(cell) {
            return cell.dataset.columnKey === 'amount';
        });
        const labelCell = cells[amountIndex > 0 ? amountIndex - 1 : 0];
        if (labelCell && labelCell.dataset.columnKey !== 'amount') {
            if (savedCaption) labelCell.replaceChildren(savedCaption);
            else labelCell.innerHTML = labelHtml;
            labelCell.classList.add('text-end');
            labelCell.dataset.totalLabelCell = 'true';
        }
    };

    const applyWidths = function() {
        const widths = readJson(widthKey, {});
        if (shared) table.dataset.sheetWidths = Object.keys(widths).length ? 'saved' : '';
        Array.from(headerRow.children).forEach(function(th) {
            const key = th.dataset.columnKey;
            const minWidth = getMinWidth(th);
            const width = parseFloat(widths[key]);
            if (Number.isFinite(width) && width > 0) {
                const normalizedWidth = Math.max(minWidth, sharedMinimums[key] || 0, width);
                th.style.width = normalizedWidth + 'px';
                th.style.minWidth = normalizedWidth + 'px';
            } else {
                th.style.width = receiptDefaults?.[key] ? receiptDefaults[key] + 'px' : initialWidths[key] || '';
                th.style.minWidth = minWidth + 'px';
            }
        });
    };

    const applyOrder = function() {
        const savedOrder = readOrder();
        reorderRow(headerRow, savedOrder);
        table.querySelectorAll('tbody tr, tfoot tr').forEach(function(row) {
            if (row.closest('tfoot') && row.querySelector('[colspan]')) return;
            reorderRow(row, savedOrder);
        });
        syncFooterLabel();
        applyWidths();
    };

    const persistCurrentWidths = function() {
        const widths = shared ? {...readJson(widthKey, {})} : {};
        Array.from(headerRow.children).forEach(function(th) {
            const key = th.dataset.columnKey;
            const measured = Math.round(th.getBoundingClientRect().width || th.offsetWidth || 0);
            if (key && (!shared || measured > 0)) widths[key] = Math.max(measured, sharedMinimums[key] || 0);
        });
        localStorage.setItem(widthKey, JSON.stringify(widths));
        if (shared) applyWidths();
    };

    let draggedKey = null;
    const setupHeaderDrag = function() {
        Array.from(headerRow.children).forEach(function(th) {
            const key = th.dataset.columnKey;
            if (!key || lockedColumns.has(key)) return;
            th.draggable = true;
            th.classList.add('detail-col-draggable');
            th.title = th.title || '拖动表头调整字段位置，拖动右侧边线调整宽度';

            th.addEventListener('dragstart', function(event) {
                if (event.target.closest('.col-resize')) {
                    event.preventDefault();
                    return;
                }
                draggedKey = key;
                th.dataset.dragging = 'true';
                th.classList.add('detail-col-dragging');
                event.dataTransfer.effectAllowed = 'move';
                event.dataTransfer.setData('text/plain', key);
            });

            th.addEventListener('dragend', function() {
                draggedKey = null;
                th.classList.remove('detail-col-dragging');
                setTimeout(function() {
                    th.dataset.dragging = 'false';
                }, 0);
                table.querySelectorAll('.detail-col-drag-over').forEach(function(cell) {
                    cell.classList.remove('detail-col-drag-over');
                });
            });

            th.addEventListener('dragover', function(event) {
                if (!draggedKey || draggedKey === key || lockedColumns.has(key)) return;
                event.preventDefault();
                event.dataTransfer.dropEffect = 'move';
                table.querySelectorAll('.detail-col-drag-over').forEach(function(cell) {
                    cell.classList.remove('detail-col-drag-over');
                });
                th.classList.add('detail-col-drag-over');
            });

            th.addEventListener('dragleave', function() {
                th.classList.remove('detail-col-drag-over');
            });

            th.addEventListener('drop', function(event) {
                event.preventDefault();
                th.classList.remove('detail-col-drag-over');
                if (!draggedKey || draggedKey === key || lockedColumns.has(key)) return;
                const currentOrder = getCurrentOrder();
                const fromIndex = currentOrder.indexOf(draggedKey);
                const toIndex = currentOrder.indexOf(key);
                if (fromIndex === -1 || toIndex === -1) return;
                const nextOrder = currentOrder.filter(function(item) { return item !== draggedKey; });
                const targetIndex = nextOrder.indexOf(key);
                nextOrder.splice(fromIndex < toIndex ? targetIndex + 1 : targetIndex, 0, draggedKey);
                saveOrder(nextOrder);
                applyOrder();
            });
        });
    };

    const setupResize = function() {
        table.querySelectorAll('thead th .col-resize').forEach(function(resizer) {
            if (resizer.dataset.dynamicResizeReady === 'true') return;
            resizer.dataset.dynamicResizeReady = 'true';
            resizer.addEventListener('mousedown', function(event) {
                event.preventDefault();
                event.stopPropagation();
                const th = resizer.closest('th');
                const key = th && th.dataset.columnKey;
                if (!th || !key) return;
                const startX = event.pageX;
                const startWidth = th.getBoundingClientRect().width || th.offsetWidth;
                const minWidth = Math.max(getMinWidth(th), sharedMinimums[key] || 0);
                resizer.classList.add('active');
                document.body.style.cursor = 'col-resize';
                document.body.style.userSelect = 'none';

                const onMove = function(moveEvent) {
                    const nextWidth = Math.max(minWidth, startWidth + moveEvent.pageX - startX);
                    th.style.width = nextWidth + 'px';
                    th.style.minWidth = nextWidth + 'px';
                };

                const onUp = function() {
                    resizer.classList.remove('active');
                    document.body.style.cursor = '';
                    document.body.style.userSelect = '';
                    persistCurrentWidths();
                    document.removeEventListener('mousemove', onMove);
                    document.removeEventListener('mouseup', onUp);
                };

                document.addEventListener('mousemove', onMove);
                document.addEventListener('mouseup', onUp);
            });
        });
    };

    if (!document.getElementById('wms-detail-column-style')) {
        const style = document.createElement('style');
        style.id = 'wms-detail-column-style';
        style.textContent =
            '.wms-detail-column-table th{position:relative;}' +
            '.wms-detail-column-table th.detail-col-draggable{cursor:grab!important;user-select:none;}' +
            '.wms-detail-column-table th.detail-col-draggable:active{cursor:grabbing!important;}' +
            '.wms-detail-column-table th.detail-col-draggable::before{content:"\\2807";position:absolute;left:3px;top:50%;transform:translateY(-50%);color:#8c8c8c;font-size:13px;opacity:0;pointer-events:none;}' +
            '.wms-detail-column-table th.detail-col-draggable:hover::before{opacity:1;}' +
            '.wms-detail-column-table th.detail-col-dragging{opacity:.55;}' +
            '.wms-detail-column-table th.detail-col-drag-over{box-shadow:inset 3px 0 0 #1890ff!important;background:#e6f7ff!important;}' +
            '.wms-detail-column-table .col-resize{position:absolute;right:0;top:0;width:5px;height:100%;cursor:col-resize;z-index:5;}' +
            '.wms-detail-column-table .col-resize:hover,.wms-detail-column-table .col-resize.active{background:#1890ff;}';
        document.head.appendChild(style);
    }

    setupHeaderDrag();
    setupResize();
    applyOrder();

    // 监听动态新增的明细行，自动应用当前字段顺序（AUD-034：关闭 subtree 并加重入锁防重排递归抖动）
    const tbody = table.querySelector('tbody');
    if (tbody && typeof MutationObserver === 'function') {
        let _reordering = false;
        const observer = new MutationObserver(function(mutations) {
            if (_reordering || table._wmsBulkMutating || (table.dataset && table.dataset.detailSortSuspend === '1')) return;
            _reordering = true;
            try {
                const currentOrder = readOrder();
                mutations.forEach(function(mutation) {
                    if (mutation.type !== 'childList') return;
                    mutation.addedNodes.forEach(function(node) {
                        if (node.nodeType !== Node.ELEMENT_NODE) return;
                        if (node.matches && node.matches('tr')) {
                            reorderRow(node, currentOrder);
                        }
                    });
                });
            } finally {
                _reordering = false;
            }
        });
        observer.observe(tbody, { childList: true, subtree: false });
    }

    const controller = {
        applyOrder: applyOrder,
        applyWidths: applyWidths,
        setOrder: function(order) {
            saveOrder(order);
            applyOrder();
        },
        reset: function() {
            // Persist explicit defaults so a reload cannot revive an older shared order.
            saveOrder(defaultOrder);
            if (shared || (config.legacyWidthKey && widthKey !== config.legacyWidthKey)) localStorage.setItem(widthKey, '{}');
            else localStorage.removeItem(widthKey);
            applyOrder();
        }
    };
    table._wmsDetailColumnController = controller;
    return controller;
}

function autoSetupResizableTables() {
    const pageScope = document.querySelector('.embedded-content') || document;
    const tables = pageScope.querySelectorAll('table');
    tables.forEach(function(table, index) {
        if (!table.querySelector('thead th')) return;
        if (table.dataset.enhanced === 'true') return;
        if (table.dataset.colResizeReady === 'true') return;
        if (table.dataset.disableAutoResize === 'true') return;
        if (table.closest('.modal')) return;
        if (table.closest('.label-canvas, .fabric-container, .tox, .tox-editor-container, .print-page')) return;
        if (table.matches('.label-table, .print-table, .mini-table') || table.id === 'labelTable') return;

        const pageKey = document.body.dataset.pageKey || window.location.pathname || 'page';
        const tableKey = table.id || 'auto_table_' + index;
        if (typeof setupResizableTable === 'function') setupResizableTable({
            tableSelector: table,
            tableId: pageKey + '_' + tableKey,
            minWidth: 70,
            enableColumnReorder: false
        });
    });
}

// setupDetailTable 已拆分至 static/js/table-enhancements.js（此处保留安全转义选项渲染辅助）
function renderDetailColumnOptionHtml(option, column) {
    option.innerHTML = '<input type="checkbox" class="form-check-input" data-column-key="' + escapeHtml(column.key) + '"><span>' + escapeHtml(column.label) + '</span>';
}

// 全选功能
function initCheckAll(tableId) {
    var table = document.getElementById(tableId);
    if (!table) return;

    var count = table.parentElement.querySelector('[data-selection-count]');
    if (count) table.addEventListener('change', function() {
        var n = table.querySelectorAll('.check-item:checked:not(:disabled)').length;
        count.textContent = n ? '已选 ' + n + ' 条，可在工具栏执行批量操作' : '';
    });
    var checkAll = table.querySelector('#checkAll');
    var checkItems = table.querySelectorAll('.check-item');

    if (!checkAll || checkItems.length === 0) return;

    checkAll.addEventListener('change', function() {
        checkItems.forEach(function(item) {
            if (item.disabled) return;
            item.checked = checkAll.checked;
        });
    });

    checkItems.forEach(function(item) {
        item.addEventListener('change', function() {
            var enabledItems = Array.from(checkItems).filter(function(i) { return !i.disabled; });
            var allChecked = enabledItems.length > 0 && enabledItems.every(function(i) { return i.checked; });
            var someChecked = enabledItems.some(function(i) { return i.checked; });
            checkAll.checked = allChecked;
            checkAll.indeterminate = someChecked && !allChecked;
        });
    });
}

// 批量删除
// A frame's single, batch and toolbar deletion entries share the entire user action.
function runWmsDeleteAction(action, failureMessage) {
    if (runWmsDeleteAction.pending) return Promise.resolve(false);
    runWmsDeleteAction.pending = true;
    var navigating = false;
    function report(error) {
        var message = error && error.name === 'SyntaxError'
            ? '服务器返回的删除结果无效，请刷新核对后重试'
            : (error && typeof error.message === 'string' && error.message) || '请刷新核对后重试';
        showToast(failureMessage + '：' + message, 'danger', 3600);
    }
    function navigate(callback, delay) {
        navigating = true;
        function go() {
            try {
                callback();
            } catch (error) {
                navigating = false;
                runWmsDeleteAction.pending = false;
                showToast('删除已完成，但页面刷新/跳转失败，请手动刷新核对', 'danger', 3600);
            }
        }
        if (delay) setTimeout(go, delay);
        else go();
    }
    return Promise.resolve().then(function() {
        return action(navigate);
    }).catch(report).finally(function() {
        // A successful action stays locked while the browser starts its navigation.
        if (!navigating) runWmsDeleteAction.pending = false;
    });
}

function batchDelete(url, tableId) {
    var checkedItems = document.querySelectorAll('#' + tableId + ' .check-item:checked');
    if (checkedItems.length === 0) {
        if (typeof window.showToast === 'function') {
            window.showToast('请选择要删除的项', 'warning');
        }
        return;
    }
    var ids = Array.from(checkedItems).map(function(item) { return item.value; });
    return runWmsDeleteAction(function(navigate) {
        var msg = '确定要删除选中的 ' + ids.length + ' 项吗？';
        function proceed(ok) {
            if (!ok) return;
            return postJsonForAction(url, { ids: ids }).then(function(res) {
                if (res.status === 'success') {
                    navigate(function() { location.reload(); });
                } else {
                    showToast(res.msg || '操作失败', 'danger');
                }
            });
        }
        if (typeof window !== 'undefined' && window.WMS && typeof window.WMS.confirm === 'function') {
            return window.WMS.confirm(msg, { title: '批量删除确认', okText: '确认删除' }).then(proceed);
        }
        return proceed(confirm(msg));
    }, '操作失败');
}

function setupColumnResizeClickGuard() {
    const resizeHandle = 'thead th .cb-col-resizer, thead th .col-resize, thead th .resize-handle';
    let pressedResizeHandle = false;
    document.addEventListener('mousedown', function(event) {
        if (event.button === 0) {
            pressedResizeHandle = Boolean(event.target.closest?.(resizeHandle));
        }
    }, true);
    document.addEventListener('click', function(event) {
        // Resizing can move the handle, so the browser may dispatch the click to the header.
        if (!pressedResizeHandle || event.detail === 0) return;
        pressedResizeHandle = false;
        event.preventDefault();
        event.stopPropagation();
    }, true);
}

function setupSortableHeaders() {
    document.querySelectorAll('.sortable-header[data-sortable]').forEach(function(th) {
        if (th.querySelector('.bi-caret-up-fill, .bi-caret-down-fill')) {
            th.dataset.sortActive = '1';
        }
        if (th.dataset.sortReady === 'true') return;
        th.dataset.sortReady = 'true';
        th.addEventListener('click', function(e) {
            if (this.dataset.dragMoved || this.dataset.dragging === 'true' || e?.target?.closest?.('.col-resize, .cb-col-resizer')) return;
            var sortField = this.dataset.sortable;
            if (!sortField) return;
            var url = new URL(window.location.href);
            var currentSort = url.searchParams.get('sort') || '';
            var currentOrder = url.searchParams.get('order') || 'desc';
            var newOrder = (currentSort === sortField && currentOrder === 'asc') ? 'desc' : 'asc';
            url.searchParams.set('sort', sortField);
            url.searchParams.set('order', newOrder);
            url.searchParams.set('page', '1');
            window.location.href = url.toString();
        });
    });
}

// 单个删除
async function deleteItem(url, id) {
    return runWmsDeleteAction(async function(navigate) {
        const confirmed = await showConfirm('确定要删除吗？', { title: '删除确认' });
        if (!confirmed) return;
        const res = await postJsonForAction(url, { ids: [id] });
        if (res.status === 'success') {
            showToast(res.msg || '删除成功', 'success');
            navigate(function() { location.reload(); }, 600);
        } else {
            showToast(res.msg || '删除失败', 'danger', 3600);
        }
    }, '删除失败');
}

const WMS_ACTION_MODULES = {
    in_order: {
        match: /^\/in_order(?:\/(?:add|\d+))?\/?$/,
        navigator: true,
        detailUrl: '/in_order/{id}',
        addUrl: '/in_order/add',
        listUrl: '/in_order',
        tableId: 'inOrderTable',
        deleteUrl: '/in_order/batch_delete',
        detailDeleteUrl: '/in_order/{id}/delete',
        detailPrintUrl: '/in_order/{id}/print_options',
        detailExportUrl: '/in_order/{id}/export',
        exportUrl: '/in_order/export',
        importUrl: '/import/in_order',
        templateUrl: '/export/template/in_order',
        printTemplateUrl: '/print_templates?target_type=document',
        printListUrl: '/report/inout/print'
    },
    out_order: {
        match: /^\/out_order(?:\/(?:add|\d+))?\/?$/,
        navigator: true,
        detailUrl: '/out_order/{id}',
        addUrl: '/out_order/add',
        listUrl: '/out_order',
        tableId: 'outOrderTable',
        deleteUrl: '/out_order/batch_delete',
        detailDeleteUrl: '/out_order/{id}/delete',
        detailPrintUrl: '/out_order/{id}/print_options',
        detailExportUrl: '/out_order/{id}/export',
        exportUrl: '/out_order/export',
        importUrl: '/import/out_order',
        templateUrl: '/export/template/out_order',
        printTemplateUrl: '/print_templates?target_type=document',
        printListUrl: '/report/inout/print'
    },
    after_sale_out: {
        match: /^\/after_sale_out(?:\/(?:add|\d+(?:\/edit)?))?\/?$/,
        navigator: true,
        detailUrl: '/after_sale_out/{id}',
        addUrl: '/after_sale_out/add',
        listUrl: '/after_sale_out',
        tableId: 'afterSaleOutTable',
        deleteUrl: '/after_sale_out/batch_delete',
        detailDeleteUrl: '/after_sale_out/{id}/delete',
        exportUrl: '/export/after_sale_out',
        importUrl: '/after_sale_out/import',
        templateUrl: '/export/template/after_sale_out'
    },
    purchase_request: {
        match: /^\/purchase_request(?:\/(?:add|\d+(?:\/edit)?))?\/?$/,
        navigator: true,
        detailUrl: '/purchase_request/{id}',
        addUrl: '/purchase_request/add',
        listUrl: '/purchase_request',
        tableId: 'purchaseRequestTable',
        deleteUrl: '/purchase_request/batch_delete',
        detailDeleteUrl: '/purchase_request/{id}/delete',
        exportUrl: '/purchase_request/export',
        detailExportUrl: '/purchase_request/{id}/export',
        importUrl: '/purchase_request/import',
        templateUrl: '/export/template/purchase_request'
    },
    purchase_order: {
        match: /^\/purchase_order(?:\/(?:add|\d+(?:\/edit)?))?\/?$/,
        navigator: true,
        detailUrl: '/purchase_order/{id}',
        addUrl: '/purchase_order/add',
        listUrl: '/purchase_order',
        tableId: 'purchaseOrderTable',
        deleteUrl: '/purchase_order/batch_delete',
        detailDeleteUrl: '/purchase_order/{id}/delete',
        detailPrintUrl: '/purchase_order/{id}/print_options',
        exportUrl: '/purchase_order/export',
        detailExportUrl: '/purchase_order/{id}/export',
        importUrl: '/purchase_order/import',
        templateUrl: '/export/template/purchase_order'
    },
    transfer: {
        match: /^\/transfer(?:\/(?:add|\d+))?\/?$/,
        navigator: true,
        detailUrl: '/transfer/{id}',
        addUrl: '/transfer/add',
        listUrl: '/transfer',
        tableId: 'transferTable',
        deleteUrl: '/transfer/batch_delete',
        detailDeleteUrl: '/transfer/{id}/delete',
        detailPrintUrl: '/transfer/{id}/print_options',
        detailExportUrl: '/transfer/{id}/export',
        exportUrl: '/transfer/export',
        importUrl: '/transfer/import',
        templateUrl: '/export/template/transfer'
    },
    adjustment: {
        match: /^\/adjustment(?:\/(?:add|\d+))?\/?$/,
        navigator: true,
        detailUrl: '/adjustment/{id}',
        addUrl: '/adjustment/add',
        listUrl: '/adjustment',
        tableId: 'adjustmentTable',
        deleteUrl: '/adjustment/batch_delete',
        detailDeleteUrl: '/adjustment/{id}/delete',
        detailPrintUrl: '/adjustment/{id}/print_options',
        exportUrl: '/adjustment/export',
        importUrl: '/adjustment/import',
        templateUrl: '/export/template/adjustment'
    },
    check: {
        match: /^\/(?:check|inventory_check)(?:\/(?:add|\d+))?\/?$/,
        navigator: true,
        detailUrl: '/check/{id}',
        addUrl: '/check/add',
        listUrl: '/check',
        tableId: 'checkTable',
        deleteUrl: '/check/batch_delete',
        detailDeleteUrl: '/check/{id}/delete',
        detailPrintUrl: '/check/{id}/print_options',
        detailExportUrl: '/check/{id}/export',
        exportUrl: '/check/export',
        importUrl: '/check/import',
        templateUrl: '/export/template/check',
        printListUrl: '/report/stock/print'
    },
    bom: {
        match: /^\/bom(?:\/(?:add|\d+))?\/?$/,
        shareEnabled: false,
        navigator: true,
        detailUrl: '/bom/{id}',
        addUrl: '/bom/add',
        listUrl: '/bom',
        tableId: 'bomTable',
        deleteUrl: '/bom/batch_delete',
        detailDeleteUrl: '/bom/{id}/delete',
        exportUrl: '/bom/export',
        importUrl: '/bom/import',
        templateUrl: '/export/template/bom'
    },
    requisition: {
        match: /^\/(?:requisition|production_requisition)(?:\/(?:add|\d+))?\/?$/,
        navigator: true,
        detailUrl: '/requisition/{id}',
        addUrl: '/requisition/add',
        listUrl: '/requisition',
        tableId: 'requisitionTable',
        deleteUrl: '/requisition/batch_delete',
        detailDeleteUrl: '/requisition/{id}/delete',
        detailPrintUrl: '/requisition/{id}/print_options',
        detailExportUrl: '/requisition/{id}/export',
        exportUrl: '/requisition/export',
        importUrl: '/requisition/import',
        templateUrl: '/export/template/requisition'
    },
    // ARCH-OS-DOC-01：期初库存多单据化后接入单据导航（用户要求"首 上下末功能要有"）。
    // 详情页 /opening_stock/<id> 是单据视图，/opening_stock/add 是新建单据。
    opening_stock: {
        match: /^\/opening_stock(?:\/(?:add|line\/\d+|\d+))?\/?$/,
        navigator: true,
        detailUrl: '/opening_stock/{id}',
        addUrl: '/opening_stock/add',
        listUrl: '/opening_stock',
        tableId: 'openingGrid',
        detailDeleteUrl: '/opening_stock/{id}/delete',
        importUrl: '/opening_stock/import',
        templateUrl: '/opening_stock/import/template'
    },
    subcontract: {
        match: /^\/subcontract(?:\/\d+)?\/?$/,
        navigator: true,
        detailUrl: '/subcontract/{id}',
        addTarget: '#addModal',
        listUrl: '/subcontract',
        tableId: 'dataTable',
        deleteUrl: '/subcontract/batch_delete',
        detailDeleteUrl: '/subcontract/{id}/delete',
        exportUrl: '/subcontract/export',
        importUrl: '/subcontract/import',
        templateUrl: '/export/template/subcontract'
    },
    subcontract_issue: {
        match: /^\/(?:subcontract_issue|subcontract\/issue)(?:\/\d+)?\/?$/,
        navigator: true,
        detailUrl: '/subcontract_issue/{id}',
        addTarget: '#addModal',
        listUrl: '/subcontract_issue',
        tableId: 'dataTable',
        // BUG-2026-09-23-008：/subcontract/issue 与 /subcontract_issue 由同一路由
        // 装饰器对提供（subcontract.py:969-970，同一函数、同一模板），服务的是
        // **同一个列表页**。若不在 isWmsListPage 里同等对待，则 005 的导航组整组
        // 隐藏与 006 的导入/导出/模板去重会在这个真实入口（委外进度页「去发料」
        // 直链）上全部失效。刻意用声明式数组而非新增正则——正则会把 match
        // 式的「列表/详情/新增」歧义重新引入。
        listAliases: ['/subcontract/issue'],
        deleteUrl: '/subcontract_issue/batch_delete',
        detailDeleteUrl: '/subcontract/issue/delete/{id}',
        exportUrl: '/subcontract_issue/export',
        importUrl: '/subcontract_issue/import',
        templateUrl: '/export/template/subcontract_issue'
    },
    subcontract_receive: {
        match: /^\/(?:subcontract_receive|subcontract\/receive)(?:\/\d+)?\/?$/,
        navigator: true,
        detailUrl: '/subcontract_receive/{id}',
        addTarget: '#addModal',
        listUrl: '/subcontract_receive',
        tableId: 'dataTable',
        // BUG-2026-09-23-008：同 subcontract_issue 的说明——/subcontract/receive
        // 是同一路由装饰器对的别名（subcontract.py:1630-1631），同一列表页。
        listAliases: ['/subcontract/receive'],
        deleteUrl: '/subcontract_receive/batch_delete',
        detailDeleteUrl: '/subcontract/receive/delete/{id}',
        exportUrl: '/subcontract_receive/export',
        importUrl: '/subcontract_receive/import',
        templateUrl: '/export/template/subcontract_receive'
    },
    material: { match: /^\/material(?:\/add)?\/?$/, addTarget: '#addModal', listUrl: '/material', tableId: 'materialTable', deleteUrl: '/material/delete', exportUrl: '/material/export', importUrl: '/material/import', templateUrl: '/material/download_template' },
    category: { match: /^\/category\/?$/, addTarget: '#addModal', listUrl: '/category', tableId: 'categoryTable', deleteUrl: '/category/delete', exportUrl: '/category/export', importUrl: '/category/import', templateUrl: '/category/download_template' },
    unit: { match: /^\/unit\/?$/, addTarget: '#addModal', listUrl: '/unit', tableId: 'unitTable', deleteUrl: '/unit/delete', exportUrl: '/unit/export', importUrl: '/unit/import', templateUrl: '/unit/download_template' },
    supplier: { match: /^\/supplier\/?$/, addTarget: '#addModal', listUrl: '/supplier', tableId: 'supplierTable', deleteUrl: '/supplier/delete', exportUrl: '/supplier/export', importUrl: '/supplier/import', templateUrl: '/supplier/download_template' },
    customer: { match: /^\/customer\/?$/, addTarget: '#addModal', listUrl: '/customer', tableId: 'customerTable', deleteUrl: '/customer/delete', exportUrl: '/customer/export', importUrl: '/customer/import', templateUrl: '/customer/download_template' },
    warehouse: { match: /^\/warehouse\/?$/, addTarget: '#addModal', listUrl: '/warehouse', tableId: 'warehouseTable', deleteUrl: '/warehouse/delete', exportUrl: '/warehouse/export', importUrl: '/warehouse/import', templateUrl: '/warehouse/download_template' },
    department: { match: /^\/department\/?$/, addTarget: '#addModal', listUrl: '/department', tableId: 'departmentTable', deleteUrl: '/department/delete', exportUrl: '/department/export', importUrl: '/department/import', templateUrl: '/department/download_template' },
    employee: { match: /^\/employee\/?$/, addTarget: '#addModal', listUrl: '/employee', tableId: 'employeeTable', deleteUrl: '/employee/delete', exportUrl: '/employee/export', importUrl: '/employee/import', templateUrl: '/employee/download_template' },
    sales: {
        // BUG-2026-09-23-006：原先含 |\/outbound 分支，会把独立的销售出库列表页
        // /sales/outbound 误判为本模块的「单据详情页」，导致全局栏错误渲染
        // 「保存 / 查找单据 / 首张 / 上一张 / 下一张 / 末张」——这些在列表页毫无意义。
        // 移除该分支后 /sales/outbound 不再匹配任何模块，getWmsActionModule() 返回 null，
        // 全局栏不注入，由 sales_outbound_list.html 自带工具栏负责（与 /other_in_order 一致）。
        // 注意：/sales/outbound_selection 是选单页，必须保留匹配。
        match: /^\/sales(?:\/(?:add|\d+(?:\/edit)?|outbound_selection))?\/?$/,
        navigator: true,
        detailUrl: '/sales/{id}',
        addUrl: '/sales/add',
        listUrl: '/sales',
        tableId: 'salesOrderTable',
        deleteUrl: '/sales/batch_delete',
        detailDeleteUrl: '/sales/{id}/delete',
        detailPrintUrl: '/sales/{id}/print_options',
        exportUrl: '/sales/export',
        importUrl: '/sales/import',
        templateUrl: '/sales/download_template'
    }
};

function getWmsActionModule() {
    var path = window.location.pathname;
    for (var key in WMS_ACTION_MODULES) {
        if (WMS_ACTION_MODULES[key].match.test(path)) {
            return Object.assign({ key: key }, WMS_ACTION_MODULES[key]);
        }
    }
    return null;
}

function getCurrentRecordId() {
    var match = window.location.pathname.match(/\/(\d+)(?:\/(?:edit|detail))?\/?$/);
    return match ? match[1] : null;
}

function isFormPage() {
    return /\/(?:add|edit)(?:\/)?$/.test(window.location.pathname) ||
        !!document.querySelector('#addForm, #docForm, #editForm') ||
        !!document.querySelector('[name="order_id"]');
}

// BUG-2026-09-23-005：路径归一化——去掉尾部斜杠，并剥离 ?query / #hash，
// 供 isWmsListPage() 做「列表页 ↔ 详情页/新增页」的精确区分。
function normalizeWmsPath(pathname) {
    if (!pathname) return '';
    var path = String(pathname).split('#')[0].split('?')[0];
    if (path.length > 1 && path.charAt(path.length - 1) === '/') {
        path = path.replace(/\/+$/, '');
    }
    return path || '/';
}

// BUG-2026-09-23-005：判断当前是否处于「模块列表页」。
// 刻意不用 module.match 反向解析：match 正则天然同时覆盖列表 / 详情 / 新增，
// 无法区分三者。这里改为与 module.listUrl 做严格等值比对——
//   /in_order      → true（列表）
//   /in_order/1    → false（详情）
//   /in_order/add  → false（新增）
//   /opening_stock/12 → false（详情）
// query string 不影响 pathname，故筛选条件不会干扰判定。
// 模块未声明 listUrl 时返回 false（保守：不隐藏任何按钮，避免误伤）。
//
// BUG-2026-09-23-008：部分模块存在「同一路由的别名 URL」——例如
// /subcontract/issue 与 /subcontract_issue 由同一函数上的双装饰器提供
// （subcontract.py:969-970），渲染同一模板、服务同一列表页。这类别名若不同等
// 对待，上方注释描述的两种修复（导航组整组隐藏、重复按钮去重）会在该 URL 上
// 静默失效。故在 listUrl 之外支持声明式 module.listAliases 数组。
// 关键：别名比对**仍用严格等值**（normalizeWmsPath 后 ===），绝不用前缀匹配或
// 正则——否则 /subcontract/issue/12（详情页）会被误判成列表页，反而制造新 BUG。
// 保守语义保持不变：module 或 module.listUrl 缺失时一律 false，
// 只声明 listAliases 而不声明 listUrl 的模块也返回 false。
function isWmsListPage(module) {
    if (!module || !module.listUrl) return false;
    var here = normalizeWmsPath(window.location.pathname);
    if (here === normalizeWmsPath(module.listUrl)) return true;
    var aliases = module.listAliases;
    if (!aliases || !aliases.length) return false;
    for (var i = 0; i < aliases.length; i++) {
        if (here === normalizeWmsPath(aliases[i])) return true;
    }
    return false;
}

function openUrl(url, target) {
    if (!url) return false;
    if (window.WmsWorkspace?.open(url)) return true;
    if (target === '_blank') window.open(url, '_blank');
    else window.location.href = url;
    return true;
}

function buildModuleUrl(pattern, id) {
    return pattern && id ? pattern.replace('{id}', encodeURIComponent(id)) : '';
}

function buildCurrentFilteredUrl(baseUrl) {
    if (!baseUrl) return '';
    var url = new URL(baseUrl, window.location.origin);
    var currentParams = new URLSearchParams(window.location.search);
    var ignoredParams = new Set(['page', 'embedded']);
    currentParams.forEach(function(value, key) {
        if (ignoredParams.has(key) || value === '') return;
        url.searchParams.set(key, value);
    });
    return url.pathname + url.search;
}

function preserveEmbeddedUrl(url) {
    var isEmbedded = document.body.classList.contains('embedded-page') ||
        new URLSearchParams(window.location.search).get('embedded') === '1';
    return isEmbedded ? withEmbeddedParam(url) : url;
}

// BUG-2026-09-23-005 / BUG-2026-10-20-003：日期改名映射保留。
// 裸报表调用保留三参数契约；带 document_type 的单据列表打印支持完整筛选。
var WMS_REPORT_PRINT_PARAM_MAP = [
    { from: 'warehouse_id', to: 'warehouse_id' },
    { from: 'date_start', to: 'start_date' },
    { from: 'date_end', to: 'end_date' }
];

function buildReportPrintUrl(baseUrl) {
    if (!baseUrl) return '';
    var url = new URL(baseUrl, window.location.origin);
    var currentParams = new URLSearchParams(window.location.search);
    WMS_REPORT_PRINT_PARAM_MAP.forEach(function(pair) {
        var value = currentParams.get(pair.from);
        if (value === null || value === '') return;
        url.searchParams.set(pair.to, value);
    });
    if (['in_order', 'out_order'].indexOf(url.searchParams.get('document_type')) !== -1) {
        ['status', 'search', 'supplier_id', 'supplier_name', 'contract_no',
         'project_name', 'business_type', 'type', 'sort', 'order'].forEach(function(key) {
            var value = currentParams.get(key);
            if (value !== null && value !== '') url.searchParams.set(key, value);
        });
        if (window.location.pathname === '/other_in_order') url.searchParams.set('type', 'other_in');
        if (window.location.pathname === '/other_out_order' &&
            ['requisition', 'other_out', 'sale', 'sales', 'purchase_return', 'return_out']
                .indexOf((currentParams.get('type') || '').toLowerCase()) === -1) {
            url.searchParams.set('type', 'other_out');
        }
    }
    // 保留 baseUrl 自带的查询参数，但不把当前页面的无关参数带出去
    url.searchParams.delete('embedded');
    return url.pathname + url.search;
}

function escapeHtml(value) {
    var map = {
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;'
    };
    return String(value == null ? '' : value).replace(/[&<>"']/g, function(ch) {
        return map[ch];
    });
}

function openAdd(module) {
    if (module.addTarget) {
        var target = document.querySelector(module.addTarget);
        if (target && window.bootstrap) new bootstrap.Modal(target).show();
        return;
    }
    var businessType = getDocumentBusinessType(module);
    var addTypes = module.key === 'in_order'
        ? { '采购入库': 'purchase_in', '产品入库': 'product', '其他入库': 'other_in', '销售退货入库': 'sales_return' }
        : module.key === 'out_order'
            ? { '销售出库': 'sale', '其他出库': 'other_out', '采购退货出库': 'purchase_return' }
            : {};
    if (addTypes[businessType]) {
        openUrl(preserveEmbeddedUrl(module.addUrl + '?type=' + addTypes[businessType]));
        return;
    }
    openUrl(typeof preserveEmbeddedUrl === 'function' ? preserveEmbeddedUrl(module.addUrl || module.listUrl) : (module.addUrl || module.listUrl));
}

function saveCurrentPage() {
    if (document.getElementById('wmsDocumentPage')?.dataset?.mode === '查看') return;
    if (typeof window.submitForm === 'function') {
        try {
            if (window.submitForm.length >= 1) window.submitForm(false);
            else window.submitForm();
            return true;
        } catch (e) {
            showToast('保存失败：' + e.message, 'danger', 3600);
            return true;
        }
    }
    if (typeof window.submitAdd === 'function') {
        window.submitAdd();
        return true;
    }
    var saveBtn = document.getElementById('saveBtn');
    if (saveBtn) {
        saveBtn.click();
        return true;
    }
    var form = document.querySelector('#addForm, #docForm, form');
    if (form) {
        if (form.requestSubmit) form.requestSubmit();
        else form.submit();
        return true;
    }
    showToast('当前页面没有可保存的表单', 'warning');
    return false;
}

function getSelectedIds(module) {
    var tableId = module.tableId;
    if (!tableId) {
        var table = document.querySelector('table[id]');
        tableId = table ? table.id : '';
    }
    var selector = '.check-item:checked, .itemCheck:checked, .order-check:checked';
    var scope = tableId ? document.getElementById(tableId) : document;
    if (!scope) scope = document;
    return Array.from(scope.querySelectorAll(selector))
        .map(function(item) { return item.value; })
        .filter(Boolean);
}

function postJsonForAction(url, body) {
    return WMS.api.postRaw(url, body || {}).then(validateWmsDeleteResult);
}

function validateWmsDeleteResult(result) {
    if (!result || typeof result !== 'object' || Array.isArray(result) || typeof result.status !== 'string') {
        throw new Error('服务器返回的删除结果无效，请刷新核对后重试');
    }
    return result;
}

function postDetailDeletes(module, ids) {
    return Promise.all(ids.map(function(id) {
        return Promise.resolve().then(function() {
            return WMS.api.postRaw(buildModuleUrl(module.detailDeleteUrl, id));
        }).then(validateWmsDeleteResult)
            .catch(function(err) {
                var message = err && err.name === 'SyntaxError'
                    ? '服务器返回的删除结果无效，请刷新核对后重试'
                    : (err && err.message) || '请刷新核对后重试';
                return { status: 'error', msg: message };
            });
    })).then(function(results) {
        var success = results.filter(function(item) { return item.status === 'success'; }).length;
        var failed = results.filter(function(item) { return item.status !== 'success'; });
        if (failed.length) {
            return {
                status: success ? 'partial' : 'error',
                msg: success + ' 条删除成功，' + failed.length + ' 条失败：' + (failed[0].msg || '删除失败')
            };
        }
        return { status: 'success', msg: '删除成功，共删除 ' + success + ' 条记录' };
    });
}

async function deleteCurrent(module) {
    if (!module.deleteUrl && !module.detailDeleteUrl) {
        showToast('当前页面暂未配置删除接口', 'warning');
        return;
    }
    var ids = getSelectedIds(module);
    if (!ids.length) {
        var recordId = getCurrentRecordId();
        if (recordId) ids = [recordId];
    }
    if (!ids.length) {
        showToast('请选择要删除的记录', 'warning');
        return;
    }
    // Preserve the exact confirmed target even if the page changes its selection/module.
    var target = { deleteUrl: module.deleteUrl, detailDeleteUrl: module.detailDeleteUrl };
    var rawListUrl = module.listUrl || window.location.pathname;
    if (module.key === 'in_order' || module.key === 'out_order') {
        if (isWmsListPage(module)) {
            rawListUrl = window.location.pathname + window.location.search;
        } else {
            var backLink = document.querySelector('a[data-wms-back]');
            if (backLink) rawListUrl = backLink.getAttribute('href');
        }
    }
    var listUrl = typeof preserveEmbeddedUrl === 'function' ? preserveEmbeddedUrl(rawListUrl) : rawListUrl;
    return runWmsDeleteAction(async function(navigate) {
        var confirmed = await showConfirm('确定删除选中的 ' + ids.length + ' 条记录吗？', { title: '删除确认' });
        if (!confirmed) return;
        // The local snapshot keeps the original helper protocol and selected IDs.
        var module = target;
        var res = await (module.deleteUrl
            ? postJsonForAction(module.deleteUrl, { ids: ids })
            : postDetailDeletes(module, ids));
        if (res.status === 'success' || res.status === 'partial') {
            showToast(res.msg || '删除成功', 'success');
            navigate(function() { window.location.href = listUrl; }, 650);
        } else {
            showToast(res.msg || '删除失败', 'danger', 3600);
        }
    }, '删除失败');
}

function printCurrent(module) {
    var id = getCurrentRecordId();
    if (id && module.detailPrintUrl) {
        window.open(buildModuleUrl(module.detailPrintUrl, id), '_blank');
        return;
    }
    if (module.printListUrl && !/\/add\/?$/.test(window.location.pathname)) {
        // BUG-2026-10-20-003：显式区分列表清单与已发生统计，不丢当前筛选。
        if (module.key === 'in_order' || module.key === 'out_order') {
            printStockDocumentList(module);
            return;
        }
        window.open(buildReportPrintUrl(module.printListUrl), '_blank');
        return;
    }
    window.print();
}

function getModuleFilename(module, suffix) {
    var title = document.title || module.key || 'wms';
    return title.replace(/[\\/:*?"<>|]+/g, '_').replace(/\s+/g, '_') + '_' + suffix;
}

function downloadBlob(content, filename, mime) {
    var blob = new Blob([content], { type: mime || 'text/plain;charset=utf-8' });
    var url = URL.createObjectURL(blob);
    var link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(function() { URL.revokeObjectURL(url); }, 1000);
}

function csvEscape(value) {
    value = value == null ? '' : String(value).replace(/\r?\n/g, ' ');
    return /[",\n]/.test(value) ? '"' + value.replace(/"/g, '""') + '"' : value;
}

function exportVisibleTable(module) {
    var table = document.querySelector('#materialTable, #itemTable, #docTable') || document.querySelector('table');
    if (!table) {
        showToast('当前页面没有可导出的表格', 'warning');
        return;
    }
    var rows = Array.from(table.querySelectorAll('tr')).map(function(row) {
        return Array.from(row.cells).map(function(cell) {
            return csvEscape(cell.innerText.trim());
        }).join(',');
    }).join('\r\n');
    downloadBlob('\ufeff' + rows, getModuleFilename(module, '导出.csv'), 'text/csv;charset=utf-8');
}

function downloadFallbackTemplate(module) {
    var templateColumns = {
        transfer: ['单据编号', '日期', '调出仓库', '调入仓库', '物料编码', '物料名称', '规格', '单位', '数量', '备注'],
        adjustment: ['单据编号', '日期', '调整类型', '物料编码', '物料名称', '规格', '单位', '数量', '库位', '原因', '备注'],
        check: ['单据编号', '日期', '物料编码', '物料名称', '规格', '单位', '系统库存', '实际库存', '差异原因', '备注'],
        requisition: ['单据编号', '日期', '工单', '用途', 'BOM编号', '物料编码', '物料名称', '规格', '单位', '数量', '备注', '仓库', '库位'],
        purchase_request: ['申请编号', '日期', '申请人', '部门', '紧急程度', '期望到货', '物料编码', '物料名称', '规格', '单位', '数量', '预估单价', '推荐供应商', '备注'],
        after_sale_out: ['单据编号', '日期', '客户', '联系人', '电话', '售后原因', '物料编码', '物料名称', '规格', '单位', '数量', '单价', '备注'],
        subcontract: ['单据编号', '日期', '加工厂商', '联系人', '电话', '交货期限', '物料编码', '物料名称', '规格', '单位', '数量', '备注'],
        subcontract_issue: ['发料单号', '日期', '委外加工单号', '加工厂商', '物料编码', '物料名称', '规格', '单位', '数量', '备注'],
        subcontract_receive: ['入库单号', '日期', '委外加工单号', '加工厂商', '物料编码', '物料名称', '规格', '单位', '收货数量', '报废数量', '单价', '备注']
    };
    var columns = templateColumns[module.key] || ['单据编号', '日期', '物料编码', '物料名称', '规格', '单位', '数量', '备注'];
    var csv = '\ufeff' + columns.map(csvEscape).join(',') + '\r\n';
    downloadBlob(csv, getModuleFilename(module, '导入导出模板.csv'), 'text/csv;charset=utf-8');
}

function showImportModalForModule(module) {
    // Opening stock writes inventory: use the reviewed two-stage import flow.
    if (module.key === 'opening_stock' || module.importUrl === '/opening_stock/import') {
        openUrl(preserveEmbeddedUrl('/batch_import?type=opening_stock'));
        return;
    }
    if (!module.importUrl) {
        showToast('当前模块暂未配置导入接口', 'warning');
        return;
    }
    if (showImportModalForModule.busy) return;
    var old = document.getElementById('cbGlobalImportModal');
    if (old) old.remove();
    var html = '' +
        '<div class="modal fade" id="cbGlobalImportModal" tabindex="-1">' +
        '<div class="modal-dialog"><div class="modal-content">' +
        '<div class="modal-header"><h5 class="modal-title"><i class="bi bi-upload"></i> 导入</h5><button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="关闭"></button></div>' +
        '<div class="modal-body"><input type="file" class="form-control" id="cbGlobalImportFile" accept=".xlsx"><div class="form-text mt-2">请按模板填写 .xlsx 文件。旧版 .xls 请另存为 .xlsx 后导入。</div></div>' +
        '<div class="modal-footer"><button type="button" class="btn btn-secondary" data-bs-dismiss="modal">取消</button><button type="button" class="btn btn-primary" id="cbGlobalImportSubmit">导入</button></div>' +
        '</div></div></div>';
    document.body.insertAdjacentHTML('beforeend', html);
    var modalEl = document.getElementById('cbGlobalImportModal');
    var modal = new bootstrap.Modal(modalEl);
    document.getElementById('cbGlobalImportSubmit').addEventListener('click', async function() {
        if (showImportModalForModule.busy) return;
        var fileInput = document.getElementById('cbGlobalImportFile');
        if (!fileInput.files.length) {
            showToast('请选择导入文件', 'warning');
            return;
        }
        var submitButton = document.getElementById('cbGlobalImportSubmit');
        var disabled = submitButton.disabled;
        var fileDisabled = fileInput.disabled;
        var succeeded = false;
        showImportModalForModule.busy = true;
        submitButton.disabled = true;
        try {
            var formData = new FormData();
            formData.append('file', fileInput.files[0]);
            fileInput.disabled = true;
            var res;
            try {
                res = await WMS.api.postRaw(module.importUrl, formData);
            } catch (error) {
                if (!WMS.retrySalesImport) throw error;
                res = await WMS.retrySalesImport(error, module.importUrl, fileInput.files[0]);
                if (res?.cancelled) return;
            }
            if (res && res.status === 'success') {
                showToast(res.msg || '导入成功', 'success');
                modal.hide();
                (globalThis.WmsSheet?.timeout || setTimeout)(function() { location.reload(); }, 800);
                // app.js survives sheet turns. Keep the lock only for this import and its pending refresh.
                globalThis.WmsSheet?.signal?.addEventListener('abort', function() {
                    showImportModalForModule.busy = false;
                    modalEl.remove();
                }, {once:true});
                succeeded = true;
            } else {
                showToast((res && res.msg) || '导入失败', 'danger', 4200);
            }
        } catch (err) {
            showToast('导入失败：' + ((err && err.message) || '请稍后重试'), 'danger', 4200);
        } finally {
            if (!succeeded) {
                showImportModalForModule.busy = false;
                submitButton.disabled = disabled;
                fileInput.disabled = fileDisabled;
            }
        }
    });
    modal.show();
}

function openSettings(module, evt) {
    if (module.printTemplateUrl) {
        var tplUrl = (module.listUrl === '/out_order' && (/[?&]type=sales?(?:&|$)/i.test(window.location.search) || /销售/.test(document.title || ''))) ? '/print_templates?target_type=document&target_code=sales_out' : module.printTemplateUrl;
        window.open(tplUrl, '_blank'); return;
    }
    var btn = document.querySelector('.cb-column-toggle-btn, [onclick*="Column"], [onclick*="Setting"], [onclick*="setting"]');
    if (btn) {
        // BUG-2026-09-08-002：阻止本次点击继续冒泡。物料页等的「点击面板外部关闭」
        // 监听挂在 document 上——openSettings 内同步点击页面按钮把面板打开后，
        // 原始点击事件冒泡到 document 时 target 是全局「设置」按钮（在面板外），
        // 面板会被同一次点击立即关掉，表现为「点设置没反应」。
        if (evt && typeof evt.stopPropagation === 'function') evt.stopPropagation();
        btn.click();
        return;
    }
    showToast('可以拖拽表头、调整列宽，设置会自动保存', 'info', 3200);
}

// 导出与分享文本构造已拆分至 static/js/document-share-and-visits.js
function filenameFromDisposition(disposition, fallback) {
    var filename = fallback || '单据.pdf';
    if (!disposition) return filename;
    var utf8Match = disposition.match(/filename\*=UTF-8''([^;]+)/i);
    if (utf8Match && utf8Match[1]) {
        try {
            return decodeURIComponent(utf8Match[1].replace(/["']/g, ''));
        } catch (error) {}
    }
    var match = disposition.match(/filename="?([^";]+)"?/i);
    return match && match[1] ? match[1] : filename;
}

// shareImageFile 已拆分至 static/js/document-share-and-visits.js
function smartShare(module) {
    if (window.__smartShareBusy) return;
    var id = getCurrentRecordId();
    if (!id || !module || !module.key) {
        showToast('请先打开一张具体单据再分享', 'warning');
        return;
    }
    window.__smartShareBusy = true;
    var title = normalizeShareText(
        (document.querySelector('.order-title') || document.querySelector('h1, h2, .page-title'))?.textContent
    ) || document.title || '单据';
    var url = '/api/share_image/' + encodeURIComponent(module.key) + '/' + encodeURIComponent(id);
    showToast('正在生成单据图片...', 'info', 1800);
    WMS.api.getResponse(url, { headers: { 'Accept': 'image/png' } })
        .then(function(response) {
            var filename = filenameFromDisposition(response.headers.get('Content-Disposition'), title.replace(/[\\/:*?"<>|]+/g, '_') + '.png');
            return response.blob().then(function(blob) {
                return shareImageFile(blob, filename, title);
            });
        })
        .catch(function(error) {
            showToast(error.message || '单据图片分享失败', 'danger', 4200);
        })
        .finally(function() {
            window.__smartShareBusy = false;
        });
}

function getDocumentBusinessType(module) {
    if (!module || ['in_order', 'out_order'].indexOf(module.key) === -1) return '';
    var table = document.getElementById('materialTable') || document.getElementById('itemTable');
    if (table && table.dataset && table.dataset.businessType) return table.dataset.businessType;
    var field = document.querySelector('[name="business_type"]');
    if (field && field.value) return field.value;
    var params = new URLSearchParams(window.location.search);
    var aliases = module.key === 'in_order'
        ? { purchase_in: '采购入库', product: '产品入库', product_in: '产品入库', other_in: '其他入库', sales_return: '销售退货入库' }
        : { requisition: '领料单', sale: '销售出库', sales: '销售出库', other_out: '其他出库', purchase_return: '采购退货出库', return_out: '采购退货出库' };
    return aliases[params.get('type')] || params.get('business_type') || '';
}

function getDocumentNavigationApiUrl(module, keyword, page, options) {
    if (window.WmsDocumentBrowse?.key === module.key) return window.WmsDocumentBrowse.query(keyword, page, options);
    var params = new URLSearchParams();
    var currentId = getCurrentRecordId();
    if (currentId) params.set('current_id', currentId);
    var businessType = getDocumentBusinessType(module);
    if (businessType) params.set('business_type', businessType);
    if (keyword) params.set('q', keyword);
    var query = params.toString();
    return '/api/document_navigation/' + encodeURIComponent(module.key) + (query ? '?' + query : '');
}

function fetchDocumentNavigation(module, keyword, page, options) {
    return WMS.api.getRaw(getDocumentNavigationApiUrl(module, keyword, page, options), {
        headers: { 'Accept': 'application/json' }
    })
    .then(function(data) {
        if (!data || data.status !== 'success') throw new Error((data && data.msg) || '单据导航查询失败');
        return data;
    });
}

function getDocumentDetailUrl(module, id, row) {
    if (row && row.url) return row.url;
    return buildModuleUrl(module.detailUrl, id) || ((module.listUrl || '') + '/' + encodeURIComponent(id));
}

function openDocumentById(module, id, row, keyword, options) {
    if (window.WmsDocumentBrowse?.key === module.key) return window.WmsDocumentBrowse.open(id, row, keyword, options);
    if (!id) {
        showToast('没有可打开的单据', 'warning');
        return;
    }
    window.WmsDocumentReturn?.switching();
    openUrl(preserveEmbeddedUrl(getDocumentDetailUrl(module, id, row)));
}

function findDocumentRow(data, id) {
    id = String(id);
    return (data.list || []).find(function(row) {
        return String(row.id) === id;
    }) || null;
}

function navigateDocument(module, target) {
    fetchDocumentNavigation(module)
    .then(function(data) {
        var targetId = data[target + '_id'];
        if (!targetId && !getCurrentRecordId()) {
            if (target === 'prev') targetId = data.last_id;
            else if (target === 'next') targetId = data.first_id;
        }
        if (!targetId) {
            if ((target === 'prev' || target === 'next') && !getCurrentRecordId()) {
                showToast('暂无可导航的单据', 'warning');
            } else if (target === 'prev') {
                showToast('已经是首张单据', 'info');
            } else if (target === 'next') {
                showToast('已经是末张单据', 'info');
            } else {
                showToast('暂无可导航的单据', 'warning');
            }
            return;
        }
        openDocumentById(module, targetId, findDocumentRow(data, targetId));
    })
    .catch(function(error) {
        showToast(error.message || '单据导航失败', 'danger', 3600);
    });
}

function formatDocumentStatus(status, moduleKey) {
    if (status === 'pending' && moduleKey === 'in_order') return '草稿';
    if (status === 'pending' && moduleKey === 'purchase_request') return '待审批';
    var map = {
        pending: '未审核/待完成',
        completed: '已完成',
        approved: '已审核',
        rejected: '已驳回',
        processing: '处理中',
        cancelled: '已取消',
        active: '启用',
        inactive: '停用'
    };
    return map[status] || status || '';
}

function renderDocumentSearchResults(container, meta, data, moduleKey) {
    var rows = data.list || [];
    if (!rows.length) {
        meta.textContent = '未找到匹配单据';
        container.innerHTML = '<div class="cb-doc-search-empty"><i class="bi bi-search"></i><span>未找到匹配单据</span></div>';
        return;
    }
    meta.textContent = '共匹配 ' + (data.total || rows.length) + ' 张单据' + (data.total > rows.length ? '，显示前 ' + rows.length + ' 张' : '');
    container.innerHTML = rows.map(function(row) {
        var status = formatDocumentStatus(row.status, moduleKey);
        return '' +
            '<button type="button" class="cb-doc-search-row" data-id="' + escapeHtml(row.id) + '">' +
                '<span class="cb-doc-search-icon"><i class="bi bi-file-earmark-text"></i></span>' +
                '<span class="cb-doc-search-main">' +
                    '<span class="cb-doc-search-no">' + escapeHtml(row.no || ('#' + row.id)) + '</span>' +
                    '<span class="cb-doc-search-title">' + escapeHtml(row.title || '无标题') + '</span>' +
                '</span>' +
                '<span class="cb-doc-search-date">' + escapeHtml(row.date || '') + '</span>' +
                '<span class="cb-doc-search-status">' + escapeHtml(status) + '</span>' +
                '<span class="cb-doc-search-open"><i class="bi bi-arrow-right-short"></i></span>' +
            '</button>';
    }).join('');
}

function showDocumentSearchModal(module) {
    var requireKeyword = !!window.WmsDocumentBrowse;
    // Every entry (including a cancelled prompt) supersedes prior search intents.
    var entryGeneration = (showDocumentSearchModal.entryGeneration || 0) + 1;
    showDocumentSearchModal.entryGeneration = entryGeneration;
    function isCurrentEntry() {
        return showDocumentSearchModal.entryGeneration === entryGeneration;
    }
    if (!window.bootstrap) {
        var promptMsg = '请输入单号、客户、供应商、用途、物料编码、物料名称或规格';
        function runSearch(keyword) {
            if (keyword === null || (requireKeyword && !keyword.trim())) return;
            return fetchDocumentNavigation(module, keyword).then(function(data) {
                if (!isCurrentEntry()) return;
                if (!data.list.length) {
                    showToast('未找到匹配单据', 'warning');
                    return;
                }
                openDocumentById(module, data.list[0].id, data.list[0], keyword);
            }).catch(function(error) {
                if (!isCurrentEntry()) return;
                showToast(error.message || '查找单据失败', 'danger', 3600);
            });
        }
        if (typeof window !== 'undefined' && window.WMS && typeof window.WMS.prompt === 'function') {
            window.WMS.prompt(promptMsg, { title: '查找单据', okText: '查找' }).then(runSearch);
        } else {
            runSearch(prompt(promptMsg));
        }
        return;
    }

    var old = document.getElementById('cbDocumentSearchModal');
    if (old) old.remove();
    var html = '' +
        '<div class="modal fade cb-doc-search-modal" id="cbDocumentSearchModal" tabindex="-1">' +
        '<div class="modal-dialog modal-lg modal-dialog-scrollable"><div class="modal-content">' +
        '<div class="modal-header">' +
            '<h5 class="modal-title"><i class="bi bi-search-heart"></i> 查找单据</h5>' +
            '<button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="关闭"></button>' +
        '</div>' +
        '<div class="modal-body">' +
        '<div class="cb-doc-search-input-wrap">' +
                '<i class="bi bi-search"></i>' +
                '<input type="search" class="form-control" id="cbDocumentSearchInput" placeholder="输入单号、状态、客户、供应商、物料编码、名称、规格" autocomplete="off">' +
            '</div>' +
            '<div class="cb-doc-search-scope small text-muted mt-2 mb-1 d-flex align-items-center justify-content-between flex-wrap gap-2" id="cbDocumentSearchScope" hidden></div>' +
            '<div class="cb-doc-search-meta" id="cbDocumentSearchMeta">正在加载单据...</div>' +
            '<div class="cb-doc-search-results" id="cbDocumentSearchResults"></div>' +
        '</div>' +
        '</div></div></div>';
    document.body.insertAdjacentHTML('beforeend', html);
    var modalEl = document.getElementById('cbDocumentSearchModal');
    var input = document.getElementById('cbDocumentSearchInput');
    var scopeBar = document.getElementById('cbDocumentSearchScope');
    var meta = document.getElementById('cbDocumentSearchMeta');
    var results = document.getElementById('cbDocumentSearchResults');
    var modal = new bootstrap.Modal(modalEl);
    var latestRows = [];
    var searchHint = '输入单号或关键词查找单据';
    var timer = null;
    var alive = true;
    var broadened = false;
    var queryGeneration = 0;
    var displayedGeneration = null;
    var displayedKeyword = null;
    function readScopeInfo() {
        return typeof window.WmsDocumentBrowse?.searchScopeInfo === 'function'
            ? window.WmsDocumentBrowse.searchScopeInfo(broadened)
            : null;
    }
    function renderScopeBar() {
        if (!scopeBar) return;
        var info = readScopeInfo();
        if (!info) {
            scopeBar.hidden = true;
            scopeBar.innerHTML = '';
            return;
        }
        scopeBar.hidden = false;
        var actionHtml = '';
        if (info.hasListFilters && !info.broadened) {
            actionHtml = '<button type="button" class="btn btn-sm btn-outline-primary py-0 px-2" data-search-broaden="1">扩大查询范围（清除列表筛选）</button>';
        } else if (info.hasListFilters && info.broadened) {
            actionHtml = '<button type="button" class="btn btn-sm btn-outline-secondary py-0 px-2" data-search-narrow="1">恢复原列表范围</button>';
        }
        scopeBar.innerHTML = '<span class="cb-doc-search-scope-text">' + escapeHtml(info.label) + '</span>' + actionHtml;
    }
    function isCurrentModal() {
        return alive && isCurrentEntry() &&
            modalEl.isConnected && input.isConnected && meta.isConnected && results.isConnected &&
            document.getElementById('cbDocumentSearchModal') === modalEl &&
            document.getElementById('cbDocumentSearchInput') === input &&
            document.getElementById('cbDocumentSearchMeta') === meta &&
            document.getElementById('cbDocumentSearchResults') === results;
    }

    function invalidateResults() {
        queryGeneration += 1;
        latestRows = [];
        displayedGeneration = null;
        displayedKeyword = null;
        results.innerHTML = '';
        return queryGeneration;
    }

    function isCurrentSearch(keyword, generation) {
        return isCurrentModal() && queryGeneration === generation && input.value.trim() === keyword;
    }

    function load(keyword, generation, page) {
        if (!isCurrentSearch(keyword, generation)) return;
        meta.textContent = '正在加载单据...';
        fetchDocumentNavigation(module, keyword, page, { broaden: broadened })
        .then(function(data) {
            if (!isCurrentSearch(keyword, generation)) return;
            latestRows = data.list || [];
            renderDocumentSearchResults(results, meta, data, module.key);
            var info = readScopeInfo();
            if (!latestRows.length && info && info.hasListFilters && !info.broadened) {
                meta.textContent = '在当前原列表筛选范围内未找到匹配单据，可扩大查询范围继续查找';
                results.innerHTML = '<div class="cb-doc-search-empty"><i class="bi bi-search"></i><span>' +
                    escapeHtml(info.label) + ' 内未找到匹配单据</span>' +
                    '<button type="button" class="btn btn-sm btn-primary mt-2" data-search-broaden="1">扩大查询范围重新查找</button></div>';
            }
            if (data.page && data.total > 80) {
                window.WmsDocumentBrowse?.pager(meta, data, function(page) {
                    if (isCurrentSearch(keyword, generation)) load(keyword, invalidateResults(), page);
                });
                results.scrollTop = 0;
            }
            displayedGeneration = generation;
            displayedKeyword = keyword;
        })
        .catch(function(error) {
            if (!isCurrentSearch(keyword, generation)) return;
            latestRows = [];
            displayedGeneration = null;
            displayedKeyword = null;
            meta.textContent = error.message || '查找单据失败';
            results.innerHTML = '';
        });
    }

    function toggleBroaden(nextBroadened) {
        if (!isCurrentModal()) return;
        broadened = !!nextBroadened;
        renderScopeBar();
        clearTimeout(timer);
        timer = null;
        var generation = invalidateResults();
        var keyword = input.value.trim();
        if (requireKeyword && !keyword) {
            meta.textContent = searchHint;
            return;
        }
        load(keyword, generation);
    }

    if (scopeBar) {
        scopeBar.addEventListener('click', function(event) {
            if (event.target.closest?.('[data-search-broaden]')) toggleBroaden(true);
            else if (event.target.closest?.('[data-search-narrow]')) toggleBroaden(false);
        });
    }

    input.addEventListener('input', function() {
        if (!isCurrentModal()) return;
        clearTimeout(timer);
        var generation = invalidateResults();
        var keyword = input.value.trim();
        if (requireKeyword && !keyword) {
            meta.textContent = searchHint;
            return;
        }
        meta.textContent = '正在加载单据...';
        timer = setTimeout(function() {
            timer = null;
            load(keyword, generation);
        }, 180);
    });
    function cancelSearch() {
        alive = false;
        clearTimeout(timer);
        timer = null;
        invalidateResults();
    }
    modalEl.addEventListener('hide.bs.modal', cancelSearch);
    modalEl.addEventListener('hidden.bs.modal', cancelSearch);
    results.addEventListener('click', function(event) {
        if (event.target.closest?.('[data-search-broaden]')) {
            toggleBroaden(true);
            return;
        }
        if (!isCurrentModal() || displayedGeneration !== queryGeneration ||
                displayedKeyword !== input.value.trim()) return;
        var rowEl = event.target.closest('.cb-doc-search-row');
        if (!rowEl) return;
        var row = latestRows.find(function(item) {
            return String(item.id) === String(rowEl.dataset.id);
        });
        if (row) {
            var selectedKeyword = displayedKeyword;
            var useBroaden = broadened;
            modal.hide();
            openDocumentById(module, row.id, row, selectedKeyword, { fromSearch: true, broaden: useBroaden });
        }
    });
    modalEl.addEventListener('shown.bs.modal', function() {
        if (!isCurrentModal()) return;
        input.focus();
        input.select();
    });
    renderScopeBar();
    modal.show();
    if (requireKeyword) meta.textContent = searchHint;
    else load('', queryGeneration);
}
function createDocumentNavigationGroup(module, isListPage) {
    if (!module.navigator) return null;
    // BUG-2026-09-23-005：列表页不渲染单据导航组。
    if (isListPage) return null;
    var ownOtherNav = document.querySelector('.other-order-navigation');
    var group = document.createElement('div');
    group.className = 'cb-doc-nav';
    group.setAttribute('aria-label', '单据导航');
    var items = [
        { key: 'search', icon: 'bi-search-heart', label: '查找单据', title: '查找单据', action: function() { showDocumentSearchModal(module); } },
        { key: 'first', icon: 'bi-chevron-bar-left', label: '首张', title: '首张', action: function() { navigateDocument(module, 'first'); } },
        { key: 'prev', icon: 'bi-chevron-left', label: '上一张', title: '上一张', action: function() { navigateDocument(module, 'prev'); } },
        { key: 'next', icon: 'bi-chevron-right', label: '下一张', title: '下一张', action: function() { navigateDocument(module, 'next'); } },
        { key: 'last', icon: 'bi-chevron-bar-right', label: '末张', title: '末张', action: function() { navigateDocument(module, 'last'); } }
    ];
    items.forEach(function(item) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-sm cb-doc-nav-btn';
        btn.title = item.title;
        btn.innerHTML = '<span class="cb-doc-nav-icon"><i class="bi ' + escapeHtml(item.icon) + '"></i></span><span class="cb-doc-nav-label">' + escapeHtml(item.label) + '</span>';
        if (item.key !== 'search' && document.querySelector('[data-empty-document-nav]')) {
            btn.disabled = true;
            btn.title = '暂无可浏览的单据';
        } else if (ownOtherNav && item.key !== 'search') {
            var ownTarget = ownOtherNav.querySelector('[data-order-nav="' + item.key + '"]');
            if (ownTarget) {
                var ownHref = ownTarget.tagName === 'A' ? ownTarget.getAttribute('href') : '';
                if (ownHref) {
                    btn.addEventListener('click', function() {
                        openUrl(typeof preserveEmbeddedUrl === 'function' ? preserveEmbeddedUrl(ownHref) : ownHref);
                    });
                } else {
                    btn.disabled = true;
                    if (ownTarget.getAttribute('title')) btn.title = ownTarget.getAttribute('title');
                }
            } else {
                btn.addEventListener('click', item.action);
            }
        } else {
            btn.addEventListener('click', item.action);
        }
        group.appendChild(btn);
    });
    if (ownOtherNav) ownOtherNav.style.display = 'none';
    return group;
}

// 单据明细表行操作菜单行为引擎已拆分至 static/js/detail-row-actions.js（此处保留菜单模板配置供其渲染）
var WMS_DETAIL_ROW_MENU_TEMPLATE =
    '<button type="button" data-action="saveInline" class="doc-grid-context-success" style="display:none;"><span>保存当前新增行</span><kbd>Enter</kbd></button>' +
    '<div class="doc-grid-context-sep" data-sep="saveInline" style="display:none;"></div>' +
    '<div class="wms-row-context-count-row" data-count-action="insertAbove">' +
        '<button type="button" class="wms-row-context-count-label" data-action="insertAbove">在上方插入行</button>' +
        '<span class="wms-row-context-count-ctrl">' +
            '<input type="number" min="1" max="50" step="1" value="1" class="wms-row-context-count-input" title="输入插入行数（1-50），回车确认">' +
            '<button type="button" class="wms-row-context-count-confirm" data-action="insertAbove" title="确认在上方插入">✓</button>' +
        '</span>' +
    '</div>' +
    '<div class="wms-row-context-count-row" data-count-action="insertBelow">' +
        '<button type="button" class="wms-row-context-count-label" data-action="insertBelow">在下方插入行</button>' +
        '<span class="wms-row-context-count-ctrl">' +
            '<input type="number" min="1" max="50" step="1" value="1" class="wms-row-context-count-input" title="输入插入行数（1-50），回车确认">' +
            '<button type="button" class="wms-row-context-count-confirm" data-action="insertBelow" title="确认在下方插入">✓</button>' +
        '</span>' +
    '</div>' +
    '<div class="doc-grid-context-sep"></div>' +
    '<button type="button" data-action="copy"><span>复制行</span><kbd>Alt+3</kbd></button>' +
    '<button type="button" data-action="remove" class="doc-grid-context-danger"><span>删除行</span><kbd>Alt+4</kbd></button>';
if (typeof window !== 'undefined') window.WMS_DETAIL_ROW_MENU_TEMPLATE = WMS_DETAIL_ROW_MENU_TEMPLATE;

function registerDetailRowActions(config) {
    if (window.WmsDetailRowActions) window.WmsDetailRowActions.register(config);
}

// Keep native empty hints out of document rows without changing their values.
function refreshWmsEntryCellHints(root) {
    if (!root || !root.querySelectorAll) return;
    var controls = Array.from(root.querySelectorAll('input[type="date"], select'));
    if (root.matches && root.matches('input[type="date"], select')) controls.unshift(root);
    controls.forEach(function(input) {
        if (!input.closest('table.wms-entry-grid') || !input.closest('tbody td')) return;
        var empty = input.value === '' && !(input.validity && input.validity.badInput);
        input.classList.toggle('wms-entry-cell-empty', empty);
    });
}

function setupWmsEntryCellHints(table) {
    if (!table || table._wmsEntryCellHints) return;
    table._wmsEntryCellHints = true;
    function refresh(event) {
        var target = event.target;
        refreshWmsEntryCellHints(target.closest && target.closest('tr') || target);
    }
    ['input', 'change', 'focusin', 'focusout'].forEach(function(name) {
        table.addEventListener(name, refresh);
    });
    refreshWmsEntryCellHints(table);
    if (typeof MutationObserver === 'function') {
        new MutationObserver(function(records) {
            if (table._wmsBulkMutating || (table.dataset && table.dataset.detailSortSuspend === '1')) return;
            records.forEach(function(record) {
                if (record.target.tagName === 'SELECT') refreshWmsEntryCellHints(record.target);
                record.addedNodes.forEach(function(node) {
                    if (node.nodeType === 1) refreshWmsEntryCellHints(node);
                });
            });
        }).observe(table, {childList: true, subtree: true});
    }
}

function initDocumentEntryMode() {
    var path = (window.location.pathname || '').replace(/\/+$/, '') || '/';
    var documentPathPatterns = [
        /^\/in_order\/add$/,
        /^\/in_order\/\d+(\/edit)?$/,
        /^\/sales\/add$/,
        /^\/sales\/\d+(\/edit)?$/,
        /^\/sales\/outbound_selection$/,
        /^\/out_order\/add$/,
        /^\/out_order\/\d+(\/edit)?$/,
        /^\/purchase_order\/add$/,
        /^\/purchase_order\/\d+(\/edit)?$/,
        /^\/purchase_request\/add$/,
        /^\/purchase_request\/\d+(\/edit)?$/,
        /^\/after_sale_out\/add$/,
        /^\/after_sale_out\/\d+(\/edit)?$/,
        /^\/adjustment\/add$/,
        /^\/adjustment\/\d+(\/edit)?$/,
        /^\/transfer\/add$/,
        /^\/transfer\/\d+(\/edit)?$/,
        /^\/check\/add$/,
        /^\/check\/\d+(\/edit)?$/,
        /^\/requisition\/add$/,
        /^\/requisition\/\d+(\/edit)?$/,
        /^\/bom\/add$/,
        /^\/bom\/\d+(\/edit)?$/,
        // ARCH-OS-DOC-01：期初库存单据页（新建 / 查看某张单）
        /^\/opening_stock\/add$/,
        /^\/opening_stock\/\d+$/
    ];
    var isDocumentPath = documentPathPatterns.some(function(pattern) {
        return pattern.test(path);
    });
    var tableSelectors = ['#docTable', '#adjustmentTable', '#materialTable', '#itemTable', '#bomItemsTable', '#openingGrid'];
    var tables = [];

    tableSelectors.forEach(function(selector) {
        document.querySelectorAll(selector).forEach(function(table) {
            if (tables.indexOf(table) !== -1) return;
            if (selector === '#materialTable' && !isDocumentPath) return;
            if (selector === '#itemTable' && !isDocumentPath && !table.closest('.modal')) return;
            if (selector === '#docTable' || selector === '#adjustmentTable' || selector === '#bomItemsTable' || isDocumentPath || table.closest('.modal')) {
                tables.push(table);
            }
        });
    });

    if (!tables.length) return;

    function closestWrapper(table) {
        return table.closest('.table-responsive, .doc-grid-wrapper, .adjust-grid-wrapper, .tplus-table-wrapper') || table.parentElement;
    }

    function ensureTabs(wrapper) {
        if (!wrapper || !wrapper.parentNode) return;
        var previous = wrapper.previousElementSibling;
        if (previous && previous.classList.contains('wms-doc-tabs')) return;

        var tabs = document.createElement('div');
        tabs.className = 'wms-doc-tabs';
        tabs.setAttribute('role', 'tablist');

        var detailTab = document.createElement('button');
        detailTab.type = 'button';
        detailTab.className = 'wms-doc-tab active';
        detailTab.setAttribute('role', 'tab');
        detailTab.setAttribute('aria-selected', 'true');
        detailTab.textContent = '\u660e\u7ec6';

        tabs.appendChild(detailTab);
        wrapper.parentNode.insertBefore(tabs, wrapper);
    }

    function markToolbar(wrapper) {
        if (!wrapper) return;
        var current = wrapper.previousElementSibling;
        while (current && current.classList.contains('wms-doc-tabs')) {
            current = current.previousElementSibling;
        }
        if (current && current.querySelector && current.querySelector('.btn')) {
            current.classList.add('wms-entry-toolbar');
        }
    }

    var hasPageTable = tables.some(function(table) {
        return !table.closest('.modal');
    });
    if (hasPageTable || isDocumentPath) {
        document.body.classList.add('wms-doc-entry');
    }

    if (isDocumentPath) {
        document.querySelectorAll('.page-header, .doc-header, .adjust-header').forEach(function(header) {
            header.classList.add('wms-entry-header');
        });
        document.querySelectorAll('.card, .doc-page, .adjust-page').forEach(function(shell) {
            if (shell.querySelector('#materialTable, #docTable, #adjustmentTable, #itemTable')) {
                shell.classList.add('wms-entry-shell');
            }
        });
        document.querySelectorAll('.tplus-toolbar, .doc-toolbar, .adjust-toolbar').forEach(function(toolbar) {
            toolbar.classList.add('wms-entry-toolbar');
        });
    }

    tables.forEach(function(table) {
        var wrapper = closestWrapper(table);
        var modal = table.closest('.modal');
        table.classList.add('wms-entry-grid');
        if (typeof setupWmsEntryCellHints === 'function') setupWmsEntryCellHints(table);
        if (wrapper) wrapper.classList.add('wms-entry-grid-wrapper');
        if (modal) modal.classList.add('wms-doc-entry-modal');
        var form = table.closest('form');
        if (form) form.classList.add('wms-entry-form');
        markToolbar(wrapper);
        ensureTabs(wrapper);
    });
}

function pageHasOwnButton(texts, selfBar) {
    var nodes = document.querySelectorAll('button, a.btn, a');
    for (var i = 0; i < nodes.length; i++) {
        var el = nodes[i];
        if (selfBar && selfBar.contains(el)) continue;
        if (el.offsetParent === null) continue;
        // 排除表格内的行级按钮（含 .table-responsive 包裹的）
        if (el.closest('table, .table-responsive, .table-responsive-wrapper, tbody, tr')) continue;
        var t = (el.innerText || el.textContent || el.getAttribute('title') || '')
            .replace(/\s+/g, ' ').trim();
        if (texts.indexOf(t) !== -1) return true;
    }
    return false;
}

function pageHasOwnListAction(action, selfBar) {
    // Exact aliases only: 删除全部 and 批量打印 have different scope.
    var aliases = {
        add: ['新增', '新增采购申请', '新增采购单', '新增销售单', '新增调拨单', '新增盘点单', '新增委外加工单', '新增供应商', '新增客户', '新增分类', '新增单位', '新增仓库', '新增部门', '新增员工', '新增单据', '新增领料单', '新增调整单', '新增售后出库', '新增售后出库单', '新增其他出库', '新增采购退货出库', '新增工单领料单', '新增BOM清单', '新增合同', '新增物料', '新增BOM'],
        delete: ['删除已选', '批量删除'],
        settings: ['字段设置', '列设置', '栏目设置'],
        import: ['批量导入'],
        export: ['导出 Excel', '导出Excel']
    };
    return !!aliases[action] && pageHasOwnButton(aliases[action], selfBar);
}

function trimWmsActionbarDividers(buttons) {
    return buttons.filter(function(item, index, arr) {
        if (!item.divider) return true;
        if (index === 0 || index === arr.length - 1) return false;
        return !arr[index - 1].divider;
    });
}

function insertGlobalActionBar() {
    if (document.getElementById('cbGlobalActionBar')) return;
    // BUG-2026-07-28-007 修复：只在「嵌入 / Tab iframe」场景注入全局工具栏。
    // 直接访问业务页时由各 list 模板自己的 page-header 工具栏负责，
    // 避免两套工具栏在直接访问模式下并行显示造成认知负担。
    // isWmsEmbeddedPage() 判定三条件任一满足即可：body.embedded-page 类 / window.self!==window.top / URL 携带 ?embedded=1
    if (!isWmsEmbeddedPage()) return;
    // opt-out：页面自带完整工具栏时不再叠加全局栏。body 带 wms-no-global-actionbar
    // 类的页面（经 base.html 的 body_class 块开启，如采购入库明细表）自身工具栏已
    // 齐备，全局栏注入会造成「全局栏 + 页面栏」两套并存。additive 开关，仅影响显式
    // 开启的页面，不改动下方既有去重逻辑与其它页面行为。
    if (document.body.classList.contains('wms-no-global-actionbar')) return;
    var module = getWmsActionModule();
    if (!module) return;
    var content = document.querySelector('.embedded-content');
    if (!content) return;
    // BUG-2026-09-23-005：先判定是否列表页，供下方「设置/保存」隐藏与导航组跳过使用。
    var isListPage = isWmsListPage(module);
    var bar = document.createElement('div');
    bar.className = 'cb-actionbar no-print';
    bar.id = 'cbGlobalActionBar';
    document.body.classList.add('cb-has-actionbar');
    if (isFormPage()) document.body.classList.add('cb-form-actionbar');
    var buttons = [
        { key: 'add', icon: 'bi-plus-lg', label: '新增', action: function() { openAdd(module); } },
        { key: 'save', icon: 'bi-save', label: '保存', action: saveCurrentPage },
        { key: 'delete', icon: 'bi-trash', label: '删除', action: function() { deleteCurrent(module); } },
        { divider: true },
        { key: 'settings', icon: 'bi-gear', label: '设置', action: function(e) { openSettings(module, e); } },
        { key: 'print', icon: 'bi-printer', label: '打印', action: function() { printCurrent(module); } },
        { divider: true },
        { key: 'import', icon: 'bi-upload', label: '导入', action: function() { showImportModalForModule(module); } },
        { key: 'export', icon: 'bi-download', label: '导出', action: function() { exportCurrent(module); } },
        { key: 'template', icon: 'bi-file-earmark-spreadsheet', label: '导入导出模板', action: function() { openTemplate(module); } },
        { divider: true },
        { key: 'share', icon: 'bi-share', label: '智能分享', action: function() { smartShare(module); } }
    ];
    if (document.body.classList.contains('wms-read-only-actionbar')) {
        buttons = buttons.filter(function(item) {
            return ['add', 'save', 'delete', 'import'].indexOf(item.key) === -1;
        });
    } else if (document.body.classList.contains('wms-create-only-actionbar')) {
        buttons = buttons.filter(function(item) { return item.key !== 'delete' && item.key !== 'import'; });
    }
    if (document.body.classList.contains('wms-no-export-actionbar')) {
        buttons = buttons.filter(function(item) { return item.key !== 'export'; });
    }
    buttons = buttons.filter(function(item) { return item.key !== 'share' ||
        (module.shareEnabled !== false && ['in_order', 'out_order'].indexOf(module.key) !== -1 && typeof getCurrentRecordId === 'function' && !!getCurrentRecordId()); });
    // BUG-2026-08-27-001：单据详情页（URL 以 /数字 结尾）自带状态感知的操作按钮
    // （草稿显示「删除」、已完成显示「反提交」、打印/发送打印等），全局工具栏再注入
    // 通用「删除/打印」会出现两个删除、两个打印；且已完成单上全局「删除」必定被后端
    // 拒绝（须先反提交），造成"反提交/删除有问题"的错觉。详情页检测到页面自带对应
    // 动作时，跳过全局重复按钮，仅保留页面自身的上下文按钮。
    if (/\/\d+\/?$/.test(window.location.pathname)) {
        // 行级删除走 class 委托（delProductBtn 等）不带 onclick，不会误判；
        // 侧边栏 /print_routing、/print_alerts 等导航链接不以 /print 结尾，也不会误判。
        var pageHasOwnDelete = !!document.querySelector('[onclick*="delete"], [onclick*="revert"], form[action*="/revert"], form[action*="/delete"]');
        var pageHasOwnPrint = !!document.querySelector('[onclick*="printOrder("], a[href$="/print"]') || !!document.querySelector('[data-wms-document-print]');
        if (pageHasOwnDelete || pageHasOwnPrint) {
            buttons = buttons.filter(function(item) {
                if (item.key === 'delete' && pageHasOwnDelete) return false;
                if (item.key === 'print' && pageHasOwnPrint) return false;
                if (item.key === 'settings' && module.printTemplateUrl && document.querySelector('[data-wms-document-print]')) return false;
                return true;
            });
            // 清理按钮移除后产生的连续/首尾分隔线
            buttons = buttons.filter(function(item, index, arr) {
                if (!item.divider) return true;
                if (index === 0 || index === arr.length - 1) return false;
                return !arr[index - 1].divider;
            });
        }
    }
    // BUG-2026-09-23-005：列表页隐藏名不副实 / 会误操作的按钮。
    // 刻意放在 buttons 字面量**之后**做运行时过滤，而不是直接改上面的数组字面量——
    // 该字面量（含 action: function(e) { openSettings(module, e); } 这句）被既有回归
    // 测试逐字断言，改动字面量会打破锁。
    if (isListPage) {
        buttons = buttons.filter(function(item) {
            // 「保存」：列表页只做过 CSS 置灰（.disabled），监听器依然会触发，
            // saveCurrentPage() 最终落到 document.querySelector('form')——
            // 命中的是**筛选表单**，属于会误提交的假按钮，直接移除。
            if (item.key === 'save') return false;
            // BUG-2026-10-27-001：列表页不再提供通用列表打印入口。
            if (item.key === 'print') return false;
            // 「设置」：openSettings() 发现 module.printTemplateUrl 就跳打印模板，
            // 在列表页表现为「点设置打开了打印模板」的名不副实。
            // 仅当 printTemplateUrl 存在时才隐藏；对 material 这类无打印模板的模块，
            // 列表页点「设置」实际是有效的字段列设置入口，隐藏等于砍掉可用功能
            // （违反 AGENTS.md §七 R8「修复必须有净正向价值」）。
            if (item.key === 'settings' && module.printTemplateUrl) return false;
            return true;
        });
        buttons = trimWmsActionbarDividers(buttons);

        // BUG-2026-09-23-006：隐藏与「页面自带工具栏」重复的按钮。
        // 此处 bar 尚未插入 DOM（插入在下方 content.insertBefore），
        // 故 pageHasOwnButton 的 document 扫描天然不会命中断全局栏按钮——
        // 这比「先 append 再检测」更干净，无需依赖排除逻辑。
        // 仍然显式传 bar 作为 selfBar，作为「将来若调整插入顺序」的防御。
        // 模板按钮文本在各页有 4 种写法，全部要识别（否则会与全局栏「导入导出模板」
        // 并存造成功能重复）：in_order 用「模板」；多数页用「下载模板」；
        // employee 用「导入模板」；全局栏自身用「导入导出模板」。
        var ownTemplateTexts = ['导入导出模板', '模板', '下载模板', '导入模板'];
        var keepImport = !pageHasOwnButton(['导入'], bar);
        var keepExport = !pageHasOwnButton(['导出'], bar);
        var keepTemplate = !pageHasOwnButton(ownTemplateTexts, bar);
        // 「删除/打印」：material 页面栏有同名按钮（行选中操作，能力更强）。
        // 全局栏的是无行选中的通用操作，同名重复会误导用户，故一并按
        // 「页面已有则隐藏全局栏」处理，保持全仓库统一规则。
        var keepDelete = !pageHasOwnButton(['删除'], bar);
        var keepPrint = !pageHasOwnButton(['打印'], bar);
        buttons = buttons.filter(function(item) {
            if (pageHasOwnListAction(item.key, bar)) return false;
            if (item.key === 'import' && !keepImport) return false;
            if (item.key === 'export' && !keepExport) return false;
            if (item.key === 'template' && !keepTemplate) return false;
            if (item.key === 'delete' && !keepDelete) return false;
            if (item.key === 'print' && !keepPrint) return false;
            return true;
        });
        buttons = trimWmsActionbarDividers(buttons);
    }
    if (!isListPage) {
        buttons = trimWmsActionbarDividers(buttons.filter(function(item) {
            // A read-only detail is not a save target; modal forms must not be submitted.
            if (item.key === 'save' && (!isFormPage() || document.querySelector('form.readonly-mask') || pageHasOwnButton(['保存', '保存草稿'], bar))) return false;
            if (item.key === 'delete' && (/\/add\/?$/.test(window.location.pathname) || document.querySelector('form[data-wms-no-delete]'))) return false;
            if (/\/add\/?$/.test(window.location.pathname) && (item.key === 'print' || (item.key === 'settings' && module.printTemplateUrl))) return false;
            if (item.key === 'add' && /\/\d+\/?$/.test(window.location.pathname) && pageHasOwnButton(['再建一张', '新增'], bar)) return false;
            if (/\/\d+\/?$/.test(window.location.pathname) && item.key === 'export' && pageHasOwnButton(['导出Excel', '导出 Excel', '导出'], bar)) return false;
            // 单据详情页顶栏不放无上下文的整单批量「导入」，明细导入由当前单据自身的「导入明细」承载
            if (/\/\d+\/?$/.test(window.location.pathname) && item.key === 'import') return false;
            if (item.key === 'settings' && !module.printTemplateUrl && pageHasOwnListAction('settings', bar)) return false;
            return true;
        }));
    }
    // Sheet controls are moved, not proxied: the original button owns the
    // business callback and its busy state, including locked adjustments.
    if (document.getElementById('wmsDocumentPage')) {
        var sheetBody = document.getElementById('wmsDocumentBody');
        var ownSave = sheetBody && sheetBody.querySelector('button[data-wms-save-complete],button[data-wms-save],button[data-doc-submit],button[data-document-action="completeAdjustment"]');
        buttons = buttons.filter(function(item) {
            if (item.key === 'settings' && !module.printTemplateUrl) return false;
            if (item.key === 'save' && ownSave) return false;
            if (item.key === 'add' && sheetBody?.querySelector('[data-doc-native-create]')) return false;
            return true;
        });
    }
    buttons.forEach(function(item) {
        if (item.divider) {
            var divider = document.createElement('span');
            divider.className = 'cb-actionbar-divider';
            bar.appendChild(divider);
            return;
        }
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-sm';
        btn.setAttribute('data-wms-action', item.key);
        if (item.key === 'add') btn.setAttribute('data-wms-new', '');
        var actionLabel = item.key === 'settings' ? (module.printTemplateUrl ? '打印设置' : '栏目设置') : item.label;
        if (item.key === 'settings' && !module.printTemplateUrl) {
            var settingsTable = module.tableId && document.getElementById(module.tableId);
            // Saved document details can place linked history before their business grid.
            if (!settingsTable) settingsTable = document.getElementById('itemTable') || document.getElementById('docTable');
            if (settingsTable) btn.setAttribute('data-field-settings-table', settingsTable.id);
        }
        // 页面显式声明合并动作时，顶部只替换保存入口，其余工具及翻页保持。
        var primarySave = item.key === 'save' && document.querySelector('button[data-wms-save-complete]');
        if (primarySave) {
            actionLabel = primarySave.getAttribute('data-wms-save-complete-label') ||
                (primarySave.getAttribute('data-wms-save-complete') === 'requisition' ? '保存并完成领料' : '保存并完成入库');
            item.action = function() { primarySave.click(); };
            btn.setAttribute('data-wms-save-complete-proxy', '1');
        } else if (item.key === 'save') {
            var nativeSave = document.querySelector('button[data-wms-save]');
            if ((nativeSave && nativeSave.textContent || '').trim() === '保存草稿') actionLabel = '保存草稿';
            if (nativeSave?.parentElement?.classList.contains('wms-entry-secondary-actions')) nativeSave.wmsSaveProxy = btn;
        }
        btn.title = actionLabel;
        btn.innerHTML = '<i class="bi ' + escapeHtml(item.icon) + '"></i><span class="cb-actionbar-label">' + escapeHtml(actionLabel) + '</span>';
        btn.addEventListener('click', item.action);
        if (item.key === 'save' && !isFormPage()) btn.classList.add('disabled');
        if (item.key === 'delete' && !module.deleteUrl && !module.detailDeleteUrl) btn.classList.add('disabled');
        bar.appendChild(btn);
        if (primarySave && primarySave.nextElementSibling && primarySave.nextElementSibling.hasAttribute('data-wms-save-note')) {
            bar.appendChild(primarySave.nextElementSibling);
        }
    });
    var navGroup = createDocumentNavigationGroup(module, isListPage);
    if (navGroup) {
        var spacer = document.createElement('span');
        spacer.className = 'cb-actionbar-spacer';
        bar.appendChild(spacer);
        bar.appendChild(navGroup);
    }
    content.insertBefore(bar, content.firstChild);
}


// DOM加载完成后初始化
document.addEventListener('DOMContentLoaded', function() {
    // 确认及输入框共用事件和键盘边界
    initDialogEvents();
    document.addEventListener('show.bs.modal', function() {
        document.querySelectorAll('#cbToastStack .cb-toast-warning .cb-toast-body').forEach(function(body) {
            if (['请选择要删除的记录', '请选择要删除的项'].includes(body.textContent)) body.closest('.cb-toast').remove();
        });
    });
    // 嵌入页面链接处理（PC-P1-13：合并重复点击监听，保留 target/download/静态导出与修饰键放行）
    if (isWmsEmbeddedPage()) {
        document.addEventListener('click', function(event) {
            if (event.defaultPrevented || (typeof event.button === 'number' && event.button !== 0) || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            const link = event.target && event.target.closest ? event.target.closest('a[href]') : null;
            if (!link || link.target || link.hasAttribute('download')) return;
            const href = link.getAttribute('href');
            if (!href || href[0] === '#' || href.startsWith('javascript:')) return;
            let target;
            try { target = new URL(href, window.location.href); } catch (error) { return; }
            if (target.origin !== window.location.origin) return;
            if (target.pathname.startsWith('/static') || target.pathname.startsWith('/export') || target.pathname.includes('/download')) return;
            target.searchParams.set('embedded', '1');
            event.preventDefault();
            window.location.href = target.pathname + target.search + target.hash;
        });
    }

    // 子菜单自动展开
    var currentPath = window.location.pathname;
    var submenuLists = document.querySelectorAll('.submenu-list');
    submenuLists.forEach(function(submenu) {
        var links = submenu.querySelectorAll('a');
        var shouldOpen = false;
        links.forEach(function(link) {
            if (link.getAttribute('href') === currentPath) {
                shouldOpen = true;
                link.classList.add('active');
            }
        });
        if (shouldOpen) {
            submenu.classList.add('open');
            var toggle = submenu.previousElementSibling;
            if (toggle && toggle.classList.contains('submenu-toggle')) {
                toggle.setAttribute('aria-expanded', 'true');
            }
        }
    });

    prepareDocumentMenus();
    // 高亮当前菜单（统一走 WmsTabs.updateActiveMenu 的最优匹配逻辑，避免 legacy 隐藏菜单被误高亮）
    document.body.dataset.pageKey = currentPath.replace(/[^a-zA-Z0-9]+/g, '_') || 'home';
    if (window.WmsTabs && window.WmsTabs.updateActiveMenu) {
        const documentMenu = document.getElementById('wmsDocumentMenu');
        window.WmsTabs.updateActiveMenu(documentMenu?.content || (currentPath + window.location.search));
    }

    if (!isWmsEmbeddedPage() && !document.body.classList.contains('mobile-app-page')) {
        // 窄屏直接显示页面。由手机切回桌面时也要初始化一次工作区。
        function startWorkspace() {
            if (isMobileViewport()) return;
            window.removeEventListener('resize', startWorkspace);
            enableMultiOpenMenus();
            setTimeout(function() { if (window.WmsTabs) window.WmsTabs.restore(); }, 100);
        }
        if (isMobileViewport()) window.addEventListener('resize', startWorkspace);
        else startWorkspace();
    }

    // 延迟初始化表格调整
    initDocumentEntryMode();
    if (typeof initMobileTableMode === 'function') initMobileTableMode();
    if (typeof initTrueMobileMode === 'function') initTrueMobileMode();

    setTimeout(function() {
        if (!isMobileViewport()) autoSetupResizableTables();
    }, 200);

    // 刷新下拉框
    if (window.WmsRefreshDropdowns) window.WmsRefreshDropdowns();

    setupColumnResizeClickGuard();
    setupSortableHeaders();
    document.querySelectorAll('table[data-detail-sort]').forEach(setupDetailRowSorting);
    insertGlobalActionBar();

    document.addEventListener('keydown', function(event) {
        if (event.key === 'Escape') closeMobileSidebar();
    });

    window.addEventListener('resize', function() {
        if (!isMobileViewport()) closeMobileSidebar();
    });

    // 最近访问功能
    if (typeof initRecentVisits === 'function') initRecentVisits();

    // 键盘快捷键
    initKeyboardShortcuts();
    initNavigationShortcuts();
});

// 键盘快捷键管理
function initKeyboardShortcuts() {
    document.addEventListener('keydown', function(e) {
        // Only an explicitly declared ordinary save may handle Ctrl/Cmd+S.
        // Never infer a save from submitForm, a generic submit button or a form:
        // those may search, create another document, or complete inventory work.
        if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && String(e.key).toLowerCase() === 's') {
            if (e.defaultPrevented || e.isComposing || e.keyCode === 229) return;
            e.preventDefault();
            if (e.repeat || (e.target && e.target.isContentEditable) ||
                document.querySelector('.modal.show, .cb-confirm-overlay.show, #completeConfirmModal, #wmsFieldSettingsBackdrop:not([hidden])')) return;
            var content = document.querySelector('.embedded-content');
            var saveBtn = content && Array.from(content.querySelectorAll('button[data-wms-save]')).find(function(button) {
                var visible = button.wmsSaveProxy || button;
                return !button.matches(':disabled') && button.getAttribute('aria-disabled') !== 'true' &&
                    !button.hasAttribute('data-wms-save-complete') && !visible.matches(':disabled, .disabled') &&
                    !button.closest('.modal, [role="dialog"], [hidden], [inert], [aria-hidden="true"], .readonly-mask') &&
                    visible.getClientRects().length > 0 && window.getComputedStyle(visible).visibility === 'visible';
            });
            if (saveBtn) saveBtn.click();
            else showToast('当前页面没有普通保存操作，请使用页面上的操作按钮', 'info', 2400);
            return;
        }

    });
}

// BUG-2026-10-24-021: navigation belongs to the current page, never hidden shell links.
function initNavigationShortcuts() {
    var occupiedEvents = new WeakSet();
    function actionFor(event) {
        if (event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey && event.key && event.key.toLowerCase() === 'n') return 'new';
        if (!event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey && event.key === 'Escape') return 'back';
        return null;
    }
    function visible(element) {
        return element && !element.closest('[hidden], [inert], [aria-hidden="true"]') &&
            element.getClientRects().length > 0 && window.getComputedStyle(element).visibility === 'visible';
    }
    function componentOpen() {
        if (document.body.classList.contains('mobile-sidebar-open') && visible(document.getElementById('appSidebar'))) return true;
        return Array.from(document.querySelectorAll(
            '.modal.show, .offcanvas.show, .offcanvas.showing, dialog[open], [role="dialog"], ' +
            '.cb-confirm-overlay.show, .ai-assistant-panel.open, .wms-row-context-menu.show, ' +
            '.module-menu.open .module-flyout, .dropdown-menu.show, .wms-contract-dropdown, .ks-menu, .cb-column-panel.show, .wms-document-more[open], ' +
            '.picker-dropdown, .material-dropdown, .supplier-dropdown, #supplierDropdown, #customerDropdown, ' +
            '#projectNameDropdown, #sourceInOrderDropdown, .flatpickr-calendar.open'
        )).some(visible);
    }
    // Remember components before their own handlers close them, including handlers that do not preventDefault.
    window.addEventListener('keydown', function(event) {
        if (actionFor(event) && componentOpen()) occupiedEvents.add(event);
    }, true);
    // Window bubbling follows every document handler, even those registered later by page scripts.
    window.addEventListener('keydown', function(event) {
        var action = actionFor(event);
        if (!action || event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.repeat) return;
        var target = event.target;
        if (target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return;
        if (occupiedEvents.has(event) || componentOpen()) return;
        var content = document.querySelector('.embedded-content');
        var button = content && Array.from(content.querySelectorAll('a[data-wms-' + action + '], button[data-wms-' + action + ']')).find(function(element) {
            return visible(element) && !element.matches(':disabled') && element.getAttribute('aria-disabled') !== 'true' &&
                !element.closest('.modal, [role="dialog"], .readonly-mask');
        });
        if (button) {
            event.preventDefault();
            button.click();
        }
    });
}

// 最近访问管理已拆分至 static/js/document-share-and-visits.js

// Global fill-down controls for editable document detail columns.
(function() {
    'use strict';
    var excludedKeys = new Set(['row_no', 'material_code', 'material_name', 'spec', 'unit', 'amount', 'stock', 'actions']);

    function editableControl(cell) {
        if (!cell) return null;
        return Array.from(cell.querySelectorAll('input,select,textarea')).find(function(control) {
            var type = (control.type || '').toLowerCase();
            return !control.disabled && !control.readOnly && type !== 'hidden' && type !== 'button' && type !== 'submit' && type !== 'file';
        }) || null;
    }

    function cellFor(row, key) {
        return Array.from(row.children).find(function(cell) { return cell.dataset && cell.dataset.columnKey === key; }) || null;
    }

    function valueOf(control) {
        if (!control) return '';
        if (control.type === 'checkbox' || control.type === 'radio') return control.checked;
        return control.value;
    }

    function hasValue(control) {
        var value = valueOf(control);
        return typeof value === 'boolean' ? value : String(value == null ? '' : value).trim() !== '';
    }

    function assignValue(control, value) {
        if (control.type === 'checkbox' || control.type === 'radio') control.checked = !!value;
        else control.value = value;
        control.dispatchEvent(new Event('input', { bubbles: true }));
        control.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function rowsOf(table) {
        return Array.from(table.tBodies).flatMap(function(tbody) { return Array.from(tbody.rows); });
    }

    function showFillResult(message, type) {
        if (typeof window.showToast === 'function') window.showToast(message, type || 'success', 1800);
        else if (type === 'warning') {
            window.alert(message); // allow-alert: showToast 未加载时,仅对 warning 级别弹窗
        }
    }

    function fillDown(table, key) {
        var rows = rowsOf(table);
        var sourceRow = table._wmsFillSource && table._wmsFillSource.key === key ? table._wmsFillSource.row : null;
        var sourceIndex = sourceRow ? rows.indexOf(sourceRow) : -1;
        if (sourceIndex < 0) {
            sourceIndex = rows.findIndex(function(row) { return hasValue(editableControl(cellFor(row, key))); });
            sourceRow = sourceIndex >= 0 ? rows[sourceIndex] : null;
        }
        var sourceControl = sourceRow ? editableControl(cellFor(sourceRow, key)) : null;
        if (!sourceControl || !hasValue(sourceControl)) {
            showFillResult('请先在该字段中填写一个值，再执行向下填充', 'warning');
            return;
        }
        var value = valueOf(sourceControl);
        var count = 0;
        var skipped = 0;
        rows.slice(sourceIndex + 1).forEach(function(row) {
            // 跳过没有物料编码的空行：仅填充有物料明细的行，避免把合同编号/工程名称
            // 错误地填到还没录物料的空行上（与 setupColumnFillDown Ctrl+D 行为一致）。
            // 仅在表格存在 material_code 列时生效，不影响无该列的其他表格。
            var materialCell = cellFor(row, 'material_code');
            if (materialCell) {
                var materialControl = editableControl(materialCell);
                if (materialControl && !hasValue(materialControl)) {
                    skipped += 1;
                    return;
                }
            }
            var target = editableControl(cellFor(row, key));
            if (!target) return;
            assignValue(target, value);
            var selection = sourceControl.dataset;
            if (window.WMS && window.WMS.purchaseReceiptContractLookup && key === 'contract_no' &&
                selection.archiveContractNo === String(value).trim()) {
                window.WMS.ContractAutocomplete.setReceiptSelection(target, selection.archiveContractId,
                    selection.archiveContractNo, selection.archiveProject);
            }
            count += 1;
        });
        if (!count) {
            showFillResult(skipped > 0 ? '已跳过 ' + skipped + ' 个空行，没有可填充的明细行' : '当前行下面没有可填充的明细行', 'warning');
            return;
        }
        showFillResult(skipped > 0 ? '已向下填充 ' + count + ' 行（跳过 ' + skipped + ' 个空行）' : '已向下填充 ' + count + ' 行');
    }

    function updateButtons(table) {
        if (!table.tHead) return;
        var allRows = rowsOf(table);
        var sampleRows = allRows.length <= 6
            ? allRows
            : [allRows[0], allRows[1], allRows[2], allRows[allRows.length - 2], allRows[allRows.length - 1]];
        Array.from(table.querySelectorAll('thead th[data-column-key]')).forEach(function(th) {
            var key = th.dataset.columnKey;
            var existing = th.querySelector('.wms-fill-down-btn');
            var supports = !th.querySelector('input[type="checkbox"]') && !excludedKeys.has(key) && sampleRows.some(function(row) { return !!editableControl(cellFor(row, key)); });
            if (!supports) { if (existing) existing.remove(); return; }
            if (existing) return;
            var button = document.createElement('button');
            button.type = 'button';
            button.className = 'wms-fill-down-btn';
            button.title = '从当前行向下填充';
            button.setAttribute('aria-label', (th.dataset.defaultLabel || th.textContent.trim()) + '向下填充');
            button.innerHTML = '<i class="bi bi-arrow-down"></i>';
            button.addEventListener('click', function(event) {
                event.preventDefault();
                event.stopPropagation();
                fillDown(table, key);
            });
            th.appendChild(button);
        });
    }

    function initialize(table) {
        if (!table.tBodies.length || table.dataset.fillDownReady === '1') return;
        if (!table.querySelector('thead th[data-column-key]')) return;
        table.dataset.fillDownReady = '1';
        table.addEventListener('focusin', function(event) {
            var control = event.target.closest('input,select,textarea');
            var cell = control && control.closest('td[data-column-key]');
            var row = cell && cell.closest('tr');
            if (row && cell) table._wmsFillSource = { row: row, key: cell.dataset.columnKey };
        });
        updateButtons(table);
        var fillQueued = false;
        new MutationObserver(function() {
            if (table._wmsBulkMutating || (table.dataset && table.dataset.detailSortSuspend === '1')) return;
            if (fillQueued) return;
            fillQueued = true;
            Promise.resolve().then(function() {
                fillQueued = false;
                if (table.isConnected !== false) updateButtons(table);
            });
        }).observe(table.tBodies[0], { childList: true, subtree: false });
    }

    function initializeAll() {
        document.querySelectorAll('table').forEach(initialize);
    }

    // Ctrl+D / Cmd+D：在可编辑明细单元格上按下，复用 fillDown 向下填充。
    // 与表头向下箭头按钮走同一个函数，保证两个入口行为永远一致
    // （跳过 material_code 空行、派发 input/change 联动金额、提示文案相同）。
    document.addEventListener('keydown', function(e) {
        if (e.defaultPrevented) return;
        if (!(e.ctrlKey || e.metaKey) || (e.key !== 'd' && e.key !== 'D')) return;
        var control = e.target;
        if (!control || !control.closest) return;
        var cell = control.closest('td[data-column-key]');
        if (!cell) return; // 不在明细单元格内（如单据头搜索框）则不拦截
        var row = cell.closest('tr');
        var table = row && row.closest('table');
        if (!table || table.dataset.fillDownReady !== '1') return;
        var key = cell.dataset.columnKey;
        if (!key || excludedKeys.has(key)) return;
        e.preventDefault();
        // 以当前焦点行作为填充源，保证与"先点单元格再按 Ctrl+D"的直觉一致
        table._wmsFillSource = { row: row, key: key };
        fillDown(table, key);
    });

    document.addEventListener('DOMContentLoaded', initializeAll);
    window.WmsFillDown = { refresh: initializeAll, fill: fillDown };
})();

// ==================== 合同编号 / 工程名称 快速匹配 ====================
(function(global) {
    'use strict';

    var ACTIVE_CLASS = 'wms-contract-dropdown';
    var ITEM_CLASS = 'wms-contract-dropdown-item';
    var currentDropdown = null;
    var currentInput = null;
    var searchVersion = 0;
    var debounceTimer = null;

    function ensureStyles() {
        if (document.getElementById('wms-contract-autocomplete-style')) return;
        var style = document.createElement('style');
        style.id = 'wms-contract-autocomplete-style';
        style.textContent =
            '.' + ACTIVE_CLASS + ' { position: fixed; min-width: 320px; max-height: 260px; overflow-y: auto; background: #fff; border: 1px solid #d9e2ef; border-radius: 6px; box-shadow: 0 8px 24px rgba(15,23,42,.14); z-index: 99999; }' +
            '.' + ITEM_CLASS + ' { padding: 8px 12px; cursor: pointer; border-bottom: 1px solid #f0f0f0; font-size: 13px; line-height: 1.45; color: #1f2937; }' +
            '.' + ITEM_CLASS + ':hover, .' + ITEM_CLASS + '.active { background-color: #e6f7ff; }' +
            '.' + ITEM_CLASS + ' .contract-no { font-weight: 600; color: #0052cc; }' +
            '.' + ITEM_CLASS + ' .project-name { color: #111827; font-weight: 500; }' +
            '.' + ITEM_CLASS + ' .remark { color: #6b7280; font-size: 12px; }';
        document.head.appendChild(style);
    }

    function removeDropdown() {
        if (currentDropdown) {
            currentDropdown.remove();
            currentDropdown = null;
        }
    }

    function closeDropdown() {
        clearTimeout(debounceTimer);
        searchVersion++;
        currentInput = null;
        removeDropdown();
    }

    function findRowInputs(input) {
        var row = input.closest('tr');
        if (!row) return null;
        return {
            row: row,
            contractNo: row.querySelector('.line-contract-no'),
            projectName: row.querySelector('.line-project-name')
        };
    }

    function renderDropdown(input, contracts) {
        if (!input) return;
        removeDropdown();
        if (!contracts || !contracts.length) return;

        var dropdown = document.createElement('div');
        dropdown.className = ACTIVE_CLASS;
        dropdown.setAttribute('role', 'listbox');

        contracts.forEach(function(c, idx) {
            var item = document.createElement('div');
            item.className = ITEM_CLASS;
            item.setAttribute('role', 'option');
            item.setAttribute('data-idx', idx);
            item.setAttribute('data-contract-id', c.id || '');
            item.setAttribute('data-contract-no', c.contract_no || '');
            item.setAttribute('data-project-name', c.project_name || '');
            item.innerHTML =
                '<div><span class="contract-no"></span> <span class="project-name"></span></div>' +
                (c.remark ? '<div class="remark"></div>' : '');
            item.querySelector('.contract-no').textContent = c.contract_no || '';
            item.querySelector('.project-name').textContent = c.project_name || '';
            if (c.remark) {
                item.querySelector('.remark').textContent = c.remark;
            }
            item.addEventListener('mousedown', function(event) {
                event.preventDefault();
                applySelection(input, c);
                closeDropdown();
            });
            dropdown.appendChild(item);
        });

        document.body.appendChild(dropdown);
        global.WMS.positionDropdown(input, dropdown, {minWidth: 320, maxHeight: 260, gap: 2});
        currentDropdown = dropdown;
    }

    function setReceiptSelection(input, id, number, project) {
        if (!input) return;
        input.dataset.archiveContractId = id || '';
        input.dataset.archiveContractNo = number || '';
        input.dataset.archiveProject = project || '';
    }

    function applySelection(input, contract) {
        var inputs = findRowInputs(input);
        if (!inputs) return;
        if (inputs.contractNo) inputs.contractNo.value = contract.contract_no || '';
        if (inputs.projectName) inputs.projectName.value = contract.project_name || '';
        if (global.WMS.purchaseReceiptContractLookup || inputs.contractNo?.dataset?.salesContract === '1') {
            setReceiptSelection(inputs.contractNo, contract.id, contract.contract_no, contract.project_name);
        }
    }

    function moveActive(direction) {
        if (!currentDropdown) return;
        var items = currentDropdown.querySelectorAll('.' + ITEM_CLASS);
        var active = currentDropdown.querySelector('.' + ITEM_CLASS + '.active');
        var idx = -1;
        if (active) {
            idx = parseInt(active.getAttribute('data-idx'), 10) || 0;
            active.classList.remove('active');
        }
        idx += direction;
        if (idx < 0) idx = items.length - 1;
        if (idx >= items.length) idx = 0;
        items[idx].classList.add('active');
        items[idx].scrollIntoView({ block: 'nearest' });
    }

    function selectActive(input) {
        if (!currentDropdown) return;
        var active = currentDropdown.querySelector('.' + ITEM_CLASS + '.active');
        if (!active) return;
        applySelection(input, {
            id: active.getAttribute('data-contract-id'),
            contract_no: active.getAttribute('data-contract-no'),
            project_name: active.getAttribute('data-project-name')
        });
        closeDropdown();
    }

    function requestContracts(keyword) {
        return global.WMS.api.getContracts(keyword).then(function(data) {
            if (!data || !Array.isArray(data.contracts) || !data.contracts.every(function(c) {
                return c && typeof c.contract_no === 'string' && typeof c.project_name === 'string';
            })) throw new Error('合同查询返回格式异常');
            return data;
        });
    }

    function resolveReceiptNumber(number) {
        return requestContracts(number).then(function(data) {
            if (data.inactive_exact) return null;
            var match = data.contracts.find(function(c) { return c.contract_no === number; });
            if (!match && /^\d+$/.test(number)) {
                var matches = data.contracts.filter(function(c) { return c.contract_no.endsWith(number); });
                if (matches.length === 1) match = matches[0];
            }
            if (match && (!Number.isSafeInteger(match.id) || match.id < 1)) throw new Error('合同档案编号无效，请重试');
            return match || null;
        });
    }

    function search(input, delayed) {
        closeDropdown();
        var value = input.value.trim();
        if (!value) return;
        currentInput = input;
        var version = searchVersion;
        function isCurrent() {
            return version === searchVersion && currentInput === input &&
                input.isConnected !== false && input.value.trim() === value;
        }
        function triggerSearch() {
            if (!isCurrent()) return;
            requestContracts(value).then(function(data) {
                if (isCurrent()) renderDropdown(input, data.contracts);
            }).catch(function() {
                if (!isCurrent()) return;
                closeDropdown();
                showToast('合同查询失败，请重试', 'danger');
            });
        }
        if (delayed) debounceTimer = setTimeout(triggerSearch, 200);
        else triggerSearch();
    }

    function bind(input) {
        if (!input || input.dataset.contractAutocompleteBound === '1') return;
        // 延迟检查 API 可用性（IIFE 加载时 api.js 可能尚未就绪）
        if (!global.WMS || !global.WMS.api || !global.WMS.api.getContracts) return;
        input.dataset.contractAutocompleteBound = '1';

        var fields = (global.WMS.purchaseReceiptContractLookup || input.dataset.salesContract === '1') && findRowInputs(input);
        var isReceiptNumber = fields && fields.contractNo === input && fields.projectName;
        var completionVersion = 0;

        function completeReceiptNumber() {
            var number = input.value.trim();
            if (!number || input.dataset.archiveContractNo === number) return;
            var project = fields.projectName.value;
            var version = ++completionVersion;
            function isCurrent() {
                return version === completionVersion && input.isConnected !== false &&
                    input.value.trim() === number && fields.projectName.value === project &&
                    input.dataset.archiveContractNo !== number;
            }
            resolveReceiptNumber(number).then(function(match) {
                if (!match || !isCurrent()) return;
                applySelection(input, match);
                // Preserve an explicitly entered project for the server's consistency check.
                if (project.trim()) fields.projectName.value = project;
            }).catch(function() {
                if (isCurrent()) showToast('合同查询失败，请重试', 'danger');
            });
        }

        input.addEventListener('input', function() {
            completionVersion++;
            if (isReceiptNumber && input.dataset.archiveContractNo !== input.value.trim()) {
                if (input.dataset.archiveProject === fields.projectName.value) fields.projectName.value = '';
                setReceiptSelection(input, null, '', '');
            }
            search(input, true);
        });

        // 聚焦时也触发搜索：让用户点击/聚焦合同编号或工程名称单元格时能看到匹配项
        // （即使已有值，也搜索该值展示对应的合同档案供快速选择/校对）
        input.addEventListener('focus', function() {
            search(input, false);
        });

        input.addEventListener('keydown', function(event) {
            if (currentInput !== input) return;
            if (event.isComposing || event.keyCode === 229) return;
            if (event.key === 'Escape') { closeDropdown(); return; }
            if (event.key === 'Enter' && isReceiptNumber &&
                (!currentDropdown || !currentDropdown.querySelector('.' + ITEM_CLASS + '.active'))) {
                event.preventDefault();
                closeDropdown();
                completeReceiptNumber();
                return;
            }
            if (!currentDropdown) return;
            if (event.key === 'ArrowDown') {
                event.preventDefault();
                moveActive(1);
            } else if (event.key === 'ArrowUp') {
                event.preventDefault();
                moveActive(-1);
            } else if (event.key === 'Enter') {
                event.preventDefault();
                selectActive(input);
            }
        });

        input.addEventListener('blur', function() {
            // Candidate mousedown prevents blur; leaving the field cancels immediately.
            if (currentInput === input) closeDropdown();
            if (isReceiptNumber) completeReceiptNumber();
        });
    }

    function bindRow(row, options) {
        if (!row) return;
        // 大批量粘贴场景下由全局 focusin 委托按需首次绑定，避免 500-1000 行创建数千闭包监听器
        if (options && options.lazy) return;
        var contractInput = row.querySelector('.line-contract-no');
        var projectInput = row.querySelector('.line-project-name');
        if (contractInput) bind(contractInput);
        if (projectInput) bind(projectInput);
    }

    function bindAll(container) {
        container = container || document;
        if (container.matches && container.matches('tr')) {
            bindRow(container);
            return;
        }
        container.querySelectorAll('tr').forEach(function(r) { bindRow(r); });
    }

    // 全局 focusin 委托：任何尚未预绑的合同/工程输入框首次聚焦时自动按需绑定并触发检索
    document.addEventListener('focusin', function(event) {
        var target = event.target;
        if (!target || !target.matches || !target.matches('.line-contract-no, .line-project-name')) return;
        if (target.dataset && target.dataset.contractAutocompleteBound !== '1') {
            bind(target);
            if (target.dataset.contractAutocompleteBound === '1') {
                search(target, false);
            }
        }
    });

    document.addEventListener('click', function(event) {
        if (!currentDropdown || !currentDropdown.contains(event.target)) {
            var input = event.target.closest('.line-contract-no, .line-project-name');
            if (!input) closeDropdown();
        }
    });

    ensureStyles();

    try {
        if (typeof global.BroadcastChannel === 'function') {
            var archiveChanges = new global.BroadcastChannel('wms_master_data_update');
            archiveChanges.onmessage = function(event) {
                if (event.data && event.data.type === 'contract_updated' && currentInput) search(currentInput, false);
            };
        }
    } catch (e) { /* Standalone lookups also work without cross-tab notifications. */ }

    global.WMS = global.WMS || {};
    global.WMS.ContractAutocomplete = {
        bind: bind,
        bindRow: bindRow,
        bindAll: bindAll,
        resolveReceiptNumber: resolveReceiptNumber,
        setReceiptSelection: setReceiptSelection
    };
})(window);

function textFromCell(cell) {
    if (!cell) return '';
    var input = cell.querySelector('input, select, textarea');
    if (input) {
        if (input.tagName === 'SELECT') {
            return input.options[input.selectedIndex] ? input.options[input.selectedIndex].text.trim() : '';
        }
        return String(input.value || '').trim();
    }
    return String(cell.textContent || '').replace(/\s+/g, ' ').trim();
}

function headerLabelsForTable(table) {
    return Array.from(table.querySelectorAll('thead th')).map(function(th) {
        return String(th.textContent || '').replace(/\s+/g, ' ').trim();
    });
}

function shouldSkipMobileField(label, value) {
    if (!label && !value) return true;
    if (/^(选择|勾选|序号|行号|#)$/i.test(label)) return true;
    if (!value && /^(操作|动作)$/i.test(label)) return true;
    return false;
}

function copyMobileCardCellContent(cell, target) {
    var copy = cell.cloneNode(true);
    copy.removeAttribute('id');
    copy.querySelectorAll('[id]').forEach(function(node) { node.removeAttribute('id'); });
    var sources = cell.querySelectorAll('button, a[href], img');
    copy.querySelectorAll('button, a[href], img').forEach(function(node, index) {
        var source = sources[index];
        node.removeAttribute('onclick');
        node.addEventListener('click', function(event) {
            event.preventDefault();
            event.stopPropagation();
            if (!source.disabled) source.click();
        });
    });
    Array.from(copy.childNodes).forEach(function(node) { target.appendChild(node); });
}

function initMobileListCards(tableToRefresh) {
    if (!tableToRefresh && !isMobileViewport()) return;
    var tables = tableToRefresh ? [tableToRefresh] : document.querySelectorAll('table.wms-mobile-table');
    tables.forEach(function(table) {
        if (table.classList.contains('wms-entry-grid') || table.dataset.mobileLiveTable !== undefined
            || table.querySelector('tbody input:not([type=hidden],[type=checkbox]), tbody select, tbody textarea')) return;
        if (table.dataset.mobileCardsReady === 'true' && table !== tableToRefresh) return;
        if (table === tableToRefresh) {
            table._wmsListCards?.remove();
            if (table._wmsListCardSelectionSync) table.removeEventListener('change', table._wmsListCardSelectionSync);
            delete table._wmsListCards;
            delete table._wmsListCardSelectionSync;
            delete table.dataset.mobileCardsReady;
            table.closest('.wms-mobile-table-scroll, .table-responsive, .table-responsive-wrapper')
                ?.classList.remove('wms-mobile-list-source-hidden');
        }
        var tbody = table.querySelector('tbody');
        if (!tbody) return;
        var rows = Array.from(tbody.querySelectorAll('tr')).filter(function(row) {
            return !row.querySelector('td[colspan]');
        });
        if (!rows.length) return;

        var allLabels = headerLabelsForTable(table);
        var cards = document.createElement('div');
        cards.className = 'wms-mobile-card-list';
        var syncCheckCallbacks = [];

        rows.forEach(function(row) {
            var visibleCells = Array.from(row.cells).map(function(cell, index) { return { cell: cell, label:allLabels[index] }; })
                .filter(function(field) { return !field.cell.hidden && !field.cell.classList.contains('d-none') &&
                    !field.cell.classList.contains('wms-field-column-hidden') && !field.cell.classList.contains('cb-detail-hidden'); });
            var cells = visibleCells.map(function(field) { return field.cell; });
            var labels = visibleCells.map(function(field) { return field.label; });
            var card = document.createElement('article');
            card.className = 'wms-mobile-list-card';

            var titleCell = cells.find(function(cell, index) {
                var label = labels[index] || '';
                return cell.querySelector('a[href]') || /单号|编码|名称|客户|供应商|物料/.test(label);
            }) || cells[1] || cells[0];
            var titleText = textFromCell(titleCell) || '记录';
            var titleLink = titleCell ? titleCell.querySelector('a[href]') : null;

            var header = document.createElement('div');
            header.className = 'wms-mobile-list-card-header';
            var sourceCheck = row.querySelector('input[type="checkbox"]');
            if (sourceCheck) {
                var cardCheck = sourceCheck.cloneNode(false);
                cardCheck.removeAttribute('id');
                cardCheck.removeAttribute('name');
                cardCheck.removeAttribute('onclick');
                cardCheck.setAttribute('aria-label', '选择 ' + titleText);
                var syncCheck = function() {
                    cardCheck.checked = sourceCheck.checked;
                    cardCheck.disabled = sourceCheck.disabled;
                };
                syncCheck();
                cardCheck.addEventListener('change', function() {
                    if (!sourceCheck.disabled) {
                        sourceCheck.checked = cardCheck.checked;
                        sourceCheck.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                    syncCheck();
                });
                syncCheckCallbacks.push(syncCheck);
                header.appendChild(cardCheck);
            }
            if (titleLink) {
                var link = titleLink.cloneNode(true);
                link.className = 'wms-mobile-list-card-title';
                header.appendChild(link);
            } else {
                var title = document.createElement('div');
                title.className = 'wms-mobile-list-card-title';
                title.textContent = titleText;
                header.appendChild(title);
            }

            var statusCell = cells.find(function(cell, index) {
                return cell.querySelector('.badge') || /状态|执行/.test(labels[index] || '');
            });
            if (statusCell) {
                var status = document.createElement('div');
                status.className = 'wms-mobile-list-card-status';
                // XSS 防护：使用 cloneNode(true) 复制子节点而非重新解析 innerHTML，
                // 避免对原始 HTML 字符串再次执行解析（保留服务端 Jinja 转义结果，不重新评估脚本）
                Array.from(statusCell.childNodes).forEach(function(node) {
                    status.appendChild(node.cloneNode(true));
                });
                status.querySelectorAll('button, a[href]').forEach(function(node) { node.remove(); });
                header.appendChild(status);
            }
            card.appendChild(header);

            var body = document.createElement('div');
            body.className = 'wms-mobile-list-card-body';
            cells.forEach(function(cell, index) {
                var label = (labels[index] || '').trim();
                var value = textFromCell(cell);
                if (cell === titleCell || cell === statusCell || shouldSkipMobileField(label, value)) return;
                if (!label && (cell.querySelector('input[type="checkbox"]') || /^\d+$/.test(value))) return;
                if (/^(操作|动作|选择|序号)$/i.test(label)) return;
                if (!label) return;
                var item = document.createElement('div');
                item.className = 'wms-mobile-field';
                item.innerHTML = '<span class="wms-mobile-field-label"></span><span class="wms-mobile-field-value"></span>';
                item.querySelector('.wms-mobile-field-label').textContent = label;
                var valueNode = item.querySelector('.wms-mobile-field-value');
                if (cell.querySelector('img') || /图片|图像|照片/i.test(label)) {
                    copyMobileCardCellContent(cell, valueNode);
                } else {
                    valueNode.textContent = value || '-';
                }
                body.appendChild(item);
            });
            card.appendChild(body);

            var actions = document.createElement('div');
            actions.className = 'wms-mobile-list-card-actions';
            cells.forEach(function(cell, index) {
                if (cell === titleCell || cell.querySelector('img') || /图片|图像|照片/i.test(labels[index] || '')) return;
                cell.querySelectorAll('a[href], button').forEach(function(action) {
                    // 菜单项已分别复制到卡片。单独复制开关会让它找不到菜单。
                    if (action.getAttribute('data-bs-toggle') === 'dropdown') {
                        var menu = action.nextElementSibling;
                        if (menu?.classList.contains('dropdown-menu') && menu.querySelector('a[href], button')) return;
                    }
                    var clone = action.cloneNode(true);
                    clone.removeAttribute('id');
                    clone.removeAttribute('onclick');
                    clone.addEventListener('click', function(event) {
                        event.preventDefault();
                        if (!action.disabled) action.click();
                    });
                    actions.appendChild(clone);
                });
            });
            if (actions.children.length) card.appendChild(actions);

            cards.appendChild(card);
        });

        if (syncCheckCallbacks.length) {
            table._wmsListCardSelectionSync = function() {
                syncCheckCallbacks.forEach(function(fn) { fn(); });
            };
            table.addEventListener('change', table._wmsListCardSelectionSync);
        }

        var wrapper = table.closest('.wms-mobile-table-scroll, .table-responsive, .table-responsive-wrapper');
        if (wrapper) {
            wrapper.classList.add('wms-mobile-list-source-hidden');
            wrapper.insertAdjacentElement('afterend', cards);
            table._wmsListCards = cards;
        }
        table.dataset.mobileCardsReady = 'true';
    });
}


// ==================== 打印任务重复提交拦截 ====================
// 入库单详情、出库单详情、物料列表三处「发送打印」都通过 WMS.api.post('/print_queue/jobs', ...)
// 提交，后端每收到一次请求就新建一条独立打印任务（无去重、无唯一约束），连点两下就出两张纸。
// 这里在统一客户端层对该路径加一层短时去重锁：
//   - 只拦截 POST /print_queue/jobs，其余路径原样透传，不影响其他接口；
//   - 指纹 = job_type + 目标集合（target_id，或归一化排序去重后的 target_ids），
//     因此 {job_type, target_id} 与 {job_type, target_ids} 两种载荷形态都能覆盖；
//   - 锁在 5 秒窗口后自动释放（用户确实需要给同一张单子再打一张时不会被永久禁止）；
//   - 请求失败立刻释放锁，允许用户直接重试。
(function(global) {
    var api = global.WMS && global.WMS.api;
    if (!api || typeof api.post !== 'function') return;
    if (api.post.__wmsPrintJobDuplicateGuard) return;  // 防止重复安装

    var PRINT_JOB_SUBMIT_PATH = '/print_queue/jobs';      // 仅拦截这一个提交路径
    var PRINT_JOB_DUPLICATE_WINDOW_MS = 5000;             // 同一任务的重复提交拦截窗口
    var lockedPrintJobKeys = {};                          // 指纹 -> 自动释放锁的 timer id

    // 去掉首尾空白，避免 "1, 2" 与 "1,2" 被当成两次不同提交。
    function trimText(value) {
        return value == null ? '' : String(value).replace(/^\s+|\s+$/g, '');
    }

    // target_ids 归一化：兼容数组与 "1,2,3" 逗号串，去空、去重、按数值排序后拼接。
    function normalizePrintJobTargetIds(value) {
        var rawItems = [];
        if (Object.prototype.toString.call(value) === '[object Array]') {
            rawItems = value;
        } else if (value != null) {
            rawItems = String(value).split(',');
        }
        var seen = {};
        var ids = [];
        for (var i = 0; i < rawItems.length; i++) {
            var text = trimText(rawItems[i]);
            if (!text || seen['#' + text]) continue;
            seen['#' + text] = true;
            ids.push(text);
        }
        ids.sort(function(left, right) {
            var leftNumber = Number(left);
            var rightNumber = Number(right);
            if (isFinite(leftNumber) && isFinite(rightNumber) && leftNumber !== rightNumber) {
                return leftNumber - rightNumber;
            }
            return left < right ? -1 : (left > right ? 1 : 0);
        });
        return ids.join(',');
    }

    // 构造提交指纹；缺少 job_type 或目标集合时返回空串（不做拦截，交由后端校验拒绝）。
    function buildPrintJobSubmitKey(data) {
        if (!data || typeof data !== 'object') return '';
        var jobType = trimText(data.job_type);
        if (!jobType) return '';
        var targets = [];
        if (trimText(data.target_id) !== '') {
            targets.push('id=' + trimText(data.target_id));
        }
        var normalizedIds = normalizePrintJobTargetIds(data.target_ids);
        if (normalizedIds) {
            targets.push('ids=' + normalizedIds);
        }
        if (!targets.length) return '';
        return jobType + '|' + targets.join('&');
    }

    function isPrintJobSubmitPath(url) {
        return trimText(url).split('?')[0] === PRINT_JOB_SUBMIT_PATH;
    }

    // 返回 true 表示本次可以提交；false 表示窗口内已有同指纹提交，需拦截。
    function acquirePrintJobKey(key) {
        if (lockedPrintJobKeys[key]) return false;
        lockedPrintJobKeys[key] = setTimeout(function() {
            delete lockedPrintJobKeys[key];
        }, PRINT_JOB_DUPLICATE_WINDOW_MS);
        return true;
    }

    function releasePrintJobKey(key) {
        var timerId = lockedPrintJobKeys[key];
        if (timerId) clearTimeout(timerId);
        delete lockedPrintJobKeys[key];
    }

    var originalPost = api.post;

    function postWithPrintJobGuard(url, data, options) {
        if (!isPrintJobSubmitPath(url)) {
            return originalPost.call(api, url, data, options);
        }
        var key = buildPrintJobSubmitKey(data);
        if (!key) {
            return originalPost.call(api, url, data, options);
        }
        if (!acquirePrintJobKey(key)) {
            // 重复点击：不再发第二次请求。提示由调用方既有的 .then(res => showToast(res.msg ...))
            // 弹出这一次，此处返回同文案，避免一次点击弹两个提示。
            return Promise.resolve({
                status: 'success',
                duplicate: true,
                msg: '已发送，请勿重复点击（' + Math.round(PRINT_JOB_DUPLICATE_WINDOW_MS / 1000) + ' 秒内不会重复提交）'
            });
        }
        var request;
        try {
            request = originalPost.call(api, url, data, options);
        } catch (error) {
            releasePrintJobKey(key);
            throw error;
        }
        if (!request || typeof request.then !== 'function') {
            releasePrintJobKey(key);
            return request;
        }
        // 成功时保留窗口锁（由 timer 到期释放）；失败立即解锁，允许用户马上重试。
        return request.then(function(result) {
            return result;
        }, function(error) {
            releasePrintJobKey(key);
            throw error;
        });
    }

    postWithPrintJobGuard.__wmsPrintJobDuplicateGuard = true;
    api.post = postWithPrintJobGuard;
})(typeof window !== 'undefined' ? window : globalThis);
// Excel 导入未知物料编码预览模块已拆分至 static/js/print-and-import-guards.js
