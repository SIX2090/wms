// 每次挂载独立持有来源、候选、行状态，离开时由 WmsSheet 释放监听与广播。
(function initAfterSaleOut() {
'use strict';
const _afterSaleAddCfgEl = document.getElementById('after-sale-out-add-config');
const _afterSaleAddCfg = _afterSaleAddCfgEl ? JSON.parse(_afterSaleAddCfgEl.textContent || '{}') : {};
const priceDimensionEnabled = !!_afterSaleAddCfg.priceDimensionEnabled;
let sourcePickerKind = 'sales', sourcePickerField = '', sourcePickerPage = 1, sourcePickerGeneration = 0;
document.getElementById('sourcePickerSearch').addEventListener('keydown', function(event) {
    if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229 || event.repeat) return;
    event.preventDefault();
    event.stopPropagation();
    loadSourcePicker(1);
});
function setSourcePicker(field, id, number) {
    document.querySelector('[name="' + field + '"]').value = id;
    const label = document.getElementById(field + '_label');
    label.value = number;
    label.dispatchEvent(new Event('change', { bubbles: true }));
}
function clearSourcePicker(field) {
    setSourcePicker(field, '', '');
}
function openSourcePicker(kind, field) {
    sourcePickerKind = kind; sourcePickerField = field; sourcePickerPage = 1;
    document.getElementById('sourcePickerSearch').value = '';
    const modal = document.getElementById('afterSaleSourceModal');
    modal.querySelector('.modal-title').textContent = kind === 'sales' ? '选择原销售订单' : '选择原销售出库单';
    bootstrap.Modal.getOrCreateInstance(modal).show();
    loadSourcePicker(1);
}
async function loadSourcePicker(page) {
    const generation = ++sourcePickerGeneration;
    const body = document.getElementById('sourcePickerRows');
    const feedback = document.getElementById('sourcePickerFeedback');
    feedback.textContent = '正在加载…'; body.replaceChildren();
    try {
        const result = await WMS.api.getRaw('/after_sale_out/source_options?type=' + sourcePickerKind +
            '&page=' + page + '&search=' + encodeURIComponent(document.getElementById('sourcePickerSearch').value));
        if (!body.isConnected || generation !== sourcePickerGeneration) return;
        if (!result || result.status !== 'success' || !Array.isArray(result.items)) throw new Error('来源单据加载失败');
        sourcePickerPage = result.page;
        result.items.forEach(item => {
            const row = document.createElement('tr');
            [item.order_no, item.customer, item.date, item.status].forEach(value => {
                const cell = document.createElement('td'); cell.textContent = value || '-'; row.appendChild(cell);
            });
            const cell = document.createElement('td'), button = document.createElement('button');
            button.type = 'button'; button.className = 'btn btn-sm btn-outline-primary'; button.textContent = '选择';
            button.addEventListener('click', () => {
                if (!body.isConnected || generation !== sourcePickerGeneration) return;
                setSourcePicker(sourcePickerField, item.id, item.order_no);
                bootstrap.Modal.getInstance(document.getElementById('afterSaleSourceModal')).hide();
            });
            cell.appendChild(button); row.appendChild(cell); body.appendChild(row);
        });
        feedback.textContent = result.total ? '共 ' + result.total + ' 张，第 ' + result.page + ' / ' + result.total_pages + ' 页' : '暂无匹配单据';
        document.getElementById('sourcePickerPrevious').disabled = result.page <= 1;
        document.getElementById('sourcePickerNext').disabled = result.page >= result.total_pages;
    } catch (error) {
        if (generation === sourcePickerGeneration) feedback.textContent = '加载失败，请重试：' + error.message;
    }
}
const materials = Array.isArray(_afterSaleAddCfg.materials) ? _afterSaleAddCfg.materials : [];
const customers = Array.isArray(_afterSaleAddCfg.customers) ? _afterSaleAddCfg.customers : [];
const initialItems = Array.isArray(_afterSaleAddCfg.initialItems) ? _afterSaleAddCfg.initialItems : [];
const initialTotalAmount = _afterSaleAddCfg.initialTotalAmount !== undefined ? _afterSaleAddCfg.initialTotalAmount : null;
let activeDropdown = null;



function addNewRow(insertBeforeRow = null, data = {}) {
    const tbody = document.getElementById('materialTableBody');
    const row = document.createElement('tr');
    row._afterSaleOriginal = data.line_id ? Object.assign({}, data) : null;
    const showPriceCols = (typeof priceDimensionEnabled !== 'undefined') ? !!priceDimensionEnabled : true;
    const priceCellsHtml = showPriceCols ? `
        <td data-column-key="price"><input type="number" class="form-control material-price num-col" min="0" step="0.01"></td>
        <td class="amount-col" data-column-key="amount"><input type="text" class="form-control material-amount" readonly></td>
` : '';
    row.innerHTML = `
        <td class="row-num" data-column-key="row_no"></td>
        <td data-column-key="material_code">
            <div class="material-input">
                <input type="text" class="form-control material-code" placeholder="">
                <div class="material-dropdown" style="display:none;"></div>
            </div>
        </td>
        <td data-column-key="brand"><input type="text" class="form-control material-brand" readonly></td>
        <td data-column-key="material_name"><input type="text" class="form-control material-name" readonly></td>
        <td data-column-key="spec"><input type="text" class="form-control material-spec" readonly></td>
        <td data-column-key="unit"><input type="text" class="form-control material-unit" readonly></td>
        <td data-column-key="stock"><input type="text" class="form-control material-stock num-col" readonly></td>
        <td data-column-key="quantity"><input type="number" class="form-control material-qty num-col" min="0.01" step="0.01"></td>${priceCellsHtml}
        <td data-column-key="remark"><input type="text" class="form-control material-remark" maxlength="500"></td>
    `;
    if (insertBeforeRow) {
        tbody.insertBefore(row, insertBeforeRow);
    } else {
        tbody.appendChild(row);
    }
    bindRow(row);
    fillRowData(row, data);
    renumberRows();
    calcAmount(row);
    return row;
}

function fillRowData(row, data) {
    if (!data) return;
    row.querySelector('.material-code').value = data.material_code || data.code || '';
    const rowMaterial = materials.find(m => m.code === (data.material_code || data.code || ''));
    row.querySelector('.material-brand').value = data.brand || (rowMaterial && rowMaterial.brand) || '';
    row.querySelector('.material-name').value = data.material_name || data.name || '';
    row.querySelector('.material-spec').value = data.spec || '';
    row.querySelector('.material-unit').value = data.unit_name || data.unit || '';
    row.querySelector('.material-stock').value = Number.isFinite(parseFloat(data.stock)) ? parseFloat(data.stock).toLocaleString('en-US', {useGrouping: false, minimumFractionDigits: 2, maximumFractionDigits: 4}) : '';
    row.querySelector('.material-qty').value = data.quantity || '';
    if (row.querySelector('.material-price')) row.querySelector('.material-price').value = data.price ?? '';
    const remarkInput = row.querySelector('.material-remark');
    if (remarkInput) remarkInput.value = data.remark || '';
}

function bindRow(row) {
    WMS.MaterialPicker.bindEntryRow(row, row.querySelector('.material-price') ? ['.material-qty', '.material-price'] : ['.material-qty'], function() {
        const next = row.nextElementSibling || addNewRow();
        return next.querySelector('.material-code');
    });
    row.querySelector('.material-code').addEventListener('input', function() {
        showDropdown(row);
    });
    row.querySelector('.material-code').addEventListener('keydown', function(event) {
        const dropdown = row.querySelector('.material-dropdown');
        if (WMS.MaterialPicker.handleKeydown(event, dropdown, function(item) {
            selectMaterial(row, item.dataset.code);
        })) {
            if (event.key === 'Escape' && !event.isComposing && event.keyCode !== 229) {
                activeDropdown = null;
                WMS.materialCache?.cancelSearch?.(materials);
            }
            return;
        }
        if (event.key === 'Escape') {
            WMS.materialCache?.cancelSearch?.(materials);
            row.querySelector('.material-dropdown').style.display = 'none';
            activeDropdown = null;
        }
    });
    row.querySelector('.material-qty').addEventListener('input', function() {
        calcAmount(row);
    });
    row.querySelector('.material-price')?.addEventListener('input', function() {
        calcAmount(row);
    });
}

function showDropdown(row, showAll = false, candidates) {
    const input = row.querySelector('.material-code');
    const dropdown = row.querySelector('.material-dropdown');
    const keyword = input.value.toLowerCase().trim();

    if (activeDropdown && activeDropdown !== dropdown) {
        activeDropdown.style.display = 'none';
    }

    if (arguments.length < 3 && WMS.materialCache?.search) {
        dropdown.style.display = 'none';
        WMS.materialCache.search(materials, input, function(items) {
            showDropdown(row, showAll, items);
        });
        return;
    }
    const filtered = candidates || materials.filter(m =>
        showAll ||
        String(m.code || '').toLowerCase().includes(keyword) ||
        String(m.name || '').toLowerCase().includes(keyword) ||
        (m.brand && String(m.brand).toLowerCase().includes(keyword)) ||
        (m.spec && String(m.spec).toLowerCase().includes(keyword))
    );

    if (filtered.length === 0) {
        dropdown.style.display = 'none';
        return;
    }

    dropdown.innerHTML = filtered.map(m => `
        <div class="material-dropdown-item" data-code="${escapeHtml(m.code || '')}">
            <span class="dropdown-code">${escapeHtml(m.code || '')}</span> - <span class="dropdown-name">${escapeHtml(m.name || '')}</span>
            <span class="dropdown-spec">${escapeHtml(m.brand || '')}</span>
            <span class="dropdown-spec">${escapeHtml(m.spec || '')}</span>
            <span class="dropdown-unit">${escapeHtml(typeof m.unit === 'string' ? m.unit : m.unit?.name || '')}</span>
        </div>
    `).join('');

    dropdown.querySelectorAll('.material-dropdown-item').forEach(item => {
        item.addEventListener('click', function() {
            selectMaterial(row, this.dataset.code);
        });
    });

    WMS.positionDropdown(input, dropdown);
    dropdown.style.display = 'block';
    activeDropdown = dropdown;
}

function selectMaterial(row, code) {
    const material = materials.find(m => m.code === code);
    if (!material) return;

    row.querySelector('.material-code').value = material.code;
    row.querySelector('.material-brand').value = material.brand || '';
    row.querySelector('.material-name').value = material.name;
    row.querySelector('.material-spec').value = material.spec || '';
    const unit = material.unit;
    row.querySelector('.material-unit').value = typeof unit === 'string' ? unit : unit?.name || '';
    row.querySelector('.material-stock').value = Number.isFinite(parseFloat(material.stock)) ? parseFloat(material.stock).toLocaleString('en-US', {useGrouping: false, minimumFractionDigits: 2, maximumFractionDigits: 4}) : '0.00';
    if (row.querySelector('.material-price')?.value === '') {
        row.querySelector('.material-price').value = material.price || 0;
    }

    row.querySelector('.material-dropdown').style.display = 'none';
    activeDropdown = null;
    calcAmount(row);
    row.querySelector('.material-qty').focus();
    row.querySelector('.material-qty').select();
}

function calcAmount(row) {
    if (!row.querySelector('.material-price')) return calcTotal();
    const qty = parseFloat(row.querySelector('.material-qty').value) || 0;
    const price = parseFloat(row.querySelector('.material-price').value) || 0;
    const original = row._afterSaleOriginal;
    const unchanged = original && row.querySelector('.material-code').value.trim() === original.material_code
        && qty === original.quantity && price === original.price;
    row.querySelector('.material-amount').value = unchanged && original.amount !== null
        && original.amount !== undefined ? Number(original.amount).toFixed(2)
        : qty || price ? window.WMSMoney.product(
            original && qty === original.quantity ? qty : window.WMSMoney.round(qty),
            original && price === original.price ? price : window.WMSMoney.round(price)
        ).toFixed(2) : '';
    calcTotal();
}

function calcTotal() {
    if (typeof WMS !== 'undefined' && WMS.refreshQuantityTotals) WMS.refreshQuantityTotals('materialTable');
    if (!document.getElementById('totalAmount')) return;
    let total = 0;
    document.querySelectorAll('#materialTableBody tr').forEach(row => {
        total += parseFloat(row.querySelector('.material-amount').value) || 0;
    });
    const rows = Array.from(document.querySelectorAll('#materialTableBody tr'));
    const originalIds = initialItems.filter(item => item.line_id).map(item => String(item.line_id));
    if (initialTotalAmount !== null && initialTotalAmount !== undefined && originalIds.length
        && rows.length === originalIds.length && rows.every(row => {
            const original = row._afterSaleOriginal;
            return original && originalIds.includes(String(original.line_id))
                && row.querySelector('.material-code').value.trim() === original.material_code
                && Number(row.querySelector('.material-qty').value) === original.quantity
                && Number(row.querySelector('.material-price').value) === original.price;
        }) && new Set(rows.map(row => String(row._afterSaleOriginal.line_id))).size === originalIds.length) {
        total = Number(initialTotalAmount);
    }
    document.getElementById('totalAmount').textContent = '¥' + total.toFixed(2);
}

function deleteRow(btn) {
    btn.closest('tr').remove();
    renumberRows();
    calcTotal();
}

function insertRowBefore(btn) {
    const currentRow = btn.closest('tr');
    const newRow = addNewRow(currentRow);
    newRow.querySelector('.material-code').focus();
    return newRow;
}

function copyRowAfter(row) {
    if (!row) {
        const emptyRow = addNewRow();
        emptyRow.querySelector('.material-code').focus();
        return;
    }
    const target = row.nextElementSibling ? insertRowBefore(row.nextElementSibling) : addNewRow();
    ['material-code', 'material-brand', 'material-name', 'material-spec', 'material-unit', 'material-stock', 'material-qty', 'material-price', 'material-remark'].forEach(cls => {
        if (!target.querySelector('.' + cls)) return;
        target.querySelector('.' + cls).value = row.querySelector('.' + cls).value;
    });
    calcAmount(target);
    target.querySelector('.material-qty').focus();
    target.querySelector('.material-qty').select();
}

function renumberRows() {
    document.querySelectorAll('#materialTableBody tr').forEach((row, index) => {
        row.querySelector('.row-num').textContent = index + 1;
    });
}

// ==================== P1-2：新建表单「一次报全部」校验 ====================
// 契约（与 in_order_add.html / sales_order_add.html 的 wms-validation-panel 保持一致）：
//   error = { message, rowIndex?, selector? }
//   rowIndex 存在   → 明细行错误，给 tr 加 wms-row-error、给匹配输入框加 wms-cell-error
//   rowIndex 不存在 → 表头错误，只给 selector 匹配的输入框加 wms-cell-error
function clearAfterSaleOutValidation() {
    const panel = document.getElementById('afterSaleOutValidationPanel');
    const list = document.getElementById('afterSaleOutValidationList');
    if (panel) panel.classList.remove('show');
    if (list) list.innerHTML = '';
    document.querySelectorAll('#materialTableBody tr').forEach(row => row.classList.remove('wms-row-error'));
    document.querySelectorAll('#materialTable .wms-cell-error').forEach(el => el.classList.remove('wms-cell-error'));
}

// 一次遍历同时产出明细与行级错误。旧实现在循环里遇到第一行数量为空就 return，
// 后面 29 行根本不检查，用户要来回点很多次。
function collectAfterSaleOutRows() {
    const items = [];
    const errors = [];
    Array.from(document.querySelectorAll('#materialTableBody tr')).forEach((row, index) => {
        const code = row.querySelector('.material-code').value.trim();
        if (!code && ['.material-qty', '.material-price', '.material-remark'].some(selector =>
            String(row.querySelector(selector)?.value ?? '').trim() !== '')) {
            errors.push({ message: '第 ' + (index + 1) + ' 行：请填写物料编码', rowIndex: index, selector: '.material-code' });
        }
        if (!code) return;
        const qty = parseFloat(row.querySelector('.material-qty').value);
        const priceRaw = (row.querySelector('.material-price')?.value || '').trim();
        const price = parseFloat(priceRaw);
        if (!isFinite(qty) || qty <= 0) {
            errors.push({ message: '第 ' + (index + 1) + ' 行：数量必须大于 0', rowIndex: index, selector: '.material-qty' });
        }
        if (priceRaw !== '' && (!isFinite(price) || price < 0)) {
            errors.push({ message: '第 ' + (index + 1) + ' 行：单价不能为负数', rowIndex: index, selector: '.material-price' });
        }
        const original = row._afterSaleOriginal;
        const lineId = original && code === original.material_code ? original.line_id : null;
        items.push({ line_id: lineId, code, quantity: qty, price: isFinite(price) ? price : 0, remark: (row.querySelector('.material-remark')?.value || '').trim() });
    });
    return { items: items, errors: errors };
}

// 表头：直接以模板上的 [required] 声明为准，避免「属性写了、JS 却不认」的假必填
function collectAfterSaleOutErrors(items) {
    const errors = [];
    document.querySelectorAll('#addForm [required]').forEach(input => {
        if (input.type === 'hidden') return;
        if ((input.value || '').trim()) return;
        const wrap = input.closest('.mb-2') || input.parentElement;
        const labelEl = wrap ? wrap.querySelector('.form-label') : null;
        const label = (labelEl && labelEl.textContent.replace('*', '').trim())
            || input.getAttribute('placeholder')
            || input.getAttribute('name')
            || '必填项';
        const verb = input.tagName === 'SELECT' ? '请选择' : '请填写';
        errors.push({ message: verb + label, selector: '[name="' + input.getAttribute('name') + '"]' });
    });
    if (!items.length) errors.push({ message: '请至少添加一条物料' });
    return errors;
}

function showAfterSaleOutValidation(errors) {
    clearAfterSaleOutValidation();
    const panel = document.getElementById('afterSaleOutValidationPanel');
    const list = document.getElementById('afterSaleOutValidationList');
    if (!panel || !list) {
        // 面板缺失时退化为一次性汇总提示，绝不回到「逐条 return」
        if (errors.length) showToast(errors.map(error => error.message).join('；'), 'warning', 5000);
        return;
    }
    if (!errors.length) return;
    list.innerHTML = errors.map(error => '<li>' + escapeHtml(error.message) + '</li>').join('');
    panel.classList.add('show');
    // 一次性高亮全部缺失/非法字段（P1-2 核心）
    errors.forEach(error => {
        if (error.rowIndex !== undefined) {
            const row = document.querySelectorAll('#materialTableBody tr')[error.rowIndex];
            if (!row) return;
            row.classList.add('wms-row-error');
            if (error.selector) {
                const input = row.querySelector(error.selector);
                if (input) input.classList.add('wms-cell-error');
            }
        } else if (error.selector) {
            document.querySelectorAll(error.selector).forEach(el => el.classList.add('wms-cell-error'));
        }
    });
    // 点击条目定位到出错字段
    Array.from(list.children).forEach((li, index) => {
        li.addEventListener('click', () => focusAfterSaleOutError(errors[index]));
    });
    panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

function focusAfterSaleOutError(error) {
    if (!error) return;
    let target = null;
    if (error.rowIndex !== undefined) {
        const row = document.querySelectorAll('#materialTableBody tr')[error.rowIndex];
        if (!row) return;
        row.scrollIntoView({ block: 'center', behavior: 'smooth' });
        target = error.selector ? row.querySelector(error.selector) : row.querySelector('input,select,textarea');
    } else if (error.selector) {
        target = document.querySelector(error.selector);
    }
    if (target) {
        target.focus();
        if (typeof target.select === 'function') target.select();
    }
}

const canEditAfterSaleOut = !!_afterSaleAddCfg.canEditAfterSaleOut;
let afterSaleOutSaveBusy = false;
async function submitForm() {
    if (!canEditAfterSaleOut || afterSaleOutSaveBusy) return;
    // P1-2：一次性收集全部缺失/非法项并高亮，而不是逐条 showToast 后立刻 return
    const rowResult = collectAfterSaleOutRows();
    const errors = collectAfterSaleOutErrors(rowResult.items).concat(rowResult.errors);
    showAfterSaleOutValidation(errors);
    if (errors.length) return;
    const items = rowResult.items;

    const locationInput = document.querySelector('[name="location"]');
    const data = {
        location: locationInput ? locationInput.value : '',
        order_id: document.querySelector('[name="order_id"]').value,
        order_no: document.querySelector('[name="order_no"]').value,
        date: document.querySelector('[name="date"]').value,
        customer: document.querySelector('[name="customer"]').value,
        contact: document.querySelector('[name="contact"]').value,
        phone: document.querySelector('[name="phone"]').value,
        warehouse_id: document.querySelector('[name="warehouse_id"]').value,
        reason: document.querySelector('[name="reason"]').value,
        source_sales_order_id: document.querySelector('[name="source_sales_order_id"]').value,
        source_out_order_id: document.querySelector('[name="source_out_order_id"]').value,
        responsibility: document.querySelector('[name="responsibility"]').value,
        remark: document.querySelector('[name="remark"]').value,
        items: items
    };

    afterSaleOutSaveBusy = true;
    const buttons = Array.from(document.querySelectorAll('button[data-aso-submit], [data-wms-save-complete-proxy]'));
    const disabled = buttons.map(button => button.disabled);
    buttons.forEach(button => { button.disabled = true; });
    let succeeded = false;
    try {
        data.save_and_complete = true;
        const result = await WMS.api.postRaw('/after_sale_out/add', data);
        if (result && result.status === 'success') {
            succeeded = true;
            if (window.WMS && window.WMS.activeDocumentDraft) window.WMS.activeDocumentDraft.clear();
            if (!await completeSavedStockDocument('/after_sale_out', result)) return;
            showToast('售后出库已完成', 'success');
            if (window.WmsDocumentBrowse?.saved) return window.WmsDocumentBrowse.saved('/after_sale_out/' + result.id);
            (globalThis.WmsSheet?.timeout || setTimeout)(function() { window.location.href = `/after_sale_out/${result.id}`; }, 400);
        } else {
            showToast('保存失败：' + ((result && result.msg) || '服务器响应无效，请重试'), 'danger');
        }
    } catch (error) {
        showToast('保存失败：' + ((error && error.message) || '请稍后重试'), 'danger');
    } finally {
        if (!succeeded) {
            afterSaleOutSaveBusy = false;
            buttons.forEach((button, index) => { button.disabled = disabled[index]; });
        }
    }
}

;(globalThis.WmsSheet?.events(document) || document).addEventListener('click', function(e) {
    if (activeDropdown && !e.target.closest('.material-input')) {
        activeDropdown.style.display = 'none';
        activeDropdown = null;
    }
});

;(globalThis.WmsSheet?.events(document) || document).addEventListener('DOMContentLoaded', function() {
    // Bind the actual controls. The toolbar may move them after mounting.
    const listen = (selector, action) => {
        for (const button of document.querySelectorAll(selector)) {
            WmsSheet.listen(button, 'click', () => action(button.dataset));
        }
    };
    if (canEditAfterSaleOut) {
        listen('[data-aso-submit]', () => submitForm());
        listen('[data-aso-add]', () => addNewRow());
        listen('[data-aso-kind]', data => openSourcePicker(data.asoKind, data.asoField));
        listen('[data-aso-clear]', data => clearSourcePicker(data.asoClear));
        listen('[data-aso-search]', () => loadSourcePicker(1));
        listen('[data-aso-prev]', () => loadSourcePicker(sourcePickerPage - 1));
        listen('[data-aso-next]', () => loadSourcePicker(sourcePickerPage + 1));
    }
    WMS.materialCache.bindWarehouse(materials);
    if (initialItems.length) {
        initialItems.forEach(function(item) {
            addNewRow(null, item);
        });
    }
    // 无初始数据时默认预置 30 行空白明细行，便于直接录入。
    if (!initialItems.length) {
        for (let i = 0; i < 30; i++) {
            addNewRow();
        }
    }
    registerDetailRowActions({
        tableSelector: '#materialTable',
        rowSelector: '#materialTableBody tr',
        add: function() {
            const row = addNewRow();
            row.querySelector('.material-code').focus();
        },
        insert: function(row) { insertRowBefore(row); },
        copy: function(row) { copyRowAfter(row); },
        remove: function(row) { deleteRow(row); }
    });
    // ==================== 明细表字段位置和列宽 ====================
    if (typeof setupDynamicDetailColumnControls === 'function') {
        window.afterSaleOutColumnController = setupDynamicDetailColumnControls({
            tableSelector: '#materialTable',
            orderKey: 'after_sale_out_col_order_v1',
            widthKey: 'after_sale_out_col_widths_v1',
            lockedColumns: ['row_no', 'actions'],
            minWidths: {
                row_no: 42,
                actions: 92,
                material_code: 120,
                brand: 90,
                material_name: 140,
                spec: 80,
                unit: 60,
                stock: 90,
                quantity: 80,
                price: 80,
                amount: 90,
                remark: 120
            }
        });
    }
    // ==================== 统一 Excel 级表格选区与双向复制粘贴 ====================
    if (window.WMS && window.WMS.DocumentGrid) {
        const afterSaleLookup = window.WMS.DocumentGrid.createMaterialLookup({
            materials: materials,
            requireWarehouse: true,
            getWarehouse: function() {
                return document.querySelector('[name="warehouse_id"]')?.value || '';
            }
        });
        function fillAfterSaleMaterialForGrid(row, material) {
            if (!material) return;
            row.querySelector('.material-code').value = material.code || '';
            row.querySelector('.material-brand').value = material.brand || '';
            row.querySelector('.material-name').value = material.name || '';
            row.querySelector('.material-spec').value = material.spec || '';
            const unit = material.unit;
            row.querySelector('.material-unit').value = typeof unit === 'string' ? unit : (unit?.name || '');
            row.querySelector('.material-stock').value = Number.isFinite(parseFloat(material.stock))
                ? parseFloat(material.stock).toLocaleString('en-US', {useGrouping: false, minimumFractionDigits: 2, maximumFractionDigits: 4}) : '0.00';
            if (row.querySelector('.material-price')?.value === '') {
                row.querySelector('.material-price').value = material.price || 0;
            }
            calcAmount(row);
        }
        const afterSaleGridColumns = [
            { key: 'material_code', label: '物料编码', headerAliases: ['编码', '料号'] },
            { key: 'brand', label: '品牌', readonly: true },
            { key: 'material_name', label: '物料名称', readonly: true },
            { key: 'spec', label: '规格', readonly: true },
            { key: 'unit', label: '单位', readonly: true },
            { key: 'stock', label: '当前库存', readonly: true },
            { key: 'quantity', label: '数量', type: 'number', numberRule: 'positive', allowFormula: true }
        ];
        if (priceDimensionEnabled) {
            afterSaleGridColumns.push(
                { key: 'price', label: '单价', type: 'number', numberRule: 'optional_nonnegative', allowFormula: true },
                { key: 'amount', label: '金额', readonly: true }
            );
        }
        afterSaleGridColumns.push({ key: 'remark', label: '备注', maxLength: 500 });
        window.afterSaleOutDocumentGrid = window.WMS.DocumentGrid.attach({
            table: 'materialTable',
            bodyId: 'materialTableBody',
            readonly: !canEditAfterSaleOut,
            columns: afterSaleGridColumns,
            createRow: function() { return addNewRow(); },
            renumberRows: renumberRows,
            recalcRow: calcAmount,
            recalcTotal: calcTotal,
            beforeMaterialLookup: afterSaleLookup.beforeMaterialLookup,
            captureContext: afterSaleLookup.captureContext,
            contextUnchanged: afterSaleLookup.contextUnchanged,
            lookupMaterials: afterSaleLookup.lookupMaterials,
            fillMaterial: fillAfterSaleMaterialForGrid,
            clearMaterial: function(row) {
                ['.material-code', '.material-brand', '.material-name', '.material-spec', '.material-unit', '.material-stock'].forEach(function(sel) {
                    const el = row.querySelector(sel);
                    if (el) el.value = '';
                });
                calcAmount(row);
            },
            restoreMaterialCode: function(row, code) {
                if (!code) {
                    ['.material-code', '.material-brand', '.material-name', '.material-spec', '.material-unit', '.material-stock'].forEach(function(sel) {
                        const el = row.querySelector(sel);
                        if (el) el.value = '';
                    });
                    calcAmount(row);
                    return;
                }
                const hit = materials.find(m => String(m.code || '').toLowerCase() === String(code).trim().toLowerCase());
                if (hit) fillAfterSaleMaterialForGrid(row, hit);
                else row.querySelector('.material-code').value = code;
            },
            captureRowMeta: function(row) {
                return {
                    afterSaleOriginal: row._afterSaleOriginal ? Object.assign({}, row._afterSaleOriginal) : null
                };
            },
            restoreRowMeta: function(row, meta) {
                if (!meta) return;
                row._afterSaleOriginal = meta.afterSaleOriginal ? Object.assign({}, meta.afterSaleOriginal) : null;
            },
            rowActions: {
                add: function() {
                    const row = addNewRow();
                    row.querySelector('.material-code').focus();
                },
                insert: function(row) { insertRowBefore(row); },
                copy: function(row) { copyRowAfter(row); },
                remove: function(row) { deleteRow(row); }
            }
        });
    }
    if (window.WMS && window.WMS.DocumentDraft) {
        const asoId = (document.querySelector('#addForm [name="order_id"], #addForm [name="id"]')?.value || 'new');
        const draftLines = new Map(initialItems.map(item => [String(item.line_id), item]));
        window.afterSaleOutDraftGuard = window.WMS.DocumentDraft.attach({
            scope: 'after_sale_out:' + asoId +
                (priceDimensionEnabled ? ':v2:priced' : ':v2:quantity'),
            form: 'addForm',
            bodyId: 'materialTableBody',
            readonly: !canEditAfterSaleOut,
            createRow: function() { return addNewRow(); },
            renumberRows: renumberRows,
            recalcRow: calcAmount,
            recalcTotal: calcTotal,
            captureRowMeta: row => ({id: row._afterSaleOriginal?.line_id || ''}),
            restoreRowMeta: (row, meta) => {
                row._afterSaleOriginal = draftLines.get(String(meta?.id || '')) || null;
            },
            restoreMaterialCode: function(row, code) {
                const hit = materials.find(m => String(m.code || '').toLowerCase() === String(code || '').trim().toLowerCase());
                if (hit) fillAfterSaleMaterialForGrid(row, hit);
                else row.querySelector('.material-code').value = code || '';
            }
        });
    }
    setupCustomerSearch();
    try {
        if (typeof BroadcastChannel !== 'undefined') {
            const masterBc = WmsSheet.channel('wms_master_data_update');
            masterBc.onmessage = function(event) {
                if (event.data && event.data.type === 'customer_updated') refreshCustomers();
            };
        }
    } catch(e) {}
});

function filterCustomers(keyword) {
    return customers.filter(function(c) {
        if (!keyword) return true;
        return String(c.name || '').toLowerCase().includes(keyword) ||
               String(c.code || '').toLowerCase().includes(keyword) ||
               String(c.phone || '').toLowerCase().includes(keyword) ||
               String(c.contact || '').toLowerCase().includes(keyword);
    });
}

function showCustomerDropdown(list) {
    const dropdown = document.getElementById('customerDropdown');
    const input = document.getElementById('customerSearch');
    if (!dropdown || !input) return;
    if (!list.length) {
        dropdown.style.display = 'none';
        return;
    }
    dropdown.innerHTML = list.map(function(c) {
        const code = c.code ? '<span style="color:#999;margin-left:6px;">' + escapeHtml(c.code) + '</span>' : '';
        const phone = c.phone ? '<span style="color:#999;margin-left:6px;">' + escapeHtml(c.phone) + '</span>' : '';
        return '<div class="customer-item" data-name="' + escapeHtml(c.name || '') + '" style="padding:8px 12px;cursor:pointer;border-bottom:1px solid #f0f0f0;font-size:13px;"><strong>' + escapeHtml(c.name || '') + '</strong>' + code + phone + '</div>';
    }).join('');
    dropdown.querySelectorAll('.customer-item').forEach(function(item) {
        item.addEventListener('mousedown', function(event) {
            event.preventDefault();
            input.value = this.dataset.name || '';
            dropdown.style.display = 'none';
        });
    });
    WMS.positionDropdown(input, dropdown, {maxHeight: 200});
    dropdown.style.display = 'block';
}

function setupCustomerSearch() {
    const input = document.getElementById('customerSearch');
    const dropdown = document.getElementById('customerDropdown');
    if (!input || !dropdown) return;
    input.addEventListener('focus', function() { showCustomerDropdown(filterCustomers(this.value.trim().toLowerCase())); });
    input.addEventListener('input', function() { showCustomerDropdown(filterCustomers(this.value.trim().toLowerCase())); });
    input.addEventListener('keydown', function(event) { if (event.key === 'Escape') dropdown.style.display = 'none'; });
    ;(globalThis.WmsSheet?.events(document) || document).addEventListener('click', function(event) {
        if (!event.target.closest('.customer-input')) dropdown.style.display = 'none';
    });
}

function refreshCustomers() {
    return WMS.listCache.refresh(customers, '/api/customers')
        .catch(function() { return false; });
}
})();
