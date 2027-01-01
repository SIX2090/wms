// Reuse the BOM draft endpoint; completion and stock changes remain manual.
async function submitBomRequisition(event) {
    event.preventDefault();
    const form = document.getElementById('bomRequisitionForm');
    const button = document.getElementById('bomRequisitionSubmit');
    if (button.disabled || !form.reportValidity()) return;
    const bomId = document.getElementById('bomRequisitionId').value;
    if (!/^[1-9]\d*$/.test(bomId)) {
        showToast('请从候选列表选择BOM', 'warning');
        return;
    }
    const warehouseId = Number(document.getElementById('bomRequisitionWarehouse').value);
    if (!Number.isInteger(warehouseId) || warehouseId <= 0) {
        showToast('请选择领料仓库', 'warning');
        return;
    }
    const location = document.getElementById('bomRequisitionLocation');
    const setsInput = document.getElementById('bomRequisitionSets');
    const orderInput = document.getElementById('bomRequisitionOrder');
    const payload = {
        warehouse_id: warehouseId, location: location ? location.value.trim() : ''
    };
    if (setsInput) {
        const setsVal = Number(setsInput.value);
        if (!Number.isFinite(setsVal) || setsVal <= 0) {
            showToast('请输入大于 0 的生产套数', 'warning');
            return;
        }
        if (setsVal !== 1) payload.sets = setsVal;
    }
    if (orderInput && orderInput.value.trim()) {
        payload.production_order = orderInput.value.trim();
    }
    button.disabled = true;
    try {
        const result = await WMS.api.post('/bom/' + bomId + '/create_requisition', payload);
        if (!result.id) throw new Error('未返回领料草稿编号，请刷新列表确认');
        const target = result.redirect_url || '/requisition/' + encodeURIComponent(result.id);
        const embedded = new URLSearchParams(window.location.search).get('embedded') === '1';
        window.location.href = target + (embedded ? (target.includes('?') ? '&' : '?') + 'embedded=1' : '');
    } catch (error) {
        showToast(error.message || '生成失败，请稍后重试', 'danger');
    } finally {
        button.disabled = false;
    }
}

;(globalThis.WmsSheet?.events(document) || document).addEventListener('DOMContentLoaded', function() {
    const button = document.getElementById('openBomRequisition');
    const bar = document.getElementById('cbGlobalActionBar');
    if (button && bar) bar.insertBefore(button, bar.children[1] || null);
    const form = document.getElementById('bomRequisitionForm');
    if (!form) return;
    form.addEventListener('submit', submitBomRequisition);
    const search = document.getElementById('bomRequisitionSearch');
    const modal = document.getElementById('bomRequisitionModal');
    const kittingBtn = document.getElementById('bomRequisitionKittingBtn');
    const box = document.getElementById('bomRequisitionKittingResult');
    let kittingRequest = 0;
    function clearKitting() {
        kittingRequest++;
        if (box) {
            box.classList.add('d-none');
            box.replaceChildren();
        }
        if (kittingBtn) kittingBtn.disabled = false;
    }
    search.addEventListener('input', function() {
        document.getElementById('bomRequisitionId').value = '';
        clearKitting();
    });
    modal.addEventListener('show.bs.modal', function() {
        form.reset();
        document.getElementById('bomRequisitionId').value = '';
        clearKitting();
    });
    if (kittingBtn) {
        const warehouse = document.getElementById('bomRequisitionWarehouse');
        const setsEl = document.getElementById('bomRequisitionSets');
        // 快选写入隐藏 ID 后触发 change，不能在这里清掉新 ID。
        search.addEventListener('change', clearKitting);
        modal.addEventListener('hide.bs.modal', clearKitting);
        for (const field of [warehouse, setsEl]) {
            field?.addEventListener('input', clearKitting);
            field?.addEventListener('change', clearKitting);
        }
        kittingBtn.addEventListener('click', async function() {
            clearKitting();
            const request = kittingRequest;
            const bomId = document.getElementById('bomRequisitionId').value;
            const warehouseId = Number(warehouse.value);
            const setsVal = setsEl ? Number(setsEl.value) : 1;
            if (!/^[1-9]\d*$/.test(bomId)) { showToast('请先从候选列表选择BOM', 'warning'); return; }
            if (!Number.isInteger(warehouseId) || warehouseId <= 0) { showToast('请先选择领料仓库', 'warning'); return; }
            if (!Number.isFinite(setsVal) || setsVal <= 0) { showToast('请输入大于 0 的生产套数', 'warning'); return; }
            if (!box) return;
            kittingBtn.disabled = true;
            try {
                const qs = new URLSearchParams({warehouse_id: String(warehouseId), sets: String(setsVal)});
                const res = await WMS.api.get('/api/bom/' + encodeURIComponent(bomId) + '/kitting?' + qs.toString());
                if (request !== kittingRequest || !box.isConnected) return;
                box.classList.remove('d-none');
                const head = document.createElement('div');
                head.className = res.is_kitted ? 'text-success fw-semibold' : 'text-danger fw-semibold';
                head.textContent = '最大可产齐套数：' + res.max_producible_sets + ' 套（目标 ' + res.sets + ' 套）— ' +
                    (res.is_kitted ? '全部子件齐套' : ('缺料 ' + res.shortage_count + ' 项'));
                box.appendChild(head);
                const shortages = (res.items || []).filter(item => !item.kitted);
                if (shortages.length) {
                    const ul = document.createElement('ul');
                    ul.className = 'mb-0 mt-1 ps-3';
                    shortages.slice(0, 8).forEach(item => {
                        const li = document.createElement('li');
                        li.textContent = item.material_code + ' ' + item.material_name +
                            '：需 ' + Number(item.required_qty).toFixed(2) +
                            '，可用 ' + Number(item.available_stock).toLocaleString('en-US', {useGrouping: false, minimumFractionDigits: 2, maximumFractionDigits: 4}) +
                            '，缺 ' + Number(item.shortage_qty).toFixed(2) + (item.unit || '');
                        ul.appendChild(li);
                    });
                    box.appendChild(ul);
                }
            } catch (error) {
                if (request === kittingRequest && box.isConnected) showToast(error.message || '齐套试算失败', 'danger');
            } finally {
                if (request === kittingRequest) kittingBtn.disabled = false;
            }
        });
    }
});
