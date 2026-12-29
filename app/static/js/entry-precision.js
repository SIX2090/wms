/** New business values only. Retain the original for device and source checks. */
(function(global) {
    'use strict';
    function confirmDecimalReview(message, action) {
        const verb = ['粘贴', '填充', '复制', '生成申请', '保存', '提交', '确认'].includes(action) ? action : '导入';
        const dialog = document.createElement('dialog');
        dialog.setAttribute('aria-label', verb + '前核对小数');
        dialog.className = 'border rounded shadow p-4';
        const title = document.createElement('h5');
        title.textContent = verb + '前核对小数';
        const details = document.createElement('pre');
        details.style.cssText = 'white-space:pre-wrap;max-height:55vh;overflow:auto';
        details.textContent = message;
        const choices = document.createElement('form');
        choices.method = 'dialog';
        for (const [value, label, style] of [['cancel', '取消', 'btn-outline-secondary'], ['proceed', '按两位小数' + verb, 'btn-primary']]) {
            const button = document.createElement('button');
            button.value = value;
            button.textContent = label;
            button.className = 'btn me-2 ' + style;
            choices.appendChild(button);
        }
        dialog.append(title, details, choices);
        document.body.appendChild(dialog);
        return new Promise(resolve => {
            dialog.addEventListener('close', () => {
                const accepted = dialog.returnValue === 'proceed';
                dialog.remove();
                resolve(accepted);
            }, {once:true});
            dialog.showModal();
        });
    }

    // 保留原输入供服务端判断整台和来源，合计使用逐行已提示的值。
    const reviewed = new WeakMap();
    global.WMS.reviewedQuantity = function(input) {
        const last = reviewed.get(input);
        return last && last.raw === input.value ? last.rounded : undefined;
    };

    // 只在经办人改动数值时提示。原单回填、反提交、百分比和编码均不参与。
    function previewEntryDecimal(event) {
        const input = event.target;
        if (!input?.matches?.('input[type="number"],input[inputmode="decimal"]') ||
            input.readOnly || input.disabled || !input.value || input.step === '1') return;
        const column = input.closest('[data-column-key]')?.dataset.columnKey || '';
        const field = String(input.name || '').replace(/\[\]$/, '');
        const quantity = /^(quantity|qty|confirmed_quantity|planned_quantity|scrap_quantity|actual_stock|initial_stock|stock|min_stock|max_stock|safety_stock|reorder_point)$/.test(field) ||
            ['quantity', 'usage', 'actual_stock', 'estimated_quantity'].includes(column) ||
            input.matches('.material-qty,.line-qty,.quantity,.qty,.qty-input,.actual-stock,.receive-qty,.mreq-qty-input,.manual-qty,.mrp-push-qty,#quantityInput,.bom-quantity,.push-item-qty,.selected-outbound-quantity,[data-amend-qty]');
        const price = /^(price|estimated_price|unit_price|unit_cost|amount)$/.test(field) ||
            ['price', 'amount', 'estimated_price', 'unit_cost'].includes(column) ||
            input.matches('.material-price,.line-price,.price,.estimated-price,[data-amend-price]');
        if ((!quantity && !price) || !Number.isFinite(Number(input.value))) return;
        const row = input.closest('tr');
        const source = row?.querySelector('[data-legacy-quantity]');
        if (quantity && (source || input.hasAttribute('data-legacy-quantity'))) return;
        const unit = row?.querySelector('.material-unit,.unit,[name="unit"]') || row?.querySelector('[data-column-key="unit"]');
        if (quantity && (unit?.selectedOptions?.[0]?.textContent || unit?.value || unit?.textContent || '').trim() === '台') return;
        if (input.matches('.material-qty,.material-price,.line-qty,.line-price,.actual-stock') &&
            global.WMS?.normalizeDecimalInput && row?.closest('#docTableBody,#materialTable') && !row?.dataset.salesSourceId) return;
        const original = input.value;
        const formatted = new Intl.NumberFormat('en-US', {
            useGrouping: false, minimumFractionDigits: 2, maximumFractionDigits: 2
        }).format(original);
        if (Number(original) === Number(formatted)) return;
        const label = quantity ? '数量' : (field === 'amount' ? '金额' : '单价');
        const message = label + '按两位小数四舍五入：' + original + ' → ' + formatted;
        if (typeof global.showToast === 'function') global.showToast(message, 'warning', 5500);
        else {
            const output = document.createElement('span');
            output.setAttribute('role', 'status');
            output.textContent = message;
            input.after(output);
            global.setTimeout(() => output.remove(), 5500);
        }
        input.title = message;
        // Preserve raw device inputs and negative values for the existing business checks.
        if (quantity && Number(original) >= 0) {
            if (!reviewed.has(input)) {
                input.addEventListener?.('input', () => reviewed.delete(input), {once:true});
            }
            reviewed.set(input, {raw:original, rounded:formatted});
        }
        if (quantity && input.step === '0.01') {
            // Let the server see the exact original before device and source checks.
            input.step = 'any';
            if (Number(input.min) === 0.01 && Number(formatted) > 0) input.min = '0';
        }
        if (Number(original) >= 0 && price) {
            input.value = formatted;
            input.dispatchEvent(new Event('input', {bubbles:true}));
        }
    }

    global.WMS.confirmDecimalReview = confirmDecimalReview;
    document.addEventListener('change', previewEntryDecimal, true);
})(window);
