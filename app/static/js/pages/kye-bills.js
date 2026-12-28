(() => {
    'use strict';
    const history = document.getElementById('historyOrders');
    if (history) init(history, true);
    const bills = document.getElementById('kyeBills');
    if (bills) init(bills, false);
    function init(dialog, isHistory) {
        const find = selector => dialog.querySelector(selector);
        const period = find(isHistory ? '[name=period]' : '#billPeriod');
        const mobile = find(isHistory ? '#billMobileHistory' : '#billMobile');
        const pay = find(isHistory ? '#billPayHistory' : '#billPay');
        const status = find(isHistory ? '[role=status]' : '#billStatus'), submit = find('[type=submit]');
        const body = find('tbody'), table = find('.table-responsive'), nav = find('nav');
        const canPick = !!document.getElementById('shipmentForm');
        const keyword = dialog.tagName === 'SECTION' ? find('[data-filter]') : null;
        const alternative = isHistory && find('#historyToBills');
        const config = isHistory ? find('form').dataset : dialog.dataset;
        const dates = find('[data-dates]'), from = find('[data-start]'), to = find('[data-end]');
        const stop = find('[data-stop]'), delivery = isHistory && find('[data-delivery]');
        const day = 86400000, today = Date.parse(config.today + 'T00:00:00Z');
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
            stop.hidden = true;
            dates.hidden = dates.disabled = period.value !== 'custom';
            submit.disabled = false;
            status.textContent = '';
            body.replaceChildren();
            table.hidden = nav.hidden = true;
            if (alternative) alternative.hidden = true;
            find(isHistory ? '[data-range]' : '#billRange').textContent = period.value === 'custom' ?
                '一次最多 366 天' : iso(startTime()) + ' 至 ' + iso(today);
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
            const term = keyword?.value.trim().toLowerCase();
            const rows = result.rows.filter(item => (!pay.value || item.pay === pay.value) &&
                (!delivery?.value || delivery.value === (item.returned ? 'returned' : item.delivered_at ? 'signed' : 'unknown')) &&
                (!term || [item.waybill, item.sender, item.recipient, item.origin, item.destination, item.phone]
                    .some(value => value?.toLowerCase().includes(term))) &&
                (!isHistory || !mobile.value || item.mobile?.endsWith(mobile.value)));
            if (alternative) alternative.hidden = rows.length > 0;
            const pages = Math.ceil(rows.length / pageSize);
            status.textContent = (result.sandbox ? '沙盒预览 · ' : '') + '共 ' + result.rows.length +
                ' 票，当前显示 ' + (pay.value || '全部付款方式') + ' ' + rows.length + ' 票。' +
                (result.rows.length > rows.length ? '可调整筛选条件查看其他运单。' : '') +
                (result.unknown ? '原账单中有 ' + result.unknown + ' 票寄件手机不完整，无法按手机匹配。' : '');
            body.replaceChildren();
            for (const item of rows.slice((page - 1) * pageSize, page * pageSize)) {
                const tr = body.insertRow();
                if (isHistory) tr.insertCell().textContent = item.pickup;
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
                if (dialog.tagName === 'SECTION') {
                    const link = document.createElement('button');
                    link.type = 'button';
                    link.className = 'btn btn-link p-0';
                    link.textContent = item.waybill;
                    link.dataset.track = item.waybill;
                    bill.append(link);
                } else bill.append(item.waybill);
                const cell = value => { tr.insertCell().textContent = value || '—'; };
                if (isHistory && find('[data-waybill-fees]')) {
                    cell(item.reference_freight);
                    cell(item.waybill_total);
                }
                if (isHistory) cell(item.returned ? '有退回记录' : item.delivered_at || '待核实');
                if (dialog.tagName === 'SECTION') {
                    const links = tr.insertCell();
                    if (isHistory && item.receipt_type) links.append(item.receipt_type + ' · ');
                    for (const [key, label] of [['receipt','查回单'],['paper','查回寄']]) {
                        const button = document.createElement('button');
                        button.type = 'button';
                        button.className = 'btn btn-link p-0 me-2';
                        button.dataset[key] = item.waybill;
                        button.textContent = label;
                        links.append(button);
                    }
                }
                if (isHistory) {
                    cell(item.origin);
                    cell(item.destination);
                    phoneCell(tr, item.phone);
                    cell(item.recipient);
                    cell(item.sender);
                    phoneCell(tr, item.mobile);
                    cell(item.pay);
                    continue;
                }
                cell(item.pickup);
                cell(item.sender);
                phoneCell(tr, item.mobile);
                cell(item.recipient);
                cell(item.pay);
                cell(item.amount || item.fee_notice || '金额待核实');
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
            const custom = period.value === 'custom';
            const first = custom ? Date.parse(from.value + 'T00:00:00Z') : startTime();
            const finish = custom ? Date.parse(to.value + 'T00:00:00Z') : today;
            if (custom && !(first <= finish && finish <= today && finish - first <= 365 * day)) {
                status.textContent = '请核对起止日期，不能晚于今天，含首尾最多 366 天。';
                return;
            }
            stop.hidden = false;
            submit.disabled = true;
            const request = controller = new AbortController();
            const bills = new Map();
            let sandbox, unknown = 0;
            try {
                for (let last = finish; last >= first; last -= 7 * day) {
                    const start = iso(Math.max(first, last - 6 * day)), end = iso(last);
                    status.textContent = '第 ' + (1 + (finish-last)/(7*day)) + ' / ' +
                        Math.ceil(((finish-first)/day+1)/7) + ' 段，正在查询 ' + start + ' 至 ' + end + '…';
                    let part = 1, expected, pages, received = 0;
                    do {
                        const params = isHistory ? {start, end, page:part} : {start, end, mobile:mobile.value};
                        const data = await WMS.api.post(config.url, params, {handlesErrors:true, signal:request.signal});
                        if (request !== controller) return;
                        if (part === 1) {
                            expected = data.total;
                            pages = isHistory ? data.total_pages : 1;
                        }
                        if (data.total !== expected || (isHistory && (data.page !== part || data.total_pages !== pages)) ||
                            (sandbox !== undefined && sandbox !== data.sandbox)) {
                            throw new Error('分页数据或环境发生变化，请重新查询');
                        }
                        sandbox = data.sandbox;
                        unknown += data.unknown_mobile || 0;
                        received += data.rows.length;
                        for (const item of data.rows) {
                            if (bills.has(item.waybill)) throw new Error('跨日期出现重复运单，请缩短查询范围核对');
                            bills.set(item.waybill, item);
                        }
                    } while (++part <= pages);
                    if (received !== expected) throw new Error('查询数据不完整，请重新查询');
                }
                const rows = Array.from(bills.values()).sort((a,b) => b.pickup.localeCompare(a.pickup));
                result = {rows, sandbox, unknown};
                render(1);
            } catch (error) {
                if (request === controller) {
                    reset();
                    status.textContent = (isHistory ? '未取得完整历史运单。' : '未取得完整账单。') + (error.message || '请重试');
                    if (isHistory && error.message?.includes('10108')) {
                        status.textContent += ' 按寄件日期查询被拒，不能据此判断没有寄件。可在上方凭运单号单独查回单照片。' +
                            (alternative ? '也可沿用条件查已出账记录，账单日期按报单时间计算。' : '');
                    }
                    if (alternative) alternative.hidden = false;
                }
            } finally {
                if (request === controller) {
                    submit.disabled = false;
                    stop.hidden = true;
                }
            }
        };
        find('[data-prev]').onclick = () => render(page - 1);
        find('[data-next]').onclick = () => render(page + 1);
        period.onchange = reset;
        from.oninput = to.oninput = from.onchange = to.onchange = reset;
        stop.onclick = () => {
            reset();
            status.textContent = '已停止查询，未显示不完整的结果。';
        };
        if (delivery) delivery.onchange = () => render(1);
        mobile.oninput = isHistory ? () => render(1) : reset;
        pay.onchange = () => render(1);
        if (keyword) keyword.oninput = () => render(1);
        function openBills(recent) {
            if (!recent && !find('form').reportValidity()) return;
            document.querySelector('[data-panel="kyeBills"]').click();
            const target = document.getElementById('kyeBills');
            target.querySelector('#billPeriod').value = recent ? '30' : period.value;
            if (!recent && period.value === 'custom') {
                setWmsDateInputValue(target.querySelector('[data-start]'), from.value);
                setWmsDateInputValue(target.querySelector('[data-end]'), to.value);
            }
            target.querySelector('#billMobile').value = recent ? '' : mobile.value;
            target.querySelector('#billPay').value = recent ? '寄付' : pay.value;
            target.querySelector('[data-filter]').value = recent ? '' : keyword.value;
            target.querySelector('#billPeriod').dispatchEvent(new Event('change'));
            target.querySelector('form').requestSubmit();
        }
        if (alternative) {
            alternative.onclick = () => openBills(false);
            const recent = document.getElementById('recentSenderBills');
            if (recent) recent.onclick = () => openBills(true);
        }
        if (dialog.tagName === 'SECTION') {
            reset();
            return;
        }
        find('[data-close-bills]').onclick = () => dialog.close();
        dialog.addEventListener('close', reset);
        document.querySelector('[data-open-bills]').onclick = () => {
            reset();
            dialog.showModal();
        };
    }
})();
