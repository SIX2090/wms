(() => {
    const byId = id => document.getElementById(id);
    const page = byId('salesEquipment');
    if (!page) return;
    const editable = page.dataset.editable === '1';
    const rows = byId('equipmentRows');
    const status = byId('equipmentStatus');
    const lines = JSON.parse(page.dataset.lines);
    const prepared = JSON.parse(page.dataset.devices);
    const receipts = JSON.parse(page.dataset.receipts);
    const keys = new Map();

    function append(device) {
        const row = rows.insertRow();
        const cell = key => {
            const td = row.insertCell();
            td.dataset.columnKey = key;
            return td;
        };
        row.dataset.deviceId = device.id || '';
        row.dataset.receiptItemId = device.receipt_item_id || '';
        row.dataset.inDraft = device.in_draft ? '1' : '';
        const check = document.createElement('input');
        check.type = 'checkbox';
        check.setAttribute('aria-label', '选择此台设备');
        check.checked = Boolean(device.in_draft || (!device.id && !device.used));
        check.disabled = !editable || Boolean(device.used);
        cell('chk').append(check);
        const select = document.createElement('select');
        select.className = 'form-select form-select-sm';
        select.setAttribute('aria-label', '来源销售明细');
        for (const line of lines) {
            const option = new Option(line.id + ' · ' + line.code + ' ' + line.name, line.id);
            select.append(option);
        }
        select.value = device.line_id || lines[0]?.id || '';
        select.disabled = !editable || Boolean(device.id || device.receipt_item_id);
        cell('source_line').append(select);
        for (const [field, title] of [['box_no', '箱体编号'], ['name', '设备名称'], ['spec', '型号']]) {
            const input = document.createElement('input');
            input.type = 'text';
            input.className = 'form-control form-control-sm';
            input.maxLength = 100;
            input.dataset.field = field;
            input.setAttribute('aria-label', title);
            input.value = device[field] || '';
            input.readOnly = !editable || Boolean(device.used) || (field === 'box_no' && Boolean(device.receipt_item_id && device.box_no));
            cell(field).append(input);
        }
        cell('quantity').textContent = '1';
        const actions = cell('actions');
        actions.textContent = device.shipped ? '已发货' : device.used || device.in_draft ? '草稿占用' : '待发';
        if (device.outbound_id) {
            const link = document.createElement('a');
            link.className = 'ms-2';
            link.href = '/out_order/' + device.outbound_id;
            link.textContent = '查看销售单';
            actions.append(link);
        }
        if (editable && !device.used && !device.in_draft) {
            const remove = document.createElement('button');
            remove.type = 'button';
            remove.className = 'btn btn-sm btn-link';
            remove.textContent = '移除';
            remove.addEventListener('click', async () => {
                if (!device.id) {
                    row.remove();
                    return;
                }
                if (!await showConfirm('移除此台未发货的设备登记？', {title: '移除设备'})) return;
                try {
                    const result = await WMS.api.postRaw(page.dataset.remove, {id: device.id},
                        {headers: {'X-Idempotency-Key': crypto.randomUUID()}});
                    if (result.status !== 'success') throw new Error(result.msg);
                    row.remove();
                } catch (error) {
                    status.textContent = error.message || '移除失败';
                }
            });
            actions.append(remove);
        }
    }

    prepared.forEach(append);
    const preferred = receipts.filter(r => r.preferred && !r.box_no);
    if (preferred.length === 1 && !prepared.some(row => row.line_id === preferred[0].line_id)) {
        const receipt = preferred[0];
        const line = lines.find(item => item.id === receipt.line_id);
        const count = Math.min(receipt.remaining, line.quantity - line.shipped);
        if (Number.isInteger(count) && count > 0 && count <= 200) {
            for (let i = 0; i < count; i++) append({line_id: receipt.line_id, receipt_item_id: receipt.id});
            status.textContent = '已带入 ' + receipt.order_no + '，请逐台填箱号，只勾选本次发货设备。';
        }
    }
    byId('selectEquipment').addEventListener('change', event => {
        for (const input of rows.querySelectorAll('[type=checkbox]:not(:disabled)')) input.checked = event.target.checked;
    });
    byId('addEquipment')?.addEventListener('click', () => append({}));
    byId('pasteEquipment')?.addEventListener('click', () => {
        const records = [];
        for (const value of byId('equipmentPaste').value.trim().split(/\r?\n/).filter(line => line.trim())) {
            const [source, box, name, spec] = value.split('\t').map(part => part.trim());
            const matches = lines.filter(line => String(line.id) === source || line.code === source);
            if (matches.length !== 1) {
                status.textContent = '无法唯一定位销售来源 ' + source + '，请使用页面中的销售行 ID。';
                return;
            }
            records.push({line_id: matches[0].id, box_no: box, name, spec});
        }
        records.forEach(append);
    });
    byId('addReceiptEquipment')?.addEventListener('click', () => {
        const receipt = receipts.find(row => row.id === Number(byId('equipmentReceipt').value));
        if (receipt) append({line_id: receipt.line_id, box_no: receipt.box_no, receipt_item_id: receipt.id});
    });

    for (const [id, mode] of [['saveEquipment', 'save'], ['draftEquipment', 'draft']]) {
        byId(id)?.addEventListener('click', async event => {
            const selected = Array.from(rows.rows).filter(row => row.querySelector('[type=checkbox]').checked);
            const devices = selected.filter(row => mode === 'draft' || !row.dataset.inDraft).map(row => ({
                line_id: Number(row.querySelector('select').value),
                id: Number(row.dataset.deviceId) || null,
                receipt_item_id: Number(row.dataset.receiptItemId) || null,
                ...Object.fromEntries(Array.from(row.querySelectorAll('[data-field]'), input => [input.dataset.field, input.value])),
            }));
            if (!devices.length || (mode === 'draft' && devices.some(device => !device.box_no.trim()))) {
                status.textContent = mode === 'draft' ? '请勾选本批设备并填写箱体编号。' : '请选择可登记设备。';
                return;
            }
            const key = mode + JSON.stringify(devices);
            if (!keys.has(key)) keys.set(key, crypto.randomUUID());
            const button = event.currentTarget;
            button.disabled = true;
            try {
                const result = await WMS.api.postRaw(page.dataset[mode], {devices},
                    {headers: {'X-Idempotency-Key': keys.get(key)}});
                if (result.status !== 'success') throw new Error(result.msg);
                if (mode === 'draft') location.href = result.url;
                else location.reload();
            } catch (error) {
                status.textContent = error.message || '保存失败，请刷新核对。';
            } finally {
                button.disabled = false;
            }
        });
    }
})();
