(() => {
    const page = document.getElementById('projectBom');
    const save = document.getElementById('bomSave');
    if (!page || !save) return;
    const byId = id => document.getElementById(id);
    const rows = byId('projectBomRows');
    const status = byId('bomStatus');
    const initial = new Map(JSON.parse(page.dataset.items).map(row => [row.code, row]));
    let current = Number(page.dataset.current) || null;
    let pending = null;
    let requestKey = null;

    function invalidate() {
        pending = null;
        byId('bomDiff').hidden = true;
    }

    function addOrUpdate(values) {
        const row = Array.from(rows.rows).find(entry => entry.dataset.code === values.code);
        if (row) {
            row.querySelector('.bom-quantity').value = values.quantity;
            row.dataset.unit = values.unit;
            return;
        }
        const added = rows.insertRow();
        added.dataset.code = values.code;
        added.dataset.unit = values.unit;
        for (const value of [values.code, '', '', values.unit]) added.insertCell().textContent = value;
        const input = document.createElement('input');
        input.type = 'number';
        input.min = '0.01';
        input.step = '0.01';
        input.setAttribute('aria-label', values.code + '工程用量');
        input.className = 'form-control form-control-sm bom-quantity';
        input.value = values.quantity;
        added.insertCell().append(input);
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'btn btn-sm btn-outline-danger bom-remove';
        remove.textContent = '移除';
        added.insertCell().append(remove);
    }

    function editedRows() {
        const changed = [];
        const found = new Set();
        for (const row of rows.rows) {
            const code = row.dataset.code;
            const quantity = row.querySelector('.bom-quantity').value;
            const original = initial.get(code);
            const unit = row.dataset.unit || original?.unit_name || '';
            if (!original || original.quantity !== Number(quantity) || original.unit_name !== unit) {
                changed.push({code, unit, quantity});
            }
            found.add(code);
        }
        for (const code of initial.keys()) {
            if (!found.has(code)) changed.push({code, remove: true});
        }
        return changed;
    }

    async function preview(body) {
        invalidate();
        status.textContent = '正在核对…';
        try {
            const result = await WMS.api.postRaw(page.dataset.preview, body);
            if (result.status !== 'success') throw new Error(result.msg);
            pending = {...result.payload, revision_id: result.revision_id};
            current = result.revision_id;
            requestKey = crypto.randomUUID();
            byId('bomChanges').replaceChildren();
            for (const line of result.changes) {
                const li = document.createElement('li');
                li.textContent = [line.code, line.name, line.before + ' → ' + line.after, line.unit].join(' ');
                byId('bomChanges').append(li);
            }
            status.textContent = result.stale ? '底稿已更新，请核对下列最新差额后保存。'
                : result.changes.length ? '请核对差额。' : '工程用量一致，可确认当前技术版本。';
            byId('bomDiff').hidden = false;
        } catch (error) {
            status.textContent = error.message || '核对失败，请重试';
        }
    }

    rows.addEventListener('input', invalidate);
    rows.addEventListener('click', event => {
        const button = event.target.closest('.bom-remove');
        if (button) {
            button.closest('tr').remove();
            invalidate();
        }
    });
    byId('bomPasteApply')?.addEventListener('click', () => {
        const lines = byId('bomPaste').value.trim().split(/\r?\n/).filter(line => line.trim());
        const seen = new Set();
        const records = lines.map(line => {
            const [code, unit, quantity] = line.split('\t').map(value => value.trim());
            return {code, unit, quantity};
        });
        for (const row of records) {
            if (!row.code || !row.quantity || seen.has(row.code)) {
                status.textContent = '请粘贴物料编码、库存单位和工程用量三列，每个编码一行。';
                return;
            }
            seen.add(row.code);
        }
        records.forEach(addOrUpdate);
        invalidate();
        status.textContent = '已填入，核对后保存。';
    });
    byId('bomPreview')?.addEventListener('click', () => preview({
        revision_id: current, mode: 'patch', items: editedRows(), note: byId('bomNote').value,
    }));
    byId('bomImport')?.addEventListener('click', () => {
        const file = byId('bomFile').files[0];
        if (!file) {
            status.textContent = '请选择完整新版 Excel。';
            return;
        }
        const body = new FormData();
        body.append('file', file);
        if (current) body.append('revision_id', current);
        preview(body);
    });
    byId('bomRestore')?.addEventListener('click', event => preview({
        revision_id: current, mode: 'restore', restore_id: Number(event.currentTarget.dataset.id),
    }));
    save.addEventListener('click', async () => {
        if (!pending || save.disabled) return;
        save.disabled = true;
        try {
            const result = await WMS.api.postRaw(page.dataset.save,
                {...pending, note: byId('bomNote')?.value || pending.note},
                {headers: {'X-Idempotency-Key': requestKey}});
            if (result.status !== 'success') throw new Error(result.msg);
            location.href = location.pathname;
        } catch (error) {
            status.textContent = error.message || '保存失败，请重试';
        } finally {
            save.disabled = false;
        }
    });
})();
