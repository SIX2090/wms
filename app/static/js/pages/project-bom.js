(() => {
    const page = document.getElementById('projectBom');
    const save = document.getElementById('bomSave');
    if (!page || !save) return;
    const byId = id => document.getElementById(id);
    const rows = byId('projectBomRows');
    const status = byId('bomStatus');
    const initial = new Map(JSON.parse(page.dataset.items).map(row => [row.code, row]));
    const current = Number(page.dataset.current) || null;
    const paste = byId('bomPaste');
    const pasteStatus = byId('bomPasteStatus');
    const fileMode = byId('bomFileMode');
    const list = byId('bomList');
    let previewNumber = 0;
    let pending = null;
    let requestKey = null;

    function invalidate() {
        previewNumber++;
        pending = null;
        status.textContent = '';
        if (pasteStatus) pasteStatus.textContent = '';
        byId('bomDiff').hidden = true;
    }

    function showEntryMode() {
        invalidate();
        byId('bomPastePanel').hidden = fileMode.checked;
        byId('bomFilePanel').hidden = !fileMode.checked;
        list.hidden = fileMode.checked || (!current && !rows.rows.length);
    }

    if (fileMode) {
        byId('bomEditMode').addEventListener('change', showEntryMode);
        fileMode.addEventListener('change', showEntryMode);
        byId('bomFile').addEventListener('change', invalidate);
        paste.addEventListener('input', invalidate);
        showEntryMode();
    }

    function addOrUpdate(values) {
        const row = Array.from(rows.rows).find(entry => entry.dataset.code === values.code);
        if (row) {
            row.querySelector('.bom-quantity').value = values.quantity;
            row.dataset.unit = values.unit;
            row.cells[3].textContent = values.unit || initial.get(values.code)?.unit_name || '按档案';
            return;
        }
        const added = rows.insertRow();
        added.dataset.code = values.code;
        added.dataset.unit = values.unit;
        for (const value of [values.code, '请在变更明细中核对', '—', values.unit || '按档案']) added.insertCell().textContent = value;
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
        const number = previewNumber;
        status.textContent = '正在核对…';
        try {
            const result = await WMS.api.postRaw(page.dataset.preview, body);
            if (number !== previewNumber) return;
            if (result.status !== 'success') throw new Error(result.msg);
            pending = {...result.payload, revision_id: result.revision_id};
            const source = pending.mode === 'replace' ? '整表导入 · ' + pending.source_name
                : pending.mode === 'restore' ? '采用历史版本' : '用料清单';
            byId('bomDiffTitle').textContent = source + '（' + result.changes.length + ' 项变更）';
            save.textContent = result.revision_id ? '确认保存新版' : '确认建立首版';
            requestKey = crypto.randomUUID();
            byId('bomChanges').replaceChildren();
            for (const line of result.changes) {
                const li = document.createElement('li');
                const action = !line.before ? '新增' : !line.after ? '移除' : '修改';
                if (!line.after) li.className = 'text-danger fw-semibold';
                const amount = !line.before ? line.after : line.before + ' → ' + line.after;
                li.textContent = [action, line.code, line.name, amount, line.unit].join(' ');
                byId('bomChanges').append(li);
            }
            status.textContent = result.stale ? '工程 BOM 已更新。以下变更已与最新版本比较，请重新核对后再保存。'
                : result.changes.length ? '尚未保存。请逐项核对以下变更，确认后生效。' : '工程用量一致。若销售数量有变化，可确认用量仍适用。';
            byId('bomDiff').hidden = false;
        } catch (error) {
            if (number !== previewNumber) return;
            status.textContent = error.message || '核对失败，请重试';
        }
        status.scrollIntoView({block: 'start', container: 'nearest'});
    }

    rows.addEventListener('input', invalidate);
    rows.addEventListener('click', event => {
        const button = event.target.closest('.bom-remove');
        if (button) {
            button.closest('tr').remove();
            showEntryMode();
            status.textContent = rows.rows.length || !current ? '已从本次清单移除，尚未保存。'
                : '清单已空，确认保存后将移除全部物料。';
        }
    });
    byId('bomPasteApply')?.addEventListener('click', () => {
        invalidate();
        const lines = paste.value.split(/\r?\n/).filter(line => line.trim());
        if (!lines.length) {
            pasteStatus.textContent = '请先从 Excel 复制三列数据，粘贴到输入框。';
            return;
        }
        const records = new Map();
        for (const [index, line] of lines.entries()) {
            const cells = line.split('\t').map(value => value.trim());
            const [code, unit, quantity] = cells;
            if (cells.length !== 3 || !code || !quantity || (code === '物料编码' && ['数量', '工程用量'].includes(quantity))) {
                pasteStatus.textContent = '第 ' + (index + 1) + ' 行请按物料编码、库存单位、工程用量三列粘贴，不含表头。';
                return;
            }
            if (records.has(code)) {
                pasteStatus.textContent = '物料编码 ' + code + ' 重复，请合并用量后再粘贴。';
                return;
            }
            if (!Number.isFinite(Number(quantity)) || Number(quantity) <= 0) {
                pasteStatus.textContent = '第 ' + (index + 1) + ' 行用量请填写大于 0 的数字。';
                return;
            }
            records.set(code, {code, unit, quantity});
        }
        records.forEach(addOrUpdate);
        paste.value = '';
        list.hidden = false;
        pasteStatus.textContent = '已填入 ' + records.size + ' 行。请检查用量，再点击“核对清单变更”。';
        list.scrollIntoView({block: 'start', container: 'nearest'});
    });
    byId('bomPreview')?.addEventListener('click', () => {
        if (paste.value.trim()) {
            pasteStatus.textContent = '还有数据未填入清单，请先点击“填入下方清单”或清空粘贴框。';
            paste.focus();
            return;
        }
        preview({revision_id: current, mode: 'patch', items: editedRows()});
    });
    byId('bomImport')?.addEventListener('click', () => {
        const file = byId('bomFile').files[0];
        if (!file) {
            status.textContent = '请选择完整的 .xlsx 用料清单。';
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
                {...pending, note: byId('bomNote')?.value ?? pending.note},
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
