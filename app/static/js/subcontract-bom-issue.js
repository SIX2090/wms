/* WMS 委外加工按 BOM 自动带料生成发料草稿弹窗脚本 */
(function (global) {
    'use strict';

    function formatQty(val) {
        var n = Number(val || 0);
        return Number.isFinite(n) ? (Math.round(n * 10000) / 10000).toString() : '0';
    }

    function escapeText(text) {
        if (typeof global.escapeHtml === 'function') return global.escapeHtml(text || '');
        return String(text || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    var planSequence = 0;
    var loadedBomIds = [];
    function openBomIssueDraftModal(orderId, requestedIds) {
        var sequence = ++planSequence;
        var params = new URLSearchParams();
        (requestedIds || []).forEach(function (id) { params.append('bom_id', id); });
        loadedBomIds = [];
        var choices = document.getElementById('bomIssueChoices');
        choices.replaceChildren();
        var modalEl = document.getElementById('bomIssueDraftModal');
        var tbody = document.getElementById('bomIssueDraftBody');
        var alertEl = document.getElementById('bomIssueDraftAlert');
        var submitBtn = document.getElementById('btnSubmitBomIssueDraft');
        if (!modalEl || !tbody) return;

        modalEl.dataset.orderId = String(orderId);
        tbody.innerHTML = '<tr><td colspan="8" class="text-center text-muted py-3">正在加载 BOM 原料计划...</td></tr>';
        if (alertEl) {
            alertEl.className = 'alert d-none py-2 small';
            alertEl.textContent = '';
        }
        if (submitBtn) submitBtn.disabled = true;

        var modal = global.bootstrap && global.bootstrap.Modal ? global.bootstrap.Modal.getOrCreateInstance(modalEl) : null;
        if (modal) modal.show();

        global.WMS.api.getRaw('/subcontract/' + encodeURIComponent(orderId) + '/bom_issue_plan' + (params.size ? '?' + params : ''))
            .then(function (res) {
                if (sequence !== planSequence) return;
                if (!res || res.status !== 'success') {
                    throw new Error((res && res.msg) || '加载 BOM 原料计划失败');
                }
                loadedBomIds = res.bom_ids || [];
                Object.entries(res.bom_choices || {}).forEach(function (entry) {
                    var label = document.createElement('label');
                    label.className = 'd-block mb-2';
                    label.textContent = entry[0] + ' 请选择 BOM';
                    var select = document.createElement('select');
                    select.className = 'form-select form-select-sm';
                    select.add(new Option('请选择版本', ''));
                    entry[1].forEach(function (bom) {
                        select.add(new Option(bom.bom_no + ' ' + (bom.version || ''), bom.id, false, loadedBomIds.includes(bom.id)));
                    });
                    select.onchange = function () {
                        var ids = Array.from(choices.querySelectorAll('select'), function (el) { return el.value; });
                        openBomIssueDraftModal(orderId, ids.filter(Boolean));
                    };
                    label.appendChild(select);
                    choices.appendChild(label);
                });
                if (res.needs_choice) {
                    tbody.innerHTML = '<tr><td colspan="8">选好各产品的 BOM 后显示原料明细</td></tr>';
                    return;
                }
                var whInput = document.getElementById('bomIssueWarehouseName');
                if (whInput) whInput.value = res.warehouse_name || '-';

                var notes = [];
                if (res.warehouse_warning) notes.push(res.warehouse_warning);
                if (Array.isArray(res.missing_bom_products) && res.missing_bom_products.length) {
                    notes.push('以下委外产品暂未配置启用 BOM：' + res.missing_bom_products.join('、'));
                }
                if (res.ambiguous_codes && res.ambiguous_codes.length) {
                    notes.push('请先明确子件 BOM 版本：' + res.ambiguous_codes.join('、'));
                }
                if (res.cycle_detected) {
                    notes.push('检测到 BOM 存在循环引用，已截断环路子件，请检查基础资料 BOM。');
                }
                if (alertEl && notes.length) {
                    alertEl.className = 'alert alert-warning py-2 small';
                    alertEl.textContent = notes.join('；');
                }

                var items = Array.isArray(res.items) ? res.items : [];
                if (!items.length) {
                    tbody.innerHTML = '<tr><td colspan="8" class="text-center text-muted py-3">未展开到可用 BOM 原料明细</td></tr>';
                    return;
                }

                var html = items.map(function (row) {
                    var inactive = !!row.is_inactive;
                    var suggest = Number(row.suggest_qty || 0);
                    var checked = !inactive && suggest > 0;
                    var statusNote = inactive ? '<span class="badge bg-danger ms-1">已停用</span>' : '';
                    return '<tr class="' + (inactive ? 'table-secondary' : '') + '">' +
                        '<td class="text-center">' +
                        '<input type="checkbox" class="form-check-input bom-issue-chk" value="' + row.material_id + '"' +
                        (checked ? ' checked' : '') + (inactive ? ' disabled' : '') + '>' +
                        '</td>' +
                        '<td><span class="fw-medium">' + escapeText(row.material_code) + '</span>' + statusNote + '</td>' +
                        '<td>' + escapeText(row.material_name) + (row.spec ? '<div class="small text-muted">' + escapeText(row.spec) + '</div>' : '') + '</td>' +
                        '<td class="text-center">' + escapeText(row.unit || '-') + '</td>' +
                        '<td class="text-end">' + formatQty(row.planned_qty) + '</td>' +
                        '<td class="text-end">' + formatQty(row.issued_qty) + (Number(row.pending_issued_qty || 0) > 0 ? '<div class="small text-muted">草稿 ' + formatQty(row.pending_issued_qty) + '</div>' : '') + '</td>' +
                        '<td class="text-end">' + formatQty(row.current_stock) + '</td>' +
                        '<td><input type="number" class="form-control form-control-sm text-end bom-issue-qty" data-material-id="' + row.material_id + '" min="0" step="0.01" value="' + (suggest > 0 ? formatQty(suggest) : '0') + '"' + (inactive ? ' disabled' : '') + '></td>' +
                        '</tr>';
                }).join('');
                tbody.innerHTML = html;

                var hasActionable = items.some(function (row) { return !row.is_inactive && Number(row.suggest_qty || 0) > 0; });
                if (res.cycle_detected || res.max_depth_reached ||
                        (res.missing_bom_products || []).length || (res.ambiguous_codes || []).length) return;
                if (submitBtn) submitBtn.disabled = !hasActionable && !items.some(function (r) { return !r.is_inactive; });
            })
            .catch(function (err) {
                if (sequence !== planSequence) return;
                tbody.innerHTML = '<tr><td colspan="8" class="text-center text-danger py-3">' + escapeText((err && err.message) || '加载失败') + '</td></tr>';
                if (typeof global.showToast === 'function') {
                    global.showToast((err && err.message) || '加载 BOM 原料计划失败', 'danger', 4000);
                }
            });
    }

    function submitBomIssueDraft(orderId) {
        var submitBtn = document.getElementById('btnSubmitBomIssueDraft');
        if (submitBtn && submitBtn.disabled) return;

        var items = [];
        document.querySelectorAll('#bomIssueDraftBody .bom-issue-chk:checked').forEach(function (cb) {
            var mid = Number(cb.value || 0);
            var qtyInput = document.querySelector('#bomIssueDraftBody .bom-issue-qty[data-material-id="' + mid + '"]');
            var qty = Number(qtyInput ? qtyInput.value : 0);
            if (mid > 0 && qty > 0) {
                items.push({ material_id: mid, quantity: qty });
            }
        });

        if (!items.length) {
            if (typeof global.showToast === 'function') {
                global.showToast('请至少勾选一项数量大于 0 的启用原料', 'warning', 3500);
            }
            return;
        }

        var locInput = document.getElementById('bomIssueLocation');
        var locVal = locInput ? locInput.value.trim() : '';
        if (locInput && !locVal) {
            if (typeof global.showToast === 'function') {
                global.showToast('库位管理已启用，请先输入发料库位', 'warning', 3500);
            }
            locInput.focus();
            return;
        }

        if (submitBtn) submitBtn.disabled = true;
        var remarkVal = (document.getElementById('bomIssueRemark')?.value || '').trim();
        global.WMS.api.postRaw('/subcontract/' + encodeURIComponent(orderId) + '/create_bom_issue_draft', {
            bom_ids: loadedBomIds,
            location: locVal,
            remark: remarkVal,
            items: items
        }).then(function (res) {
            if (res && res.status === 'success') {
                if (typeof global.showToast === 'function') {
                    global.showToast(res.msg || '已生成发料草稿', 'success', 3500);
                }
                if (res.redirect_url) {
                    global.location.href = res.redirect_url;
                } else {
                    global.location.reload();
                }
            } else {
                if (submitBtn) submitBtn.disabled = false;
                if (typeof global.showToast === 'function') {
                    global.showToast((res && res.msg) || '生成发料草稿失败', 'danger', 4500);
                }
            }
        }).catch(function (err) {
            if (submitBtn) submitBtn.disabled = false;
            if (typeof global.showToast === 'function') {
                global.showToast((err && err.message) || '生成发料草稿失败', 'danger', 4500);
            }
        });
    }

    global.openBomIssueDraftModal = openBomIssueDraftModal;
    global.submitBomIssueDraft = submitBomIssueDraft;
})(window);
