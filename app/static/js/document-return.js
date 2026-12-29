/* Shared document navigation. Keep href as the no-source and post-delete fallback. */
(function () {
    'use strict';
    if (typeof WMS_ACTION_MODULES === 'undefined') return;
    const frame = window.frameElement;
    const owner = document.getElementById('tabBar')?.dataset.tabOwner;
    // Recognize standard document routes and explicitly allow additional read-only
    // entry pages. Never accept an arbitrary action path just because it is local.
    // New standard documents only need their listUrl in WMS_ACTION_MODULES
    // and an <a data-wms-back href="..."> with a safe direct-entry fallback.
    const modules = new Set([
        'other_in_order', 'other_out_order', 'work_order', 'sales/quotes', 'sales/shipments',
        'sales/returns', 'sales/outbound', 'sales/outbound_selection', 'ai/document_jobs',
        'ai/agent_tasks', 'mrp', 'subcontract/issue', 'subcontract/receive'
    ]);
    for (const item of Object.values(WMS_ACTION_MODULES)) {
        for (const path of [item.listUrl, ...(item.listAliases || [])]) {
            if (path) modules.add(path.slice(1));
        }
    }
    const entries = new Set([
        '/', '/index', '/pending_documents', '/approval', '/operation_audit', '/contract',
        '/contract/progress', '/opening_stock/progress', '/purchase_order/followup',
        '/subcontract/progress', '/wechat_share', '/batch_import',
        '/ai/warehouse_workbench', '/ai/purchase_workbench', '/ai/sales_workbench',
        '/report', '/report/dashboard', '/purchase_report', '/stock_query',
        '/sales/dashboard', '/sales/exceptions', '/sales/reconciliation', '/sales/report',
        '/sales/outflow_report', '/sales/trend_report', '/sales/execution_report',
        '/sales/availability', '/sales/availability/selection', '/sales/contracts/fulfillment',
        '/mobile', '/mobile/', '/mobile/me', '/mobile/scan', '/mobile/connect', '/mobile/material'
    ]);
    function businessPage(path) {
        const module = path.slice(1).replace(/\/(?:add|new|list|\d+(?:\/(?:edit|push|amend|equipment))?)$/, '');
        return modules.has(module) || entries.has(path) || window.WmsWorkspace?.match(path) ||
            window.WmsWorkspace?.logisticsPage?.(path) || /^\/report\/view\/[a-z_]+$/.test(path) ||
            /^\/contract\/\d+\/project-bom(?:\/workbench)?$/.test(path);
    }

    // Only actual same-origin business pages, never a user-supplied redirect parameter.
    function address(raw) {
        if (!raw) return '';
        let url;
        try { url = new URL(raw, location.origin); } catch (_) { return ''; }
        if (url.origin !== location.origin || url.username || url.password ||
            !businessPage(url.pathname)) return '';
        for (const key of url.searchParams.keys()) {
            if (/token|signature|password|secret|^sig$/i.test(key)) return '';
        }
        url.searchParams.delete('embedded');
        return url.pathname + url.search + url.hash;
    }

    // Preserve the live caller for the desktop workspace. Reuse the tab
    // manager's open/activate logic, including its dirty-form and capacity guards.
    const tabs = window.WmsTabs;
    if (tabs?.getActiveFrame) {
        tabs.openFrom = function (url, title, sourceWindow) {
            const source = tabs.getActiveContext();
            const sourceFrame = tabs.getActiveFrame();
            if (!source || sourceFrame?.contentWindow !== sourceWindow) return;
            const origin = address(sourceWindow.location.href);
            const requested = address(url);
            const opened = tabs.open(url,title);
            function attach(ok) {
                if (ok !== false && address(sourceWindow.location.href) === origin)
                    attachCaller(source,sourceFrame,sourceWindow,origin,requested);
            }
            if (opened?.then) return opened.then(attach);
            attach(opened);
        };
        function attachCaller(source,sourceFrame,sourceWindow,origin,requested) {
            const dest = tabs.getActiveFrame();
            const detail = address(tabs.getActiveContext()?.url);
            const id = window.WmsWorkspace?.documentId?.(requested);
            if (!origin || !requested || !detail ||
                (requested !== detail && (!id || id !== window.WmsWorkspace.documentId(detail))) ||
                !dest || dest === sourceFrame || sourceFrame.wmsReturnSource?.url === detail) return;
            const caller = {
                detail, url: origin,
                activate() {
                    if (!sourceFrame.isConnected || sourceFrame.contentWindow !== sourceWindow ||
                        address(sourceWindow.location.href) !== origin) return false;
                    tabs.activate(source.key);
                    return true;
                }
            };
            if (address(dest.wmsReturn?.url) === detail) dest.wmsReturn.trail = [origin];
            dest.wmsReturnSource = caller;
            dest.contentWindow?.WmsDocumentBrowse?.setListSource?.(origin);
            const back = dest.contentDocument?.querySelector?.('#wmsDocumentPage a[data-wms-back]');
            if (back) back.hidden = false;
            const lookup = dest.contentDocument?.getElementById?.('wmsLookupPage');
            if (lookup) lookup.hidden = false;
        }
    }

    if (frame) {
        document.addEventListener('click', event => {
            const anchor = event.target.closest?.('a[data-document-origin]');
            if (!anchor || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
                event.shiftKey || event.altKey || !address(anchor.href) || !parent.WmsTabs?.openFrom) return;
            event.preventDefault();
            parent.WmsTabs.openFrom(anchor.getAttribute('href'), anchor.textContent.trim(), window);
        });
    }
    let current = address(location.href);
    if (!owner) return;
    if (!current) {
        if (frame) frame.wmsReturn = null;
        return;
    }
    const stored = history.state?.wmsReturn;
    // Standalone pages have no parent iframe. Accept a one-use handoff
    // only for this user's exact source and destination in the same tab.
    const handoffKey = 'wms.document.turn';
    let previous = frame?.wmsReturn;
    if (!frame) {
        try {
            const handoff = JSON.parse(sessionStorage.getItem(handoffKey) || 'null');
            sessionStorage.removeItem(handoffKey);
            if (handoff?.owner === owner && handoff.next === current &&
                handoff.url === address(document.referrer) && Array.isArray(handoff.trail)) {
                previous = {...handoff, trail:handoff.trail.map(address).filter(Boolean), switching:true};
            }
        } catch (_) { /* Storage unavailable. Keep the safe fallback. */ }
    }
    let source = address(document.referrer);
    let trail = [];
    if (stored?.owner === owner && stored.url === current) {
        trail = stored.trail;
    } else if (frame && !previous && source === address(parent.location.href)) {
        // The shell renders the same URL a second time in an iframe. Sidebar tabs
        // have no caller. A browser tab opened with noopener retains its referrer.
        const outer = parent.history?.state?.wmsReturn;
        if (outer?.owner === owner && outer.url === current) trail = outer.trail;
    } else if (source) {
        if (previous?.owner === owner && previous.url === source) trail = previous.trail;
        const index = trail.lastIndexOf(current);
        if (index >= 0) {
            trail = trail.slice(0, index);
        } else if (source !== current && !previous?.switching) {
            const from = new URL(source, location.origin);
            const to = location.pathname;
            // A save must not reopen the draft that was just posted. Editing a
            // document and landing on its detail is a single step in the trail.
            if ((from.searchParams.get('mode') === 'edit' && from.pathname === to) ||
                from.pathname === to + '/edit' || from.pathname === to + '/amend' ||
                (from.pathname.endsWith('/add') && from.searchParams.has('order_id') &&
                 to.endsWith('/' + from.searchParams.get('order_id')))) {
                source = '';
            }
            if (source && from.pathname !== to) trail = trail.concat(source).slice(-16);
        }
    }
    // An app tab opened from a list may navigate through edit, save and next
    // before the operator returns. Keep the caller even across these transitions.
    const originTab = frame?.wmsReturnSource;
    if (originTab?.detail === current && address(originTab.url)) trail = [address(originTab.url)];
    if (originTab && document.getElementById('wmsLookupPage')) document.getElementById('wmsLookupPage').hidden = false;
    const state = {owner, url:current, trail};
    history.replaceState({...history.state, wmsReturn:state}, '');
    if (frame) frame.wmsReturn = state;

    function target() {
        const caller = frame?.wmsReturnSource;
        if (caller?.detail === current) return address(caller.url);
        return address(trail[trail.length - 1]);
    }
    const selector = 'a[data-wms-back]';
    if (target()) {
        document.querySelectorAll(selector).forEach(function (link) {
            const label = link.lastChild;
            if (label?.nodeType === 3 && /返回|退货单列表/.test(label.textContent)) label.textContent = ' 返回';
        });
    }
    document.addEventListener('click', function (event) {
        if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
            event.altKey || event.shiftKey) return;
        const link = event.target.closest?.(selector);
        if (!link || link.hasAttribute('download')) return;
        const dest = target();
        if (!dest || dest === current) return;
        event.preventDefault();
        const caller = frame?.wmsReturnSource;
        if (caller && address(caller.url) === dest && caller.activate()) return;
        if (frame && parent.WmsTabs?.open && !parent.isMobileViewport?.()) {
            parent.WmsTabs.open(dest,'返回来源');
            return;
        }
        const url = new URL(dest, location.origin);
        if (frame || new URLSearchParams(location.search).get('embedded') === '1') {
            url.searchParams.set('embedded', '1');
        }
        location.assign(url.href);
    });

    // First/previous/next/last and document search replace the current detail.
    window.WmsDocumentReturn = {
        hasSource: () => !!target(),
        clearSource() {
            if (frame) frame.wmsReturnSource = null;
            state.trail = trail = [];
        },
        changed() {
            const next = address(location.href);
            if (!next) return;
            if (frame?.wmsReturnSource?.detail === current) frame.wmsReturnSource.detail = next;
            current = state.url = next;
            history.replaceState({...history.state,wmsReturn:state}, '');
        },
        switching(destination) {
            if (frame) {
                // A lookup from a blank form still has that form as its caller.
                state.switching = !/\/(add|new)$/.test(location.pathname);
            }
            else if (address(destination)) {
                try {
                    sessionStorage.setItem(handoffKey, JSON.stringify({...state, next:address(destination)}));
                } catch (_) { /* Use normal referrer handling. */ }
            }
        }
    };
})();
