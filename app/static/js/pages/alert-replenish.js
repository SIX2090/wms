(function () {
    'use strict';

    if (typeof window === 'undefined' || typeof document === 'undefined') {
        return;
    }

    function escapeText(value) {
        if (typeof window.escapeHtml === 'function') {
            return window.escapeHtml(value);
        }
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function notify(msg, type, duration) {
        if (typeof window.showToast === 'function') {
            window.showToast(msg, type || 'info', duration || 3200);
        }
    }

    function getSelectedRows() {
        var checked = document.querySelectorAll('#alertTable .alert-check:checked');
        var rows = [];
        checked.forEach(function (box) {
            var tr = box.closest('tr');
            if (!tr) return;
            rows.push({
                material_id: Number(tr.dataset.materialId || box.value || 0),
                code: tr.dataset.code || '',
                name: tr.dataset.name || '',
                spec: tr.dataset.spec || '',
                unit: tr.dataset.unit || '',
                supplier_id: tr.dataset.supplierId ? Number(tr.dataset.supplierId) : null,
                supplier: tr.dataset.supplier || '',
                stock: Number(tr.dataset.stock || 0),
                purchase: Number(tr.dataset.purchase || 0),
                request: Number(tr.dataset.request || 0),
                suggested_qty: Number(tr.dataset.suggestedQty || 0),
                status: tr.dataset.status || '',
                inactive: tr.dataset.inactive === '1'
            });
        });
        return rows;
    }

    function createIdempotencyKey() {
        return 'alert-pr-' + Date.now() + '-' + Math.random().toString(36).slice(2, 10);
    }

    document.addEventListener('DOMContentLoaded', function () {
        var selectNetBtn = document.getElementById('selectNetShortageBtn');
        if (selectNetBtn) {
            selectNetBtn.addEventListener('click', function () {
                var matched = 0;
                document.querySelectorAll('#alertTable tbody tr').forEach(function (tr) {
                    var box = tr.querySelector('.alert-check');
                    if (!box) return;
                    var suggested = Number(tr.dataset.suggestedQty || 0);
                    var inactive = tr.dataset.inactive === '1';
                    var pick = !inactive && suggested > 0;
                    box.checked = pick;
                    box.dispatchEvent(new Event('change'));
                    if (pick) matched += 1;
                });
                if (!matched) {
                    notify('当前列表没有需要新增请购的物料', 'info');
                } else {
                    notify('已选中 ' + matched + ' 个需要新增请购的物料', 'success', 2200);
                }
            });
        }

        var onlyNetFilter = document.getElementById('onlyNetShortageFilter');
        if (onlyNetFilter && onlyNetFilter.form) {
            onlyNetFilter.addEventListener('change', function () {
                onlyNetFilter.form.submit();
            });
        }

        var openPrBtn = document.getElementById('openCreatePrModalBtn');
        var modalEl = document.getElementById('alertCreatePrModal');
        var modalBody = document.getElementById('alertCreatePrBody');
        var confirmPrBtn = document.getElementById('confirmAlertCreatePrBtn');
        var urgencyEl = document.getElementById('alertPrUrgency');
        var expectedDateEl = document.getElementById('alertPrExpectedDate');
        var reasonEl = document.getElementById('alertPrReason');
        var prSubmitting = false;
        var requestKey;

        if (openPrBtn && modalEl && modalBody && confirmPrBtn) {
            var bsModal = null;
            openPrBtn.addEventListener('click', function () {
                if (prSubmitting) return;
                var rows = getSelectedRows();
                if (!rows.length) {
                    notify('请先勾选需要补货的物料，或点击“全选净缺口”', 'warning');
                    return;
                }
                var activeRows = rows.filter(function (r) { return !r.inactive; });
                if (!activeRows.length) {
                    notify('所选物料均为已停用物料，不能发起采购申请', 'warning');
                    return;
                }
                if (activeRows.length < rows.length) {
                    notify('已自动过滤 ' + (rows.length - activeRows.length) + ' 个已停用物料', 'info');
                }

                requestKey = createIdempotencyKey();
                var hasLow = activeRows.some(function (r) { return r.status === 'low'; });
                if (urgencyEl) urgencyEl.value = hasLow ? 'urgent' : 'normal';
                if (expectedDateEl) expectedDateEl.value = '';
                if (reasonEl) {
                    var whName = (modalEl.dataset.warehouseName || '').trim();
                    reasonEl.value = whName ? ('库存预警一键补货（' + whName + '）') : '库存预警一键补货';
                }

                modalBody.innerHTML = activeRows.map(function (r) {
                    var defaultQty = r.suggested_qty > 0 ? r.suggested_qty : '';
                    var specText = r.spec ? (' <span class="text-muted small">(' + escapeText(r.spec) + ')</span>') : '';
                    var unitText = r.unit ? (' <span class="text-muted small">' + escapeText(r.unit) + '</span>') : '';
                    return '<tr data-material-id="' + r.material_id + '" data-supplier-id="' + (r.supplier_id || '') + '">' +
                        '<td><code>' + escapeText(r.code) + '</code></td>' +
                        '<td>' + escapeText(r.name) + specText + unitText + '</td>' +
                        '<td>' + escapeText(r.supplier || '-') + '</td>' +
                        '<td class="text-end">' + escapeText(r.stock) + '</td>' +
                        '<td class="text-end">' + escapeText(r.purchase) + ' / ' + escapeText(r.request) + '</td>' +
                        '<td><input type="number" class="form-control form-control-sm text-end alert-pr-qty" min="0.01" step="0.01" value="' + escapeText(defaultQty) + '" placeholder="请输入数量"></td>' +
                        '<td><input type="text" class="form-control form-control-sm alert-pr-remark" maxlength="200" placeholder="选填"></td>' +
                        '</tr>';
                }).join('');

                if (window.bootstrap && window.bootstrap.Modal) {
                    bsModal = window.bootstrap.Modal.getOrCreateInstance(modalEl);
                    bsModal.show();
                }
            });

            confirmPrBtn.addEventListener('click', async function () {
                if (prSubmitting) return;
                var items = [];
                var invalidMsg = '';
                modalBody.querySelectorAll('tr').forEach(function (tr, idx) {
                    if (invalidMsg) return;
                    var qtyInput = tr.querySelector('.alert-pr-qty');
                    var remarkInput = tr.querySelector('.alert-pr-remark');
                    var qty = Number(qtyInput ? qtyInput.value : 0);
                    if (!Number.isFinite(qty) || qty <= 0) {
                        invalidMsg = '第 ' + (idx + 1) + ' 行申请数量必须大于 0';
                        if (qtyInput) qtyInput.focus();
                        return;
                    }
                    items.push({
                        material_id: Number(tr.dataset.materialId || 0),
                        supplier_id: tr.dataset.supplierId ? Number(tr.dataset.supplierId) : null,
                        quantity: qtyInput.value.trim(),
                        remark: remarkInput ? remarkInput.value.trim() : ''
                    });
                });
                if (invalidMsg) {
                    notify(invalidMsg, 'warning');
                    return;
                }
                if (!items.length) {
                    notify('请至少保留一条补货明细', 'warning');
                    return;
                }

                prSubmitting = true;
                var navigated = false;
                var origHtml = confirmPrBtn.innerHTML;
                confirmPrBtn.disabled = true;
                confirmPrBtn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>生成中';
                try {
                    var res = await window.WMS.api.postRaw('/alert/create_purchase_request', {
                        items: items,
                        urgency: urgencyEl ? urgencyEl.value : 'normal',
                        expected_date: expectedDateEl ? expectedDateEl.value : '',
                        reason: reasonEl ? reasonEl.value.trim() : '',
                        warehouse_id: Number(modalEl.dataset.warehouseId || 0),
                        warehouse_name: (modalEl.dataset.warehouseName || '').trim()
                    }, {
                        headers: { 'X-Idempotency-Key': requestKey }
                    });
                    if (res && res.status === 'success') {
                        navigated = true;
                        if (bsModal) bsModal.hide();
                        notify(res.msg || '已生成采购申请单', 'success', 4000);
                        var targetUrl = res.edit_url || res.redirect_url || '/purchase_request';
                        setTimeout(function () {
                            window.location.href = targetUrl;
                        }, 650);
                        return;
                    }
                    notify((res && res.msg) || '生成采购申请单失败', 'danger', 4200);
                } catch (err) {
                    notify('生成采购申请单失败：' + ((err && err.message) || '请稍后重试'), 'danger', 4200);
                } finally {
                    if (!navigated) {
                        prSubmitting = false;
                        confirmPrBtn.disabled = false;
                        confirmPrBtn.innerHTML = origHtml;
                    }
                }
            });
        }

        var manualDigestBtn = document.getElementById('manualSendDigestBtn');
        var digestBusy = false;
        if (manualDigestBtn) {
            manualDigestBtn.addEventListener('click', async function () {
                if (digestBusy) return;
                digestBusy = true;
                var reloading = false;
                var origHtml = manualDigestBtn.innerHTML;
                manualDigestBtn.disabled = true;
                manualDigestBtn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>检测中';
                try {
                    var res = await window.WMS.api.postRaw('/alert/send_low_stock_digest', {});
                    if (res && res.status === 'success') {
                        reloading = true;
                        notify(res.msg || '已完成缺货提醒检测', 'success', 4200);
                        setTimeout(function () { window.location.reload(); }, 900);
                        return;
                    }
                    notify((res && res.msg) || '发送提醒失败', 'danger', 4200);
                } catch (err) {
                    notify('发送提醒失败：' + ((err && err.message) || '请稍后重试'), 'danger', 4200);
                } finally {
                    if (!reloading) {
                        digestBusy = false;
                        manualDigestBtn.disabled = false;
                        manualDigestBtn.innerHTML = origHtml;
                    }
                }
            });
        }
    });
})();
