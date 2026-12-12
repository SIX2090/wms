(() => {
    const review = document.querySelector('[data-project-review]');
    if (review) {
        review.addEventListener('click', async () => {
            review.disabled = true;
            try {
                const result = await WMS.api.postRaw(review.dataset.projectReview,
                    {revision_id: Number(review.dataset.revision)},
                    {headers: {'X-Idempotency-Key': crypto.randomUUID()}});
                if (result.status !== 'success') throw new Error(result.msg);
                location.reload();
            } catch (error) {
                document.getElementById('projectReviewStatus').textContent = error.message;
                review.disabled = false;
            }
        });
    }
    const panel = document.getElementById('projectOperations');
    if (!panel) return;
    const byId = id => document.getElementById(id);
    const status = byId('projectOperationStatus');
    const warehouse = byId('projectWarehouse');
    const due = byId('projectDue');
    const quantities = byId('projectQuantities');
    let snapshot = null;
    const requestKeys = new Map();
    const clear = () => {
        snapshot = null;
        quantities.replaceChildren();
    };
    warehouse.addEventListener('change', clear);
    due.addEventListener('change', clear);

    byId('projectCalculate').addEventListener('click', async () => {
        clear();
        if (!warehouse.value) {
            status.textContent = '请选择领料仓。';
            return;
        }
        try {
            const query = new URLSearchParams({warehouse_id: warehouse.value, expected_date: due.value});
            const result = await WMS.api.getRaw(panel.dataset.shortage + '?' + query);
            if (result.status !== 'success') throw new Error(result.msg);
            snapshot = result;
            const showDocuments = byId('projectDocuments');
            showDocuments.replaceChildren();
            for (const doc of result.documents) {
                const link = document.createElement('a');
                link.href = doc.url;
                link.className = 'd-inline-block me-3';
                link.textContent = doc.number;
                showDocuments.append(link);
            }
            for (const item of snapshot.rows) {
                const row = quantities.insertRow();
                const check = document.createElement('input');
                check.type = 'checkbox';
                check.setAttribute('aria-label', '选择 ' + item.code);
                row.dataset.id = item.material_id;
                row.insertCell().append(check);
                for (const text of [item.code, item.name, item.spec || '未填写', item.total, item.issued, item.returned,
                    item.stock, item.unordered, item.inbound, item.other_supply, item.received,
                    item.shortage, item.requestable, item.available_to_issue, item.surplus]) {
                    row.insertCell().textContent = text;
                }
                const quantityInput = document.createElement('input');
                quantityInput.type = 'number';
                quantityInput.className = 'form-control form-control-sm';
                quantityInput.min = '0.01';
                quantityInput.step = '0.01';
                quantityInput.setAttribute('aria-label', item.code + '本次数量');
                quantityInput.addEventListener('input', () => { check.checked = Number(quantityInput.value) > 0; });
                row.insertCell().append(quantityInput);
            }
            status.textContent = '工程 BOM 版本 ' + snapshot.version + '，请勾选本次物料并填写数量。';
        } catch (error) {
            status.textContent = error.message || '核算失败';
        }
    });

    for (const button of panel.querySelectorAll('[data-project-draft]')) {
        button.addEventListener('click', async () => {
            if (!snapshot || button.disabled) {
                status.textContent = '请先核算当前工程用料。';
                return;
            }
            const items = Array.from(quantities.rows).filter(row => row.querySelector('[type=checkbox]').checked)
                .map(row => ({material_id: Number(row.dataset.id), quantity: Number(row.querySelector('[type=number]').value)}));
            if (!items.length || items.some(item => item.quantity <= 0)) {
                status.textContent = '请勾选物料并填写大于零的本次数量。';
                return;
            }
            const body = {revision_id: snapshot.revision_id, warehouse_id: Number(warehouse.value),
                expected_date: due.value || null, work_order_id: Number(panel.dataset.workOrder) || null,
                location: byId('projectLocation')?.value || '', items};
            const identity = button.dataset.projectDraft + JSON.stringify(body);
            if (!requestKeys.has(identity)) requestKeys.set(identity, crypto.randomUUID());
            button.disabled = true;
            try {
                const result = await WMS.api.postRaw(button.dataset.projectDraft, body,
                    {headers: {'X-Idempotency-Key': requestKeys.get(identity)}});
                if (result.status !== 'success') throw new Error(result.msg);
                location.href = result.url;
            } catch (error) {
                status.textContent = error.message || '保存失败，请先核对最新工程数据';
            } finally {
                button.disabled = false;
            }
        });
    }
})();
