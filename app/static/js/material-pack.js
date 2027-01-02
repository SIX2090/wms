(() => {
    'use strict';
    const purpose = document.currentScript.dataset.purpose;
    const selector = '.material-qty';
    function identity(row) {
        const code = row.querySelector('.material-code')?.value.trim();
        const source = purpose === 'return' ? row.querySelector('.line-source-in-item-id')?.value :
            row.dataset.sourcePurchaseOrderItemId;
        return new URLSearchParams({code:code || '', source:source || '', purpose}).toString();
    }
    const scope = document.getElementById('wmsDocumentBody') || document;
    const events = window.WmsSheet?.events(scope) || scope;
    events.addEventListener('focusin', async event => {
        if (!event.target.matches(selector)) return;
        const row = event.target.closest('tr');
        if (row && row.querySelector('.material-code')?.value.trim()) await loadPackages(row, event.target);
    });

    WMS.capturePackDraft = row => {
        if (row._restoringPack) return row._restoringPack;
        const input = WMS.packInput(row);
        if (!input.pack_id) return;
        return {...input, key:row.dataset.loadedPack, ratio:row.dataset.packRatio};
    };

    WMS.restorePackDraft = (row, saved) => {
        const qty = row.querySelector('.material-qty');
        if (!qty || (!saved && !row.dataset.packId && !row._restoringPack && !row.dataset.loadedPack)) return;
        row.querySelector('[data-pack]')?.remove();
        delete row.dataset.loadedPack;
        delete row.dataset.packId;
        delete row.dataset.packRatio;
        row._restoringPack = saved;
        if (!saved) return;
        const source = row.querySelector('.line-source-in-item-id');
        if (purpose === 'return' && source && !source.value) {
            source.value = new URLSearchParams(saved.key).get('source') || '';
        }
        loadPackages(row, qty);
    };

    function rejectDraft(row, qty) {
        delete row._restoringPack;
        qty.value = '';
        const price = row.querySelector('.material-price');
        if (price) price.value = '';
        qty.dispatchEvent(new Event('input', {bubbles:true}));
        const warning = document.createElement('small');
        warning.dataset.pack = '';
        warning.className = 'text-warning';
        warning.textContent = '草稿包装或来源已变化，请重新选择单位并核对数量和单价';
        qty.parentElement.appendChild(warning);
        window.showToast?.(warning.textContent, 'warning');
    }

    async function loadPackages(row, qtyInput) {
        const saved = row._restoringPack;
        const id = identity(row);
        if (row.dataset.loadedPack === id) return;
        row.querySelector('[data-pack]')?.remove();
        if (row.dataset.packId) {
            delete row.dataset.packId;
            qtyInput.value = '';
            const price = row.querySelector('.material-price');
            if (price) price.value = '';
        }
        try {
            const result = await WMS.api.getRaw('/api/material-control/packages?' + id);
            if (!row.isConnected || identity(row) !== id || row.dataset.loadedPack === id ||
                    saved !== row._restoringPack) return;
            if (saved && (saved.key !== id || !result.rows.some(p =>
                    String(p.id) === saved.pack_id && String(p.ratio) === saved.ratio &&
                    (!saved.pack_barcode || p.barcode === saved.pack_barcode.toUpperCase())))) {
                rejectDraft(row, qtyInput);
                return;
            }
            row.dataset.loadedPack = id;
            if (!result.rows.length) return;
            const group = document.createElement('div');
            group.dataset.pack = '';
            const select = document.createElement('select');
            select.className = 'form-select form-select-sm';
            select.setAttribute('aria-label', '录入单位');
            select.add(new Option('按基本单位', ''));
            for (const r of result.rows) select.add(new Option(r.label, r.id));
            const preview = document.createElement('small');
            const scan = document.createElement('input');
            scan.className = 'form-control form-control-sm';
            scan.placeholder = '核对包装条码';
            scan.autocomplete = 'off';
            function update() {
                const pack = result.rows.find(r => String(r.id) === select.value);
                const qty = Number(qtyInput.value);
                preview.textContent = pack ? '库存 ' + Number((qty * +pack.ratio).toFixed(6)) + ' ' +
                    pack.base + ' · 单价按' + pack.unit : '';
            }
            select.onchange = () => {
                row.dataset.packId = select.value;
                const pack = result.rows.find(r => String(r.id) === select.value);
                row.dataset.packRatio = String(pack?.ratio || '');
                scan.value = '';
                qtyInput.value = '';
                const price = row.querySelector('.material-price');
                if (price) price.value = pack?.price ?? '';
                qtyInput.dispatchEvent(new Event('input', {bubbles:true}));
                qtyInput.focus();
            };
            scan.onkeydown = e => {
                if (e.key !== 'Enter') return;
                e.preventDefault();
                e.stopPropagation();
                const pack = result.rows.find(r => r.barcode && r.barcode === scan.value.trim().toUpperCase());
                if (!pack || (select.value && select.value !== String(pack.id))) {
                    preview.textContent = '条码冲突，请核对包装';
                    return;
                }
                const entered = scan.value;
                if (!select.value) { select.value = String(pack.id); select.onchange(); }
                scan.value = entered;
                update();
            };
            qtyInput.addEventListener('input', update);
            group.append(select, preview);
            if (result.rows.some(r => r.barcode)) group.append(scan);
            qtyInput.parentElement.appendChild(group);
            if (saved) {
                select.value = row.dataset.packId = saved.pack_id;
                row.dataset.packRatio = saved.ratio;
                scan.value = saved.pack_barcode || '';
                delete row._restoringPack;
                update();
            }
        } catch (error) {
            if (saved && row._restoringPack === saved && row.isConnected && identity(row) === id) {
                window.showToast?.('未能核对包装，请重新聚焦数量后重试', 'warning');
                return;
            }
            window.showToast?.(error.message, 'warning');
        }
    }
    WMS.packInput = row => {
        if (row._restoringPack) return {pack_id:-1};
        const barcode = row.querySelector('[data-pack] input')?.value?.trim();
        if (!row.dataset.packId && !barcode) return {};
        if (identity(row) !== row.dataset.loadedPack) return {pack_id:-1};
        return {pack_id:row.dataset.packId || -1, pack_barcode:barcode};
    };
})();
