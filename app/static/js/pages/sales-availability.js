(function() {
    'use strict';
    const panel = document.querySelector('[data-sales-availability]');
    if (!panel) return;
    const warehouse = document.querySelector('select[name="warehouse_id"]');
    const message = panel.querySelector('[data-availability-message]');
    const table = panel.querySelector('table');
    const tbody = table.tBodies[0];
    let context = '';
    let version = 0;

    function display(items, selection) {
        tbody.replaceChildren();
        Object.entries(items).forEach(([code, row]) => {
            const cells = [code, row.physical, row.other_committed, row.available];
            if (selection) cells.push(row.remaining, row.open_draft ? '待处理 ' + row.open_draft : row.pushable);
            const tr = tbody.insertRow();
            cells.forEach(value => { tr.insertCell().textContent = value; });
        });
        table.hidden = !tbody.rows.length;
    }

    function selectionState() {
        const codes = [...new Set(Array.from(
            document.querySelectorAll('#materialTableBody .material-code, [data-sales-material]'),
            field => (field.dataset.salesMaterial || field.value || '').trim()
        ).filter(Boolean))];
        const selectedWarehouse = warehouse?.value || '';
        return {codes, selectedWarehouse, key: JSON.stringify([selectedWarehouse, codes])};
    }

    async function refresh() {
        const {codes, selectedWarehouse, key: next} = selectionState();
        if (next === context) return;
        context = next;
        const requestVersion = ++version;
        const isCurrent = () => requestVersion === version && selectionState().key === next;
        display({});
        if ((warehouse && !selectedWarehouse) || !codes.length) {
            message.textContent = warehouse && !selectedWarehouse ? '请选择发货仓库' : '请先选择物料';
            return;
        }
        message.textContent = '正在查询…';
        try {
            if (panel.dataset.selectionUrl) {
                const query = new URLSearchParams({order_id: panel.dataset.order});
                const result = await WMS.api.getRaw(panel.dataset.selectionUrl + '?' + query);
                if (!isCurrent()) return;
                if (result.status !== 'success') throw new Error('分仓可发量查询失败');
                const rows = document.querySelectorAll('[data-sales-line]');
                const entries = Array.from(rows).filter(row => result.items[row.dataset.salesLine]).map(row => [
                    row.dataset.salesMaterial + ' · #' + row.dataset.salesLine, result.items[row.dataset.salesLine]
                ]);
                display(Object.fromEntries(entries), true);
                message.textContent = entries.length ? '同物料多行共用本仓可发量' : '请核对订单发货仓和状态';
                return;
            }
            const batches = [];
            for (let start = 0; start < codes.length; start += 100) {
                const query = new URLSearchParams();
                if (selectedWarehouse) query.set('warehouse_id', selectedWarehouse);
                if (panel.dataset.order) query.set('order_id', panel.dataset.order);
                codes.slice(start, start + 100).forEach(code => query.append('code', code));
                for (const batch of WMS.api.splitCodeQuery(query.toString())) {
                    batches.push(WMS.api.getRaw(panel.dataset.url + '?' + batch));
                }
            }
            const results = await Promise.all(batches);
            if (!isCurrent()) return;
            if (results.some(result => result.status !== 'success')) throw new Error('分仓可发量查询失败');
            const items = Object.assign(Object.create(null), ...results.map(result => result.items));
            display(items);
            message.textContent = Object.keys(items).length ? results[0].warehouse : '未查到所选物料';
        } catch (error) {
            if (!isCurrent()) return;
            message.textContent = error.data?.msg || '分仓可发量查询失败，请重新展开查询';
        }
    }

    let pending;
    function schedule() {
        if (!panel.open) return;
        clearTimeout(pending);
        pending = setTimeout(refresh, 180);
    }
    if (window.WmsSheet) WmsSheet.listen(document, 'wms:sales-materials-changed', schedule);
    else document.addEventListener('wms:sales-materials-changed', schedule);
    document.getElementById('materialTableBody')?.addEventListener('input', schedule);
    warehouse?.addEventListener('change', schedule);
    panel.addEventListener('toggle', () => {
        clearTimeout(pending);
        context = '';
        version += 1;
        if (panel.open) refresh();
    });
})();
