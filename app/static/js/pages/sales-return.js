(function () {
    const form = document.querySelector('#addForm[data-return-add]');
    if (!form) return;
    // Read-only and editing use the same browser column order and widths.
    window.setupDynamicDetailColumnControls?.({
        tableSelector: form.querySelector('#materialTable'),
        orderKey: 'sales_return_detail_col_order_v1',
        widthKey: 'sales_return_detail_col_widths_v1',
        lockedColumns: ['row_no', 'chk', 'label', 'action'],
        minWidths: {row_no:50, box_no:160, material_code:100, brand:80,
            material_name:120, quantity:80, price:80, amount:90, remark:100},
    });
    // The shared toolbar may already own the nodes when this deferred script loads.
    const buttons = Array.from(form.elements).filter(field => field.type === 'submit');
    let saving = false;
    const status = form.querySelector('[data-error]');
    let prior = '';
    let requestKey;
    const warehouseField = form.elements.namedItem('warehouse_id');
    const stockCells = Array.from(form.querySelectorAll('[data-return-stock]'));
    let stockRequest = 0;
    let stockFor = warehouseField?.value;
    async function syncStock() {
        const request = ++stockRequest;
        const warehouse = warehouseField.value;
        stockFor = warehouse;
        stockCells.forEach(cell => { cell.textContent = warehouse ? '查询中…' : '请选仓'; });
        if (!warehouse) return;
        const params = new URLSearchParams({
            stock: '1', stock_warehouse_id: warehouse,
            shipment_id: form.elements.namedItem('shipment_id').value,
        });
        try {
            const result = await WMS.api.getRaw(form.dataset.returnAdd + '?' + params);
            if (request !== stockRequest || !form.isConnected || warehouseField.value !== warehouse) return;
            stockCells.forEach(cell => {
                cell.textContent = String(result.stock[cell.dataset.returnStock] ?? 0);
            });
        } catch (_) {
            if (request !== stockRequest || !form.isConnected || warehouseField.value !== warehouse) return;
            stockCells.forEach(cell => { cell.textContent = '查询失败'; });
        }
    }
    warehouseField?.addEventListener('change', syncStock);

    const boxFilter = form.querySelector('[data-box-filter]');
    const summary = form.querySelector('[data-return-summary]');
    const quantityTotal = form.querySelector('[data-return-quantity]');
    const amountTotal = form.querySelector('[data-return-total]');
    const showAll = form.querySelector('[data-show-all-returns]');
    function selectedInputs() {
        return Array.from(form.querySelectorAll('[data-source-id]:enabled'))
            .filter(input => input.type === 'checkbox' ? input.checked : input.value !== '');
    }
    function updateSummary() {
        const selected = selectedInputs();
        const chosen = new Set(selected);
        let amountCents = 0;
        for (const row of form.querySelectorAll('[data-return-box]')) {
            const line = row.querySelector('[data-source-id]');
            const amount = row.querySelector('[data-return-amount]');
            if (amount && amount.dataset.unitPrice !== undefined) {
                const cents = line && chosen.has(line)
                    ? Math.round(window.WMSMoney.product(line.value, amount.dataset.unitPrice) * 100) : null;
                amount.textContent = cents === null ? '' : (cents / 100).toFixed(2);
                if (cents !== null) amountCents += cents;
            }
        }
        if (quantityTotal) quantityTotal.textContent = String(Number(selected.reduce((sum, line) => sum + Number(line.value), 0).toFixed(4)));
        if (amountTotal) amountTotal.textContent = (amountCents / 100).toFixed(2);
        const hidden = selected.filter(input => input.closest('[data-return-box]').hidden).length;
        summary.textContent = '已选 ' + selected.length + ' 行' +
            (hidden ? '，其中 ' + hidden + ' 行被筛选隐藏，请核对后保存。' : '');
        summary.classList.toggle('text-danger', hidden > 0);
        showAll.hidden = !boxFilter.value;
        return hidden;
    }
    function filterRows() {
        const query = boxFilter.value.trim().toLowerCase();
        form.querySelectorAll('[data-return-box]').forEach(row => {
            row.hidden = !row.dataset.returnBox.toLowerCase().includes(query);
        });
        updateSummary();
    }
    boxFilter.addEventListener('input', filterRows);
    showAll.addEventListener('click', () => {
        boxFilter.value = '';
        filterRows();
        boxFilter.focus();
    });
    const events = target => globalThis.WmsSheet?.events(target) || target;
    events(form).addEventListener('input', event => {
        if (event.target.matches('[data-source-id]')) updateSummary();
    });
    filterRows();

    const returnControls = () => Array.from(form.querySelectorAll('#materialTableBody [data-source-id]'));
    WMS.DocumentDraft?.attach({
        form, bodyId: 'materialTableBody',
        scope: 'sales-return:' + (form.elements.order_id.value || 'new'),
        dateFields: ['date'],
        headerFilter: field => ['date', 'warehouse_id', 'location', 'remark'].includes(field.name),
        captureRows: () => returnControls().map(field => ({
            sourceId: field.dataset.sourceId, kind: field.type, limit: field.max || '',
            step: field.step || '', disabled: field.disabled,
            quantity: field.type === 'checkbox' ? (field.checked ? '1' : '') : field.value
        })),
        restoreRows: savedRows => {
            const saved = new Map(savedRows.map(item => [item.sourceId, item]));
            for (const field of returnControls()) {
                const item = saved.get(field.dataset.sourceId);
                if (!item || field.disabled || item.kind !== field.type ||
                    item.limit !== (field.max || '') || item.step !== (field.step || '')) continue;
                if (field.type === 'checkbox') field.checked = item.quantity === '1';
                else {
                    const old = field.value;
                    field.value = item.quantity;
                    if (!field.validity.valid) field.value = old;
                }
            }
            updateSummary();
            if (warehouseField && warehouseField.value !== stockFor) syncStock();
        }
    });

    // Session history can restore controls after the initial script (and after
    // pageshow itself) without dispatching input/change events.
    events(window).addEventListener('pageshow', event => {
        if (!event.persisted && performance.getEntriesByType('navigation')[0]?.type !== 'back_forward') return;
        setTimeout(() => {
            if (!summary.isConnected) return;
            filterRows();
            if (warehouseField && warehouseField.value !== stockFor) syncStock();
        }, 0);
    });

    events(form).addEventListener('submit', async function (event) {
        event.preventDefault();
        if (saving) return;
        if (updateSummary()) {
            showAll.focus();
            return;
        }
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
        data.items = selectedInputs()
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
            data.save_and_complete = true;
            const result = await WMS.api.post(form.dataset.url, data, {headers: {'X-Idempotency-Key': requestKey}});
            saved = true;
            if (!await completeSavedStockDocument('/in_order', result)) return;
            if (window.WmsDocumentBrowse?.saved) return window.WmsDocumentBrowse.saved(event.submitter?.value === 'new' ? form.dataset.returnAdd : result.redirect_url);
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
