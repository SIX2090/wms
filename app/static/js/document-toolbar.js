/* One toolbar per mounted sheet. Move the original controls so that callbacks,
 * disabled state, native form submission and server permissions stay together. */
(function () {
    'use strict';

    function popup(host, label, kind) {
        const details = document.createElement('details');
        details.className = 'wms-command-popup' + (kind === 'docMore' ? ' wms-document-more' : '');
        details.dataset[kind] = '';
        const toggle = document.createElement('summary');
        toggle.className = 'btn btn-sm btn-outline-secondary';
        toggle.textContent = label;
        const menu = document.createElement('div');
        menu.className = 'wms-document-more-items';
        details.append(toggle, menu);
        host.append(details);
        const listen = WmsSheet.listen;
        function close(focus) {
            if (!details.open) return;
            details.open = false;
            if (focus) toggle.focus({preventScroll:true});
        }
        function place() {
            if (!details.open) return;
            const rect = toggle.getBoundingClientRect();
            const w = document.documentElement.clientWidth;
            const h = document.documentElement.clientHeight;
            const below = h - rect.bottom - 12, above = rect.top - 12;
            const up = below < menu.scrollHeight && above > below;
            menu.style.maxHeight = Math.max(72, up ? above : below) + 'px';
            menu.style.left = Math.max(6, Math.min(w - menu.offsetWidth - 6, rect.left)) + 'px';
            menu.style.top = Math.max(6, Math.min(h - menu.offsetHeight - 6,
                up ? rect.top - menu.offsetHeight - 4 : rect.bottom + 4)) + 'px';
        }
        function open() {
            details.open = true;
            place();
        }
        toggle.addEventListener('click', event => {
            event.preventDefault();
            if (details.open) close(false);
            else open();
        });
        menu.addEventListener('click', event => {
            if (event.target.closest('button,a')) close(menu.contains(document.activeElement));
        });
        details.addEventListener('keydown', event => {
            if (event.key === 'Escape' && details.open) {
                event.preventDefault();
                event.stopPropagation();
                close(true);
            }
            if (event.target.closest('input,select,textarea,[contenteditable]')) return;
            if (!['ArrowDown','ArrowUp','Home','End'].includes(event.key)) return;
            event.preventDefault();
            if (!details.open) open();
            const items = [...menu.querySelectorAll('button:enabled,a[href],select:enabled')].filter(
                item => !item.closest('[hidden],.disabled,[aria-disabled=true]') && item.getClientRects().length);
            const index = items.indexOf(document.activeElement);
            const prev = event.key === 'ArrowUp';
            const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 :
                (index < 0 && prev ? items.length - 1 : (index + (prev ? -1 : 1) + items.length) % items.length);
            items[next]?.focus();
        });
        const leave = event => { if (details.open && !details.contains(event.target)) close(false); };
        listen(document,'pointerdown',leave,true);
        listen(document,'focusin',leave);
        listen(window,'scroll',place,true);
        listen(window,'resize',place);
        return {details, menu, toggle, close, place};
    }

    // A resize must never clone a command or infer that a hidden tab lacks one.
    function layoutRow(row, overflow, entries, reserve) {
        const width = row.clientWidth;
        if (!width) return;
        const {menu,details} = overflow;
        const active = document.activeElement;
        const cutoff = entries.filter(x => x.at > width);
        function fold(entry) {
            if (entry.el.parentNode !== menu) menu.prepend(entry.el);
        }
        for (const entry of entries) {
            if (entry.at <= width && entry.el.parentNode === menu) {
                const after = entries.find(other => other.rank > entry.rank && other.el.parentNode === row);
                row.insertBefore(entry.el,after?.el || reserve() || details);
            }
        }
        for (const entry of [...cutoff].reverse()) fold(entry);
        details.hidden = !menu.childElementCount;
        const candidates = entries.filter(x=>x.el.parentElement === row).reverse();
        while (candidates.length && row.scrollWidth > width + 1) {
            details.hidden = false;
            fold(candidates.shift());
        }
        if (details.hidden) overflow.close(false);
        else if (menu.contains(active) && !details.open) overflow.toggle.focus({preventScroll:true});
        overflow.place();
    }

    function collapseNavigation(nav) {
        const turns = [...nav.querySelectorAll('[data-turn]:not([data-turn=search])')];
        const group = popup(nav,'翻单','docTurns');
        const update = () => {
            const compact = nav.parentElement.clientWidth < 760;
            for (const button of turns) {
                if (compact && button.parentElement !== group.menu) group.menu.append(button);
                else if (!compact && button.parentElement !== nav) nav.insertBefore(button,group.details);
            }
            group.details.hidden = !compact;
            if (!compact) group.close(false);
        };
        update();
        return update;
    }

    function mount(page, body, bar, key, listUrl) {
        if (page.querySelector('#wmsDocumentActions')) return;
        const heading = page.querySelector('.wms-document-heading');
        const nav = page.querySelector('.wms-turn-bar');
        const actions = document.createElement('div');
        actions.id = 'wmsDocumentActions';
        const parent = bar && !bar.hidden ? bar : page;
        parent.append(actions);
        const groups = [];
        // A turn temporarily marks the two sheet roots inert. Never lift an
        // action out of a disabled subtree, a dialog or the hidden list behind a form.
        function eligible(node) {
            if (!node || node.closest('[hidden],.modal,dialog,[aria-hidden="true"],fieldset:disabled,[inert]:not(#wmsDocumentPage,#wmsDocumentBody)')) return false;
            return body.dataset.entry !== 'subcontract' || !body.contains(node) || !!node.closest('#addModal');
        }
        const take = (node, rank, at = 0) => {
            if (!eligible(node) || node.closest('.dropdown-menu,template')) return false;
            if (node.form && node.type === 'submit') {
                if (!node.form.id) return;
                node.setAttribute('form',node.form.id);
            }
            if (node.matches('button,a')) node.classList.add('btn');
            if (rank === 1) node.dataset.docPrimary = '';
            actions.append(node);
            if (at) groups.push({el:node,rank,at});
            return true;
        };

        let back = [...body.querySelectorAll('a[data-wms-back]')].find(eligible);
        if (!back) {
            back = document.createElement('a');
            back.dataset.wmsBack = '';
            back.href = listUrl;
        }
        back.classList.add('btn','btn-outline-secondary');
        back.setAttribute('aria-label','返回');
        back.replaceChildren('返回');
        // Direct entry has no caller. Never take it to a register by default.
        back.hidden = !window.WmsWorkspace?.source?.() && !window.WmsDocumentReturn?.hasSource?.();
        heading.prepend(back);

        const nativeNew = [...body.querySelectorAll('[data-doc-native-create]')].find(eligible);
        const create = page.querySelector('[data-doc-create]');
        const global = name => parent === bar ? bar.querySelector(':scope > [data-wms-action="'+name+'"]') : null;
        const globalAdd = global('add');
        if (nativeNew || globalAdd) create.hidden = true;
        take(nativeNew || globalAdd || create,0);
        const edit = page.querySelector('[data-doc-edit]');
        const primary = [...body.querySelectorAll(
            'button[data-wms-save-complete]:not([hidden]),button[data-wms-save]:not([hidden]),' +
            '[data-document-action="completeAdjustment"],[data-doc-submit]:not([hidden]),' +
            '.opening-doc [onclick="saveDocument()"]:not([hidden]),#saveBtn:not([hidden]),' +
            '[data-entry="subcontract"] #addModal #submitAdd')].find(eligible);
        take(primary || global('save') || edit,1);
        if (primary) take(edit,3,760);
        take(body.querySelector('[data-wms-save-new],[data-wms-save-and-new],[data-doc-continue],#saveNewBtn'),2,680);
        take(body.querySelector('[onclick="completeDocument()"]:not([hidden])'),3,680);
        take(page.querySelector('[data-doc-view]'),3,540);
        take(global('print'),4,940);
        const settings = page.querySelector('[data-wms-sheet-field-settings]');
        take(settings,5);
        const more = popup(actions,'更多操作','docMore');
        function extra(node, danger) {
            if (!eligible(node) || node.closest('.dropdown-menu')) return;
            if (node.matches('a,button')) node.classList.add('btn');
            if (danger) node.dataset.docDanger = '';
            more.menu.append(node);
        }
        if (['in_order','out_order'].includes(key) && page.dataset.mode !== '查看' &&
            body.querySelector('#materialTable input.material-code:not(:disabled):not([readonly])')) {
            const jump = document.createElement('button');
            jump.type = 'button';
            jump.className = 'btn btn-sm btn-outline-primary wms-document-lines-jump';
            jump.textContent = '录入明细';
            jump.addEventListener('click', () => {
                const code = Array.from(body.querySelectorAll('#materialTable input.material-code:not(:disabled):not([readonly])'))
                    .find(input => input.getClientRects().length > 0);
                const qty = code?.value.trim() ? code.closest('tr')?.querySelector('input.material-qty:not(:disabled):not([readonly])') : null;
                const target = qty?.getClientRects().length ? qty : code;
                if (!target) return;
                target.style.scrollMarginTop = (page.offsetHeight + 12) + 'px';
                target.scrollIntoView({block:'start',inline:'nearest'});
                target.focus({preventScroll:true});
            });
            extra(jump);
        }

        if (window.WmsWorkspace && window.WmsDocumentBrowse?.lookup) {
            const batch = document.createElement('button');
            batch.type = 'button';
            batch.className = 'btn btn-sm btn-outline-secondary';
            batch.textContent = '批量操作';
            batch.addEventListener('click', () => window.WmsWorkspace.open(window.WmsDocumentBrowse.lookup()));
            extra(batch);
        }
        for (const name of ['settings','import','export','template','share']) extra(global(name));
        extra(global('delete'),true);
        const place = (node, rank, at) => {
            if (take(node, rank, at)) actions.insertBefore(node,
                actions.querySelector(':scope > [data-wms-sheet-field-settings]') || more.details);
        };
        const tool = body.querySelector('.other-order-toolbar,.opening-doc .toolbar-left');
        if (tool) {
            for (const item of tool.querySelectorAll('.tool-btn')) {
                if (item.dataset.action === 'print' || item.getAttribute('onclick')?.startsWith('print')) {
                    place(item,4,940);
                } else extra(item,item.matches('[data-action=delete],[onclick*="delete" i],[onclick*="clear" i]'));
            }
            const note = tool.querySelector('.small.text-muted');
            if (note) actions.append(note);
        }
        for (const node of body.querySelectorAll(
            '.wms-action-bar > *, .doc-header > div > *, .adjust-header > div > *, ' +
            '[data-wms-document-print]:not(td *),[data-doc-secondary]')) {
            if (!eligible(node) || node.closest('td,.dropdown-menu') || node.matches('[data-wms-back]')) continue;
            if (node.matches('.wms-more-dropdown')) {
                const list = node.querySelector(':scope > ul.dropdown-menu');
                if (list && list.querySelector('button:not([hidden]),a[href],form')) {
                    list.className = 'wms-command-list';
                    more.menu.append(list);
                }
                node.hidden = true;
            } else if (node.matches('[data-wms-document-print]')) place(node,4,940);
            else if (node.matches('[onclick*="revert" i],[onclick*="delete" i]')) extra(node,true);
            else if (node.matches('button,a.btn')) place(node,3,680);
        }
        // Keep the quotation handler and its warehouse/contract fields together.
        const quote = body.querySelector('#sales-quote-actions');
        if (quote?.querySelector('button,a')) extra(quote);
        extra(body.querySelector('.opening-doc [onclick="deleteCurrentDoc()"]'),true);
        // Keep the most common controls adjacent. A resize restores their original order.
        for (const print of groups.filter(x=>x.rank===4)) actions.insertBefore(print.el,
            actions.querySelector(':scope > [data-wms-sheet-field-settings]') || more.details);
        const note = body.querySelector('[data-wms-save-note]') || actions.querySelector('[data-wms-save-note]');
        if (eligible(note)) actions.append(note);
        for (const node of body.querySelectorAll('.page-header,.doc-header,.adjust-header,.other-order-toolbar,.opening-toolbar,.wms-action-bar')) {
            if (!node.querySelector('input:not([type=hidden]),select,textarea,button:not([hidden]):not([hidden] *),a[href]:not([hidden]):not([hidden] *),[role=button]') &&
                !node.querySelector('.alert,.badge:not(h2 *)')) node.classList.add('wms-screen-duplicate-heading');
        }
        if (bar) bar.querySelectorAll(':scope > .cb-actionbar-divider').forEach(node=>node.remove());
        groups.sort((a,b)=>a.rank-b.rank);
        const findSettings = () => actions.querySelector('[data-wms-sheet-field-settings]');
        const updateNav = collapseNavigation(nav);
        const rows = [];
        for (const row of body.querySelectorAll('.tplus-toolbar,.doc-toolbar,.adjust-toolbar,.opening-doc .line-toolbar')) {
            if (!eligible(row)) continue;
            const buttons = [...row.querySelectorAll(':scope > :is(button,select):not([hidden])')];
            if (!buttons.length) continue;
            row.dataset.docLines = '';
            if (buttons.length <= 2) continue;
            const menu = popup(row,'明细工具','docTools');
            const movable = buttons.slice(1).map((el,index) => ({el,rank:index,at:[355,540,680,760,940][index] || Infinity}));
            rows.push(() => layoutRow(row,menu,movable,()=>null));
        }
        function update() {
            updateNav();
            layoutRow(actions,more,groups,findSettings);
            for (const change of rows) change();
        }
        const observer = new ResizeObserver(update);
        observer.observe(page);
        observer.observe(actions);
        WmsSheet.signal.addEventListener('abort',()=>observer.disconnect(),{once:true});
        update();
    }

    window.WmsDocumentToolbar = {mount};
})();
