window.initShipmentSources = function (selectedIds, onChoose) {
    'use strict';
    const byId = id => document.getElementById(id);
    const form = document.querySelector('[data-sources]');
    const picker = byId('sourcePicker');
    const search = byId('sourceSearch');
    const available = byId('availableNotes');
    const checked = new Map();
    let page = 1;
    let sequence = 0;
    function countSelection() {
        const action = form.id === 'shipmentForm' ? '确认下推' : '确认选择';
        byId('addNotes').textContent = action + '（' + checked.size + '）';
        byId('addNotes').disabled = !checked.size;
    }

    async function loadNotes(number) {
        const current = ++sequence;
        const params = new URLSearchParams({q: search.elements.q.value, page: number,
            unlinked: search.elements.unlinked.checked ? 1 : 0});
        available.replaceChildren();
        byId('noteCount').textContent = '查询中…';
        byId('prevNotes').disabled = byId('nextNotes').disabled = true;
        try {
            const result = await WMS.api.getRaw(form.dataset.sources + '?' + params);
            if (current !== sequence) return;
            if (result.status !== 'success') throw new Error(result.msg);
            page = result.page;
            const selected = new Set(selectedIds());
            for (const note of result.data) {
                const tr = available.insertRow();
                const box = document.createElement('input');
                box.type = 'checkbox';
                box.className = 'form-check-input';
                box.setAttribute('aria-label', note.number);
                box.disabled = selected.has(note.source_id);
                box.checked = box.disabled || checked.has(note.source_id);
                box.onchange = () => {
                    if (box.checked) checked.set(note.source_id, note);
                    else checked.delete(note.source_id);
                    countSelection();
                };
                tr.insertCell().append(box);
                for (const value of [note.number, note.day, note.customer, note.contract_no, note.project_name, note.warehouse,
                    note.linked ? '已登记，可分批' : '未登记']) tr.insertCell().textContent = value;
                tr.onclick = e => { if (e.target !== box) box.click(); };
            }
            byId('prevNotes').disabled = page <= 1;
            byId('nextNotes').disabled = page >= result.total_pages;
            byId('noteCount').textContent = result.total ?
                '第 ' + page + ' / ' + result.total_pages + ' 页，共 ' + result.total + ' 张' : '没有符合条件的送货单';
        } catch (err) {
            if (current === sequence) byId('noteCount').textContent = err.message || '查询失败，请重试';
        }
    }

    byId('prevNotes').onclick = () => loadNotes(page - 1);
    byId('nextNotes').onclick = () => loadNotes(page + 1);
    search.onsubmit = event => { event.preventDefault(); loadNotes(1); };
    search.elements.unlinked.onchange = () => loadNotes(1);
    byId('pickNote').onclick = () => {
        checked.clear();
        countSelection();
        picker.showModal();
        loadNotes(1);
    };
    byId('closePicker').onclick = () => picker.close();
    byId('addNotes').onclick = () => {
        if (checked.size && onChoose([...checked.values()]) !== false) picker.close();
    };
    if (picker.hasAttribute('data-auto')) byId('pickNote').click();
};
