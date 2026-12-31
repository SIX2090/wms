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
        if (field === 'quantity' && row.dataset?.sourcePurchaseOrderItemId && row.dataset.purchaseTail &&
            row.querySelector('.material-code').value.trim() === row.dataset.purchaseTailCode &&
            row.querySelector('.material-qty').value === row.dataset.purchaseTail) {
            return {quantity: Number(row.dataset.purchaseTail)};
        }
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

    // 展示值舍入后，后端仍需按物料分类核查设备是否整台。
    const unrounded = new WeakMap();
    WMS.originalQuantity = function(input) {
        const saved = unrounded.get(input);
        return saved && Number(input.value) === saved.rounded ? {original_quantity: saved.raw} : {};
    };
    WMS.rememberQuantity = function(input, raw, rounded) {
        if (!unrounded.has(input)) {
            input.addEventListener?.('input', () => unrounded.delete(input), {once:true});
        }
        unrounded.set(input, {raw:String(raw), rounded:Number(rounded)});
    };
    WMS.normalizeDecimalInput = function(input, label) {
        if (!input || input.readOnly || input.disabled) return;
        var original = String(input.value).trim();
        if (!original) return;
        var value = Number(original);
        if (!Number.isFinite(value)) return;
        if (!label || label === '数量') {
            var row = input.closest?.('tr');
            var unit = row?.querySelector('.material-unit')?.value?.trim();
            var box = row?.querySelector('.material-box-no')?.value?.trim();
            if ((unit === '台' || box) && (!Number.isInteger(value) || (box && value !== 1))) {
                global.showToast?.('设备必须整台，每个箱号只能有一台。请核对数量。', 'warning');
                return false; // Keep the exact input for the server-side equipment check.
            }
        }
        var rounded = formatter.format(value);
        if (Number(rounded) !== value) {
            if (!label || label === '数量') WMS.rememberQuantity(input, original, rounded);
            input.value = rounded;
            if (typeof global.showToast === 'function') {
                global.showToast((label || '数量') + '已按两位小数四舍五入：' +
                    original + ' → ' + rounded, 'warning', 5000);
            }
        }
    };
})(window);
