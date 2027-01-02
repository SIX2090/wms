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
    const manualStatus = byId('bomManualStatus');
    const add = byId('bomAdd');
    let previewNumber = 0;
    let pending = null;
    let requestKey = null;
    let modified = false;
    page.addEventListener('input', () => { modified = true; });
    window.WmsLookupGuard = {dirty:()=>modified || !!pending, busy:()=>save.disabled && !!pending};
    (window.WmsSheet?.events(window) || window).addEventListener('beforeunload', event => {
        if (!modified && !pending) return;
        event.preventDefault();
        event.returnValue = true;
    });

    function invalidate() {
        previewNumber++;
        pending = null;
        status.textContent = '';
        if (pasteStatus) pasteStatus.textContent = '';
        byId('bomDiff').hidden = true;
    }

    function showEntryMode() {
        invalidate();
        byId('bomManualHelp').hidden = !manualMode.checked;
        byId('bomPastePanel').hidden = !byId('bomEditMode').checked;
        byId('bomFilePanel').hidden = !fileMode.checked;
        list.hidden = fileMode.checked;
    }

    const codeOf = row => row.querySelector('.bom-code');
    const amountOf = row => row.querySelector('.bom-quantity');
    const empty = row => !row.dataset.code && !codeOf(row).value.trim();

    function updateGrid() {
        let count = 0;
        for (const row of rows.rows) {
            const number = row.sectionRowIndex + 1;
            row.querySelector('.bom-index').textContent = number;
            codeOf(row).setAttribute('aria-label', '第 ' + number + ' 行物料编码');
            if (row.dataset.code) count++;
        }
        byId('bomCount').textContent = '已选 ' + count + ' 种物料';
        byId('bomPreview').disabled = !current && !count;
    }

    function fill(row, material, quantity) {
        const code = material.code;
        row.classList.remove('bom-choosing');
        row.dataset.code = code;
        row.dataset.unit = material.unit;
        codeOf(row).value = code;
        row.querySelector('.bom-name').textContent = material.name;
        row.querySelector('.bom-spec').textContent = material.spec || '未填写';
        row.querySelector('.bom-unit').textContent = material.unit;
        row.querySelector('.bom-remove').setAttribute('aria-label', '移除 ' + code);
        const amount = amountOf(row);
        amount.disabled = false;
        amount.value = quantity;
        amount.setAttribute('aria-label', code + '工程用量');
    }

    function bindRow(row) {
        const input = codeOf(row);
        const amount = amountOf(row);
        const dropdown = row.querySelector('.bom-options');
        let generation = 0;
        function choose(material) {
            invalidate();
            picker.hide();
            generation++;
            if (!material.unit) {
                manualStatus.textContent = '请先在物料档案中补充库存单位。';
                return;
            }
            const duplicate = Array.from(rows.rows).find(other => other !== row && other.dataset.code === material.code);
            if (duplicate) {
                row.classList.remove('bom-choosing');
                input.value = row.dataset.code;
                amount.disabled = !row.dataset.code;
                manualStatus.textContent = material.code + ' 已在第 ' + (duplicate.sectionRowIndex + 1)
                    + ' 行，原用量 ' + (amountOf(duplicate).value || '未填') + '。请在原行填写合计用量，回车返回。';
                duplicate.scrollIntoView({block: 'center', container: 'nearest'});
                const originalAmount = amountOf(duplicate);
                if (!originalAmount.disabled) {
                    originalAmount.focus();
                    originalAmount.select();
                    originalAmount.addEventListener('blur', () => { originalAmount.resumeRow = null; }, {once: true});
                    originalAmount.resumeRow = row;
                } else {
                    codeOf(duplicate).focus();
                }
                return;
            }
            fill(row, material, row.dataset.code === material.code ? amount.value : '');
            manualStatus.textContent = '';
            updateGrid();
            amount.focus();
            amount.select();
        }
        input.addEventListener('input', () => {
            generation++;
            picker.hide();
            row.classList.toggle('bom-choosing', !!row.dataset.code);
            amount.disabled = true;
            manualStatus.textContent = '';
        });
        input.addEventListener('blur', () => {
            generation++;
            picker.hide();
        });
        input.addEventListener('keydown', event => {
            if (event.isComposing || event.keyCode === 229) event.stopImmediatePropagation();
        }, true);
        const picker = WMS.MaterialPicker.create({
            input, dropdown,
            emptyText: '未找到启用的物料，请核对编码、名称或规格。',
            async fetchMaterials(keyword) {
                const seq = generation;
                const result = await WMS.api.getRaw('/api/material/search?quantity_only=1&kw=' + encodeURIComponent(keyword));
                if (seq !== generation || input !== document.activeElement || keyword !== input.value.trim()) {
                    throw new Error('已切换物料');
                }
                WMS.positionDropdown(input, dropdown, {minWidth: 450});
                manualStatus.textContent = result.truncated ? '共 ' + result.total + ' 条匹配，请细化关键词。' : '';
                const exact = result.data.find(item => item.code === keyword);
                return exact ? [exact, ...result.data.filter(item => item !== exact)] : result.data;
            },
            onSelect: choose,
        });
        input.addEventListener('keydown', async event => {
            if (event.key === 'Escape') {
                row.classList.remove('bom-choosing');
                input.value = row.dataset.code;
                amount.disabled = !row.dataset.code;
                generation++;
                return;
            }
            if (event.key !== 'Enter' || event.defaultPrevented) return;
            event.preventDefault();
            const code = input.value.trim();
            if (!code) return;
            const seq = ++generation;
            try {
                const matches = await WMS.api.get('/material/api/by_codes?quantity_only=1&code=' + encodeURIComponent(code));
                if (seq !== generation || input !== document.activeElement) return;
                const exact = matches.find(item => item.code === code) || (matches.length === 1 ? matches[0] : null);
                if (exact) choose({...exact, unit: exact.unit?.name});
                else manualStatus.textContent = '未找到完整编码，请核对或从候选中选择物料。';
            } catch (error) {
                if (seq === generation) manualStatus.textContent = error.message || '查询失败，请重试。';
            }
        });
        amount.addEventListener('keydown', event => {
            if (event.key !== 'Enter' || event.isComposing) return;
            event.preventDefault();
            if (!amount.reportValidity()) return;
            const next = amount.resumeRow?.isConnected ? amount.resumeRow : row.nextElementSibling || appendRow();
            codeOf(next).focus();
            codeOf(next).select();
        });
    }

    function appendRow() {
        const row = byId('bomRowTemplate').content.firstElementChild.cloneNode(true);
        rows.append(row);
        bindRow(row);
        const number = rows.rows.length;
        row.querySelector('.bom-index').textContent = number;
        codeOf(row).setAttribute('aria-label', '第 ' + number + ' 行物料编码');
        return row;
    }

    function incompleteRow() {
        for (const row of rows.rows) {
            if (empty(row)) continue;
            if (codeOf(row).value !== row.dataset.code || amountOf(row).disabled) {
                manualStatus.textContent = '第 ' + (row.sectionRowIndex + 1) + ' 行请选定物料，按 Esc 可恢复原编码。';
                codeOf(row).focus();
                return true;
            }
        }
        return false;
    }

    if (fileMode) {
        for (const row of rows.rows) bindRow(row);
        const blankCount = current ? 1 : 5;
        for (let i = 0; i < blankCount; i++) appendRow();
        updateGrid();
        for (const mode of page.querySelectorAll('[name=bomMode]')) mode.addEventListener('change', showEntryMode);
        byId('bomFile').addEventListener('change', invalidate);
        paste.addEventListener('input', invalidate);
        add.addEventListener('click', () => {
            const row = Array.from(rows.rows).find(empty) || appendRow();
            codeOf(row).focus();
        });
        showEntryMode();
    }

    function editedRows() {
        const changed = [];
        const found = new Set();
        for (const row of rows.rows) {
            if (empty(row)) continue;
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
            WMS.renderProjectBomImpact(byId('bomImpact'), result.impact);
            pending = {...result.payload, revision_id: result.revision_id};
            save.disabled = false;
            const source = pending.source_name ? 'Excel 更新 · ' + pending.source_name
                : pending.mode === 'restore' ? '采用历史版本' : '用料清单';
            byId('bomDiffTitle').textContent = source + '（' + result.changes.length + ' 项变更）';
            save.textContent = result.revision_id ? '确认保存新版' : '确认建立首版';
            requestKey = crypto.randomUUID();
            byId('bomChanges').replaceChildren();
            for (const detail of result.rounding || []) {
                const cell = byId('bomChanges').insertRow().insertCell();
                cell.colSpan = 7;
                cell.className = 'table-warning';
                cell.textContent = '按两位小数四舍五入：' + detail;
            }
            for (const line of result.changes) {
                const row = byId('bomChanges').insertRow();
                const action = !line.before ? '新增' : !line.after ? '移除' : '修改';
                if (!line.after) row.className = 'table-danger fw-semibold';
                const unit = line.change === null ? line.old_unit + ' → ' + line.unit : line.unit;
                for (const value of [action, line.code, line.name, line.spec || '未填写', unit, line.before, line.after]) {
                    row.insertCell().textContent = value;
                }
            }
            for (const [label, lines] of [['缺行，保留待核', result.missing], ['保留', result.unchanged]]) {
                for (const line of lines || []) {
                    const row = byId('bomChanges').insertRow();
                    if (lines === result.missing) row.className = 'table-warning';
                    for (const value of [label, line.code, line.name, line.spec || '未填写', line.unit_name, line.quantity, line.quantity]) {
                        row.insertCell().textContent = value;
                    }
                }
            }
            status.textContent = result.stale ? '工程 BOM 已更新。以下变更已与最新版本比较，请重新核对后再保存。'
                : result.changes.length ? '尚未保存。请逐项核对以下变更，确认后生效。' : '工程用量一致。若销售数量有变化，可确认用量仍适用。';
            if (result.missing?.length) status.textContent += ' 文件缺少 ' + result.missing.length + ' 行，保留原用量，请核对。';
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
        if (!button) return;
        button.closest('tr').remove();
        invalidate();
        if (!rows.rows.length) appendRow();
        updateGrid();
        manualStatus.textContent = current && !Array.from(rows.rows).some(row => row.dataset.code)
            ? '清单已空，确认保存后将移除全部物料。' : '已移除该行，尚未保存。';
    });
    byId('bomPasteApply')?.addEventListener('click', async () => {
        invalidate();
        if (incompleteRow()) return;
        const lines = paste.value.split(/\r?\n/).filter(line => line.trim());
        if (!lines.length) {
            pasteStatus.textContent = '请先从 Excel 复制用料数据，粘贴到输入框。';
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
        const existing = new Map(Array.from(rows.rows).map(row => [row.dataset.code, row]));
        const blanks = Array.from(rows.rows).filter(empty).reverse();
        for (const item of records.values()) {
            fill(existing.get(item.code) || blanks.pop() || appendRow(), item, item.quantity);
        }
        if (!empty(rows.lastElementChild)) appendRow();
        updateGrid();
        manualStatus.textContent = '';
        paste.value = '';
        list.hidden = false;
        byId('bomPreview').disabled = false;
        pasteStatus.textContent = '已填入 ' + records.size + ' 行。请核对名称、规格和用量，再点击“核对清单变更”。';
        list.scrollIntoView({block: 'start', container: 'nearest'});
    });
    byId('bomPreview')?.addEventListener('click', () => {
        if (incompleteRow()) return;
        for (const row of rows.rows) {
            if (!empty(row) && !amountOf(row).reportValidity()) return;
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
            status.textContent = '请选择 .xlsx 用料清单。';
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
            const next = new URL(location.href);
            next.searchParams.delete('version');
            modified = false;
            pending = null;
            location.href = next.href;
        } catch (error) {
            if (error.data?.impact) {
                WMS.renderProjectBomImpact(byId('bomImpact'), error.data.impact);
                pending = null;
            }
            status.textContent = error.message || '保存失败，请重试';
            status.scrollIntoView({block: 'start', container: 'nearest'});
        } finally {
            save.disabled = !pending;
        }
    });
})();
