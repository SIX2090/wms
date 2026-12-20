const materialPageData = JSON.parse(document.getElementById('material-list-data').textContent);
const quickSelectData = materialPageData.relations;

const quickSelectTypeByHiddenId = {
    add_category_id: 'category',
    edit_category_id: 'category',
    add_unit_id: 'unit',
    edit_unit_id: 'unit',
    add_supplier_id: 'supplier',
    edit_supplier_id: 'supplier'
};

const quickSelectApiByType = {
    category: '/api/categories',
    unit: '/api/units',
    supplier: '/api/suppliers'
};

function normalizeQuickText(value) {
    return String(value || '').trim().toLowerCase();
}

function quickSelectLabel(item) {
    return item ? (item.name || item.code || '') : '';
}

function filterQuickSelectItems(type, keyword) {
    const normalized = normalizeQuickText(keyword);
    const items = quickSelectData[type] || [];
    if (!normalized) return items.slice();
    return items.filter(function(item) {
        return normalizeQuickText(item.name).includes(normalized) ||
               normalizeQuickText(item.code).includes(normalized);
    });
}

function setQuickSelectValue(hiddenId, id) {
    const hidden = document.getElementById(hiddenId);
    const type = quickSelectTypeByHiddenId[hiddenId];
    if (!hidden || !type) return;
    const input = document.getElementById(hiddenId.replace('_id', '_input'));
    const item = id ? (quickSelectData[type] || []).find(function(row) { return String(row.id) === String(id); }) : null;
    hidden.value = item ? item.id : '';
    if (input) input.value = item ? quickSelectLabel(item) : '';
}

function closeQuickSelects(exceptRoot) {
    document.querySelectorAll('.quick-select.open').forEach(function(root) {
        if (root !== exceptRoot) root.classList.remove('open');
    });
}

function renderQuickSelectMenu(root, showAll) {
    const hidden = document.getElementById(root.dataset.hiddenId);
    const input = root.querySelector('.quick-select-input');
    const menu = root.querySelector('.quick-select-menu');
    const type = quickSelectTypeByHiddenId[root.dataset.hiddenId];
    if (!hidden || !input || !menu || !type) return;
    const matches = filterQuickSelectItems(type, showAll ? '' : input.value);
    if (!matches.length) {
        menu.innerHTML = '<div class="quick-select-empty">没有匹配项</div>';
    } else {
        menu.innerHTML = matches.map(function(item) {
            const active = String(item.id) === String(hidden.value) ? ' active' : '';
            const code = item.code ? '<span class="quick-code">' + escapeHtml(item.code) + '</span>' : '';
            return '<div class="quick-select-item' + active + '" data-id="' + item.id + '">' + escapeHtml(item.name) + code + '</div>';
        }).join('');
    }
    closeQuickSelects(root);
    root.classList.add('open');
    WMS.positionDropdown(input, menu, {minWidth: 220, maxHeight: 220});
}

function commitQuickSelectInput(root) {
    const hidden = document.getElementById(root.dataset.hiddenId);
    const input = root.querySelector('.quick-select-input');
    const type = quickSelectTypeByHiddenId[root.dataset.hiddenId];
    if (!hidden || !input || !type) return true;
    const value = normalizeQuickText(input.value);
    if (!value) {
        hidden.value = '';
        return true;
    }
    const matches = (quickSelectData[type] || []).filter(item =>
        normalizeQuickText(item.name) === value || normalizeQuickText(item.code) === value);
    const selected = matches.find(item => String(item.id) === hidden.value);
    const item = selected || (matches.length === 1 ? matches[0] : null);
    hidden.value = item ? item.id : '';
    if (item) input.value = quickSelectLabel(item);
    return Boolean(item);
}

function commitQuickSelects(form) {
    for (const root of form.querySelectorAll('.quick-select')) {
        if (!commitQuickSelectInput(root)) {
            root.querySelector('.quick-select-input').focus();
            showToast('请从候选中明确选择分类、单位或供应商，或清空该字段', 'warning');
            return false;
        }
        root.classList.remove('open');
    }
    return true;
}

function initQuickSelects() {
    document.querySelectorAll('.quick-select').forEach(function(root) {
        if (root.dataset.ready === '1') return;
        root.dataset.ready = '1';
        const hidden = document.getElementById(root.dataset.hiddenId);
        const input = root.querySelector('.quick-select-input');
        const toggle = root.querySelector('.quick-select-toggle');
        const menu = root.querySelector('.quick-select-menu');
        if (!hidden || !input || !toggle || !menu) return;

        input.addEventListener('focus', function() { renderQuickSelectMenu(root, false); });
        input.addEventListener('input', function() {
            hidden.value = '';
            renderQuickSelectMenu(root, false);
        });
        input.addEventListener('keydown', function(event) {
            if (event.key === 'Escape') {
                root.classList.remove('open');
                return;
            }
            if (event.key === 'Enter') {
                event.preventDefault();
                const active = menu.querySelector('.quick-select-item.active');
                if (active) setQuickSelectValue(root.dataset.hiddenId, active.dataset.id);
                else commitQuickSelectInput(root);
                root.classList.remove('open');
            }
        });
        input.addEventListener('blur', function() {
            setTimeout(function() {
                if (!root.contains(document.activeElement)) {
                    commitQuickSelectInput(root);
                    root.classList.remove('open');
                }
            }, 160);
        });
        toggle.addEventListener('click', function() {
            renderQuickSelectMenu(root, true);
            input.focus();
        });
        menu.addEventListener('mousedown', function(event) {
            const item = event.target.closest('.quick-select-item');
            if (!item) return;
            event.preventDefault();
            setQuickSelectValue(root.dataset.hiddenId, item.dataset.id);
            root.classList.remove('open');
        });
    });
}

function refreshQuickSelectData(types) {
    return Promise.all((types || Object.keys(quickSelectApiByType)).map(function(type) {
        return WMS.listCache.refresh(quickSelectData[type], quickSelectApiByType[type])
            .catch(function() { return false; });
    }));
}

window.WmsRefreshDropdowns = function() {
    refreshQuickSelectData();
};





function setInputValueIfExists(id, value) {
    var node = document.getElementById(id);
    if (node) node.value = value;
}

var materialDeleteBusy = false;
var materialBatchEditBusy = false;

function getSelectedMaterialIds() {
    return Array.from(document.querySelectorAll('#materialTable .check-item:checked'), function(cb) {
        return cb.value;
    });
}

function getSelectedSingleId() {
    var ids = getSelectedMaterialIds();
    return ids.length === 1 ? ids[0] : null;
}

function updateToolbarButtons() {
    var selected = getSelectedMaterialIds();
    var count = selected.length;
    var hasSelection = count > 0;
    var batchLink = document.getElementById('materialBatchLabelLink');
    if (batchLink) batchLink.href = materialPageData.urls.printBatch + (hasSelection ? '?ids=' + selected.join(',') : '');
    var mergeHint = document.getElementById('mergeSelectionHint');
    if (mergeHint) mergeHint.hidden = !materialPageData.canDelete || count <= 2;
    var isSingleSelection = count === 1;
    document.getElementById('toolbarEditBtn').disabled = !isSingleSelection;
    var batchEditBtn = document.getElementById('toolbarBatchEditBtn');
    if (batchEditBtn) batchEditBtn.disabled = !hasSelection || materialBatchEditBusy;
    document.getElementById('toolbarCopyBtn').disabled = !isSingleSelection;
    document.getElementById('toolbarPrintBtn').disabled = !hasSelection;
    const remotePrintButton = document.getElementById('toolbarRemotePrintBtn');
    remotePrintButton.disabled = !hasSelection || remotePrintButton.dataset?.runtimePaused === '1';
    document.getElementById('toolbarFindImageBtn').disabled = !isSingleSelection;
    document.getElementById('toolbarDeleteBtn').disabled = !materialPageData.canDelete || !hasSelection || materialDeleteBusy;
    document.getElementById('toolbarMergeBtn').disabled = !materialPageData.canDelete || count < 1 || count > 2;
    var selectionBar = document.getElementById('materialSelectionBar');
    if (selectionBar) selectionBar.hidden = !hasSelection;
    var selectionCount = document.getElementById('materialSelectionCount');
    if (selectionCount) selectionCount.textContent = String(count);
}

function initToolbarActions() {
    var table = document.getElementById('materialTable');
    if (table) {
        table.addEventListener('change', function(e) {
            if (e.target.classList.contains('check-item') || e.target.id === 'checkAll') {
                updateToolbarButtons();
            }
        });
        // 初始化时更新一次
        updateToolbarButtons();
    }
}

function toolbarEdit() {
    var id = getSelectedSingleId();
    if (id) editMaterial(id);
}

function toolbarCopy() {
    var id = getSelectedSingleId();
    if (id) copyMaterial(id);
}

function toolbarPrint() {
    printLabels();
}

function sendLabelsToPrintStation() {
    var ids = getSelectedMaterialIds();
    if (!ids.length) {
        // 空选时给明确反馈：原来静默 return，用户会以为按钮失效。
        showToast('请先勾选要打印的物料', 'warning');
        return;
    }
    WMS.api.post('/print_queue/jobs', {job_type: 'label', target_ids: ids.join(',')})
    .then(function(res) {
        showToast(res.msg || '已发送标签到打印工作站', (res && res.duplicate) ? 'warning' : 'success');
    })
    .catch(function(err) {
        showToast('发送打印任务失败：' + err.message, 'danger');
    });
}

function toolbarFindImage() {
    var id = getSelectedSingleId();
    if (id) findMaterialImage(id);
}

// 列表缩略图点击放大预览
function previewMaterialImage(src) {
    if (!src) return;
    document.getElementById('imagePreviewImg').src = src;
    var modalEl = document.getElementById('imagePreviewModal');
    var modal = bootstrap.Modal.getInstance(modalEl) || new bootstrap.Modal(modalEl);
    modal.show();
}

function showMaterialDeleteResult(result) {
    var modalEl = document.getElementById('materialDeleteResultModal');
    var body = document.getElementById('materialDeleteResults');
    body.replaceChildren();
    document.getElementById('materialDeleteSummary').textContent = '已选 ' + result.selected_count + ' 条：已删除 ' +
        result.deleted_count + ' 条，保留 ' + result.skipped_count + ' 条，失败 ' + result.failed_count + ' 条。';
    var labels = {deleted: '已删除', skipped: '保留', failed: '失败，已保留'};
    (result.items || []).forEach(function(item) {
        var row = document.createElement('tr');
        [item.code || ('ID ' + item.id), item.name || '', labels[item.status] || '保留', item.reason || ''].forEach(function(value) {
            var cell = document.createElement('td');
            cell.textContent = value;
            row.appendChild(cell);
        });
        body.appendChild(row);
    });
    modalEl._deleteReload = result.deleted_count > 0;
    if (!modalEl._deleteResultBound) {
        modalEl.addEventListener('hidden.bs.modal', function() {
            if (modalEl._deleteReload) {
                modalEl._deleteReload = false;
                window.location.reload();
            }
        });
        modalEl._deleteResultBound = true;
    }
    (bootstrap.Modal.getInstance(modalEl) || new bootstrap.Modal(modalEl)).show();
}

async function toolbarDelete() {
    if (materialDeleteBusy) return;
    if (!materialPageData.canDelete) {
        showToast('仅 admin 账号可以删除物料档案', 'warning');
        return;
    }
    var ids = getSelectedMaterialIds();
    if (!ids.length) {
        showToast('请先勾选要清理的物料', 'warning');
        return;
    }
    materialDeleteBusy = true;
    updateToolbarButtons();
    try {
        var confirmed = await showConfirm('确定清理已勾选的 ' + ids.length + ' 条物料吗？\n仅删除未使用、无库存且无引用的档案；已使用、有库存或图片的会自动保留。\n只处理本次勾选项，删除后不能在页面恢复。', {title: '删除未使用物料确认'});
        if (!confirmed) return;
        var password = await requestMaterialDeletePassword();
        if (password === null) return;
        // Selection was captured before confirmation; never expand it to other pages or filters.
        var result = await WMS.api.post(materialPageData.urls.delete, {ids: ids, admin_password: password});
        showMaterialDeleteResult(result);
    } catch (err) {
        var result = err && err.data && err.data.data;
        if (result && Array.isArray(result.items)) showMaterialDeleteResult(result);
        else showToast((err && err.message) || '物料清理失败，请稍后重试', 'danger');
    } finally {
        password = null;
        materialDeleteBusy = false;
        updateToolbarButtons();
    }
}

function requestMaterialDeletePassword() {
    var element = document.getElementById('materialDeletePasswordModal');
    var input = document.getElementById('materialDeletePassword');
    var button = document.getElementById('materialDeletePasswordConfirm');
    var modal = bootstrap.Modal.getOrCreateInstance(element);
    input.value = '';
    return new Promise(function(resolve) {
        var password = null;
        function submit() {
            if (!input.reportValidity()) return;
            password = input.value;
            input.value = '';
            modal.hide();
        }
        function enter(event) {
            if (event.key === 'Enter' && !event.isComposing) {
                event.preventDefault();
                submit();
            }
        }
        button.addEventListener('click', submit);
        input.addEventListener('keydown', enter);
        element.addEventListener('shown.bs.modal', function() { input.focus(); }, {once: true});
        element.addEventListener('hidden.bs.modal', function() {
            input.value = '';
            button.removeEventListener('click', submit);
            input.removeEventListener('keydown', enter);
            resolve(password);
            password = null;
        }, {once: true});
        modal.show();
    });
}

// 2026-09-25：物料停用 / 启用。停用只挡「新建单据时能否选到」，历史单据、
// 库存与报表不受影响——确认文案必须讲清这一点，否则用户不敢点。
function toggleMaterialStatus(id, status) {
    var label = status === 'inactive' ? '停用' : '启用';
    var tip = status === 'inactive'
        ? '停用后：新建单据不能再选到这个物料；\n已录入的历史单据、库存数量、台账与报表都不受影响。'
        : '启用后：新建单据可以重新选到这个物料。';
    var msg = '确定' + label + '这个物料吗？\n\n' + tip;
    var proceed = function(ok) {
        if (!ok) return;
        return WMS.api.postRaw('/material/' + id + '/set_status', {status: status}).then(function (r) {
            if (r && r.status === 'success') {
                window.location.reload();
            } else {
                showToast((r && r.msg) || label + '失败', 'danger');
            }
        }).catch(function (e) {
            showToast(label + '失败：' + (e && e.message ? e.message : e), 'danger');
        });
    };
    if (typeof WMS !== 'undefined' && typeof WMS.confirm === 'function') {
        return WMS.confirm(msg, { title: label + '物料' }).then(proceed);
    }
    return proceed(confirm(msg));
}

// MATERIAL-MERGE-HUMAN-001：行按钮固定被合并方；工具栏支持选1或2条，再人工核对方向。
function mergeMaterialInto(id, sourceCode) {
    if (typeof materialPageData !== 'undefined' && !materialPageData.canDelete) {
        showToast('仅 admin 账号可以合并物料档案', 'warning');
        return;
    }
    WMS.MaterialMerge.open({id: Number(id), code: sourceCode});
}
function toolbarMerge() {
    if (typeof materialPageData !== 'undefined' && !materialPageData.canDelete) {
        showToast('仅 admin 账号可以合并物料档案', 'warning');
        return;
    }
    var selected = Array.from(document.querySelectorAll('#materialTable .check-item:checked')).map(function (node) {
        return {id: Number(node.value), code: node.closest('tr').querySelector('[data-column-key="code"]').textContent.trim()};
    });
    if (selected.length < 1 || selected.length > 2) return;
    WMS.MaterialMerge.open(selected[0], selected[1] || null);
}

// ==================== 批量修改物料 ====================
var batchEditSelectedIds = [];
var BATCH_EDIT_FIELDS = [
    {key: 'brand', checkboxId: 'batchEditEnableBrand', inputId: 'batchEditBrand', kind: 'text', label: '品牌'},
    {key: 'category_id', checkboxId: 'batchEditEnableCategory', inputId: 'batchEditCategory', kind: 'fk', label: '分类'},
    {key: 'unit_id', checkboxId: 'batchEditEnableUnit', inputId: 'batchEditUnit', kind: 'fk', label: '单位'},
    {key: 'storage_location', checkboxId: 'batchEditEnableStorageLocation', inputId: 'batchEditStorageLocation', kind: 'text', label: '库位'},
    {key: 'min_stock', checkboxId: 'batchEditEnableMinStock', inputId: 'batchEditMinStock', kind: 'number', label: '最低库存'}
];

function resetBatchEditForm() {
    BATCH_EDIT_FIELDS.forEach(function(field) {
        var cb = document.getElementById(field.checkboxId);
        var input = document.getElementById(field.inputId);
        if (cb) cb.checked = false;
        if (input) {
            input.value = '';
            input.disabled = true;
        }
    });
    var submitBtn = document.getElementById('batchEditSubmitBtn');
    if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = '确认批量修改';
    }
}

function toggleBatchEditField(checkbox) {
    if (!checkbox) return;
    var targetId = checkbox.dataset && checkbox.dataset.targetId;
    var input = targetId ? document.getElementById(targetId) : null;
    if (!input) return;
    input.disabled = !checkbox.checked;
    if (checkbox.checked && typeof input.focus === 'function') {
        input.focus();
    }
}

function toolbarBatchEdit() {
    if (materialBatchEditBusy) return;
    var ids = getSelectedMaterialIds();
    if (!ids.length) {
        showToast('请先勾选要批量修改的物料', 'warning');
        return;
    }
    if (ids.length > 200) {
        showToast('每次最多批量修改 200 条物料，请缩小勾选范围', 'warning');
        return;
    }
    batchEditSelectedIds = ids.slice();
    var countEl = document.getElementById('batchEditCount');
    if (countEl) countEl.textContent = String(ids.length);
    resetBatchEditForm();
    var modalEl = document.getElementById('batchEditModal');
    if (modalEl) {
        bootstrap.Modal.getOrCreateInstance(modalEl).show();
    }
}

function buildBatchEditPayload() {
    var updates = {};
    var checkedCount = 0;
    for (var i = 0; i < BATCH_EDIT_FIELDS.length; i++) {
        var field = BATCH_EDIT_FIELDS[i];
        var cb = document.getElementById(field.checkboxId);
        var input = document.getElementById(field.inputId);
        if (!cb || !cb.checked || !input) continue;
        checkedCount++;
        var raw = String(input.value == null ? '' : input.value).trim();
        if (field.kind === 'text') {
            if (raw.length > 100) {
                showToast(field.label + '不能超过 100 个字符', 'warning');
                if (typeof input.focus === 'function') input.focus();
                return null;
            }
            updates[field.key] = raw;
        } else if (field.kind === 'fk') {
            updates[field.key] = raw ? Number(raw) : null;
        } else if (field.kind === 'number') {
            if (!raw) {
                showToast('请输入有效的' + field.label + '（大于等于 0 的数字）', 'warning');
                if (typeof input.focus === 'function') input.focus();
                return null;
            }
            var num = Number(raw);
            if (!Number.isFinite(num) || num < 0) {
                showToast(field.label + '必须是大于等于 0 的数字', 'warning');
                if (typeof input.focus === 'function') input.focus();
                return null;
            }
            updates[field.key] = num;
        }
    }
    if (!checkedCount) {
        showToast('请至少勾选一个要批量修改的字段', 'warning');
        return null;
    }
    return {ids: batchEditSelectedIds.slice(), updates: updates};
}

function submitBatchEdit() {
    if (materialBatchEditBusy) return;
    if (!batchEditSelectedIds.length) {
        showToast('请先勾选要批量修改的物料', 'warning');
        return;
    }
    var payload = buildBatchEditPayload();
    if (!payload) return;
    var submitBtn = document.getElementById('batchEditSubmitBtn');
    materialBatchEditBusy = true;
    if (submitBtn) {
        submitBtn.disabled = true;
        submitBtn.textContent = '保存中...';
    }
    updateToolbarButtons();
    return WMS.api.post(materialPageData.urls.batchEdit, payload)
        .then(function(res) {
            var modalEl = document.getElementById('batchEditModal');
            var modalInst = modalEl ? bootstrap.Modal.getInstance(modalEl) : null;
            if (modalInst) modalInst.hide();
            try {
                if (typeof BroadcastChannel !== 'undefined') {
                    var bc = new BroadcastChannel('wms_material_update');
                    bc.postMessage({type: 'material_updated', timestamp: Date.now()});
                    bc.close();
                }
            } catch(e) {}
            showToast((res && res.msg) || '批量修改成功', 'success', 2200);
            setTimeout(function() { location.reload(); }, 500);
        })
        .catch(function(err) {
            showToast((err && err.message) || '批量修改失败，请稍后重试', 'danger', 4000);
        })
        .finally(function() {
            materialBatchEditBusy = false;
            if (submitBtn) {
                submitBtn.disabled = false;
                submitBtn.textContent = '确认批量修改';
            }
            updateToolbarButtons();
        });
}
// ==================== 批量修改物料结束 ====================

// ==================== 列设置（显示/隐藏字段） ====================
var MATERIAL_COL_STORAGE_KEY = 'material_col_visibility_v1';
var MATERIAL_COL_LABELS_KEY = 'material_col_labels_v1';
var MATERIAL_COL_ORDER_KEY = 'material_col_order_v1';
var MATERIAL_COL_WIDTHS_KEY = 'material_col_widths_v1';
var MATERIAL_LEGACY_FIELD_SETTINGS_KEY = 'wms:field-settings:v3:/material:materialTable';
var MATERIAL_LOCKED_COLUMNS = ['select', 'actions'];
var MATERIAL_COL_DEFAULTS = [
    {key: 'code',             label: '物料编码'},
    {key: 'name',             label: '物料名称'},
    {key: 'brand',            label: '品牌'},
    {key: 'spec',             label: '规格'},
    {key: 'storage_location', label: '库位'},
    {key: 'stock',            label: '库存'},
    {key: 'unit',             label: '单位'},
    {key: 'price',            label: '单价'},
    {key: 'status',           label: '状态'},
    {key: 'category',         label: '分类'},
    {key: 'supplier',         label: '供应商'},
    {key: 'purpose',          label: '用途'},
    {key: 'min_stock',        label: '最低库存'},
    {key: 'remark',           label: '备注'},
    {key: 'image',            label: '图片'}
];

function getMaterialColDefaults() {
    var alertEnabled = materialPageData.inventoryAlertEnabled !== false;
    return MATERIAL_COL_DEFAULTS.filter(function(col) {
        return alertEnabled || col.key !== 'min_stock';
    });
}

function clearMaterialSelection() {
    var checkAll = document.getElementById('checkAll');
    if (checkAll) {
        checkAll.checked = false;
        checkAll.indeterminate = false;
    }
    document.querySelectorAll('#materialTable .check-item:checked').forEach(function(cb) {
        cb.checked = false;
    });
    updateToolbarButtons();
}

function materialColumnPreferenceKey(key) {
    key = key || MATERIAL_COL_STORAGE_KEY;
    var table = document.getElementById('materialTable');
    return window.wmsPreferenceStorageKey?.(key, table) || key;
}

function loadMaterialColLabels() {
    try {
        var labels = JSON.parse(localStorage.getItem(materialColumnPreferenceKey(MATERIAL_COL_LABELS_KEY)) || '{}');
        return Object.fromEntries(MATERIAL_COL_DEFAULTS
            .filter(function(col) { return typeof labels?.[col.key] === 'string' && labels[col.key].trim(); })
            .map(function(col) { return [col.key, labels[col.key].trim().slice(0, 30)]; }));
    } catch(e) { return {}; }
}

function loadMaterialColVisibility() {
    try {
        var key = materialColumnPreferenceKey();
        var saved = JSON.parse(localStorage.getItem(key) || localStorage.getItem(MATERIAL_COL_STORAGE_KEY) || 'null');
        if (Array.isArray(saved) && saved.length) return new Set(saved);
    } catch(e) {}
    return null;
}

function saveMaterialColVisibility(hiddenSet) {
    localStorage.setItem(materialColumnPreferenceKey(), JSON.stringify(Array.from(hiddenSet)));
}

function buildMaterialColOptions() {
    var container = document.getElementById('materialColOptions');
    if (!container) return;
    var hidden = loadMaterialColVisibility() || new Set();
    var html = '';
    getMaterialColDefaults().forEach(function(col) {
        var checked = !hidden.has(col.key) ? ' checked' : '';
        html += '<div class="form-check material-col-option">' +
            '<input class="form-check-input" type="checkbox" id="matCol_' + col.key + '"' + checked + ' data-col-key="' + col.key + '">' +
            '<label class="form-check-label" for="matCol_' + col.key + '">' + col.label + '</label>' +
            '</div>';
    });
    container.innerHTML = html;

    container.querySelectorAll('.form-check-input').forEach(function(cb) {
        cb.addEventListener('change', function() {
            var key = this.dataset.colKey;
            var curHidden = loadMaterialColVisibility() || new Set();
            if (this.checked) {
                curHidden.delete(key);
            } else {
                curHidden.add(key);
            }
            saveMaterialColVisibility(curHidden);
            applyMaterialColVisibility(curHidden);
        });
    });
}

function applyMaterialColVisibility(hiddenSet) {
    var table = document.getElementById('materialTable');
    if (!table) return;
    hiddenSet = hiddenSet || loadMaterialColVisibility() || new Set();
    // 清理可能残留的旧全局字段设置隐藏类，避免双系统并存导致列被错误隐藏
    table.querySelectorAll('.wms-field-column-hidden').forEach(function(cell) {
        cell.classList.remove('wms-field-column-hidden');
    });
    // 仅修改标题文本，保留原有排序和列宽控件。
    var labels = loadMaterialColLabels();
    table.querySelectorAll('thead th[data-column-key]').forEach(function(th) {
        var key = th.dataset.columnKey;
        if (MATERIAL_LOCKED_COLUMNS.indexOf(key) !== -1) return;
        th.classList.toggle('cb-detail-hidden', hiddenSet.has(key));
        var title = Array.from(th.childNodes || []).find(function(n) { return n.nodeType === 3 && n.textContent.trim(); });
        if (!title) return;
        if (th.dataset.defaultLabel === undefined) th.dataset.defaultLabel = title.textContent.trim();
        var text = labels[key] || th.dataset.defaultLabel;
        if (title.textContent.trim() !== text) title.textContent = text;
    });
    // 表体
    table.querySelectorAll('tbody tr').forEach(function(tr) {
        tr.querySelectorAll('td[data-column-key]').forEach(function(td) {
            var key = td.dataset.columnKey;
            if (MATERIAL_LOCKED_COLUMNS.indexOf(key) !== -1) return;
            td.classList.toggle('cb-detail-hidden', hiddenSet.has(key));
        });
    });
    // 首次载入时手机卡片可能已生成。只重建本表，并让公共入口清理旧卡片与勾选监听。
    if (table.dataset.mobileCardsReady === 'true' && typeof initMobileListCards === 'function') initMobileListCards(table);
}

function toggleMaterialColumnSettings(button) {
    var table = document.getElementById('materialTable');
    if (table && window.WmsFieldSettings?.openAdapter) {
        var definitions = new Map(getMaterialColDefaults().map(function(c) { return [c.key,c.label]; }));
        var activeKeys = Array.from(table.querySelectorAll('thead th[data-column-key]'))
            .map(function(th) { return th.dataset.columnKey; }).filter(function(key) { return definitions.has(key); });
        var known = new Set(activeKeys);
        var columns = Array.from(definitions).filter(function(entry) { return known.has(entry[0]); })
            .map(function(entry) { return {key:entry[0], defaultLabel:entry[1]}; });
        var hidden = loadMaterialColVisibility() || new Set();
        var labels = loadMaterialColLabels();
        if (window.WmsFieldSettings.openAdapter(button, {
            labels:Object.fromEntries(Object.entries(labels).filter(function(entry) { return known.has(entry[0]); })),
            columns:columns, allowOrder:!!window.materialColumnController,
            current:{order:activeKeys, hidden:Array.from(hidden)},
            defaults:{hidden:[]},
            apply:function(state, intent) {
                var next = new Set(Array.from(hidden).filter(function(key) { return !known.has(key); }).concat(state.hidden));
                saveMaterialColVisibility(next);
                // 关价或关闭预警时未展示的列沿用原设置。
                known.forEach(function(key) { delete labels[key]; });
                localStorage.setItem(materialColumnPreferenceKey(MATERIAL_COL_LABELS_KEY), JSON.stringify(Object.assign(labels, state.labels)));
                if (intent.reset) window.materialColumnController?.reset();
                // A user can reset widths and then still move columns before confirming.
                if (intent.sorted) window.materialColumnController?.setOrder(state.order);
                applyMaterialColVisibility(next);
            }
        })) return;
    }
    var panel = document.getElementById('materialColSettingsPanel');
    if (!panel) return;
    var isOpen = panel.classList.contains('show');
    if (!isOpen) {
        buildMaterialColOptions();
    }
    panel.classList.toggle('show');
}

function resetMaterialColumns() {
    localStorage.removeItem(materialColumnPreferenceKey(MATERIAL_COL_LABELS_KEY));
    if (materialColumnPreferenceKey() === MATERIAL_COL_STORAGE_KEY) {
        localStorage.removeItem(MATERIAL_COL_STORAGE_KEY);
        localStorage.removeItem(MATERIAL_COL_ORDER_KEY);
        localStorage.removeItem(MATERIAL_COL_WIDTHS_KEY);
        localStorage.removeItem(MATERIAL_LEGACY_FIELD_SETTINGS_KEY);
    } else saveMaterialColVisibility(new Set());
    if (window.materialColumnController && typeof window.materialColumnController.reset === 'function') {
        window.materialColumnController.reset();
    }
    buildMaterialColOptions();
    applyMaterialColVisibility(new Set());
    showToast('列设置（显示、顺序与列宽）已重置', 'success', 1500);
}

// 点击面板外部关闭
document.addEventListener('click', function(e) {
    var panel = document.getElementById('materialColSettingsPanel');
    var btn = document.getElementById('toolbarColumnBtn');
    if (panel && !panel.contains(e.target) && btn && !btn.contains(e.target)) {
        panel.classList.remove('show');
    }
});

document.addEventListener('DOMContentLoaded', function() {
    initCheckAll('materialTable');
    initToolbarActions();
    if (typeof setupDynamicDetailColumnControls === 'function') {
        window.materialColumnController = setupDynamicDetailColumnControls({
            tableSelector: '#materialTable',
            orderKey: MATERIAL_COL_ORDER_KEY,
            widthKey: MATERIAL_COL_WIDTHS_KEY,
            legacyOrderKey: MATERIAL_COL_ORDER_KEY,
            legacyWidthKey: MATERIAL_COL_WIDTHS_KEY,
            lockedColumns: MATERIAL_LOCKED_COLUMNS,
            minWidths: {
                select: 44,
                code: 110,
                name: 150,
                brand: 88,
                spec: 110,
                storage_location: 88,
                stock: 76,
                unit: 64,
                price: 80,
                status: 72,
                actions: 118,
                category: 96,
                supplier: 110,
                purpose: 110,
                min_stock: 86,
                remark: 150,
                image: 68
            }
        });
    }
    applyMaterialColVisibility();
    var materialTable = document.getElementById('materialTable');
    if (materialTable) {
        // 双击物料数据行快捷打开编辑弹窗（避开复选框、按钮、链接、图片与下拉菜单）
        materialTable.addEventListener('dblclick', function(e) {
            if (e.target.closest('input, button, a, img, select, textarea, label, .dropdown, .dropdown-menu')) return;
            var row = e.target.closest('tbody tr[data-material-id]');
            if (!row) return;
            var id = Number(row.dataset.materialId);
            if (id && typeof window.editMaterial === 'function') {
                window.editMaterial(id);
            }
        });
        // 行内「更多」下拉改用 fixed 定位，防止被表格横向滚动容器裁剪
        if (window.bootstrap && typeof bootstrap.Dropdown === 'function') {
            materialTable.querySelectorAll('.material-row-more-btn').forEach(function(btn) {
                bootstrap.Dropdown.getOrCreateInstance(btn, {
                    popperConfig: { strategy: 'fixed' }
                });
            });
        }
    }
    initQuickSelects();
    try {
        if (typeof BroadcastChannel !== 'undefined') {
            var masterBc = new BroadcastChannel('wms_master_data_update');
            masterBc.onmessage = function(event) {
                var type = event.data && event.data.type;
                if (type === 'unit_updated') refreshQuickSelectData(['unit']);
                if (type === 'supplier_updated') refreshQuickSelectData(['supplier']);
                if (type === 'category_updated') refreshQuickSelectData(['category']);
            };
        }
    } catch(e) {}

    var importForm = document.getElementById('importMaterialForm');
    if (importForm) {
        importForm.addEventListener('submit', function(e) {
            e.preventDefault();
            var btn = document.getElementById('importBtn');
            var resultDiv = document.getElementById('importResult');
            btn.disabled = true;
            btn.textContent = '导入中...';
            resultDiv.style.display = 'none';
            resultDiv.innerHTML = '';
            var formData = new FormData(this);
            // The shared API preserves structured errors and non-JSON HTTP status.
            WMS.api.postRaw(this.action, formData)
            .then(function(res) {
                btn.disabled = false;
                btn.textContent = '导入';
                resultDiv.style.display = 'block';
                if (res && res.status === 'success') {
                    var html = '<div class="alert alert-success"><i class="bi bi-check-circle"></i> ' + escapeHtml(res.msg) + '</div>';
                    if (res.warnings) {
                        html += '<div class="alert alert-warning"><i class="bi bi-exclamation-triangle"></i> ' + escapeHtml(res.warnings) + '</div>';
                    }
                    resultDiv.innerHTML = html;
                    setTimeout(function() { location.reload(); }, 2000);
                } else {
                    var errMsg = (res && res.msg) ? res.msg : '未知错误';
                    resultDiv.innerHTML = '<div class="alert alert-danger"><i class="bi bi-x-circle"></i> ' + escapeHtml(errMsg) + '</div>';
                }
            })
            .catch(function(err) {
                btn.disabled = false;
                btn.textContent = '导入';
                resultDiv.style.display = 'block';
                var msg = (err && err.message) ? err.message : '请求失败，请稍后重试';
                resultDiv.innerHTML = '<div class="alert alert-danger"><i class="bi bi-x-circle"></i> ' + escapeHtml(msg) + '</div>';
            });
        });
    }

    // 每页显示条数切换
    var perPageSelect = document.getElementById('perPageSelect');
    if (perPageSelect) {
        perPageSelect.addEventListener('change', function() {
            var perPage = this.value;
            var currentUrl = new URL(window.location.href);
            currentUrl.searchParams.set('per_page', perPage);
            currentUrl.searchParams.set('page', '1');
            window.location.href = currentUrl.toString();
        });
    }

    document.getElementById('addModal').addEventListener('show.bs.modal', function() {
        window.WmsRefreshDropdowns && window.WmsRefreshDropdowns();
    });
    document.getElementById('editModal').addEventListener('show.bs.modal', function() {
        window.WmsRefreshDropdowns && window.WmsRefreshDropdowns();
    });

    // 新增物料
    var addForm = document.getElementById('addForm');
    if (addForm) {
        document.getElementById('addModal').addEventListener('hidden.bs.modal', function() {
            addForm.reset();
            setWmsDateInputValue(document.getElementById('add_expiry_date'), '');
            ['add_category_id', 'add_unit_id', 'add_supplier_id'].forEach(function(id) { setQuickSelectValue(id, ''); });
            document.getElementById('addModalTitle').textContent = '新增物料';
            document.getElementById('copyHint').classList.add('d-none');
        });

        addForm.addEventListener('submit', function(e) {
            e.preventDefault();
            if (this._submitting) return;
            if (!commitQuickSelects(this)) return;
            var formEl = this;
            var submitBtn = formEl.querySelector ? formEl.querySelector('button[type="submit"]') : null;
            formEl._submitting = true;
            if (submitBtn) submitBtn.disabled = true;
            var formData = new FormData(formEl);
            WMS.api.postRaw(materialPageData.urls.add, formData)
            .then(function(res) {
                if (res.status === 'success') {
                    // 广播通知其他页面刷新物料列表
                    try {
                        if (typeof BroadcastChannel !== 'undefined') {
                            var bc = new BroadcastChannel('wms_material_update');
                            bc.postMessage({type: 'material_updated', timestamp: Date.now()});
                            bc.close();
                        }
                    } catch(e) {}
                    showToast(res.msg || '物料保存成功，正在刷新列表…', 'success', 1800);
                    setTimeout(function(){ location.reload(); }, 500);
                } else {
                    formEl._submitting = false;
                    if (submitBtn) submitBtn.disabled = false;
                    showToast(res.msg || '保存失败', 'danger', 3600);
                }
            })
            .catch(function(err){
                formEl._submitting = false;
                if (submitBtn) submitBtn.disabled = false;
                showToast('保存失败：' + err.message, 'danger', 3600);
            });
        });
    }

    // 编辑物料 - 打开编辑弹窗
    window.editMaterial = function(id) {
        return loadWmsMasterEditor('material', id, function(mat) {
            document.getElementById('edit_id').value = mat.id;
            document.getElementById('edit_revision').value = mat.edit_revision;
            document.getElementById('edit_code').value = mat.code;
            document.getElementById('edit_code').setAttribute('data-original', mat.code);
            document.getElementById('edit_name').value = mat.name;
            document.getElementById('edit_name').setAttribute('data-original', mat.name);
            setQuickSelectValue('edit_category_id', mat.category_id || '');
            setQuickSelectValue('edit_unit_id', mat.unit_id || '');
            setQuickSelectValue('edit_supplier_id', mat.supplier_id || '');
            document.getElementById('edit_spec').value = mat.spec || '';
            document.getElementById('edit_brand').value = mat.brand || '';
            setInputValueIfExists('edit_storage_location', mat.storage_location || '');
            document.getElementById('edit_purpose').value = mat.purpose || '';
            document.getElementById('edit_price').value = mat.price || 0;
            setInputValueIfExists('edit_min_stock', mat.min_stock || 0);
            setInputValueIfExists('edit_max_stock', mat.max_stock || 0);
            setInputValueIfExists('edit_reorder_point', mat.reorder_point || 0);
            setWmsDateInputValue(document.getElementById('edit_expiry_date'), mat.expiry_date || '');
            setInputValueIfExists('edit_alert_days', mat.alert_days || 30);
            setInputValueIfExists('edit_supply_type', mat.supply_type || '');
            setInputValueIfExists('edit_lead_time_days', mat.lead_time_days || 0);
            setInputValueIfExists('edit_remark', mat.remark || '');
            var imageInput = document.getElementById('edit_image_upload');
            if (imageInput) imageInput.value = '';

            // 统一多图：加载物料档案图片（手机/电脑共用 MaterialImage 表）
            loadEditMaterialImages(mat.id);

            // 显示编辑弹窗（复用已有 Modal 实例，避免重复实例化）
            var editModalEl = document.getElementById('editModal');
            var editModal = bootstrap.Modal.getInstance(editModalEl) || new bootstrap.Modal(editModalEl);
            materialEditBaseline = materialEditValues();
            editModal.show();
        });
    };

    window.getEditMaterialContext = function(id) {
        var modal = document.getElementById('editModal');
        var input = document.getElementById('edit_id');
        var state = modal && modal._wmsMasterEditor;
        var version = state && state.version;
        function current() {
            return !!(state && !state.pending && state.recordId === String(id) && state.version === version &&
                modal._wmsMasterEditor === state && modal.isConnected && input && input.isConnected &&
                document.getElementById('editModal') === modal && document.getElementById('edit_id') === input &&
                String(input.value) === String(id));
        }
        return current() ? { isCurrent: current } : null;
    };

    // 编辑物料 - 加载物料档案图片（手机/电脑统一的多图）
    window.loadEditMaterialImages = function(id) {
        var context = getEditMaterialContext(id);
        var grid = document.getElementById('editMaterialImageGrid');
        if (!context || !grid || !grid.isConnected) return;
        var version = (loadEditMaterialImages.version || 0) + 1;
        loadEditMaterialImages.version = version;
        function current() {
            return context.isCurrent() && loadEditMaterialImages.version === version && grid.isConnected &&
                document.getElementById('editMaterialImageGrid') === grid;
        }
        grid.textContent = '图片加载中…';
        return WMS.api.getRaw('/mobile/api/material_archive/' + id + '/images')
            .then(function(res) {
                if (!current()) return;
                if (!res || res.status !== 'success') {
                    grid.innerHTML = '<div class="text-muted small">图片加载失败</div>';
                    return;
                }
                var images = (res.data && res.data.images) || [];
                if (!Array.isArray(images)) throw new Error('返回的图片数据无效，请重试');
                if (!images.length) {
                    grid.innerHTML = '<div class="text-muted small">暂无图片</div>';
                    return;
                }
                function escapeAttr(val) {
                    return String(val == null ? '' : val)
                        .replace(/&/g, '&amp;')
                        .replace(/\x22/g, '&quot;')
                        .replace(/\x27/g, '&#39;')
                        .replace(/</g, '&lt;')
                        .replace(/>/g, '&gt;');
                }
                var html = '';
                images.forEach(function(img) {
                    var src = escapeAttr(img.url || img.image || '');
                    var imgId = escapeAttr(img.id);
                    html += '<div class="material-image-card">'
                        + '<img src="' + src + '" alt="物料图片">'
                        + '<div class="image-meta">'
                        + '<button type="button" class="btn btn-sm btn-outline-danger" data-material-action="deleteEditMaterialImage" data-material-id="' + imgId + '">删除</button>'
                        + '</div>'
                        + '</div>';
                });
                grid.innerHTML = html;
            })
            .catch(function(err){
                if (current()) grid.textContent = '图片加载失败：' + err.message;
            });
    };

    // 编辑物料 - 删除一张档案图片
    window.deleteEditMaterialImage = function(imageId) {
        if (isWmsMasterEditPending()) return;
        var proceed = function(ok) {
            if (!ok) return;
            var editId = document.getElementById('edit_id').value;
            var context = getEditMaterialContext(editId);
            if (!context) return;
            WMS.api.delete('/mobile/api/material_archive/images/' + imageId)
                .then(function(res) {
                    if (!context.isCurrent()) return;
                    showToast('图片已删除', 'success', 2000);
                    loadEditMaterialImages(editId);
                })
                .catch(function(err){ if (context.isCurrent()) showToast((err && (err.msg || err.message)) || '删除失败', 'danger', 3600); });
        };
        if (typeof WMS !== 'undefined' && typeof WMS.confirm === 'function') {
            return WMS.confirm('确定删除这张物料图片吗？', { title: '删除物料图片', okText: '确认删除' }).then(proceed);
        }
        return proceed(confirm('确定删除这张物料图片吗？'));
    };

    // 编辑物料 - 上传一张档案图片（即时上传，调用移动端统一 upload 接口）
    window.uploadEditMaterialImage = function(input) {
        if (!input || !input.files || !input.files.length) return;
        if (isWmsMasterEditPending()) return;
        var editId = document.getElementById('edit_id').value;
        if (!editId) { showToast('请先选择要编辑的物料', 'danger'); input.value = ''; return; }
        var context = getEditMaterialContext(editId);
        if (!context) return;
        var file = input.files[0];
        var formData = new FormData();
        formData.append('image', file);
        var uploadToken = (input._uploadToken || 0) + 1;
        input._uploadToken = uploadToken;
        input._uploading = true;
        showToast('正在上传图片...', 'info', 1500);
        WMS.api.post('/mobile/api/material_archive/' + editId + '/images', formData)
            .then(function() {
                if (input._uploadToken === uploadToken) input._uploading = false;
                if (!context.isCurrent()) return;
                showToast('图片已上传', 'success', 2000);
                input.value = '';
                loadEditMaterialImages(editId);
            })
            .catch(function(err){
                if (input._uploadToken === uploadToken) input._uploading = false;
                if (context.isCurrent()) { showToast((err && (err.msg || err.message)) || '上传失败', 'danger', 3600); input.value = ''; }
            });
    };

    window.copyMaterial = function(id) {
        WMS.api.post('/material/' + id + '/copy')
            .then(function(res) {
                var mat = res.material;
                var modalEl = document.getElementById('addModal');
                    var modal = bootstrap.Modal.getInstance(modalEl);
                    if (!modal) {
                        modal = new bootstrap.Modal(modalEl);
                    }
                    modal.hide();
                    setTimeout(function() {
                        addForm.reset();
                        document.getElementById('addModalTitle').textContent = '复制物料（编辑状态）';
                        document.getElementById('copyHint').classList.remove('d-none');
                        document.getElementById('add_code').value = mat.suggested_code || '';
                        document.getElementById('add_code').placeholder = '系统已自动生成编号';
                        document.getElementById('add_name').value = mat.name || '';
                        setQuickSelectValue('add_category_id', mat.category_id || '');
                        setQuickSelectValue('add_unit_id', mat.unit_id || '');
                        setQuickSelectValue('add_supplier_id', mat.supplier_id || '');
                        document.getElementById('add_spec').value = mat.spec || '';
                        document.getElementById('add_brand').value = mat.brand || '';
                        setInputValueIfExists('add_storage_location', mat.storage_location || '');
                        document.getElementById('add_purpose').value = mat.purpose || '';
                        document.getElementById('add_price').value = mat.price || 0;
                        setInputValueIfExists('add_min_stock', mat.min_stock || 0);
                        setInputValueIfExists('add_max_stock', mat.max_stock || 0);
                        setInputValueIfExists('add_reorder_point', mat.reorder_point || 0);
                        setInputValueIfExists('add_alert_days', mat.alert_days || 30);
                        setWmsDateInputValue(document.getElementById('add_expiry_date'), mat.expiry_date || '');
                        setInputValueIfExists('add_supply_type', mat.supply_type || '');
                        setInputValueIfExists('add_lead_time_days', mat.lead_time_days || 0);
                        setInputValueIfExists('add_remark', mat.remark || '');
                        modal.show();
                    }, 150);
            })
            .catch(function(err){ showToast((err && (err.msg || err.message)) || '复制失败', 'danger', 3600); });
    };

    var materialImageRequestGeneration = 0;
    var materialImageContext = null;

    function materialImageDomIsCurrent(context) {
        return materialImageContext === context && context.generation === materialImageRequestGeneration
            && context.modalEl.isConnected && context.statusEl.isConnected
            && context.gridEl.isConnected && context.queryEl.isConnected
            && document.getElementById('materialImageModal') === context.modalEl
            && document.getElementById('materialImageStatus') === context.statusEl
            && document.getElementById('materialImageGrid') === context.gridEl
            && document.getElementById('materialImageQuery') === context.queryEl
            && context.modalEl.dataset.materialImageId === context.materialId;
    }

    function materialImageIsCurrent(context) {
        return context.active && materialImageDomIsCurrent(context);
    }

    window.findMaterialImage = function(id) {
        var modalEl = document.getElementById('materialImageModal');
        var statusEl = document.getElementById('materialImageStatus');
        var gridEl = document.getElementById('materialImageGrid');
        var queryEl = document.getElementById('materialImageQuery');
        if (!modalEl || !statusEl || !gridEl || !queryEl) return;
        var modal = bootstrap.Modal.getInstance(modalEl) || new bootstrap.Modal(modalEl);
        var context = {
            generation: ++materialImageRequestGeneration, materialId: String(id),
            modalEl: modalEl, statusEl: statusEl, gridEl: gridEl, queryEl: queryEl,
            active: true, saving: false, completed: false, buttons: []
        };
        materialImageContext = context;
        modalEl.dataset.materialImageId = context.materialId;
        if (!modalEl._materialImageLifecycleBound) {
            modalEl._materialImageLifecycleBound = true;
            ['hide.bs.modal', 'hidden.bs.modal'].forEach(function(eventName) {
                modalEl.addEventListener(eventName, function() {
                    if (materialImageContext && materialImageContext.modalEl === modalEl) {
                        materialImageContext.active = false;
                    }
                });
            });
        }
        statusEl.textContent = '正在搜索候选图片...';
        statusEl.className = 'text-muted py-3';
        gridEl.innerHTML = '';
        queryEl.textContent = '';
        modal.show();

        WMS.api.getRaw('/material/' + id + '/image_candidates')
            .then(function(res) {
                if (!materialImageIsCurrent(context)) return;
                if (res.status !== 'success') {
                    statusEl.textContent = res.msg || '找图失败';
                    statusEl.className = 'text-danger py-3';
                    return;
                }
                queryEl.textContent = res.query ? ('搜索词：' + res.query) : '';
                var candidates = res.candidates || [];
                if (!candidates.length) {
                    statusEl.textContent = '没有找到可用候选图，请尝试补充规格/品牌，或手动上传图片。';
                    statusEl.className = 'text-muted py-3';
                    return;
                }
                statusEl.textContent = '请选择一张确认绑定。';
                statusEl.className = 'text-muted pb-3';
                candidates.forEach(function(candidate) {
                    var card = document.createElement('div');
                    card.className = 'material-image-card';
                    var img = document.createElement('img');
                    img.src = candidate.thumb_url || candidate.image_url;
                    img.alt = candidate.title || '候选图片';
                    img.referrerPolicy = 'no-referrer';
                    img.onerror = function() {
                        this.onerror = null;
                        if (candidate.image_url && this.src !== candidate.image_url) {
                            this.src = candidate.image_url;
                        }
                    };
                    var meta = document.createElement('div');
                    meta.className = 'image-meta';
                    var title = document.createElement('div');
                    title.className = 'image-title';
                    title.textContent = candidate.title || candidate.source_url || '候选图片';
                    var btn = document.createElement('button');
                    btn.type = 'button';
                    btn.className = 'btn btn-sm btn-primary mt-2';
                    btn.innerHTML = '<i class="bi bi-check2"></i> 选用';
                    context.buttons.push(btn);
                    btn.addEventListener('click', function() {
                        if (!materialImageIsCurrent(context) || !btn.isConnected || context.saving || context.completed) return;
                        context.saving = true;
                        context.buttons.forEach(function(button) { button.disabled = true; });
                        btn.textContent = '保存中...';
                        WMS.api.postRaw('/material/' + id + '/image_select', {image_url: candidate.image_url})
                        .then(function(saveRes) {
                            if (!materialImageIsCurrent(context) || !btn.isConnected) return;
                            if (saveRes.status === 'success') {
                                context.completed = true;
                                showToast('图片已保存', 'success', 2200);
                                modal.hide();
                                setTimeout(function() {
                                    if (context.completed && materialImageDomIsCurrent(context)) location.reload();
                                }, 300);
                            } else {
                                context.saving = false;
                                context.buttons.forEach(function(button) { button.disabled = false; });
                                btn.innerHTML = '<i class="bi bi-check2"></i> 选用';
                                showToast(saveRes.msg || '保存失败', 'danger', 3600);
                            }
                        })
                        .catch(function(err) {
                            if (!materialImageIsCurrent(context) || !btn.isConnected) return;
                            context.saving = false;
                            context.buttons.forEach(function(button) { button.disabled = false; });
                            btn.innerHTML = '<i class="bi bi-check2"></i> 选用';
                            showToast('保存失败：' + err.message, 'danger', 3600);
                        });
                    });
                    meta.appendChild(title);
                    meta.appendChild(btn);
                    card.appendChild(img);
                    card.appendChild(meta);
                    gridEl.appendChild(card);
                });
            })
            .catch(function(err) {
                if (!materialImageIsCurrent(context)) return;
                statusEl.textContent = '找图失败：' + err.message;
                statusEl.className = 'text-danger py-3';
            });
    };

    // 修复空分类/单位
    window.fixEmptyFields = function() {
        if (window.fixEmptyFields._busy) return;
        const category_id = document.getElementById('repairCategory').value;
        const unit_id = document.getElementById('repairUnit').value;
        window.fixEmptyFields._busy = true;
        return WMS.api.postRaw(materialPageData.urls.fix, {category_id, unit_id})
        .then(function(res) {
            window.fixEmptyFields._busy = false;
            showToast(res.msg || '修复完成', res.status === 'success' ? 'success' : 'danger');
            if (res.status === 'success') location.reload();
        })
        .catch(function(err){
            window.fixEmptyFields._busy = false;
            showToast('修复失败: ' + err.message, 'danger');
        });
    };

    // 删除全部物料入口已禁用，后端也会拒绝请求。
    window.deleteAllMaterials = function() {
        showToast('线上系统已禁用删除全部物料，请走停机维护流程', 'warning');
    };

    // 批量修改物料 - 表单回车提交
    var batchEditForm = document.getElementById('batchEditForm');
    if (batchEditForm && typeof batchEditForm.addEventListener === 'function') {
        batchEditForm.addEventListener('submit', function(e) {
            e.preventDefault();
            submitBatchEdit();
        });
    }

    // 编辑物料 - 提交表单
    var editForm = document.getElementById('editForm');
    var materialEditBaseline = null;
    function materialEditValues() {
        if (!editForm) return null;
        return JSON.stringify(Array.from(new FormData(editForm)).filter(function(entry) {
            return typeof entry[1] === 'string';
        }));
    }
    if (editForm) {
        window.WmsPageHasUnsavedChanges = function() {
            var modal = document.getElementById('editModal');
            return modal && modal.classList.contains('show') && materialEditBaseline !== null
                ? materialEditValues() !== materialEditBaseline : null;
        };
        window.addEventListener('beforeunload', function(event) {
            if (window.WmsPageHasUnsavedChanges() === true) {
                event.preventDefault();
                event.returnValue = '';
            }
        });
        document.getElementById('editModal').addEventListener('hidden.bs.modal', function() {
            materialEditBaseline = null;
            if (window.parent !== window) window.parent.WmsTabs?.clearDirty(window);
        });
    }
    if (editForm) {
        editForm.addEventListener('submit', function(e) {
            e.preventDefault();
            if (isWmsMasterEditPending()) return;
            var formEl = this;
            if (formEl._submitting) return;
            var editImgInput = document.getElementById('edit_image_upload');
            if (editImgInput && editImgInput._uploading) {
                showToast('图片正在上传，请稍候再保存', 'warning', 2400);
                return;
            }
            if (!commitQuickSelects(this)) return;
            var formData = new FormData(formEl);
            // #edit_image_upload 已通过 uploadEditMaterialImage 即时上传，提交表单时不再重复附带 image 文件
            if (typeof formData.delete === 'function') {
                formData.delete('image');
            }
            var id = document.getElementById('edit_id').value;
            var originalCode = document.getElementById('edit_code').getAttribute('data-original');
            var currentCode = document.getElementById('edit_code').value.trim();
            var originalName = document.getElementById('edit_name').getAttribute('data-original');
            var currentName = document.getElementById('edit_name').value.trim();
            var submitBtn = formEl.querySelector ? formEl.querySelector('button[type="submit"]') : null;

            function doSubmit() {
                formEl._submitting = true;
                if (submitBtn) submitBtn.disabled = true;
                // 立即关闭确认对话框的 overlay
                var confirmOverlay = document.getElementById('cbConfirmOverlay');
                if (confirmOverlay) {
                    confirmOverlay.classList.remove('show');
                }

                WMS.api.postRaw('/material/edit/' + id, formData, { handlesErrors: true })
                .then(function(res) {
                    if (res.status === 'success') {
                        materialEditBaseline = null;
                        // 先关闭编辑弹窗
                        var editModalEl = document.getElementById('editModal');
                        var editModalInstance = bootstrap.Modal.getInstance(editModalEl);
                        if (editModalInstance) {
                            editModalInstance.hide();
                        }

                        // 广播通知其他页面刷新物料列表
                        try {
                            if (typeof BroadcastChannel !== 'undefined') {
                                var bc = new BroadcastChannel('wms_material_update');
                                bc.postMessage({type: 'material_updated', timestamp: Date.now()});
                                bc.close();
                            }
                        } catch(e) {}

                        // 等待模态框完全关闭后再重新加载页面
                        setTimeout(function() {
                            if (res.msg && res.msg !== '物料更新成功') {
                                showToast(res.msg, 'success', 4000);
                                setTimeout(function(){ location.reload(); }, 1200);
                            } else {
                                location.reload();
                            }
                        }, 300);
                    } else {
                        formEl._submitting = false;
                        if (submitBtn) submitBtn.disabled = false;
                        showToast(res.msg || '保存失败', 'danger', 3600);
                    }
                })
                .catch(function(err){
                    formEl._submitting = false;
                    if (submitBtn) submitBtn.disabled = false;
                    showToast('保存失败：' + err.message, 'danger', 3600);
                });
            }

            // 直接提交，不再弹出确认对话框
            doSubmit();
        });
    }
});

// 物料标签打印与 Excel 模板入口（旧版标签模板设计器已彻底移除，统一接入 Excel 打印模板中心）
function __notify(msg, type) {
    if (typeof showToast === 'function') { showToast(msg, type || 'info'); }
    else if (typeof WMS !== 'undefined' && typeof WMS.alert === 'function') { WMS.alert(msg); } // allow-alert: WMS统一非阻塞对话框
    else { alert(msg); }  // allow-alert
}

function openLabelTemplate() {
    window.open('/print_templates?target_type=label&target_code=material_label', '_blank', 'noopener');
}

function printLabels() {
    var selected = getSelectedMaterialIds();
    if (selected.length === 0) {
        __notify('请先选择要打印标签的物料（勾选表格中的复选框）', 'warning');
        return;
    }
    window.open(materialPageData.urls.printBatch + '?ids=' + selected.join(','), '_blank');
}

function printSingleLabel(id) {
    window.open(materialPageData.urls.printBatch + '?ids=' + id, '_blank');
}

// Explicit page actions; no string compilation or global-name lookup.
const materialPageActions = {
    clearMaterialSelection: function(node) { clearMaterialSelection(); },
    copyMaterialRow: function(node) { copyMaterial(Number(node.dataset.materialId)); },
    deleteEditMaterialImage: function(node) { deleteEditMaterialImage(Number(node.dataset.materialId)); },
    editMaterialRow: function(node) { editMaterial(Number(node.dataset.materialId)); },
    findMaterialImage: function(node) { findMaterialImage(Number(node.dataset.materialId)); },
    fixEmptyFields: function(node) { fixEmptyFields(); },
    mergeMaterialInto: function(node) { mergeMaterialInto(Number(node.dataset.materialId), node.dataset.code); },
    openLabelTemplate: function(node) { openLabelTemplate(); },
    previewMaterialImage: function(node) { previewMaterialImage(node.src); },
    printLabels: function(node) { printLabels(); },
    resetMaterialColumns: function(node) { resetMaterialColumns(); },
    sendLabelsToPrintStation: function(node) { sendLabelsToPrintStation(); },
    submitBatchEdit: function(node) { submitBatchEdit(); },
    submitFilterForm: function(node) { node.form.submit(); },
    toggleBatchEditField: function(node) { toggleBatchEditField(node); },
    toggleMaterialColumnSettings: function(node) { toggleMaterialColumnSettings(node); },
    toggleMaterialStatus: function(node) { toggleMaterialStatus(Number(node.dataset.materialId), node.dataset.materialValue); },
    toolbarBatchEdit: function(node) { toolbarBatchEdit(); },
    toolbarCopy: function(node) { toolbarCopy(); },
    toolbarDelete: function(node) { toolbarDelete(); },
    toolbarEdit: function(node) { toolbarEdit(); },
    toolbarFindImage: function(node) { toolbarFindImage(); },
    toolbarMerge: function(node) { toolbarMerge(); },
    toolbarPrint: function(node) { toolbarPrint(); },
    uploadEditMaterialImage: function(node) { uploadEditMaterialImage(node); }
};
['click', 'change', 'input'].forEach(function(eventName) {
    document.addEventListener(eventName, function(event) {
        const attribute = 'data-material-' + (eventName === 'click' ? 'action' : eventName);
        const node = event.target.closest('[' + attribute + ']');
        if (!node || node.disabled) return;
        const action = materialPageActions[node.getAttribute(attribute)];
        if (!Object.prototype.hasOwnProperty.call(materialPageActions, node.getAttribute(attribute))) return;
        if (eventName === 'click') event.preventDefault();
        action(node);
    });
});
document.addEventListener('keydown', function(event) {
    if ((event.key === 'Enter' || event.key === ' ') && event.target.matches('img[data-material-action="previewMaterialImage"]')) {
        event.preventDefault(); event.target.click();
    }
});
