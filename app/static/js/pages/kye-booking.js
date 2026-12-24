(() => {
    'use strict';
    const dialog = document.getElementById('kyeBooking');
    if (!dialog) return;
    const form = dialog.querySelector('form');
    const fields = form.elements;
    const notice = form.querySelector('[role=alert]');
    const send = form.querySelector('[type=submit]');
    let source;
    let busy = false;
    function receiptOptions() {
        const none = fields.receipt.value === '20';
        fields.receipt_count.disabled = none;
        form.querySelector('[data-requirements]').disabled = none;
    }
    fields.receipt.addEventListener('change', receiptOptions);
    for (const button of document.querySelectorAll('button[data-book]')) {
        button.addEventListener('click', () => {
            if (busy) return;
            source = button.dataset;
            form.reset();
            fields.receipt_count.value = source.count;
            receiptOptions();
            form.querySelector('[data-summary]').textContent = source.summary;
            notice.textContent = '';
            dialog.showModal();
        });
    }
    for (const button of dialog.querySelectorAll('[data-close]')) {
        button.addEventListener('click', () => { if (!busy) dialog.close(); });
    }
    dialog.addEventListener('cancel', e => { if (busy) e.preventDefault(); });
    form.addEventListener('input', e => {
        if (e.target !== fields.confirm) fields.confirm.checked = false;
    });
    form.addEventListener('submit', async e => {
        e.preventDefault();
        if (busy || !source || !fields.confirm.checked) return;
        const input = new FormData(form);
        const payload = Object.fromEntries(input);
        for (const key of ['packages', 'service', 'receipt']) payload[key] = Number(payload[key]);
        payload.receipt_count = Number(input.get('receipt_count') || 1);
        payload.requirements = input.getAll('requirements');
        payload.weight = payload.weight || null;
        payload.volume = payload.volume || null;
        payload.version = Number(source.version);
        payload.environment = source.env;
        payload.confirm = true;
        busy = send.disabled = true;
        notice.textContent = '正在提交，请勿重复预约…';
        try {
            await WMS.api.post(source.book, payload, {handlesErrors:true});
            window.location.reload();
        } catch (err) {
            notice.textContent = err.message || '未取得结果，请刷新核对，勿重复预约。';
            fields.confirm.checked = false;
            busy = send.disabled = false;
        }
    });
})();
