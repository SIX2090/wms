(() => {
    'use strict';
    const byId = id => document.getElementById(id);
    const form = byId('trackWaybill');
    const number = byId('trackNumber');
    const status = byId('trackStatus');
    const details = window.initKyeDetails(form);
    const panels = [...document.querySelectorAll('#trackSources [data-panel]')];
    function select(active) {
        for (const tab of panels) {
            tab.classList.toggle('active', tab === active);
            byId(tab.dataset.panel).hidden = tab !== active;
        }
    }
    panels.forEach(tab => { tab.onclick = () => select(tab); });
    select(panels[0]);
    const local = byId('localOrders');
    const dates = local.querySelector('[data-dates]');
    const period = byId('localPeriod');
    const dateError = local.querySelector('[role=alert]');
    period.onchange = () => {
        dates.hidden = dates.disabled = period.value !== 'custom';
        dateError.textContent = '';
    };
    local.querySelector('form').onsubmit = event => {
        if (period.value !== 'custom') return;
        const from = dates.querySelector('[data-start]'), to = dates.querySelector('[data-end]');
        if (!from.value || !to.value || from.value > to.value || to.value > to.max) {
            event.preventDefault();
            dateError.textContent = '请核对起止日期，结束日期不能晚于今天。';
        }
    };

    const records = byId('trackRecords');
    const paper = byId('paperStatus');
    const bill = byId('trackBillResult');
    const requests = new Map();
    let active = '';
    function clear() {
        active = '';
        requests.clear();
        details.clear();
        byId('paperEvents').replaceChildren();
        byId('kyeDetails').hidden = records.hidden = true;
        records.replaceChildren();
        paper.textContent = status.textContent = '';
        if (bill) bill.textContent = '';
    }
    number.oninput = clear;

    function showRecords(data) {
        records.replaceChildren();
        const line = (...values) => {
            const div = document.createElement('div');
            div.textContent = values.filter(Boolean).join('　');
            records.append(div);
            return div;
        };
        const link = (row, url, text) => {
            const a = document.createElement('a');
            a.className = 'ms-2';
            a.href = url;
            a.textContent = text;
            row.append(a);
            return a;
        };
        if (data.restricted) line('原预约单号或企业归属待核，已禁止跨账号查询。');
        for (const item of data.shipments) {
            const signed = item.notes.filter(n => n.returned).length;
            const head = line('发货登记', item.date, item.signed ? '已签收' : '未登记签收', item.signed_at,
                '送货单已签回 ' + signed + '/' + item.notes.length, item.freight && '登记运费 ' + item.freight + ' 元');
            head.className = 'fw-semibold';
            link(head, item.url, '核对 / 签回');
            item.files.forEach((file, i) => {
                const photo = link(head, file.url, '归档原图 ' + (i + 1));
                photo.target = '_blank';
                photo.rel = 'noopener';
                link(head, file.url + '?download=1', '下载');
            });
            for (const note of item.notes) {
                line(note.number, note.customer, note.returned ? '已签回 ' + note.returned : '未签回',
                    item.origin, '→', note.destination, note.phone);
            }
        }
        for (const item of data.orders) {
            line(item.sandbox ? '本系统寄件（沙盒）' : '本系统寄件', item.created, item.state,
                item.customer && '原客户 ' + item.customer, item.goods, item.count && item.count + ' 件', item.order_no,
                item.insurance_value && '保价申报 ' + item.insurance_value + ' 元');
            line(item.sender, item.origin, '→', item.recipient, item.destination, item.phone);
        }
        const e = data.enterprise;
        if (e) line(e.sandbox ? '企业同步记录（沙盒）' : '企业同步记录', e.pickup, e.transport,
            e.sender, e.origin, '→', e.recipient, e.destination, e.phone);
        if (!records.childElementCount) line('本地暂无该票记录。手机下单可在跨越历史运单或已出账记录中查找。');
    }

    async function query(waybill, action) {
        // 两个入口都会显示本票费用。新查询使另一入口的旧金额和迟到响应同时失效。
        if (action === 'lookup' || action === 'bill') {
            requests.delete(action === 'lookup' ? 'bill' : 'lookup');
            status.textContent = '';
            if (bill) bill.textContent = '';
            byId('kyeNotice').textContent = '';
            byId('kyeNotice').hidden = true;
        }
        const ticket = {};
        requests.set(action, ticket);
        const target = {records, paper, bill, lookup:status}[action];
        target.hidden = false;
        target.textContent = '正在查询 ' + waybill + '…';
        if (action === 'paper') byId('paperEvents').replaceChildren();
        if (action === 'lookup') byId('kyeTimeline').hidden = true;
        try {
            const result = await WMS.api.post(form.dataset.url,
                {waybill, action:action === 'bill' ? 'checked_bill' : action}, {handlesErrors:true});
            if (requests.get(action) !== ticket) return;
            if (result.waybill !== waybill) throw new Error('返回单号不一致，请核对');
            if (action === 'records') {
                showRecords(result);
            } else if (action === 'bill') {
                bill.textContent = [result.sandbox ? '沙盒账单' : '跨越账单', result.waybill, result.pickup,
                    result.sender, result.mobile, result.origin, '→', result.recipient, result.phone, result.destination,
                    result.pay, result.delivered_at && '签收 ' + result.delivered_at,
                    result.fee_notice, result.preview_only ? '缺少总页数，仅供参考，不能自动填入' : '',
                    result.amount ? '账单金额 ' + result.amount + ' 元，收回单时请复核。' : '金额待核实'].filter(Boolean).join('　');
            } else if (action === 'paper') {
                paper.textContent = [result.sandbox ? '沙盒预览' : '', '原运单 ' + waybill,
                    result.number && '回寄单号 ' + result.number, result.status, result.signed_at,
                    '仅供核对，不自动登记送货单签回。'].filter(Boolean).join('　');
                for (const text of result.events) {
                    const li = document.createElement('li');
                    li.textContent = text;
                    byId('paperEvents').append(li);
                }
            } else {
                status.textContent = ['跨越运输', waybill, result.signed ? '已签收' : '签收待核实', result.signed_at,
                    !result.tracking.length && '未取得轨迹', result.origin, result.destination,
                    result.freight && '账单运费 ' + result.freight + ' 元'].filter(Boolean).join('　');
                byId('kyeDetails').hidden = false;
                details.show(result);
                byId('kyeTimeline').open = true;
            }
        } catch (err) {
            if (requests.get(action) === ticket) target.textContent =
                ({paper:'未取得回单路由。', lookup:'未取得物流轨迹。', records:'读取本地记录失败。', bill:'未取得本票账单。'})[action] +
                (err.message || '请重试');
        }
    }
    function lookup(action) {
        const waybill = number.value.trim().toUpperCase();
        if (waybill !== active) clear();
        if (!/^(KY)?[0-9]{6,30}$/.test(waybill)) {
            status.textContent = '请输入完整的跨越运单号';
            return;
        }
        active = number.value = waybill;
        if (action === 'records' || action === 'lookup' || records.hidden) query(waybill, 'records');
        if (action === 'receipt') details.receipt(waybill);
        else if (action !== 'records') query(waybill, action);
    }
    clear();
    form.onsubmit = event => { event.preventDefault(); lookup('lookup'); };
    byId('trackAll').onclick = () => {
        lookup('lookup');
        if (active) details.receipt(active);
    };
    byId('trackReceipt').onclick = () => lookup('receipt');
    byId('trackPaper').onclick = () => lookup('paper');
    byId('trackLocal').onclick = () => lookup('records');
    if (bill) byId('trackBill').onclick = () => lookup('bill');
    byId('trackSources').addEventListener('click', event => {
        const link = event.target.closest('[data-track],[data-receipt],[data-paper]');
        if (!link) return;
        number.value = link.dataset.track || link.dataset.receipt || link.dataset.paper;
        form.scrollIntoView({block:'nearest'});
        lookup(link.dataset.paper ? 'paper' : link.dataset.receipt ? 'receipt' : 'lookup');
    });

    const verify = byId('verifyBooking');
    const check = verify.querySelector('form'), v = check.elements;
    const save = check.querySelector('[type=submit]');
    const resultError = check.querySelector('[role=alert]');
    let selected;
    for (const button of document.querySelectorAll('[data-verify]')) {
        button.onclick = () => {
            selected = button.dataset;
            check.reset();
            resultError.textContent = '';
            verify.querySelector('p').textContent = [selected.info, selected.state,
                '客户订单号 ' + selected.order, '候选运单 ' + (selected.bill || '未返回')].join('\n');
            v.outcome.onchange();
            verify.showModal();
        };
    }
    v.outcome.onchange = () => {
        v.waybill.required = v.outcome.value === 'effective';
        v.waybill.disabled = !v.waybill.required;
        v.waybill.readOnly = !!selected.bill;
        v.waybill.value = v.waybill.required ? selected.bill : '';
        v.confirm.checked = false;
    };
    v.waybill.oninput = v.evidence.onchange = () => { v.confirm.checked = false; };
    verify.querySelector('[data-back]').onclick = () => { if (!save.disabled) verify.close(); };
    verify.oncancel = event => { if (save.disabled) event.preventDefault(); };
    check.onsubmit = async event => {
        event.preventDefault();
        if (save.disabled) return;
        save.disabled = true;
        try {
            await WMS.api.post(selected.verify, {order_no:selected.order, state:selected.state,
                outcome:v.outcome.value, evidence:v.evidence.value, waybill:v.waybill.value,
                confirm:v.confirm.checked}, {handlesErrors:true});
            window.location.reload();
        } catch (err) {
            resultError.textContent = err.message || '请刷新核实状态';
            save.disabled = false;
        }
    };

    const review = byId('bindReview');
    const submit = review.querySelector('[data-commit]');
    const back = review.querySelector('[data-back]');
    const error = review.querySelector('[role=alert]');
    let source, pending;
    for (const button of document.querySelectorAll('[data-bind]')) {
        button.onclick = () => {
            source = button.dataset;
            byId('pickNote').click();
        };
    }
    window.initShipmentSources(() => [], notes => {
        const customer = notes[0].customer;
        if (!customer || notes.some(n => n.customer !== customer)) {
            byId('noteCount').textContent = '请选择同一客户的送货单';
            return false;
        }
        pending = {customer, order_no:source.order, split:notes.some(n => n.linked),
            sources:notes.map(({number,source_id}) => ({number, source_id}))};
        const reviewed = review.querySelector('[data-reviewed]');
        reviewed.checked = false;
        reviewed.disabled = submit.disabled = true;
        reviewed.onchange = () => { submit.disabled = !reviewed.checked || !pending.review; };
        error.textContent = '';
        const text = review.querySelector('p');
        text.textContent = '正在核对送货单…';
        review.showModal();
        const request = pending;
        WMS.api.post(source.bind, {...request, preview:true}, {handlesErrors:true}).then(result => {
            if (request !== pending || !review.open) return;
            pending.review = result.review;
            text.textContent = [source.bill, '原寄件客户　' + (source.customer || '未填写'),
                '实际收件　' + source.recipient, '送货单客户　' + customer,
                source.customer !== customer && '⚠ 客户不同或原客户未填，请核实是否代发。',
                ...result.targets.map(n => [n.number, n.contact_hint, n.destination].filter(Boolean).join(' · ')),
                pending.split && '已有登记，请确认本次为分批发货。'].filter(Boolean).join('\n');
            reviewed.disabled = false;
        }).catch(err => {
            if (request === pending) text.textContent = err.message || '请重新选择送货单';
        });
    });
    review.oncancel = event => { if (back.disabled) event.preventDefault(); };
    back.onclick = () => review.close();
    submit.onclick = async () => {
        if (submit.disabled) return;
        submit.disabled = back.disabled = true;
        try {
            const result = await WMS.api.post(source.bind, {...pending, confirmed:review.querySelector('[data-reviewed]').checked}, {handlesErrors:true});
            window.location.assign(result.url);
        } catch (err) {
            error.textContent = err.message || '请刷新后核对绑定状态';
            back.disabled = false;
            review.querySelector('[data-reviewed]').disabled = true;
            submit.disabled = true;
        }
    };
})();
