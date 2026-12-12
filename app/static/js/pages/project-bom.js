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
    const manualMode = byId('bomManualMode');
    const codeInput = byId('bomCode');
    const amount = byId('bomAmount');
    const manualStatus = byId('bomManualStatus');
    const add = byId('bomAdd');
    let selected = null;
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
        byId('bomManual').hidden = !manualMode.checked;
        byId('bomManualHelp').hidden = !manualMode.checked;
        manualStatus.hidden = !manualMode.checked;
        byId('bomPastePanel').hidden = !byId('bomEditMode').checked;
        byId('bomFilePanel').hidden = !fileMode.checked;
        list.hidden = fileMode.checked || (!manualMode.checked && !current && !rows.rows.length);
        byId('bomPreview').disabled = !current && !rows.rows.length;
    }

    function resetMaterial() {
        selected = null;
        byId('bomName').textContent = '待查询';
        byId('bomSpec').textContent = byId('bomUnit').textContent = '—';
        amount.value = '';
        amount.disabled = add.disabled = true;
        add.textContent = '加入清单';
        manualStatus.textContent = '';
    }

    function findRow(code) {
        return Array.from(rows.rows).find(entry => entry.dataset.code === code);
    }

    async function lookup() {
        invalidate();
        resetMaterial();
        const code = codeInput.value.trim();
        if (!code) {
            manualStatus.textContent = '请先输入物料编码。';
            codeInput.focus();
            return;
        }
        const number = previewNumber;
        manualStatus.textContent = '正在查询物料…';
        try {
            const matches = await WMS.api.get('/material/api/by_codes?quantity_only=1&code=' + encodeURIComponent(code));
            if (number !== previewNumber) return;
            const material = matches.find(item => item.code === code) || (matches.length === 1 ? matches[0] : null);
            if (!material) throw new Error(matches.length ? '请按档案核对编码大小写。' : '没有找到启用的物料，请核对编码。');
            if (!material.unit?.name) throw new Error('请先在物料档案中补充库存单位。');
            selected = material;
            codeInput.value = material.code;
            byId('bomName').textContent = material.name;
            byId('bomSpec').textContent = material.spec || '未填写';
            byId('bomUnit').textContent = material.unit.name;
            const row = findRow(material.code);
            amount.disabled = add.disabled = false;
            if (row) {
                amount.value = row.querySelector('.bom-quantity').value;
                add.textContent = '更新总量';
            }
            manualStatus.textContent = row ? '清单已有该编码。请填写新的总用量，更新后替换原数量。' : '请核对名称、规格和单位，再填写工程总用量。';
            amount.focus();
            amount.select();
        } catch (error) {
            if (number === previewNumber) manualStatus.textContent = error.message || '查询失败，请重试。';
        }
    }

    function applyManual() {
        if (!selected || !amount.reportValidity()) return;
        invalidate();
        const {code, name, spec, unit} = selected;
        const message = (findRow(code) ? '已更新' : '已加入') + ' ' + code + ' ' + name + '，总用量 ' + amount.value + ' ' + unit.name + '。';
        addOrUpdate({code, name, spec, unit: unit.name, quantity: amount.value});
        codeInput.value = '';
        resetMaterial();
        manualStatus.textContent = message + '可继续录入，或核对清单变更。';
        byId('bomPreview').disabled = false;
        codeInput.focus();
    }

    if (fileMode) {
        manualMode.addEventListener('change', showEntryMode);
        codeInput.addEventListener('input', () => {
            invalidate();
            resetMaterial();
        });
        byId('bomLookup').addEventListener('click', lookup);
        add.addEventListener('click', applyManual);
        byId('bomManual').addEventListener('keydown', event => {
            if (event.key !== 'Enter' || event.isComposing || event.target.tagName !== 'INPUT') return;
            event.preventDefault();
            if (event.target === codeInput) lookup();
            else applyManual();
        });
        byId('bomEditMode').addEventListener('change', showEntryMode);
        fileMode.addEventListener('change', showEntryMode);
        byId('bomFile').addEventListener('change', invalidate);
        paste.addEventListener('input', invalidate);
        showEntryMode();
    }

    function addOrUpdate(values) {
        const row = findRow(values.code);
        if (row) {
            row.querySelector('.bom-quantity').value = values.quantity;
            row.dataset.unit = values.unit;
            row.cells[1].textContent = values.name;
            row.cells[2].textContent = values.spec || '未填写';
            row.cells[3].textContent = values.unit;
            return;
        }
        const added = rows.insertRow();
        added.dataset.code = values.code;
        added.dataset.unit = values.unit;
        for (const value of [values.code, values.name, values.spec || '未填写', values.unit]) added.insertCell().textContent = value;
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
                const row = byId('bomChanges').insertRow();
                const action = !line.before ? '新增' : !line.after ? '移除' : '修改';
                if (!line.after) row.className = 'table-danger fw-semibold';
                for (const value of [action, line.code, line.name, line.spec || '未填写', line.unit, line.before, line.after]) {
                    row.insertCell().textContent = value;
                }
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

    rows.addEventListener('input', () => {
        invalidate();
        if (selected) resetMaterial();
    });
    rows.addEventListener('click', event => {
        const button = event.target.closest('.bom-remove');
        if (button) {
            button.closest('tr').remove();
            if (selected) resetMaterial();
            showEntryMode();
            status.textContent = rows.rows.length || !current ? '已从本次清单移除，尚未保存。'
                : '清单已空，确认保存后将移除全部物料。';
        }
    });
    byId('bomPasteApply')?.addEventListener('click', async () => {
        invalidate();
        const lines = paste.value.split(/\r?\n/).filter(line => line.trim());
        if (!lines.length) {
            pasteStatus.textContent = '请先从 Excel 复制三列数据，粘贴到输入框。';
            return;
        }
        const records = new Map();
        for (const [index, line] of lines.entries()) {
            const cells = line.split('\t').map(value => value.trim());
            const code = cells[0];
            const [unit, quantity] = cells.slice(-2);
            if (![3, 5].includes(cells.length) || !code || !quantity || (code === '物料编码' && ['数量', '工程用量'].includes(quantity))) {
                pasteStatus.textContent = '第 ' + (index + 1) + ' 行请粘贴示例五列，或编码、库存单位、工程用量三列，不含表头。';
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
        // Reuse the read-only preview so pasted names and specs never override the material record.
        const number = previewNumber;
        pasteStatus.textContent = '正在按编码核对物料…';
        try {
            const result = await WMS.api.postRaw(page.dataset.preview, {
                mode: 'patch', revision_id: current, items: Array.from(records.values()),
            });
            if (number !== previewNumber) return;
            if (result.status !== 'success') throw new Error(result.msg);
            if (result.stale) throw new Error('工程 BOM 已更新，请刷新后再粘贴。');
            const changes = new Map(result.changes.map(line => [line.code, line]));
            for (const item of records.values()) {
                const material = changes.get(item.code) || initial.get(item.code);
                item.name = material.name;
                item.spec = material.spec;
                item.unit = material.unit || material.unit_name;
            }
        } catch (error) {
            if (number === previewNumber) pasteStatus.textContent = error.message || '核对物料失败，请重试。';
            return;
        }
        records.forEach(addOrUpdate);
        if (selected) resetMaterial();
        paste.value = '';
        list.hidden = false;
        byId('bomPreview').disabled = false;
        pasteStatus.textContent = '已填入 ' + records.size + ' 行。请核对名称、规格和用量，再点击“核对清单变更”。';
        list.scrollIntoView({block: 'start', container: 'nearest'});
    });
    byId('bomPreview')?.addEventListener('click', () => {
        if (codeInput.value.trim()) {
            manualMode.checked = true;
            showEntryMode();
            manualStatus.textContent = '手工输入的物料尚未加入清单，请先加入或清空编码。';
            codeInput.focus();
            return;
        }
        if (paste.value.trim()) {
            byId('bomEditMode').checked = true;
            showEntryMode();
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
