/** 手机待确认领料单只更正原行，重新读取版本后再由用户确认。 */
(function (wms) {
    'use strict';
    wms.editPendingQuantity = async function (button, warehouse, refresh) {
        const card = button.closest('.mobile-confirm-card');
        const confirm = card.querySelector('[data-confirm]');
        if (!warehouse || confirm.disabled || button.disabled) return;
        button.disabled = confirm.disabled = true;
        const panel = document.createElement('div');
        panel.className = 'mt-2';
        card.appendChild(panel);
        const notice = document.createElement('p');
        notice.setAttribute('role', 'status');
        panel.appendChild(notice);
        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'btn btn-secondary btn-sm';
        close.textContent = '取消修改';
        close.onclick = () => {
            panel.remove();
            button.disabled = confirm.disabled = false;
        };
        const id = confirm.dataset.id;
        const version = confirm.dataset.revision;
        try {
            const response = await wms.api.getRaw('/api/mobile/out_order/' + id + '?warehouse=' + encodeURIComponent(warehouse));
            if (!card.isConnected) return;
            const order = response.data;
            if (!order || String(order.id) !== id || order.status !== 'pending' ||
                order.business_type !== '领料单' || !version || order.document_revision !== version) {
                throw new Error('原单已变化，请刷新待确认列表');
            }
            // 只修改当前选定的一行，避免多次请求部分成功；先展示全部原行供用户核对。
            const select = document.createElement('select');
            select.className = 'form-select mb-2';
            select.setAttribute('aria-label', '选择需要修改的领料明细');
            for (const [i, item] of order.items.entries()) {
                select.add(new Option((i + 1) + '. ' + item.material_code + ' ' + item.material_name +
                    ' ' + item.material_spec + ' × ' + item.quantity + item.unit, String(i)));
            }
            const quantity = document.createElement('input');
            quantity.className = 'form-control mb-2';
            quantity.type = 'number';
            quantity.inputMode = 'decimal';
            quantity.step = '0.01';
            quantity.min = '0.01';
            quantity.setAttribute('aria-label', '修改后数量');
            select.onchange = () => { quantity.value = order.items[select.value].quantity; };
            select.onchange();
            const save = document.createElement('button');
            save.type = 'button';
            save.className = 'btn btn-primary btn-sm me-2';
            save.textContent = '保存本行数量';
            save.onclick = async () => {
                if (save.disabled || !card.isConnected) return;
                const item = order.items[select.value];
                const value = Number(quantity.value);
                if (!Number.isFinite(value) || value <= 0 || (item.unit === '台' && !Number.isInteger(value))) {
                    notice.textContent = '请输入正数，设备必须为整台';
                    quantity.focus();
                    return;
                }
                const original = quantity.value;
                wms.normalizeDecimalInput(quantity);
                if (Number(quantity.value) !== Number(original)) {
                    notice.textContent = '数量 ' + original + ' → ' + quantity.value + '，核对后请再次保存';
                    return;
                }
                const form = new FormData();
                form.set('id', item.id);
                form.set('quantity', quantity.value);
                save.disabled = close.disabled = quantity.disabled = select.disabled = true;
                try {
                    const result = await wms.api.postRaw('/out_order/item/update', form, {
                        headers: {'X-WMS-Document-Revision': order.document_revision}
                    });
                    if (result.status !== 'success') throw result;
                    if (!card.isConnected) return;
                    window.showToast?.('原单数量已保存，请核对后再确认出库', 'success');
                    refresh();
                } catch (error) {
                    if (!card.isConnected) return;
                    notice.textContent = error?.msg || error?.message || '保存结果待核，请刷新原单';
                    close.disabled = false;
                    if (error?.status === 409 || !error?.status) {
                        close.textContent = '重新读取原单';
                        close.onclick = refresh;
                    } else {
                        save.disabled = quantity.disabled = select.disabled = false;
                    }
                }
            };
            panel.append(select, quantity, save, close);
            quantity.focus();
        } catch (error) {
            notice.textContent = error?.message || '读取失败，请刷新原单';
            close.textContent = '重新读取原单';
            close.onclick = refresh;
            panel.appendChild(close);
        }
    };
})(window.WMS = window.WMS || {});
