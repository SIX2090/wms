// Run on the official order-list page only. No storage, credentials or private API calls.
(function startExport(scope, start, end) {
    'use strict';
    if (window.wmsHllTask || location.href !== 'https://bfe-epc-web-v.huolala.cn/#/order-center/order-list') return false;
    const task = window.wmsHllTask = {message:'正在查询订单', code:'query_failed'};
    const orderPage = location.href;
    let leftPage = false;
    window.addEventListener('hashchange', () => { leftPage = true; }, {once:true});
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
    const dialog = () => all('[role=dialog]').find(e => text(e).includes('导出记录'));
    const ready = () => !all('.ant-spin-spinning').length;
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
        check(text(only(all('[role=tab][aria-selected=true]'))) === '同城货运');
        check(document.querySelector('input[type=radio]:checked')?.closest('label')?.innerText.trim() === '发货单');
        check(!document.querySelector('#orderNo').value && !document.querySelector('#phone').value);
        check(!document.querySelector('#finishTimeRange').value);
        check(dates().map(e => e.value).join(',') === start + ',' + end, '用车日期不一致，请核对后重试。');
        check(all('.ant-select-selection-item').every(e => /^(全部|\d+\s*条\/页)$/.test(text(e))));
    }
    function readPage() {
        checkFilters();
        const table = only(all('table').filter(t => text(t).includes('企业ID') && text(t).includes('订单号')));
        const heads = all('th', table).map(text);
        const result = [];
        for (const row of all('tbody tr.ant-table-row', table)) {
            const field = label => text(row.cells[heads.indexOf(label)]);
            check(field('企业ID') === scope, '企业 ID 不一致，已停止同步。', 'company_mismatch');
            const id = field('订单号'), date = field('用车时间').slice(0,10);
            check(/^\d{19}$/.test(id) && /^\d{4}-\d\d-\d\d$/.test(date) &&
                date >= start && date <= end, '请检查订单号及用车日期。');
            result.push(id);
        }
        check(result.length, '未读取到订单，请核对日期、企业和列表栏目。');
        return result;
    }
    // Export history may have its own pagination on top of the order list.
    const orderControls = selector => all(selector).filter(e => !e.closest?.('[role=dialog]'));
    const current = () => only(orderControls('li.ant-pagination-item-active')).title;
    const nextPage = () => only(orderControls('li[title="下一页"]'));
    const isLast = next => next.classList.contains('ant-pagination-disabled');
    function orderCount() {
        const labels = orderControls('.ant-pagination-total-text');
        const match = labels.length === 1 && text(labels[0]).match(/共\s*([1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)\s*条/);
        const count = match && Number(match[1].replaceAll(',', ''));
        check(Number.isSafeInteger(count), '无法确认订单总数，请核对列表或使用文件导入。');
        return count;
    }
    async function readList() {
        const seen = new Set();
        let total;
        for (let page=1; page<=1000; page++) {
            await delay(450);
            await wait(ready);
            check(current() === String(page), '无法确认订单页码，未导出。');
            const count = orderCount();
            check(total === undefined || total === count, '订单总数发生变化，请重新查询。');
            total = count;
            const ids = readPage();
            for (const id of ids) {
                check(!seen.has(id), '翻页时订单发生变化，请重新核对。');
                seen.add(id);
            }
            check(seen.size <= 10000, '订单过多，请缩短日期范围。');
            const next = nextPage();
            if (isLast(next)) {
                check(total === seen.size, '列表单号与订单总数不符，未导出。');
                return {ids:[...seen], last:ids.join(','), page:String(page)};
            }
            next.click();
            await wait(() => current() === String(page+1) && ready());
        }
        throw new CheckFailed('无法确认末页，请缩短日期范围。');
    }
    function records(d) {
        check(text(d).includes('导出时间') && text(d).includes('状态'));
        const rows = all('tbody tr.ant-table-row', d);
        check(rows.length || text(d).includes('暂无数据'));
        return rows.map(row => ({time:text(row.cells[0]), state:text(row.cells[1]), row}));
    }
    async function history() {
        button('导出记录').click();
        const d = await wait(dialog);
        await delay(850);
        await wait(ready);
        return d;
    }
    async function close(d) {
        only(all('button[aria-label="Close"]', d)).click();
        await wait(() => !dialog());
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
        button('重置').click();
        await delay(600);
        const input = dates()[0];
        input.focus();
        press(input);
        await choose(start);
        await choose(end);
        checkFilters();
        button('查询').click();
        await delay(900);
        const {ids, last, page} = await readList();
        const unchanged = () => currentTask() && ready() && current() === page && orderCount() === ids.length &&
            isLast(nextPage()) && readPage().join(',') === last;
        const d = await history();
        const prior = records(d);
        const snapshot = rows => JSON.stringify(rows.map(r => [r.time, r.state]));
        check(unchanged());
        check(await confirmCreation(d, ids.length, prior.length));
        check(unchanged() && snapshot(records(d)) === snapshot(prior));
        await close(d);
        // The user may have spent time checking the history. Re-read every page
        // before the one permitted click, including pages no longer in view.
        check(currentTask());
        button('查询').click();
        await delay(900);
        const verified = await readList();
        check(verified.ids.join(',') === ids.join(',') && unchanged());
        const currentHistory = await history();
        check(snapshot(records(currentHistory)) === snapshot(prior));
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
        const since = Date.now();
        task.message = '正在生成导出文件';
        // Once the click has been attempted, never retry it on a missing reply.
        task.code = 'export_unknown';
        trigger.click();
        const view = await wait(() => button('查看导出记录'));
        view.click();
        for (let retry=0; retry<12; retry++) {
            const modal = retry ? await history() : await wait(dialog);
            await delay(1100);
            await wait(ready);
            check(currentTask());
            const fresh = records(modal).filter(r => !before.has(r.time));
            check(fresh.length <= 1, '同时出现多个导出任务，请人工核对。', 'owner_unknown');
            if (fresh.length) {
                const record = fresh[0];
                const at = Date.parse(record.time.replace(' ', 'T') + '+08:00');
                check(at >= since-5000 && at <= Date.now()+5000 && (!task.time || task.time === record.time),
                    '无法确认导出任务归属，请人工核对。', 'owner_unknown');
                task.time = record.time;
                if (record.state === '已完成' && button('下载', record.row)) {
                    task.expected = ids.join(',');
                    task.message = '等待人工验证导出归属';
                    task.code = 'owner_unknown';
                    let used = false;
                    task.download = () => {
                        if (used || !currentTask() || dialog() !== modal || !ready()) return false;
                        used = true;
                        const freshNow = records(modal).filter(r => !before.has(r.time));
                        if (freshNow.length !== 1 || freshNow[0].time !== task.time ||
                            freshNow[0].row !== record.row || freshNow[0].state !== '已完成' ||
                            !unchanged()) return false;
                        const link = button('下载', record.row);
                        if (!link) return false;
                        link.click();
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
        task.error = error instanceof CheckFailed ? error.message :
            '页面响应异常，请先核对官方导出记录，勿重复提交。';
    });
    return true;
})
