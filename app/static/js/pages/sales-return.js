(function () {
    const form = document.getElementById('sales-return-form');
    if (!form) return;
    const buttons = [...form.querySelectorAll('button[type="submit"]')];
    let saving = false;
    const status = form.querySelector('[data-error]');
    let prior = '';
    let requestKey;

    const boxFilter = form.querySelector('[data-box-filter]');
    boxFilter?.addEventListener('input', () => {
        const query = boxFilter.value.trim().toLowerCase();
        form.querySelectorAll('[data-return-box]').forEach(row => {
            row.hidden = !row.dataset.returnBox.toLowerCase().includes(query);
        });
    });

    form.addEventListener('submit', async function (event) {
        event.preventDefault();
        if (saving) return;
        const fields = new FormData(form);
        const data = {
            order_id: fields.get('order_id') ? Number(fields.get('order_id')) : null,
            shipment_id: Number(fields.get('shipment_id')),
            revision: fields.get('revision') || '',
            date: fields.get('date'),
            warehouse_id: Number(fields.get('warehouse_id')),
            location: fields.get('location') || '',
            remark: fields.get('remark') || '',
        };
        data.items = Array.from(form.querySelectorAll('[data-source-id]:enabled'))
            .filter(input => input.type === 'checkbox' ? input.checked : input.value !== '')
            .map(input => ({source_id: Number(input.dataset.sourceId), quantity: Number(input.value)}));
        if (!data.items.length) {
            status.textContent = '请填写至少一项退货数量';
            return;
        }
        const content = JSON.stringify(data);
        if (prior !== content) {
            prior = content;
            requestKey = 'sales-return-' + Date.now() + '-' + Math.random().toString(36).slice(2);
        }
        saving = true;
        buttons.forEach(button => { button.disabled = true; });
        status.textContent = '';
        let saved = false;
        try {
            const result = await WMS.api.post(form.dataset.url, data, {headers: {'X-Idempotency-Key': requestKey}});
            saved = true;
            if (!await completeSavedStockDocument('/in_order', result)) return;
            window.location.href = event.submitter?.value === 'new' ? form.dataset.returnAdd : result.redirect_url;
        } catch (error) {
            status.textContent = error.message || '保存失败，请重试';
        } finally {
            if (!saved) {
                saving = false;
                buttons.forEach(button => { button.disabled = false; });
            }
        }
    });
})();
