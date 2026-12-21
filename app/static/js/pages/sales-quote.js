(function () {
    const form = document.getElementById('sales-quote-form');
    const actions = document.getElementById('sales-quote-actions');
    const status = document.querySelector('[data-quote-error]');
    let busy = false;
    let edited = false;
    let prior = '';
    let key;

    async function save(url, data) {
        if (busy) return;
        const submit = form && Array.from(form.elements).find(field => field.type === 'submit');
        if (!data.action && (!submit || submit.disabled || submit.hidden)) return;
        busy = true;
        if (submit) submit.disabled = true;
        status.textContent = '';
        const intent = url + JSON.stringify(data);
        if (intent !== prior) {
            prior = intent;
            key = 'sales-quote-' + Date.now() + '-' + Math.random().toString(36).slice(2);
        }
        try {
            const result = await WMS.api.post(url, data, {headers: {'X-Idempotency-Key': key}});
            if (window.WmsDocumentBrowse?.saved) return window.WmsDocumentBrowse.saved(result.redirect_url);
            if (window.self !== window.top) {
                const url = new URL(result.redirect_url, window.location.href);
                url.searchParams.set('embedded', '1');
                window.location.href = url.href;
            } else {
                window.location.href = result.redirect_url;
            }
        } catch (error) {
            status.textContent = error.message || '报价操作失败，请重试';
            if (submit) submit.disabled = false;
            busy = false;
        }
    }

    if (form) {
        const lines = form.querySelector('[data-quote-lines]');
        const template = document.getElementById('sales-quote-row');
        function addLine(item) {
            const row = template.content.firstElementChild.cloneNode(true);
            if (item) {
                for (const field of ['code', 'quantity', 'price', 'tax_rate']) {
                    row.querySelector('[name="' + field + '"]').value = field === 'tax_rate' ? item[field] * 100 : item[field];
                }
            }
            lines.append(row);
            const input = row.querySelector('[name="code"]');
            const description = row.querySelector('[data-quote-material]');
            description.textContent = item?.name || '';
            WMS.MaterialPicker.create({
                input,
                dropdown: row.querySelector('[data-quote-picker]'),
                onClear() { description.textContent = ''; },
                onSelect(material) {
                    input.value = material.code;
                    description.textContent = [material.name, material.spec, material.unit_name].filter(Boolean).join(' · ');
                    edited = true;
                    row.querySelector('[name="quantity"]').focus();
                }
            });
        }
        const existing = JSON.parse(document.getElementById('saved-quote-lines').textContent);
        if (existing.length) existing.forEach(addLine);
        else addLine();
        lines.id = 'wmsSalesQuoteDraftLines';
        const lineNames = ['code', 'quantity', 'price', 'tax_rate'];
        WMS.DocumentDraft?.attach({
            form, bodyId: lines.id, scope: 'sales-quote',
            dateFields: ['date', 'valid_until'],
            headerFilter: field => ['customer_id','date','valid_until','currency','notes'].includes(field.name),
            captureRows: () => [...lines.rows].map(row => Object.fromEntries(lineNames.flatMap(name => {
                const field = row.querySelector('[name="' + name + '"]');
                return !field || field.disabled || field.readOnly ? [] : [[name, field.value]];
            }))).filter(row => row.code?.trim() || row.quantity || row.price || row.tax_rate),
            restoreRows: savedRows => {
                // Rebuild with the real row constructor so the material picker
                // and remove-line behavior are unchanged after recovery.
                for (const row of [...lines.rows]) row.remove();
                for (const values of savedRows.length ? savedRows : [{}]) {
                    addLine();
                    const row = lines.rows[lines.rows.length - 1];
                    for (const name of lineNames) {
                        if (!Object.hasOwn(values, name)) continue;
                        const field = row.querySelector('[name="' + name + '"]');
                        if (field && !field.disabled && !field.readOnly) field.value = values[name];
                    }
                }
                edited = true;
            }
        });

        ;(globalThis.WmsSheet?.events(form) || form).addEventListener('input', () => { edited = true; });
        form.querySelector('[data-add-line]').addEventListener('click', () => { addLine(); edited = true; });
        lines.addEventListener('click', event => {
            const button = event.target.closest('[data-remove-line]');
            if (button && lines.rows.length > 1) { button.closest('tr').remove(); edited = true; }
        });
        ;(globalThis.WmsSheet?.events(form) || form).addEventListener('submit', event => {
            event.preventDefault();
            const fields = new FormData(form);
            const data = {};
            for (const name of ['customer_id', 'date', 'valid_until', 'currency', 'notes', 'revision']) {
                data[name] = fields.get(name);
            }
            data.items = Array.from(lines.rows, row => ({
                code: row.querySelector('[name="code"]').value.trim(),
                quantity: Number(row.querySelector('[name="quantity"]').value),
                price: Number(row.querySelector('[name="price"]').value),
                tax_rate: Number(row.querySelector('[name="tax_rate"]').value) / 100
            }));
            save(form.dataset.url, data);
        });
    }

    actions?.addEventListener('click', event => {
        if (event.target.closest('[data-print-quote]')) window.print();
        const button = event.target.closest('[data-quote-action]');
        if (!button) return;
        if (edited) { status.textContent = '请先保存当前报价修改'; return; }
        const data = {action: button.dataset.quoteAction, revision: actions.dataset.revision};
        if (data.action === 'convert') {
            data.warehouse_id = Number(document.getElementById('quoteWarehouse').value) || null;
            data.contract_id = Number(document.getElementById('quoteContract').value) || null;
        }
        save(actions.dataset.url, data);
    });
})();
