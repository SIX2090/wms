(() => {
    'use strict';
    const dialog = document.getElementById('kyeBills');
    const find = selector => dialog.querySelector(selector);
    const period = find('#billPeriod'), mobile = find('#billMobile'), pay = find('#billPay');
    const status = find('#billStatus'), submit = find('[type=submit]');
    const body = find('tbody'), table = find('.table-responsive'), nav = find('nav');
    const canPick = !!document.getElementById('shipmentForm');
    const day = 86400000, today = Date.parse(dialog.dataset.today + 'T00:00:00Z');
    const iso = time => new Date(time).toISOString().slice(0, 10);
    const pageSize = 20;
    let controller, result, page;

    function startTime() {
        const start = new Date(today);
        if (period.value === 'ytd') return start.setUTCMonth(0, 1);
        if (period.value === 'year') {
            const month = start.getUTCMonth();
            start.setUTCFullYear(start.getUTCFullYear() - 1);
            if (start.getUTCMonth() !== month) start.setUTCDate(0);
            return start.getTime();
        }
        return today - (Number(period.value) - 1) * day;
    }
    function reset() {
        controller?.abort();
        controller = result = null;
        submit.disabled = false;
        status.textContent = '';
        body.replaceChildren();
        table.hidden = nav.hidden = true;
        find('#billRange').textContent = iso(startTime()) + ' 至 ' + iso(today);
    }
    function phoneCell(tr, value) {
        const cell = tr.insertCell();
        if (!value) {
            cell.textContent = '—';
            return;
        }
        const details = document.createElement('details');
        const summary = document.createElement('summary');
        summary.textContent = '****' + value.slice(-4);
        details.append(summary, value);
        cell.append(details);
    }
    function render(next) {
        if (!result) return;
        page = next;
        const rows = result.rows.filter(item => !pay.value || item.pay === pay.value);
        const pages = Math.ceil(rows.length / pageSize);
        status.textContent = (result.sandbox ? '沙盒预览 · ' : '') + '共 ' + result.rows.length +
            ' 票，当前显示 ' + (pay.value || '全部') + ' ' + rows.length + ' 票。' +
            (result.rows.length > rows.length ? '可选「全部」查看其他付款方式。' : '') +
            (result.unknown ? '原账单中有 ' + result.unknown + ' 票寄件手机不完整，无法按手机匹配。' : '');
        body.replaceChildren();
        for (const item of rows.slice((page - 1) * pageSize, page * pageSize)) {
            const tr = body.insertRow();
            const bill = tr.insertCell();
            if (canPick) {
                const button = document.createElement('button');
                button.type = 'button';
                button.className = 'btn btn-sm btn-outline-primary me-2';
                button.textContent = result.sandbox ? '预览' : '核对填入';
                button.onclick = () => {
                    const detail = {...item, sandbox:result.sandbox};
                    dialog.close();
                    dialog.dispatchEvent(new CustomEvent('kye-bill-selected', {detail}));
                };
                bill.append(button);
            }
            bill.append(item.waybill);
            const cell = value => { tr.insertCell().textContent = value || '—'; };
            cell(item.pickup);
            cell(item.sender);
            phoneCell(tr, item.mobile);
            cell(item.recipient);
            cell(item.pay);
            cell(item.amount);
            cell(item.delivered_at);
            cell(item.origin);
            cell(item.destination);
            phoneCell(tr, item.phone);
        }
        table.hidden = !rows.length;
        table.scrollTop = 0;
        nav.hidden = pages <= 1;
        find('nav span').textContent = page + ' / ' + pages;
        find('[data-prev]').disabled = page <= 1;
        find('[data-next]').disabled = page >= pages;
    }
    find('form').onsubmit = async event => {
        event.preventDefault();
        if (submit.disabled) return;
        reset();
        submit.disabled = true;
        const request = controller = new AbortController();
        const first = startTime(), bills = new Map();
        let sandbox, unknown = 0;
        try {
            for (let last = today; last >= first; last -= 7 * day) {
                const start = iso(Math.max(first, last - 6 * day)), end = iso(last);
                status.textContent = '正在查询 ' + start + ' 至 ' + end + '…';
                const data = await WMS.api.post(dialog.dataset.url, {start, end, mobile:mobile.value},
                    {handlesErrors:true, signal:request.signal});
                if (request !== controller) return;
                if (data.total !== data.rows.length || (sandbox !== undefined && sandbox !== data.sandbox)) {
                    throw new Error('账单数据不完整或环境发生变化，请重新查询');
                }
                sandbox = data.sandbox;
                unknown += data.unknown_mobile;
                for (const item of data.rows) {
                    if (bills.has(item.waybill)) throw new Error('跨日期出现重复运单，请缩短查询范围核对');
                    bills.set(item.waybill, item);
                }
            }
            const rows = Array.from(bills.values()).sort((a,b) => b.pickup.localeCompare(a.pickup));
            result = {rows, sandbox, unknown};
            render(1);
        } catch (error) {
            if (request === controller) {
                reset();
                status.textContent = '未取得完整账单。' + (error.message || '请重试');
            }
        } finally {
            if (request === controller) submit.disabled = false;
        }
    };
    find('[data-prev]').onclick = () => render(page - 1);
    find('[data-next]').onclick = () => render(page + 1);
    period.onchange = mobile.oninput = reset;
    pay.onchange = () => render(1);
    find('[data-close-bills]').onclick = () => dialog.close();
    dialog.addEventListener('close', reset);
    document.querySelector('[data-open-bills]').onclick = () => {
        reset();
        dialog.showModal();
    };
})();
