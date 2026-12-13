(() => {
    'use strict';
    const byId = id => document.getElementById(id);
    const form = byId('shipmentForm');
    const rows = byId('noteRows');
    const picker = byId('sourcePicker');
    const search = byId('sourceSearch');
    const available = byId('availableNotes');
    const checked = new Map();
    const field = (line, key) => line.querySelector('[name="' + key + '"]');
    let page = 1;
    let sequence = 0;

    function appendNote(note) {
        const line = byId('manualLine').content.firstElementChild.cloneNode(true);
        if (note) {
            line.dataset.source = note.source_id;
            for (const key of ['number', 'customer', 'contract_no', 'project_name', 'destination']) {
                field(line, key).value = note[key];
                field(line, key).readOnly = key !== 'destination';
            }
            if (!form.elements.origin.value) form.elements.origin.value = note.origin;
        }
        rows.append(line);
        if (window.initFlatpickrDates) window.initFlatpickrDates(line);
    }

    function removeNote(line) {
        const picker = field(line, 'returned_on')._flatpickr;
        if (picker) picker.destroy();
        line.remove();
    }

    byId('manualNote').onclick = () => appendNote();
    rows.addEventListener('click', event => {
        if (!event.target.matches('[data-remove]')) return;
        removeNote(event.target.closest('tr'));
    });
    rows.addEventListener('change', event => {
        if (event.target.name !== 'returned') return;
        const date = field(event.target.closest('tr'), 'returned_on');
        date.disabled = !event.target.checked;
        const value = date.disabled ? '' : form.dataset.today;
        const picker = date._flatpickr;
        if (picker) {
            (picker.mobileInput || picker.altInput).disabled = date.disabled;
            picker.setDate(value);
        } else date.value = value;
    });

    function countSelection() {
        byId('addNotes').textContent = '确认下推（' + checked.size + '）';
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
            const selected = new Set(Array.from(rows.rows, r => Number(r.dataset.source)));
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
        for (const line of Array.from(rows.rows)) {
            if (!line.dataset.source && !['number', 'customer', 'contract_no', 'project_name', 'destination', 'returned_on'].some(
                key => field(line, key).value)) removeNote(line);
        }
        checked.forEach(appendNote);
        picker.close();
    };
    if (picker.hasAttribute('data-auto')) byId('pickNote').click();

    form.onsubmit = async event => {
        event.preventDefault();
        const save = form.querySelector('[type=submit]');
        if (save.disabled) return;
        const error = byId('shipmentError');
        error.textContent = '';
        if (!rows.rows.length) {
            error.textContent = '请选择送货单或添加手工行';
            return;
        }
        const data = {key: form.dataset.key, id: Number(form.dataset.id) || null,
            version: Number(form.dataset.version) || null, signed: form.elements.signed.value === '1'};
        for (const key of ['shipped_on', 'carrier', 'origin', 'waybill', 'payment', 'remark']) {
            data[key] = form.elements[key].value;
        }
        if (form.elements.freight) data.freight = form.elements.freight.value || null;
        data.notes = Array.from(rows.rows, line => ({
            source_id: Number(line.dataset.source) || null, number: field(line, 'number').value,
            customer: field(line, 'customer').value, destination: field(line, 'destination').value,
            contract_no: line.dataset.source ? undefined : field(line, 'contract_no').value,
            project_name: line.dataset.source ? undefined : field(line, 'project_name').value,
            returned_on: field(line, 'returned_on').value || null
        }));
        save.disabled = true;
        try {
            const result = await WMS.api.post(form.dataset.save, data);
            window.location.assign(result.url + (window.self === window.top ? '' : '?embedded=1'));
        } catch (err) {
            error.textContent = err.message || '保存失败，请核对后重试';
            save.disabled = false;
        }
    };
})();
