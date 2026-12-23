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
    let sequence = 0;
    const requestKeys = new Map();
    const clear = () => {
        sequence++;
        snapshot = null;
        byId('projectDocuments').replaceChildren();
        status.textContent = '';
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
        const currentRequest = sequence;
        try {
            const current = sequence;
            const query = new URLSearchParams({warehouse_id: warehouse.value, expected_date: due.value});
            if (panel.dataset.workOrder) query.set('work_order', panel.dataset.workOrder);
            const result = await WMS.api.getRaw(panel.dataset.shortage + '?' + query);
            if (result.status !== 'success') throw new Error(result.msg);
            if (current !== sequence) return;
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
                row.cells[7].textContent = item.stock + ' / 分配 ' + item.allocated;
                row.cells[7].title = '前序工程试算占用 ' + item.prior + '，单独测算缺 ' + item.single_shortage;
                if (item.next_step) {
                    const detail = document.createElement('details');
                    detail.className = 'small text-wrap';
                    const summary = document.createElement('summary');
                    summary.className = 'text-primary text-nowrap';
                    summary.textContent = '尚需领料 ' + item.still_needed + ' · 草稿 ' + item.pending_issue;
                    detail.append(summary, '实存 ' + item.on_hand + '，实际净领 ' + item.net + '。' + item.next_step);
                    row.cells[2].append(detail);
                }
                if (item.warning) row.cells[10].textContent += ' · ' + item.warning;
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
            if (currentRequest === sequence) status.textContent = error.message || '核算失败';
        }
    });

    for (const button of panel.querySelectorAll('[data-fill-project]')) {
        button.addEventListener('click', () => {
            if (!snapshot) {
                status.textContent = '请先核算当前发料仓。';
                return;
            }
            const rows = Array.from(quantities.rows);
            const checked = rows.filter(row => row.querySelector('input').checked);
            const items = new Map(snapshot.rows.map(item => [item.material_id, item]));
            let filled = 0;
            for (const row of checked.length ? checked : rows) {
                const item = items.get(Number(row.dataset.id));
                const qty = button.dataset.fillProject === 'issue'
                    ? Math.max(0, Math.min(item.stock, item.available_to_issue)) : item.requestable;
                row.querySelector('input[type=number]').value = qty > 0 ? qty : '';
                row.querySelector('input[type=checkbox]').checked = qty > 0;
                if (qty > 0) filled++;
            }
            status.textContent = '已填入 ' + filled + ' 行，请核对数量后生成草稿。' +
                (!due.value ? '需料日期未定，请核对生产安排。' : '');
        });
    }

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
            if (button.dataset.projectDraft.endsWith('/purchase-request')) {
                const warnings = [];
                body.reviewed_orders = {};
                for (const line of items) {
                    const r = snapshot.rows.find(x => x.material_id === line.material_id);
                    if (!r?.review_key) continue;
                    body.reviewed_orders[line.material_id] = r.review_key;
                    warnings.push(r.code + ' ' + r.warning + '，可能重复 ' + Math.min(r.overlap, line.quantity));
                }
                if (warnings.length && !window.confirm(warnings.join('\n') +
                    '\n取消后可催料、调整原单或换供应商。确认仍要追加采购申请？')) return;
            }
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
