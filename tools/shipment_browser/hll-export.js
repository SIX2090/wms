// Run on the official order-list page only. No storage, credentials or private API calls.
(function startExport(scope, start, end, queryOnly, companyVerified, browserSync, relay) {
    'use strict';
    const isOrderListUrl = raw => typeof raw === 'string' &&
        /^https:\/\/bfe-epc-web-v\.huolala\.cn\/(?:\?[^#]*)?#\/order-center\/order-list(?:\?[^#]*)?$/.test(raw);
    if (window.wmsHllTask || !isOrderListUrl(location.href)) return false;
    const task = window.wmsHllTask = {message:'正在查询订单', code:'query_failed'};
    // Report only fixed stages. A failed final read must never expose portal text.
    function queryStep(name) {
        if (queryOnly && task.queryStep !== 'verify') task.queryStep = name;
    }
    const orderPage = location.href;
    let leftPage = false;
    function leave() { leftPage = true; }
    window.addEventListener('hashchange', leave, {once:true});
    if (relay) task.dispose = () => {
        observer?.disconnect();
        window.removeEventListener('hashchange', leave);
        leave();
    };
    const currentTask = () => !leftPage && location.href === orderPage && window.wmsHllTask === task;
    // Only our own fixed messages may leave the portal. A browser exception
    // can contain a private download address or a fragment of the page.
    class CheckFailed extends Error {}
    const all = (selector, parent=document) => Array.from(parent.querySelectorAll(selector)).filter(e => e.getClientRects().length);
    const text = e => e.innerText.trim();
    const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
    function check(ok, message='未能确认网页内容，请改用文件导入。', code=task.code) {
        if (!ok) {
            task.code = code;
            throw new CheckFailed(message);
        }
    }
    function only(items) {
        check(items.length === 1);
        return items[0];
    }
    function button(label, parent) {
        return all('button', parent).find(e => text(e) === label && !e.disabled);
    }
    async function wait(read, ms=15000) {
        const until = Date.now() + ms;
        while (Date.now() < until) {
            const value = read();
            if (value) return value;
            await delay(180);
        }
        throw new CheckFailed('页面响应超时，请核对导出记录。');
    }
    // The portal can retain the modal in the DOM after the exit animation.
    const shown = e => e.checkVisibility?.({checkVisibilityCSS:true, visibilityProperty:true}) !== false;
    const dialogs = () => all('[role=dialog]').filter(shown);
    const dialog = () => dialogs().find(e => text(e).includes('导出记录') &&
        text(e).includes('导出时间') && text(e).includes('状态'));
    const warning = () => all('.ant-message-error,.ant-message-warning,.ant-alert-error,.ant-alert-warning,' +
        '.ant-notification-notice-error,.ant-notification-notice-warning,' +
        '.ant-notification-notice-icon-error,.ant-notification-notice-icon-warning').length > 0;
    let observer, warned = false;
    function orderLoading(table) {
        const area = table.closest('.ant-spin-nested-loading,.ant-table-wrapper');
        return area && all('.ant-spin-spinning', area).length > 0;
    }
    function ready() {
        if (!queryOnly && !browserSync) return !all('.ant-spin-spinning').length;
        check(currentTask());
        if (warned || warning()) {
            queryStep('refresh');
            throw new CheckFailed();
        }
        return !orderLoading(orderTable()) && (!browserSync || !all('.ant-spin-spinning').length);
    }
    const dates = () => all('input', document.querySelector('#useCarTimeRange').closest('.ant-picker-range'));
    function press(e) {
        check(e && !e.disabled);
        e.dispatchEvent(new MouseEvent('mousedown', {bubbles:true}));
        e.dispatchEvent(new MouseEvent('mouseup', {bubbles:true}));
        e.click();
    }
    async function choose(day) {
        for (let step=0; step<125; step++) {
            const panels = await wait(() => all('.ant-picker-content').length && all('.ant-picker-content'));
            const cell = all('td.ant-picker-cell-in-view[title="' + day + '"]')[0];
            if (cell) {
                check(!cell.classList.contains('ant-picker-cell-disabled'), '平台不允许所选日期，请缩短时间范围。');
                press(cell);
                await delay(300);
                return;
            }
            const first = panels[0].querySelector('td.ant-picker-cell-in-view[title]')?.title;
            check(first);
            const dir = first > day ? 'prev' : 'next';
            const nav = all('.ant-picker-header-' + dir + '-btn').find(e => getComputedStyle(e).visibility !== 'hidden');
            press(nav);
            await wait(() => all('td.ant-picker-cell-in-view[title]')[0]?.title !== first);
        }
        throw new CheckFailed('日期跨度过大，请分段导入。');
    }
    function checkFilters() {
        queryStep('filters');
        // 查询期间可能已切换企业。即使没有订单行，也要复核当前可见的企业标识。
        if (browserSync) {
            const ids = all('[data-company-id]').map(e => (e.getAttribute('data-company-id') || '').trim());
            check(ids.every(id => id === scope), '企业 ID 不一致，已停止同步。', 'company_mismatch');
        }
        check(text(only(all('[role=tab][aria-selected=true]'))) === '同城货运');
        check(document.querySelector('input[type=radio]:checked')?.closest('label')?.innerText.trim() === '发货单');
        check(!document.querySelector('#orderNo').value && !document.querySelector('#phone').value);
        check(!document.querySelector('#finishTimeRange').value);
        queryStep('dates');
        check(dates().map(e => e.value).join(',') === start + ',' + end, '用车日期不一致，请核对后重试。');
        queryStep('filters');
        check(all('.ant-select-selection-item').every(e => /^(全部|\d+\s*条\/页)$/.test(text(e))));
    }
    function orderTable() {
        const tables = all('table').filter(t => text(t).includes('企业ID') && text(t).includes('订单号'));
        if (tables.length !== 1) queryStep('rows');
        return only(tables);
    }
    const statusValues = new Set(['运输中','待确认回单','已完成','已取消','待接单','已接单']);
    function readPage() {
        checkFilters();
        queryStep('rows');
        const table = orderTable();
        const heads = all('th', table).map(text);
        const unique = name => heads.includes(name) && heads.indexOf(name) === heads.lastIndexOf(name);
        if (browserSync) check(['企业ID','订单号','用车时间','订单状态','实付金额（元）'].every(unique),
            '请在官网列设置显示企业ID、订单号、用车时间、订单状态和实付金额。');
        if (queryOnly) check(['企业ID','订单号','用车时间'].every(unique));
        const result = [];
        for (const row of all('tbody tr.ant-table-row', table)) {
            if (queryOnly) check(row.cells.length === heads.length);
            const field = label => text(row.cells[heads.indexOf(label)]);
            check(field('企业ID') === scope, '企业 ID 不一致，已停止同步。', 'company_mismatch');
            const id = field('订单号'), when = field('用车时间').replace(/\s+/g, ' '), date = when.slice(0,10);
            check(/^\d{19}$/.test(id) && /^\d{4}-\d\d-\d\d$/.test(date) &&
                date >= start && date <= end, '请检查订单号及用车日期。');
            if (queryOnly) {
                check(/^\d{4}-\d\d-\d\d(?: (?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)?$/.test(when) &&
                    new Date(date).toISOString().slice(0,10) === date);
                const status = unique('订单状态') ? field('订单状态') : '';
                result.push([id, when, statusValues.has(status) ? status : '']);
            } else if (browserSync) {
                check(row.cells.length === heads.length && statusValues.has(field('订单状态')));
                const status = field('订单状态');
                let cents = '';
                if (status === '已完成') {
                    const value = field('实付金额（元）');
                    check(/^\d{1,10}(?:\.\d{1,2})?$/.test(value), '实付金额不完整，未导出。');
                    cents = String(Math.round(Number(value) * 100));
                }
                result.push([id, status, cents, when]);
            } else result.push(id);
        }
        check(result.length, '未读取到订单，请核对日期、企业和列表栏目。');
        return result;
    }
    // Export history may have its own pagination on top of the order list.
    const orderControls = selector => all(selector).filter(e => !e.closest?.('[role=dialog]'));
    const current = () => only(orderControls('li.ant-pagination-item-active')).title;
    const nextPage = () => only(orderControls('li[title="下一页"]'));
    const isLast = next => next.classList.contains('ant-pagination-disabled');
    const noPager = () => !orderControls('li.ant-pagination-item-active').length &&
        !orderControls('li[title="下一页"]').length &&
        !orderControls('li.ant-pagination-item,li[title="上一页"],.ant-pagination-prev,.ant-pagination-next,' +
            '.ant-pagination-jump-prev,.ant-pagination-jump-next,.ant-pagination-simple-pager').length;
    function confirmedEmpty() {
        checkFilters();
        queryStep('rows');
        const table = orderTable();
        if (all('tbody tr.ant-table-row', table).length) return false;
        queryStep('empty');
        const totals = orderControls('.ant-pagination-total-text');
        // 严禁凭整个网页文字包含企业 ID 放行空表；空表必须有结构化或已验证企业身份。
        check(companyVerified === true, '列表为空且未核验企业身份，已停止。');
        check(text(only(all('.ant-empty-description', table))) === '暂无数据' &&
            (!totals.length || /^共\s*0\s*条$/.test(text(only(totals)))) &&
            orderControls('li.ant-pagination-item-active').every(e => e.title === '1') &&
            orderControls('li[title="下一页"]').every(isLast));
        return true;
    }
    function visibleNumbers(table) {
        const index = all('th', table).map(text).indexOf('订单号');
        return all('tbody tr.ant-table-row', table).map(row => text(row.cells[index])).join(',');
    }
    // An unrelated spinner or an empty placeholder during a refresh proves nothing.
    async function queryOrders() {
        queryStep('refresh');
        await wait(ready);
        checkFilters();
        queryStep('rows');
        const table = orderTable();
        const before = visibleNumbers(table);
        queryStep('refresh');
        let loading = false;
        if (typeof MutationObserver === 'function') {
            observer = new MutationObserver(() => {
                if (orderLoading(table)) loading = true;
                if (warning()) warned = true;
            });
            observer.observe(document.body, {childList:true, subtree:true, attributes:true, attributeFilter:['class']});
        }
        button('查询').click();
        await wait(() => {
            if (!ready() || loading) return true;
            const numbers = visibleNumbers(orderTable());
            return numbers && numbers !== before;
        });
        await delay(450);
        await wait(ready);
    }
    function provideQuery(rows, valid) {
        queryStep('verify');
        task.readQuery = () => {
            observer?.disconnect();
            const value = rows;
            rows = null;
            delete task.queryReady;
            try { return value && currentTask() && ready() && valid() ? value : null; }
            catch { return null; }
        };
        task.queryReady = '1';
    }
    function orderExtent(page) {
        queryStep('total');
        const labels = orderControls('.ant-pagination-total-text');
        // The enterprise list can show numbered pages without "共 N 条".
        // Browser sync also compares both full passes and the downloaded file.
        if ((queryOnly || browserSync) && !labels.length) {
            const pager = only(orderControls('.ant-pagination'));
            const active = only(orderControls('li.ant-pagination-item-active'));
            const prev = only(orderControls('li[title="上一页"]')), next = nextPage();
            const pages = orderControls('li.ant-pagination-item');
            check(pages.includes(active) && active.title === String(page) &&
                [prev, next, ...pages].every(e => e.parentElement === pager));
            const numbers = pages.map(e => Number(e.title));
            check(numbers[0] === 1 && numbers.every((n, i) => Number.isSafeInteger(n) &&
                n > (numbers[i-1] || 0) && n <= 1000 && text(pages[i]) === String(n)));
            const lastPage = numbers[numbers.length-1];
            check(isLast(prev) === (page === 1) && isLast(next) === (page === lastPage));
            const size = text(only(orderControls('.ant-pagination .ant-select-selection-item')))
                .match(/^([1-9]\d{0,3})\s*条\s*\/\s*页$/);
            check(size);
            return {lastPage, pageSize:Number(size[1])};
        }
        const match = labels.length === 1 && text(labels[0]).match(/共\s*([1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)\s*条/);
        const count = match && Number(match[1].replaceAll(',', ''));
        check(Number.isSafeInteger(count), '无法确认订单总数，请核对列表或使用文件导入。');
        return {count};
    }
    function sameExtent(a, b) {
        return a.count === b.count && a.pageSize === b.pageSize && a.lastPage === b.lastPage;
    }
    async function readList() {
        const seen = new Set();
        const rows = [];
        let extent;
        for (let page=1; page<=1000; page++) {
            queryStep('page');
            await delay(450);
            await wait(ready);
            if (queryOnly) check(currentTask());
            const single = queryOnly && page === 1 && noPager();
            check(single || current() === String(page), '无法确认订单页码，未导出。');
            const observed = orderExtent(page);
            check(!extent || sameExtent(extent, observed), '订单总数或分页发生变化，请重新查询。');
            extent = observed;
            const items = readPage();
            if (extent.pageSize) {
                check(seen.size === (page-1) * extent.pageSize && items.length <= extent.pageSize &&
                    (page === extent.lastPage || items.length === extent.pageSize));
            }
            for (const item of items) {
                const id = queryOnly || browserSync ? item[0] : item;
                check(!seen.has(id), '翻页时订单发生变化，请重新核对。');
                seen.add(id);
                if (queryOnly || browserSync) rows.push(item);
            }
            queryStep('total');
            check(seen.size <= 10000, '订单过多，请缩短日期范围。');
            queryStep('page');
            const next = single ? null : nextPage();
            if (single || isLast(next)) {
                queryStep('total');
                const total = extent.count ?? (extent.lastPage - 1) * extent.pageSize + items.length;
                check(total === seen.size, '列表单号与订单总数不符，未导出。');
                return {ids:[...seen], rows, last:items.join(','), page:String(page), single, extent};
            }
            next.click();
            await wait(() => {
                if (current() !== String(page+1) || !ready()) return false;
                if (!queryOnly && !browserSync) return true;
                // Ant can update the active page before it replaces the previous rows.
                const numbers = visibleNumbers(orderTable());
                return numbers && numbers !== items.map(item => item[0]).join(',');
            });
        }
        throw new CheckFailed('无法确认末页，请缩短日期范围。');
    }
    function records(d) {
        check(text(d).includes('导出时间') && text(d).includes('状态'));
        const rows = all('tbody tr.ant-table-row', d);
        check(rows.length || text(d).includes('暂无数据'));
        const headers = browserSync ? all('th', d).map(text) : [];
        const keys = headers.filter(h => /^(导出)?任务(编号|ID)$/.test(h));
        check(keys.length <= 1, '无法确认导出记录的任务编号。', 'owner_unknown');
        const index = headers.indexOf(keys[0]);
        return rows.map(row => {
            const id = index < 0 ? '' : text(row.cells[index]);
            check(index < 0 || /^[A-Za-z0-9_-]{6,80}$/.test(id), '任务编号不完整。', 'owner_unknown');
            return {time:text(row.cells[0]), state:text(row.cells[1]), id, row};
        });
    }
    async function allRecords(d) {
        const totals = all('.ant-pagination-total-text', d);
        let expectedTotal = null;
        if (totals.length) {
            const m = text(only(totals)).match(/共\s*(\d[\d,]*)\s*条/);
            check(m, '无法确认导出记录总数。', 'owner_unknown');
            expectedTotal = Number(m[1].replaceAll(',', ''));
        }
        const actives = all('li.ant-pagination-item-active', d);
        const nexts = all('li[title="下一页"]', d);
        if (!nexts.length || (actives.length === 1 && actives[0].title === '1' && isLast(nexts[0]))) {
            const pageRows = records(d);
            if (expectedTotal !== null) {
                check(pageRows.length === expectedTotal, '导出记录条数与总数不符，请人工核对。', 'owner_unknown');
            }
            return pageRows;
        }
        check(actives.length === 1 && actives[0].title === '1' && nexts.length === 1,
            '导出记录分页状态异常，请人工核对。', 'owner_unknown');
        const collected = [], pages = [];
        const signature = rows => JSON.stringify(rows.map(r => [r.time, r.state, r.id]));
        // 翻页时页码可能先变化。确认内容已切换且总数不变，不能把旧页重复计入。
        async function turn(control, target, previous) {
            control.click();
            await wait(() => {
                const a = all('li.ant-pagination-item-active', d);
                if (a.length !== 1 || a[0].title !== String(target) || !ready()) return false;
                const total = all('.ant-pagination-total-text', d);
                check(total.length === totals.length && (!total.length ||
                    text(total[0]).match(/共\s*([\d,]+)\s*条/)?.[1].replaceAll(',', '') === String(expectedTotal)),
                    '导出记录总数发生变化，请人工核对。', 'owner_unknown');
                return signature(records(d)) !== previous;
            });
        }
        for (let page = 1; page <= 20; page++) {
            const cur = all('li.ant-pagination-item-active', d);
            check(cur.length === 1 && cur[0].title === String(page), '导出记录页码异常，请人工核对。', 'owner_unknown');
            const pageRows = records(d);
            pages.push(signature(pageRows));
            collected.push(...pageRows);
            const nextBtn = all('li[title="下一页"]', d);
            check(nextBtn.length === 1, '导出记录分页控件缺失，请人工核对。', 'owner_unknown');
            if (isLast(nextBtn[0])) {
                if (expectedTotal !== null) {
                    check(collected.length === expectedTotal, '导出记录分页总条数不符，请人工核对。', 'owner_unknown');
                }
                // 翻回第 1 页并刷新第 1 页活 DOM 行句柄，以便后续安全点击新记录下载按钮
                for (let back = page; back > 1; back--) {
                    const prevBtn = all('li[title="上一页"]', d);
                    check(prevBtn.length === 1 && !isLast(prevBtn[0]), '无法返回导出记录首页，请人工核对。', 'owner_unknown');
                    await turn(prevBtn[0], back - 1, pages[back - 1]);
                    check(signature(records(d)) === pages[back - 2],
                        '翻页期间导出记录已变化，请人工核对。', 'owner_unknown');
                }
                const liveFirst = records(d);
                for (let i = 0; i < liveFirst.length && i < collected.length; i++) {
                    if (collected[i].time === liveFirst[i].time && collected[i].state === liveFirst[i].state &&
                        collected[i].id === liveFirst[i].id) {
                        collected[i].row = liveFirst[i].row;
                    }
                }
                return collected;
            }
            await turn(nextBtn[0], page + 1, pages[page - 1]);
        }
        throw new CheckFailed('导出记录页数过多，无法完整核对。');
    }
    function receiptId(view) {
        const box = view.closest('.ant-message-notice,.ant-notification-notice,[role=dialog]');
        if (!box || !/任务(编号|ID)/.test(text(box))) return '';
        const matches = [...text(box).matchAll(/(?:^|\s)(?:导出)?任务(?:编号|ID)\s*[:：]\s*([A-Za-z0-9_-]{6,80})(?=\s|$)/g)];
        check(matches.length === 1 && text(box).match(/任务(编号|ID)/g).length === 1,
            '无法识别本次导出的任务编号。', 'owner_unknown');
        return matches[0][1];
    }
    async function history() {
        if (relay) task.syncStep = 'history_open';
        button('导出记录').click();
        const d = await wait(dialog);
        if (relay) task.syncStep = 'history_read';
        await delay(850);
        await wait(ready);
        return d;
    }
    async function close(d) {
        if (relay) task.syncStep = 'history_close';
        // Match only the close control in the exact, previously verified modal.
        const control = await wait(() => {
            check(currentTask() && only(dialogs()) === d && text(d).includes('导出记录'));
            const candidates = new Set([
                ...all('button[aria-label="Close"]', d),
                ...all('button.ant-modal-close,button.ant-drawer-close,button[aria-label="关闭"],' +
                    '[role="button"][aria-label="Close"],[role="button"][aria-label="关闭"]', d)
            ].filter(shown));
            if (!candidates.size) return;
            const item = only([...candidates]);
            check(['', '关闭', 'Close', '×', '✕'].includes(text(item)) &&
                !item.disabled && item.getAttribute?.('aria-disabled') !== 'true');
            return item;
        }, 2000);
        check(currentTask() && only(dialogs()) === d && d.contains?.(control) !== false);
        const icons = all('svg', control).filter(shown);
        if (icons.length) {
            const icon = only(icons);
            check(control.contains?.(icon) !== false &&
                (!icon.closest || icon.closest('button,[role="button"]') === control));
            icon.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, composed:true}));
        } else {
            control.click();
        }
        await wait(() => {
            check(currentTask());
            const remaining = dialogs();
            check(remaining.every(item => item === d));
            return !remaining.length;
        });
    }
    function confirmCreation(modal, count, visible) {
        // Leave the official history on screen. Reading the list, waiting or
        // closing the window cannot create a task. Only the host can resume it.
        return new Promise(resolve => {
            task.readyCount = String(count);
            task.historyCount = String(visible);
            task.message = '请先核对官网导出记录';
            let used = false;
            task.reviewExport = () => {
                if (used) return false;
                used = true;
                delete task.readyCount;
                delete task.historyCount;
                resolve(currentTask() && ready() && dialog() === modal);
                return true;
            };
        });
    }
    async function run() {
        queryStep('filters');
        button('重置').click();
        await delay(600);
        queryStep('dates');
        const input = dates()[0];
        input.focus();
        press(input);
        await choose(start);
        await choose(end);
        checkFilters();
        if (queryOnly || browserSync) {
            await queryOrders();
            if (confirmedEmpty()) {
                if (browserSync) { task.empty = true; return; }
                return provideQuery([], confirmedEmpty);
            }
        } else {
            button('查询').click();
            await delay(900);
        }
        const {ids, rows, last, page, single, extent} = await readList();
        const unchanged = () => currentTask() && ready() && sameExtent(extent, orderExtent(Number(page))) &&
            (single ? noPager() : current() === page && isLast(nextPage())) && readPage().join(',') === last;
        if (queryOnly) return provideQuery(rows, unchanged);
        if (browserSync) {
            const paid = rows.filter(r => r[1] === '已完成');
            task.orders = rows.map(([id, st, cents, when]) => [id, st, cents || '', when || ''].join('|')).join(',');
            if (!paid.length && !relay) { task.empty = true; return; }
            task.completed = paid.map(([id,,cents]) => id + ':' + cents).join(',');
        }
        async function verifyOrders() {
            if (relay) task.syncStep = 'verify_orders';
            check(currentTask());
            button('查询').click();
            await delay(900);
            const verified = await readList();
            if (browserSync) check(JSON.stringify(verified.rows) === JSON.stringify(rows),
                '订单状态或实付金额发生变化，请重新核对。');
            check(verified.ids.join(',') === ids.join(',') && unchanged());
        }
        if (browserSync && relay) {
            // Compare both full passes before touching export history. A missing
            // order only allows history inspection, never an export click.
            await verifyOrders();
            task.numbers = ids.join(',');
            await new Promise(resolve => {
                task.compareReady = true;
                task.checkHistory = () => {
                    if (!task.compareReady) return false;
                    delete task.compareReady;
                    resolve();
                    return true;
                };
            });
            check(unchanged());
        }
        const d = await history();
        const prior = await allRecords(d);
        const blockingPrior = prior.filter(r => r.state !== '已完成').length;
        if (relay) task.syncStep = 'history_changed';
        if (browserSync) {
            task.numbers = ids.join(',');
            task.prior = relay ? blockingPrior : prior.length;
        }
        const snapshot = rows => JSON.stringify(rows.map(r => [r.time, r.state, r.id]));
        function addedRows(base, current) {
            // Preserve every prior row in order; reject if any prior row vanished or changed.
            let i = 0;
            const added = [];
            for (const row of current) {
                if (i < base.length && row.time === base[i].time &&
                    row.state === base[i].state && row.id === base[i].id) {
                    i++;
                } else {
                    added.push(row);
                }
            }
            return i === base.length ? added : null;
        }
        check(unchanged());
        check(await confirmCreation(d, ids.length, prior.length));
        check(unchanged() && snapshot(await allRecords(d)) === snapshot(prior));
        await close(d);
        // The user may have spent time checking the history. Re-read every page
        // before the one permitted click, including pages no longer in view.
        await verifyOrders();
        const currentHistory = await history();
        const refreshed = await allRecords(currentHistory);
        if (relay) task.syncStep = 'history_changed';
        check(snapshot(refreshed) === snapshot(prior));
        const before = new Set(prior.map(r => r.time));
        await close(currentHistory);
        // Re-reading the list can take minutes. Wait for a fresh WMS check
        // after pagination and leave no asynchronous gap before the click.
        await new Promise(resolve => {
            task.canCreate = '1';
            task.createExport = () => {
                if (task.canCreate !== '1') return false;
                delete task.canCreate;
                resolve();
                return true;
            };
        });
        check(!dialog());
        check(unchanged(), '导出前企业或订单列表变化，未导出。');
        const trigger = button('导出');
        check(trigger && currentTask(), '未找到可用的导出按钮，请核对权限和日期。');
        if (browserSync) check(!button('查看导出记录'), '上次导出的提示还在，请核对记录。');
        const since = Date.now();
        task.message = '正在生成导出文件';
        // Once the click has been attempted, never retry it on a missing reply.
        task.code = 'export_unknown';
        trigger.click();
        const view = await wait(() => button('查看导出记录'));
        // Lock the upper time bound when the portal confirms submission; polling must not extend it.
        const submitted = Date.now();
        const receipt = browserSync ? receiptId(view) : '';
        if (receipt) check(!prior.some(r => r.id === receipt), '任务编号已存在。', 'owner_unknown');
        view.click();
        for (let retry=0; retry<12; retry++) {
            const modal = retry ? await history() : await wait(dialog);
            await delay(1100);
            await wait(ready);
            check(currentTask());
            const historyRows = await allRecords(modal);
            const added = addedRows(prior, historyRows);
            if (!receipt) check(added !== null, '导出记录发生变化，无法确认任务归属。', 'owner_unknown');
            const fresh = added !== null ? added : historyRows.filter(r => !before.has(r.time));
            check(fresh.length <= 1, '同时出现多个导出任务，请人工核对。', 'owner_unknown');
            if (fresh.length) {
                const record = fresh[0];
                function sameId(list, targetRow) {
                    if (!browserSync) return true;
                    if (receipt && list.filter(r => r.id === receipt).length !== 1) return false;
                    return list.some(r => (targetRow ? r.row === targetRow : r.time === record.time) && r.id === receipt);
                }
                check(sameId(historyRows, record.row), '任务编号与提交回执不符。', 'owner_unknown');
                const at = Date.parse(record.time.replace(' ', 'T') + '+08:00');
                check(at >= since-5000 && at <= submitted+5000 &&
                    !before.has(record.time) && (!task.time || task.time === record.time),
                    '无法确认导出任务归属，请人工核对。', 'owner_unknown');
                task.time = record.time;
                if (record.state === '已完成' && button('下载', record.row)) {
                    // When the portal has no task-ID column, completed historical exports do not
                    // block a new date range, but pending/unknown prior tasks do, and we still
                    // require every prior row intact with exactly one fresh row inside the fixed
                    // submission window before WMS verifies every order and paid amount.
                    const solo = Boolean(relay && !receipt && !blockingPrior && !record.id &&
                        added !== null && added.length === 1 && added[0] === record &&
                        historyRows.length === prior.length + 1);
                    if (browserSync) task.ownerVerified = Boolean(receipt || solo);
                    task.expected = ids.join(',');
                    task.message = '等待人工验证导出归属';
                    task.code = 'owner_unknown';
                    let used = false;
                    function matchFresh(list, strictRow) {
                        if (!sameId(list, strictRow ? record.row : null)) return null;
                        const delta = addedRows(prior, list);
                        if (solo && (!delta || delta.length !== 1 || list.length !== prior.length + 1)) return null;
                        const currentFresh = delta !== null ? delta : list.filter(r => !before.has(r.time));
                        if (currentFresh.length !== 1) return null;
                        const hit = currentFresh[0];
                        if (hit.time !== task.time || hit.state !== '已完成' || hit.id !== receipt) return null;
                        if (strictRow && hit.row !== record.row) return null;
                        return hit;
                    }
                    task.download = () => {
                        if (used || !currentTask() || dialog() !== modal || !ready()) return false;
                        used = true;
                        const now = records(modal);
                        const hit = matchFresh(now, true);
                        if (!hit || !unchanged()) return false;
                        const link = button('下载', hit.row);
                        if (!link) return false;
                        if (browserSync) task.verifyDownload = () => {
                            if (!currentTask() || !ready() || dialog() !== modal || !unchanged()) return false;
                            return Boolean(matchFresh(records(modal), true));
                        };
                        link.click();
                        return true;
                    };
                    // 多页导出记录完整复核入口：下载前后均通过 allRecords(modal) 核验全部页面。
                    task.downloadVerified = async (beforeClick, afterClick) => {
                        if (used || !currentTask() || dialog() !== modal || !ready()) return false;
                        used = true;
                        let fullNow;
                        try { fullNow = await allRecords(modal); } catch { return false; }
                        const hit = matchFresh(fullNow, false);
                        if (!hit || !unchanged()) return false;
                        const link = button('下载', hit.row);
                        if (!link) return false;
                        if (browserSync) {
                            task.verifyDownload = () => {
                                if (!currentTask() || !ready() || dialog() !== modal || !unchanged()) return false;
                                return Boolean(matchFresh(records(modal), false));
                            };
                            task.verifyDownloadVerified = async () => {
                                if (!currentTask() || !ready() || dialog() !== modal || !unchanged()) return false;
                                try { return Boolean(matchFresh(await allRecords(modal), false)); } catch { return false; }
                            };
                        }
                        if (beforeClick) beforeClick();
                        try { link.click(); } finally { if (afterClick) afterClick(); }
                        return true;
                    };
                    return;
                }
                check(!record.state.includes('失败'), '平台导出失败，请核对导出记录。', 'export_failed');
            }
            await close(modal);
            await delay(2500);
        }
        throw new CheckFailed('导出尚未完成，请稍后查看导出记录，不必重复提交。');
    }
    run().catch(error => {
        observer?.disconnect();
        if (task.code === 'company_mismatch') queryStep('company');
        task.error = queryOnly ? '无法核对官网订单，请检查日期、企业及分页后重新查询。' :
            error instanceof CheckFailed ? error.message :
            '页面响应异常，请先核对官方导出记录，勿重复提交。';
    });
    return true;
})
