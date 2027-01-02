/* Each desktop tab owns its own live sheet or lookup and its navigation history. */
(function () {
    'use strict';
    const regular = /^\/(adjustment|after_sale_out|bom|check|in_order|opening_stock|out_order|purchase_order|purchase_request|requisition|sales|transfer|work_order)(?:\/(add|\d+)(\/edit)?)?$/;
    const aliases = {inventory_check:'check', production_requisition:'requisition',
        other_in_order:'in_order', other_out_order:'out_order', 'sales/returns':'in_order',
        'sales/quotes':'sales_quote', 'sales/shipments':'sales_shipment',
        'subcontract/issue':'subcontract_issue', 'subcontract/receive':'subcontract_receive'};
    // 寄件、查件和企业运单各保留自己的桌面标签，页内检索仍使用原工作区。
    function logisticsPage(raw) {
        if (!raw) return '';
        let url;
        try { url = new URL(raw, location.origin); } catch (_) { return ''; }
        if (url.origin !== location.origin || url.username || url.password) return '';
        if (url.pathname === '/sales/shipments/hll') return 'hll';
        const route = /^\/sales\/shipments\/(?:\d+\/)?kye\/(booking|track|enterprise)$/.exec(url.pathname);
        return route ? route[1] : '';
    }
    function match(raw) {
        if (!raw) return null;
        let url;
        try { url = new URL(raw, location.origin); } catch (_) { return null; }
        if (url.origin !== location.origin || url.username || url.password ||
            [...url.searchParams.keys()].some(k => /token|signature|password|secret|^sig$|^export$|^download$/i.test(k))) return null;
        const path = url.pathname;
        const parts = regular.exec(path);
        if (parts) {
            if (parts[3] && (parts[2] === 'add' || !['sales','after_sale_out','purchase_order','purchase_request'].includes(parts[1]))) return null;
            return parts[1];
        }
        if (path === '/opening_stock/list') return 'opening_stock';
        if (path === '/sales/returns/new') return 'in_order';
        if (path === '/sales/outbound' || path === '/sales/outbound_selection') return 'out_order';
        if (/^\/sales\/shipments\/(?:\d+\/)?kye\/booking$/.test(path) || path === '/sales/shipments/kye/track') return 'sales_shipment';
        if (/^\/contract\/\d+\/project-bom(?:\/workbench)?$/.test(path)) return 'project_bom';
        const other = /^\/(inventory_check|production_requisition|other_in_order|other_out_order)(?:\/add)?$/.exec(path) ||
            /^\/(sales\/quotes|sales\/shipments)(?:\/(?:new|\d+))?$/.exec(path) ||
            /^\/(mrp|subcontract(?:[_/](?:issue|receive))?)(?:\/\d+)?$/.exec(path);
        return other ? aliases[other[1]] || other[1] : null;
    }

    // Identity is for deduplication only. Always navigate with the complete original URL.
    function documentId(raw) {
        const family = match(raw);
        if (!family || logisticsPage(raw)) return '';
        const url = new URL(raw,location.origin);
        // A contract can have several independent work orders and historical revisions.
        if (family === 'project_bom') {
            const work = url.searchParams.get('work_order') || '';
            const revision = url.pathname.endsWith('/workbench') ? '' : url.searchParams.get('version') || '';
            return [family,url.pathname,work,revision].join(':');
        }
        let id = /\/(\d+)(?:\/edit)?$/.exec(url.pathname)?.[1];
        if (!id && /^\/(?:(?:other_)?(?:in|out)_order\/add|sales\/returns\/new)$/.test(url.pathname) &&
                url.searchParams.get('review') !== '1') id = url.searchParams.get('order_id');
        return id && /^\d+$/.test(id) ? family + ':' + id.replace(/^0+(?=\d)/,'') : '';
    }
    function isEntry(raw) {
        const url = new URL(raw,location.origin);
        return !documentId(raw) && !!match(raw) && !logisticsPage(raw) &&
            (/\/(?:add|new)$/.test(url.pathname) && url.searchParams.get('review') !== '1' ||
             /^\/(?:inventory_check|production_requisition)$/.test(url.pathname) ||
             /^\/subcontract(?:[_/](?:issue|receive))?$/.test(url.pathname) && url.searchParams.get('mode') === 'new');
    }
    function blankGroup(raw) {
        if (!isEntry(raw)) return '';
        const family = match(raw);
        if (!family) return '';
        const url = new URL(raw, location.origin);
        if (family === 'in_order') {
            if (url.pathname === '/other_in_order/add') return 'in_order:other_in';
            if (url.pathname === '/sales/returns/new') return 'in_order:sales_return';
            const t = (url.searchParams.get('type') || 'purchase_in').toLowerCase();
            if (t === 'product' || t === 'product_in') return 'in_order:product_in';
            if (t === 'other_in') return 'in_order:other_in';
            if (t === 'sales_return' || t === 'return') return 'in_order:sales_return';
            return 'in_order:purchase_in';
        }
        if (family === 'out_order') {
            if (url.pathname === '/other_out_order/add') return 'out_order:other_out';
            const t = (url.searchParams.get('type') || 'requisition').toLowerCase();
            if (t === 'other_out') return 'out_order:other_out';
            if (t === 'sale' || t === 'sales') return 'out_order:sale';
            if (t === 'purchase_return' || t === 'return_out') return 'out_order:purchase_return';
            return 'out_order:requisition';
        }
        return family;
    }
    function desktopTabs() {
        return window.frameElement && window.parent.WmsTabs?.open && !window.parent.isMobileViewport?.() ?
            window.parent.WmsTabs : null;
    }
    function openLinked(raw, title) {
        const tabs = desktopTabs();
        if (!tabs || !match(raw)) return false;
        const url = new URL(raw,location.origin);
        const target = url.pathname + url.search + url.hash;
        if (tabs.openFrom) tabs.openFrom(target,title,window);
        else tabs.open(target,title);
        return true;
    }

    // Canonical business identity for re-entry only. Never use this as the click target.
    function menuUrl(raw) {
        const url = new URL(raw, location.origin);
        if (url.hash) return raw;
        if (url.pathname === '/subcontract' && url.search === '?mode=new') return '/subcontract';
        if (['/sales/quotes/new','/sales/shipments/new'].includes(url.pathname) && !url.search)
            return url.pathname.slice(0,-4);
        if (url.pathname === '/sales/returns/new') return '/in_order?type=sales_return';
        if (url.pathname === '/out_order/add' && !url.search) return '/out_order?type=requisition';
        if (url.pathname === '/in_order/add' && !url.search) return '/in_order?type=purchase_in';
        const list = url.pathname.replace(/\/add$/, '');
        if (list === '/in_order' && url.searchParams.get('type') === 'product') {
            url.searchParams.set('type','product_in');
        }
        return list + url.search;
    }

    // A sidebar action is distinct from a search, a document URL or a linked task.
    // Use the mounted sheet's kind, never the detail URL's (possibly stale) type.
    const movements = {
        in_order:{purchase_in:'采购入库', product_in:'产品入库', other_in:'其他入库', sales_return:'销售退货入库'},
        out_order:{requisition:'领料单', other_out:'其他出库', sale:'销售出库', purchase_return:'采购退货出库'}
    };
    function keepsMenu(raw) {
        const sheet = document.getElementById('wmsDocumentPage');
        const key = window.WmsDocumentBrowse?.key;
        if (!sheet || !key || match(raw) !== key) return false;
        const url = new URL(menuUrl(raw),location.origin);
        if (url.hash || [...url.searchParams.keys()].some(name=>name !== 'type')) return false;
        if (!movements[key]) {
            const list = {sales_quote:'/sales/quotes', sales_shipment:'/sales/shipments'}[key] || '/' + key;
            const legacy = key === 'opening_stock' && url.pathname === '/opening_stock/list';
            return !url.search && (url.pathname === list || legacy) && !location.pathname.includes('/kye/');
        }
        let kind = sheet.dataset.kind || document.querySelector('#materialTable,#itemTable')?.dataset.businessType ||
            document.querySelector('[name="business_type"]')?.value;
        if (['Android扫码出库','生产出库','requisition'].includes(kind)) kind = '领料单';
        // The sales sidebar starts at order selection. Explicit selection is not a menu intent.
        if (key === 'out_order' && url.pathname === '/sales/outbound_selection')
            return !url.search && kind === movements.out_order.sale;
        const other = url.pathname === '/other_' + key;
        const type = other ? (key === 'in_order' ? 'other_in' : 'other_out') : url.searchParams.get('type');
        return !!kind && (other || url.pathname === '/' + key) && movements[key][type] === kind;
    }

    const trail = [];
    const active = () => document.getElementById('wmsDocumentPage') || document.getElementById('wmsLookupPage');
    // Remember coordinates, never field values or a copy of the sheet.
    const quantityEditor = 'tbody td[data-column-key="quantity"] input[type="number"],tbody input.material-qty';
    // Reopening the current menu must not move the caret, commit a partial
    // number on blur, or rerun a lookup by blurring then focusing its input.
    // Flatpickr's visible date picker is readonly to prevent manual typing.
    // Keep focus only for the live picker's display field, never for a locked source date.
    function menuEditorEnabled(field) {
        if (!field || field.disabled) return false;
        if (!field.readOnly) return true;
        const source = field.previousElementSibling;
        return source?._flatpickr?.altInput === field && !source.readOnly && !source.disabled;
    }
    function editingSheet(doc) {
        const field = doc.activeElement;
        if (!doc.hasFocus() || !menuEditorEnabled(field)) return false;
        if (field.matches(quantityEditor)) return true;
        return field.closest('#wmsDocumentBody:not([inert])') &&
            (field.isContentEditable || field.matches('textarea,select') ||
             (field.matches('input') && ['text','number','search','tel','email','url','date','time','datetime-local'].includes(field.type)));
    }
    function repeatsMenu(link, doc) {
        const href = link.getAttribute('href');
        if (!match(href) || link.hasAttribute('data-document-lookup')) return false;
        if (!link.hasAttribute('data-document-new')) {
            return doc.defaultView.WmsWorkspace?.keepsMenu(href);
        }
        // An explicit new order is a different action from opening its list.
        // Only the exact active new form is a repeat. Keep source and edit parameters.
        if (!doc.getElementById('wmsDocumentPage')) return false;
        const current = new URL(doc.location.href);
        current.searchParams.delete('embedded');
        return current.href === new URL(href, location.origin).href;
    }
    if (window === window.top) document.addEventListener('mousedown', event => {
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        // 桌面多标签模式下点击左侧业务菜单允许新开独立空白单，不再阻断点击。
        if (!window.isMobileViewport?.()) return;
        const menu = event.target.closest?.('#mobileMenuToggle,.sidebar .module-toggle,.sidebar .flyout-link,.sidebar .menu-multi-open');
        if (!menu || event.target.closest('.menu-link-open-btn')) return;
        const frame = window.WmsTabs?.getActiveFrame?.();
        const doc = frame?.contentDocument || document;
        if (!editingSheet(doc)) return;
        if (doc === document && menu.id === 'mobileMenuToggle') {
            event.preventDefault();
            return;
        }
        const links = menu.matches('.module-toggle')
            ? menu.closest('.module-menu')?.querySelectorAll('a[href]') || [] : [menu];
        for (const link of links) {
            if (repeatsMenu(link, doc)) {
                event.preventDefault();
                return;
            }
        }
    }, true);

    let lastCell, lastField, restoringFocus = false;
    function refocus() {
        // Only a same-kind menu in the foreground reaches this point. Do not
        // refocus lookup controls: their focus handlers issue new requests.
        if (lastField?.isConnected && lastField.closest('#wmsDocumentBody:not([inert])') &&
                menuEditorEnabled(lastField) && lastField.getClientRects().length) {
            restoringFocus = true;
            try { lastField.focus({preventScroll:true}); }
            finally { restoringFocus = false; }
        } else if (window.WmsDocumentBrowse?.key === 'opening_stock') window.focus();
    }
    function trackCell(event) {
        if (event.type === 'focusin') {
            const target = event.target;
            const inSheet = target?.closest?.('#wmsDocumentBody');
            const isLookup = target?.closest?.('[data-document-lookup], .document-lookup-box');
            const selector = 'input:not([type=hidden]),textarea,select,[contenteditable=true]';
            lastField = (inSheet && !isLookup && target.matches?.(selector)) ? target : null;
        }
        const cell = event.target.closest?.('tbody td');
        if (cell && cell.closest('#wmsLookupBody,#wmsDocumentBody')) lastCell = event.target;
    }
    document.addEventListener('focusin',trackCell,true);
    document.addEventListener('pointerdown',trackCell,true);
    const focusable = 'input:not([type=hidden]),select,textarea,button,a[href],[contenteditable]';
    function cellPosition(scope) {
        if (!lastCell || !scope.contains(lastCell)) return;
        const cell = lastCell.closest('td');
        if (!cell) return;
        const row = cell.parentElement;
        return {table:[...scope.querySelectorAll('table')].indexOf(row.closest('table')),
            row:row.rowIndex, column:cell.cellIndex,
            control:[...cell.querySelectorAll(focusable)].indexOf(lastCell.closest(focusable))};
    }
    function snapshot() {
        const scope = document.getElementById('wmsLookupBody') || document.getElementById('wmsDocumentBody');
        return {url:location.pathname + location.search + location.hash, x:window.scrollX, y:window.scrollY,
            cell:cellPosition(scope),
            focus:document.activeElement?.closest?.('tbody a[href]')?.href,
            expanded:[...scope.querySelectorAll('details[open],.collapse.show')].map(el=>el.id).filter(Boolean),
            offsets:[...scope.querySelectorAll('.table-responsive,.table-responsive-wrapper,.card-body')].map(el=>[el.scrollLeft,el.scrollTop]),
            outer:document.querySelector('.main-content,.embedded-content')?.scrollTop};
    }
    function restore(point) {
        const scope = document.getElementById('wmsLookupBody') || document.getElementById('wmsDocumentBody');
        for (const id of point.expanded) {
            const el = document.getElementById(id);
            if (el && scope.contains(el)) {
                if (el.tagName === 'DETAILS') el.open = true;
                else window.bootstrap?.Collapse.getOrCreateInstance(el,{toggle:false}).show();
            }
        }
        const link = [...scope.querySelectorAll('a[href]')].find(el=>el.href === point.focus);
        const pos = point.cell;
        const cell = pos && scope.querySelectorAll('table')[pos.table]?.rows[pos.row]?.cells[pos.column];
        const target = link || cell?.querySelectorAll(focusable)[pos?.control] || cell;
        if (target) {
            target.closest('tr')?.classList.add('table-active');
            if (target === cell) target.tabIndex = -1;
            target.focus({preventScroll:true});
        }
        scope.querySelectorAll('.table-responsive,.table-responsive-wrapper,.card-body').forEach((el,i)=>{
            if (point.offsets[i]) el.scrollTo(...point.offsets[i]);
        });
        const outer = document.querySelector('.main-content,.embedded-content');
        if (outer) outer.scrollTop = point.outer || 0;
        window.scrollTo(point.x,point.y);
    }

    // Only a live turn from an authorised creation form establishes a blank
    // endpoint. A saved detail or a copied nav_new URL has no such capability.
    let blankOrigin = null;
    let loading = false;
    function sheetIdentity() {
        const page = active();
        return page && [page.dataset.sheetOwner,page.dataset.role,location.pathname + location.search].join('|');
    }
    function rememberTrail(resume, browse) {
        const clean = point => ({...point,focus:match(point.focus) ? point.focus : undefined});
        const points = trail.filter(point => match(point.url)).map(clean);
        const sheets = {identity:sheetIdentity(),points};
        // Only a policy reload during a live browse may carry this one-shot origin.
        // Never derive it from nav_new, persist it across manual reloads or copy it into URLs.
        if (browse) sheets.browse = browse;
        if (resume && match(resume.url)) sheets.resume = clean(resume);
        history.replaceState({...history.state,wmsSheets:sheets},'');
    }
    const saved = window.history?.state?.wmsSheets;
    if (saved && saved.identity === sheetIdentity() && Array.isArray(saved.points)) {
        for (const point of saved.points.slice(-32)) {
            if (match(point?.url) && Array.isArray(point.expanded) && Array.isArray(point.offsets)) trail.push(point);
        }
        const lookup = document.getElementById('wmsLookupPage');
        if (lookup) lookup.hidden = !trail.length;
        if (saved.browse) {
            blankOrigin = saved.browse;
            rememberTrail();
        }
        const point = saved.resume;
        if (point && point.url === location.pathname + location.search + location.hash &&
            Array.isArray(point.expanded) && Array.isArray(point.offsets)) {
            rememberTrail();
            window.addEventListener('pageshow',()=>restore(point),{once:true});
        }
    }
    async function turn(url, key, beforeCommit, how) {
        if (loading) return;
        const tabs = desktopTabs();
        const id = documentId(url);
        if (tabs && id && tabs.activateOther?.(url,window.frameElement)) return;
        loading = true;
        const point = snapshot();
        const previousTrail = trail.slice();
        const previousOrigin = blankOrigin;
        const previous = trail.at(-1);
        let reloading = false;
        const origin = how === 'browse' ? window.WmsDocumentBrowse?.browseOrigin() : null;
        if (tabs && id) window.frameElement.wmsTurningTo = id;
        try {
            await window.WmsSheet.turn(url,key,()=>{
                beforeCommit();
                blankOrigin = origin;
                if (how === 'back') trail.pop();
                else if (how === 'follow' && point.url !== url) {
                    trail.push(point);
                    if (trail.length > 32) trail.shift();
                }
                else if (how === 'menu') {
                    trail.length = 0;
                }
            },()=>{
                if (how === 'menu') window.WmsDocumentReturn?.clearSource?.();
                rememberTrail(how === 'back' ? previous : null, origin);
                reloading = true;
            });
            if (reloading) return;
            lastCell = lastField = null;
            if (how === 'menu') window.WmsDocumentReturn?.clearSource?.();
            rememberTrail();
            const lookup = document.getElementById('wmsLookupPage');
            if (lookup) lookup.hidden = !trail.length;
            if (how === 'back' && previous) restore(previous);
        } catch (error) {
            trail.splice(0,trail.length,...previousTrail);
            blankOrigin = previousOrigin;
            throw error;
        } finally {
            loading = reloading;
            if (tabs && id && !reloading) delete window.frameElement?.wmsTurningTo;
        }
    }

    function open(raw, how='follow') {
        const dest = how === 'back' && trail.length ? trail.at(-1).url : raw;
        const key = match(dest);
        const source = logisticsPage(location.href);
        const next = logisticsPage(dest);
        if (how === 'follow' && !next && key &&
            ((documentId(dest) && documentId(dest) !== documentId(location.href)) ||
             isEntry(dest) || key === 'project_bom') && openLinked(dest,'单据')) return true;
        if (source !== next && (key || (source && ['enterprise', 'hll'].includes(next))) &&
            window.frameElement && window.parent.WmsTabs?.open && !window.parent.isMobileViewport?.()) {
            const url = new URL(dest, location.origin);
            const title = {hll:'货拉拉企业运单',booking:'寄件',track:'查件',enterprise:'跨越企业运单'}[next] || '发货信息';
            window.parent.WmsTabs.open(url.pathname + url.search + url.hash, title);
            return true;
        }
        if (!key || !active() || !window.WmsSheet) return false;
        if (loading || window.WmsSheet.writing || window.WmsDocumentBrowse?.isBusy?.()) {
            showToast('请等待当前操作完成','warning');
            return true;
        }
        const url = new URL(dest,location.origin);
        if (url.pathname === '/in_order/add' && ['sales_return','return'].includes(url.searchParams.get('type'))) {
            url.pathname = '/sales/returns/new';
            url.searchParams.delete('type');
        }
        const target = url.pathname + url.search + url.hash;
        if (window.WmsDocumentBrowse?.navigate) {
            window.WmsDocumentBrowse.navigate(target,how);
            return true;
        }
        const run = async () => {
            const page = active();
            page.inert = true;
            const address = preserveEmbeddedUrl(target);
            try { await turn(window.WmsMobileUrl?.(address) || address,key,()=>{},how); }
            catch (error) { showToast(error.message || '无法打开单据','danger'); }
            finally { if (!window.WmsSheet?.replacing) page.inert = false; }
        };
        if (window.WmsLookupGuard?.busy()) showToast('请等待当前操作完成','warning');
        else if (window.WmsLookupGuard?.dirty()) {
            showConfirm('有未保存的修改，确认放弃后离开？',{title:'切换单据',okText:'放弃修改'}).then(ok=>{if(ok) run();});
        } else run();
        return true;
    }

    window.WmsWorkspace = {match,logisticsPage,menuUrl,keepsMenu,refocus,isRestoringFocus:()=>restoringFocus,
        documentId,isEntry,blankGroup,openLinked,open,turn,blankOrigin:()=>blankOrigin,source:()=>trail.at(-1)?.url};
    if (document.querySelector?.('#wmsLookupBody [data-wms-field-settings-adapter-only]')) {
        document.body.setAttribute('data-wms-field-settings-adapter-only','');
    }
    // The shell builds the initial trail once. On a sheet turn reuse the
    // active menu's business type, even when two types share the same URL.
    document.addEventListener('wms:sheet-changed', () => {
        const nav = document.getElementById('wmsBreadcrumb');
        const list = document.getElementById('wmsBreadcrumbList');
        if (!nav || !list) return;
        window.WmsTabs.updateActiveMenu(document.getElementById('wmsDocumentMenu')?.content || location.href);
        const link = document.querySelector('.sidebar .flyout-link.active');
        const section = link?.closest('.module-flyout')?.querySelector('.flyout-title')?.textContent.trim();
        list.replaceChildren();
        nav.hidden = !link;
        if (!link) return;
        for (const title of ['首页',section,document.title].filter(Boolean)) {
            const item = document.createElement('li');
            item.className = 'breadcrumb-item';
            if (!list.children.length) {
                const home = document.createElement('a');
                home.href = '/';
                home.textContent = title;
                item.append(home);
            } else item.textContent = title;
            list.append(item);
        }
        list.lastElementChild.classList.add('active');
        list.lastElementChild.setAttribute('aria-current','page');
    });
    // Some older success callbacks assign a URL directly, and filters can
    // submit via form.submit(). Keep these same-origin reads in the workspace.
    window.navigation?.addEventListener('navigate',event=>{
        if (!active() || !event.cancelable || !event.canIntercept || event.hashChange || event.destination.sameDocument ||
            event.downloadRequest != null || event.formData || event.navigationType === 'traverse' ||
            (event.navigationType === 'reload' && event.userInitiated) || loading ||
            window.WmsDocumentBrowse?.isBusy?.() || window.WmsSheet?.writing) return;
        const url = new URL(event.destination.url);
        if (!match(url.href)) return;
        // 空白新单保存成功后通过 location.href 跳往同模块真实单号时，原位转换当前标签身份，不留僵尸新单。
        const sameFamilySave = isEntry(location.href) && !!documentId(url.href) && match(url.href) === match(location.href);
        if (open(url.href, (url.pathname === location.pathname || sameFamilySave) ? 'replace' : 'follow')) event.preventDefault();
    });
    document.addEventListener('click',event=>{
        if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
        if (event.target.closest?.('[data-lookup-back]')) {
            if (!trail.length && window.frameElement?.wmsReturnSource?.activate()) return;
            open(null,'back');
            return;
        }
        const link = event.target.closest?.('a[href]');
        // Narrow layouts show the sheet directly, without the desktop tab dispatcher.
        // 仅在手机端当前本就是同类型空白新单且正在编辑时保留原页；已完成/历史单点击开单菜单应正常进入新增页。
        if (window === window.top && link?.matches('.sidebar .flyout-link') &&
                !link.target && document.body.classList.contains('mobile-sidebar-open') &&
                !documentId(location.href) && repeatsMenu(link, document)) {
            event.preventDefault();
            window.closeMobileSidebar();
            refocus();
            return;
        }
        if (!link || link.hasAttribute('download') || link.hasAttribute('data-mobile-desktop') ||
            link.hasAttribute('data-bs-toggle') ||
            link.getAttribute('href').startsWith('#') || link.closest('#appSidebar,.sidebar')) return;
        const back = link.hasAttribute('data-wms-back');
        if (back && !trail.length && window.WmsDocumentReturn?.hasSource?.()) return;
        const url = new URL(link.href,location.origin);
        if (link.hasAttribute('data-sheet-edit')) url.searchParams.set('mode','edit');
        if (!active() && !back && match(url.href) && window.frameElement && window.parent.WmsTabs?.openFrom) {
            event.preventDefault();
            event.stopImmediatePropagation();
            window.parent.WmsTabs.openFrom(url.pathname + url.search + url.hash,link.textContent.trim(),window);
            return;
        }
        const how = back ? 'back' : match(url.href) === 'project_bom' ? 'follow' : link.closest('.pagination') ||
            (document.getElementById('wmsLookupPage') && url.pathname === location.pathname &&
            url.searchParams.get('mode') !== 'new') ? 'replace' : 'follow';
        if (open(url.href,how)) {
            event.preventDefault();
            event.stopImmediatePropagation();
        }
    },true);
    document.addEventListener('submit',event=>{
        const form = event.target;
        if (event.defaultPrevented || form.method !== 'get' || !form.closest('#wmsLookupBody,#wmsDocumentBody') ||
            !form.hasAttribute('method') || form.target === '_blank' || !match(form.action)) return;
        const target = new URL(form.action);
        target.search = new URLSearchParams(new FormData(form,event.submitter));
        if (open(target.href,'replace')) event.preventDefault();
    });
})();
