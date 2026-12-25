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

    let sequence = 0;
    function clear() {
        sequence++;
        details.clear();
        byId('paperEvents').replaceChildren();
        byId('kyeDetails').hidden = true;
        status.textContent = '';
    }
    number.oninput = clear;
    async function lookup(action) {
        clear();
        const waybill = number.value.trim().toUpperCase();
        if (!/^(KY)?[0-9]{6,30}$/.test(waybill)) {
            status.textContent = '请输入完整的跨越运单号';
            return;
        }
        const version = sequence;
        status.textContent = '正在查询 ' + waybill + '…';
        try {
            if (action === 'paper') {
                const result = await WMS.api.post(form.dataset.url, {waybill, action}, {handlesErrors:true});
                if (version !== sequence) return;
                if (result.waybill !== waybill) throw new Error('返回单号不一致，请核对');
                status.textContent = [result.sandbox ? '沙盒预览' : '', '原运单 ' + waybill,
                    result.number && '回寄单号 ' + result.number, result.status, result.signed_at,
                    '仅供核对，不自动登记送货单签回。'].filter(Boolean).join('　');
                for (const text of result.events) {
                    const li = document.createElement('li');
                    li.textContent = text;
                    byId('paperEvents').append(li);
                }
                return;
            }
            if (action === 'receipt') {
                await details.receipt(waybill);
                if (version !== sequence) return;
                status.textContent = '运单 ' + waybill;
                return;
            }
            const order = await WMS.api.post(form.dataset.url, {waybill}, {handlesErrors:true});
            if (version !== sequence) return;
            if (order.waybill !== waybill) throw new Error('返回单号不一致，请核对');
            status.textContent = [waybill, order.signed_at ? '已签收 ' + order.signed_at : '签收时间待核实',
                order.origin, order.destination, order.freight ? '账单运费 ' + order.freight + ' 元' : '']
                .filter(Boolean).join('　');
            byId('kyeDetails').hidden = false;
            details.show(order);
            byId('kyeTimeline').open = true;
        } catch (err) {
            if (version === sequence) status.textContent = (action === 'paper' ?
                '回单路由未取得，请核对「查询回单运单号」接口权限。照片可单独查询。' : '') +
                (err.message || '查询未成功，请重试');
        }
    }
    form.onsubmit = event => { event.preventDefault(); lookup('lookup'); };
    byId('trackReceipt').onclick = () => lookup('receipt');
    byId('trackPaper').onclick = () => lookup('paper');
    byId('trackSources').addEventListener('click', event => {
        const link = event.target.closest('[data-track],[data-receipt],[data-paper]');
        if (!link) return;
        number.value = link.dataset.track || link.dataset.receipt || link.dataset.paper;
        form.scrollIntoView({block:'nearest'});
        lookup(link.dataset.paper ? 'paper' : link.dataset.receipt ? 'receipt' : 'lookup');
    });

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
        review.querySelector('p').textContent = [source.bill, source.recipient, customer,
            notes.map(n => n.number).join('、'), pending.split ? '已登记过送货单，请确认本次为分批发货。' : ''].join('\n');
        error.textContent = '';
        review.showModal();
    });
    review.oncancel = event => { if (submit.disabled) event.preventDefault(); };
    back.onclick = () => review.close();
    submit.onclick = async () => {
        if (submit.disabled) return;
        submit.disabled = back.disabled = true;
        try {
            const result = await WMS.api.post(source.bind, pending, {handlesErrors:true});
            window.location.assign(result.url);
        } catch (err) {
            error.textContent = err.message || '请刷新后核对绑定状态';
            submit.disabled = back.disabled = false;
        }
    };
})();
