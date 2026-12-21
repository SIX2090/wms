/** Two-decimal entry rounding, matching the backend's ROUND_HALF_UP contract. */
(function(global) {
    'use strict';
    var WMS = global.WMS = global.WMS || {};
    // Decimal formatting avoids toFixed's binary tie errors (e.g. 1.005 -> 1.00).
    var formatter = new Intl.NumberFormat('en-US', {
        useGrouping: false, minimumFractionDigits: 2, maximumFractionDigits: 2
    });

    // 行号随排序和草稿移动。只认当前表的原行，不能按位置或物料猜历史价格。
    const originals = new WeakMap();
    WMS.registerStockRows = function(table, items) {
        if (!table || !items?.length) return;
        const rows = new Map();
        for (const item of items) {
            const id = item.line_id ?? item.out_order_item_id ?? item.id;
            if (id) rows.set(String(id), item);
        }
        originals.set(table, rows);
    };
    WMS.recordedStockRow = function(row, field) {
        const id = row.dataset?.lineId || row.dataset?.outOrderItemId || row.dataset?.transferLineId;
        if (!id) return;
        const item = originals.get(row.closest?.('table'))?.get(String(id));
        if (!item || row.querySelector('.material-code').value.trim() !== (item.material_code ?? item.code)) return;
        const prefix = row.dataset.transferLineId ? '.line-' : '.material-';
        function matches(input, value) {
            if (!input || input.validity?.badInput) return false;
            if (value == null) return input.value === '';
            return input.value !== '' && Number(input.value) === value;
        }
        if (field !== 'price' && !matches(row.querySelector(prefix + 'qty'), item.quantity)) return;
        if (field !== 'quantity' && !matches(row.querySelector(prefix + 'price'), item.price)) return;
        return item;
    };

    WMS.normalizeDecimalInput = function(input, label) {
        if (!input || input.readOnly || input.disabled) return;
        var original = String(input.value).trim();
        if (!original) return;
        var value = Number(original);
        if (!Number.isFinite(value)) return;
        var rounded = formatter.format(value);
        if (Number(rounded) !== value) {
            input.value = rounded;
            if (typeof global.showToast === 'function') {
                global.showToast((label || '数量') + '已按两位小数四舍五入：' +
                    original + ' → ' + rounded, 'warning', 5000);
            }
        }
    };
})(window);
