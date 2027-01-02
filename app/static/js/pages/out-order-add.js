{
const outAddConfig = JSON.parse(document.getElementById('outAddConfigData').textContent);
const materials = outAddConfig.materials;
const units = outAddConfig.units;
const customers = outAddConfig.customers;
const suppliers = outAddConfig.suppliers;
const isSaleOrder = outAddConfig.isSaleOrder;
const isOtherOut = outAddConfig.isOtherOut;
// P1-7 采购退货出库：退回给供应商（客户归属字段复用 customer），并关联来源采购入库单。
const isPurchaseReturn = outAddConfig.isPurchaseReturn;
const purchaseReturnRequiresOrder = outAddConfig.purchaseReturnRequiresOrder;
const returnAddUrl = outAddConfig.returnAddUrl;
const prefill = outAddConfig.prefill;
const priceDimensionEnabled = outAddConfig.priceDimensionEnabled;
const salesQuantityOnly = !priceDimensionEnabled;
let activeDropdown = null;
let activeIndex = -1;

const stockNumberFormatter = typeof Intl !== 'undefined' && Intl.NumberFormat
    ? new Intl.NumberFormat('en-US', { useGrouping: false, minimumFractionDigits: 2, maximumFractionDigits: 4 })
    : null;
let materialIndexLen = -1;
let materialIndexMap = new Map();

function ensureMaterialCodeIndex() {
    if (materialIndexLen === materials.length) return materialIndexMap;
    const map = new Map();
    for (let i = 0; i < materials.length; i++) {
        const m = materials[i];
        const key = String(m && m.code || '').trim().toLowerCase();
        if (key && !map.has(key)) map.set(key, m);
    }
    materialIndexMap = map;
    materialIndexLen = materials.length;
    return map;
}

function formatStock(value) {
    const stock = parseFloat(value);
    const _fmt = (typeof stockNumberFormatter !== 'undefined' && stockNumberFormatter) ? stockNumberFormatter : null;
    return Number.isFinite(stock)
        ? (_fmt ? _fmt.format(stock) : stock.toLocaleString('en-US', {useGrouping: false, minimumFractionDigits: 2, maximumFractionDigits: 4}))
        : '0.00';
}

function findMaterialByCode(code) {
    const normalized = String(code || '').trim().toLowerCase();
    if (!normalized) return null;
    if (typeof ensureMaterialCodeIndex !== 'function') {
        return (Array.isArray(materials) ? materials : []).find(
            m => String(m && m.code || '').trim().toLowerCase() === normalized
        ) || null;
    }
    const map = ensureMaterialCodeIndex();
    const hit = map.get(normalized);
    if (hit && String(hit.code || '').trim().toLowerCase() === normalized) return hit;
    materialIndexLen = -1;
    return ensureMaterialCodeIndex().get(normalized) || null;
}

function getMaterialUnit(material) {
    if (!material || !material.unit) return '';
    return typeof material.unit === 'object' ? (material.unit.name || '') : material.unit;
}



function fillMaterialFields(row, material, options = {}) {
    row.querySelector('.material-code').value = material.code;
    row.querySelector('.material-brand').value = material.brand || '';
    row.querySelector('.material-name').value = material.name;
    row.querySelector('.material-spec').value = material.spec || '';
    row.querySelector('.material-unit').value = getMaterialUnit(material);
    row.querySelector('.material-stock').value = formatStock(material.stock);

    const priceInput = row.querySelector('.material-price');
    if (priceInput && !priceInput.readOnly && (options.forcePrice || priceInput.value === '')) {
        const price = parseFloat(material.price);
        priceInput.value = Number.isFinite(price) ? price.toFixed(2) : '0.00';
    }
    if (typeof applyHeaderContractToRow === 'function') applyHeaderContractToRow(row);
    if (!options.deferEntryRow) ensureIssueEntryRow();
}

function applyHeaderContractToRow(row) {
    if (!row) return;
    const codeVal = (row.querySelector('.material-code')?.value || '').trim();
    if (!codeVal) return;
    const headerContractNo = (document.getElementById('headerContractNo')?.value || '').trim();
    const headerProjectName = (document.getElementById('headerProjectName')?.value || '').trim();
    const lineContract = row.querySelector('.line-contract-no');
    const lineProject = row.querySelector('.line-project-name');
    if (lineContract && headerContractNo && (!lineContract.value.trim() || lineContract.dataset.headerSynced === '1')) {
        lineContract.value = headerContractNo;
        lineContract.dataset.headerSynced = '1';
    }
    if (lineProject && headerProjectName && (!lineProject.value.trim() || lineProject.dataset.headerSynced === '1')) {
        lineProject.value = headerProjectName;
        lineProject.dataset.headerSynced = '1';
    }
}

function syncHeaderContractToMaterialRows() {
    document.querySelectorAll('#materialTableBody tr').forEach(applyHeaderContractToRow);
}

function setupHeaderContractSync() {
    const contractInput = document.getElementById('headerContractNo');
    const contractIdInput = document.getElementById('headerContractId');
    const projectInput = document.getElementById('headerProjectName');
    if (!contractInput || !projectInput) return;
    let lookupVersion = 0;

    contractInput.addEventListener('input', function() {
        lookupVersion++;
        if (contractIdInput) contractIdInput.value = '';
    });
    projectInput.addEventListener('input', function() {
        delete projectInput.dataset.autoContractProject;
    });
    contractInput.addEventListener('change', function() {
        const code = contractInput.value.trim();
        const cid = contractIdInput ? contractIdInput.value.trim() : '';
        const version = ++lookupVersion;
        syncHeaderContractToMaterialRows();
        if (!code || !window.WMS || !window.WMS.api || !window.WMS.api.getRaw) return;
        window.WMS.api.getRaw('/api/options/contract_active?kw=' + encodeURIComponent(code))
            .then(function(res) {
                if (version !== lookupVersion || contractInput.value.trim() !== code) return;
                const list = res && Array.isArray(res.data) ? res.data : [];
                const matched = list.find(function(item) {
                    return (cid && String(item.id || '') === cid) || String(item.code || '').trim() === code;
                });
                if (matched && matched.name && (!projectInput.value.trim() || projectInput.dataset.autoContractProject === '1')) {
                    projectInput.value = matched.name;
                    projectInput.dataset.autoContractProject = '1';
                    syncHeaderContractToMaterialRows();
                }
            })
            .catch(function() {});
    });
    contractInput.addEventListener('blur', syncHeaderContractToMaterialRows);
    projectInput.addEventListener('change', syncHeaderContractToMaterialRows);
    projectInput.addEventListener('blur', syncHeaderContractToMaterialRows);
}

function ensureIssueEntryRow(deferOrder = false) {
    if (isSaleOrder || isOtherOut || isPurchaseReturn) return;
    const last = document.getElementById('materialTableBody').lastElementChild;
    if (!last || last.querySelector('.material-code').value.trim()) addNewRow(deferOrder);
}

function clearMaterialFields(row) {
    row.querySelector('.material-brand').value = '';
    row.querySelector('.material-name').value = '';
    row.querySelector('.material-spec').value = '';
    row.querySelector('.material-unit').value = '';
    row.querySelector('.material-stock').value = '';
}

function handleMaterialCodeInput(row) {
    const material = findMaterialByCode(row.querySelector('.material-code').value);
    if (material) {
        fillMaterialFields(row, material);
        calcAmount(row);
    } else {
        clearMaterialFields(row);
    }
    showDropdown(row);
}

function _initOutOrderRow(row, rowIndex) {
    const showPrice = typeof priceDimensionEnabled === 'undefined' ? true : !!priceDimensionEnabled;
    const priceCellClass = showPrice ? '' : ' class="d-none"';
    const amountCellClass = showPrice ? 'amount-col' : 'amount-col d-none';
    if (row.firstElementChild) {
        // 同一批次的空行副本已有单元格，只改行号，事件仍在下方逐行绑定。
        row.querySelector('.row-num').textContent = rowIndex;
    } else {
        row.innerHTML = `
        <td data-column-key="row_no" class="row-num">${rowIndex}</td>
        <td data-column-key="material_code">
            <div class="material-input">
                <input type="text" class="form-control material-code" placeholder="">
            </div>
        </td>
        <td data-column-key="brand"><input type="text" class="form-control material-brand" readonly></td>
        <td data-column-key="material_name"><input type="text" class="form-control material-name" readonly></td>
        <td data-column-key="spec"><input type="text" class="form-control material-spec" readonly></td>
        <td data-column-key="unit"><input type="text" class="form-control material-unit" readonly></td>
        <td data-column-key="quantity"><input type="number" class="form-control material-qty" min="0" step="0.01"></td>
        <td data-column-key="price"${priceCellClass}><input type="text" inputmode="decimal" data-lazy-number="1" class="form-control material-price" min="0" step="0.01"${isSaleOrder && !showPrice ? ' readonly' : ''}></td>
        <td data-column-key="amount" class="${amountCellClass}"><input type="text" class="form-control material-amount" readonly></td>
        <td data-column-key="stock" class="num-col"><input type="text" class="form-control material-stock" readonly></td>
        <td data-column-key="contract_no"><input type="text" class="form-control line-contract-no" maxlength="50"></td>
        <td data-column-key="project_name"><input type="text" class="form-control line-project-name" maxlength="200"></td>
        <td data-column-key="remark"><input type="text" class="form-control material-remark" maxlength="500"></td>
        `;
        // P1-7：行级来源采购入库明细（隐藏字段），供保存时回传与编辑草稿时回填。
        if (isPurchaseReturn) {
            const sourceCell = row.querySelector('[data-column-key="remark"]');
            const sourceInput = document.createElement('input');
            sourceInput.type = 'hidden';
            sourceInput.className = 'line-source-in-item-id';
            sourceInput.value = '';
            if (sourceCell) sourceCell.appendChild(sourceInput);
        }
    }

    const delegated = !!(typeof document !== 'undefined' &&
        document.getElementById?.('materialTableBody')?.dataset?.rowEventsDelegated === '1');
    if (delegated) return;

    row.querySelector('.material-code').addEventListener('input', function() {
        handleMaterialCodeInput(row);
    });
    row.querySelector('.material-code').addEventListener('keydown', function(event) {
        handleKeydown(event, row);
    });
    row.querySelector('.line-contract-no').addEventListener('input', function() {
        delete this.dataset.headerSynced;
    });
    row.querySelector('.line-project-name').addEventListener('input', function() {
        delete this.dataset.headerSynced;
    });
    row.querySelector('.material-qty').addEventListener('input', function() {
        calcAmount(row);
    });
    row.querySelector('.material-qty').addEventListener('keydown', function(event) {
        if (event.key === 'Enter') {
            event.preventDefault();
            if (showPrice) {
                row.querySelector('.material-price').focus();
                row.querySelector('.material-price').select();
            } else {
                let nextRow = row.nextElementSibling;
                if (!nextRow) {
                    addNewRow();
                    nextRow = document.querySelector('#materialTableBody tr:last-child');
                }
                nextRow.querySelector('.material-code').focus();
                nextRow.querySelector('.material-code').select();
            }
        }
    });
    row.querySelector('.material-qty').addEventListener('blur', function() {
        if (isSaleOrder && row.dataset.salesSourceId) {
            calcAmount(row);
            return;
        }
        if (WMS.recordedStockRow?.(row, 'quantity')) return;
        if (WMS.normalizeDecimalInput(this) === false) return;
        if (this.value) {
            this.value = parseFloat(this.value).toFixed(2);
            calcAmount(row);
        }
    });
    row.querySelector('.material-price').addEventListener('input', function() {
        calcAmount(row);
    });
    row.querySelector('.material-price').addEventListener('keydown', function(event) {
        if (event.key === 'Enter') {
            event.preventDefault();
            let nextRow = row.nextElementSibling;
            if (!nextRow) {
                addNewRow();
                nextRow = document.querySelector('#materialTableBody tr:last-child');
            }
            nextRow.querySelector('.material-code').focus();
            nextRow.querySelector('.material-code').select();
        }
    });
    row.querySelector('.material-price').addEventListener('blur', function() {
        if (WMS.recordedStockRow?.(row, 'price')) return;
        WMS.normalizeDecimalInput(this, '单价');
        if (this.value) {
            this.value = parseFloat(this.value).toFixed(2);
            calcAmount(row);
        }
    });
}

function addNewRow(deferOrder = false, batch = null) {
    const tbody = document.getElementById('materialTableBody');
    if (!tbody) return;
    let row;
    if (batch && batch.fragment) {
        row = batch.blank ? batch.blank.cloneNode(true) : document.createElement('tr');
        batch.rowCount = (batch.rowCount ?? tbody.rows.length) + 1;
        _initOutOrderRow(row, batch.rowCount);
        if (!batch.blank) batch.blank = row.cloneNode(true);
        batch.fragment.appendChild(row);
    } else {
        row = batch?.blank ? tbody.appendChild(batch.blank.cloneNode(true)) : tbody.insertRow();
        _initOutOrderRow(row, tbody.rows.length);
        // 必须在绑定联想控件和填入物料前留存空行，不能带入来源、用户输入或绑定标记。
        if (batch && !batch.blank) batch.blank = row.cloneNode(true);
    }

    if (!deferOrder && window.outOrderColumnController) {
        window.outOrderColumnController.applyOrder();
    }
    if (window.WMS && window.WMS.ContractAutocomplete) {
        window.WMS.ContractAutocomplete.bindRow(row, batch ? { lazy: true } : undefined);
    }
    return row;
}

function ensureMaterialDropdown(row) {
    let dropdown = row.querySelector('.material-dropdown');
    if (dropdown) return dropdown;
    const host = row.querySelector('.material-input');
    if (!host || typeof document.createElement !== 'function') return null;
    dropdown = document.createElement('div');
    dropdown.className = 'material-dropdown';
    dropdown.style.display = 'none';
    host.appendChild(dropdown);
    return dropdown;
}

function showDropdown(row, showAll = false, candidates) {
    const input = row.querySelector('.material-code');
    const dropdown = (typeof ensureMaterialDropdown === 'function')
        ? ensureMaterialDropdown(row)
        : row.querySelector('.material-dropdown');
    if (!dropdown) return;
    const keyword = input.value.toLowerCase().trim();

    if (activeDropdown && activeDropdown !== dropdown) {
        activeDropdown.style.display = 'none';
    }
    if (arguments.length < 3 && WMS.materialCache?.search) {
        dropdown.style.display = 'none';
        WMS.materialCache.search(materials, input, function(items) {
            showDropdown(row, showAll, items);
        }, {quantityOnly: salesQuantityOnly});
        return;
    }

    const filtered = candidates || materials.filter(m =>
        showAll ||
        m.code.toLowerCase().includes(keyword) ||
        m.name.toLowerCase().includes(keyword) ||
        (m.brand && m.brand.toLowerCase().includes(keyword)) ||
        (m.spec && m.spec.toLowerCase().includes(keyword))
    );

    if (filtered.length === 0) {
        dropdown.style.display = 'none';
        return;
    }

    dropdown.innerHTML = filtered.map(m => `
        <div class="material-dropdown-item" data-code="${escapeHtml(m.code)}">
            <span class="dropdown-code">${escapeHtml(m.code)}</span> - <span class="dropdown-name">${escapeHtml(m.name)}</span>
            <span class="dropdown-spec">${escapeHtml(m.brand || '')}</span>
            <span class="dropdown-spec">${escapeHtml(m.spec || '')}</span>
            <span class="dropdown-unit">${escapeHtml(getMaterialUnit(m))}</span>
            <span class="stock">库存 ${escapeHtml(formatStock(m.stock))}</span>
        </div>
    `).join('');

    dropdown.querySelectorAll('.material-dropdown-item').forEach(item => {
        item.addEventListener('click', function() {
            selectMaterial(row, this.dataset.code);
        });
    });

    dropdown.style.display = 'block';
    activeDropdown = dropdown;
    activeIndex = Array.from(document.querySelectorAll('#materialTableBody tr')).indexOf(row);

    WMS.positionDropdown(input, dropdown);
}

function selectMaterial(row, code) {
    const material = materials.find(m => m.code === code);
    if (!material) return;

    fillMaterialFields(row, material);

    const dd = row.querySelector('.material-dropdown');
    if (dd) dd.style.display = 'none';
    activeDropdown = null;
    calcAmount(row);
    row.querySelector('.material-qty').focus();
    row.querySelector('.material-qty').select();
}

function handleKeydown(event, row) {
    if (event.isComposing || event.keyCode === 229) return;
    const dropdown = row.querySelector('.material-dropdown');
    const isCodeInput = event.target.classList.contains('material-code');
    const dropdownOpen = dropdown && dropdown.style.display !== 'none';

    if (isCodeInput && dropdownOpen && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
        event.preventDefault();
        const items = Array.from(dropdown.querySelectorAll('.material-dropdown-item[data-code]'));
        if (!items.length) return;
        let idx = items.findIndex(el => el.classList.contains('active'));
        if (idx < 0) idx = event.key === 'ArrowDown' ? -1 : items.length;
        const nextIdx = event.key === 'ArrowDown'
            ? Math.min(idx + 1, items.length - 1)
            : Math.max(idx - 1, 0);
        items.forEach(el => el.classList.remove('active'));
        items[nextIdx].classList.add('active');
        items[nextIdx].scrollIntoView({ block: 'nearest' });
        return;
    }
    if (event.key === 'Enter') {
        event.preventDefault();
        const activeItem = dropdownOpen
            ? (dropdown.querySelector('.material-dropdown-item.active[data-code]') || dropdown.querySelector('.material-dropdown-item[data-code]'))
            : null;
        if (activeItem && isCodeInput) {
            selectMaterial(row, activeItem.dataset.code);
            return;
        }
        focusNextEditable(event.target);
        return;
    }
    if (event.key === 'Escape') {
        WMS.materialCache?.cancelSearch?.(materials);
        const dd = row.querySelector('.material-dropdown');
        if (dd) dd.style.display = 'none';
        activeDropdown = null;
    }
}

function focusNextEditable(current) {
    const fields = Array.from(document.querySelectorAll('#addForm input:not([type="hidden"]):not([readonly]), #addForm select, #addForm textarea'));
    const index = fields.indexOf(current);
    const next = fields[index + 1];
    if (next) {
        next.focus();
        if (next.select) next.select();
        return;
    }
    addNewRow();
    const rows = document.querySelectorAll('#materialTableBody tr');
    const last = rows[rows.length - 1];
    if (last) last.querySelector('.material-code').focus();
}

function calcAmount(row) {
    const suspended = row.closest?.('table')?.dataset?.detailSortSuspend === '1' ||
        (!row.isConnected && typeof document !== 'undefined' && document.getElementById?.('materialTable')?.dataset?.detailSortSuspend === '1');
    const qty = parseFloat(row.querySelector('.material-qty').value) || 0;
    const price = parseFloat(row.querySelector('.material-price').value) || 0;
    const amount = window.WMS?.recordedStockRow?.(row)?.amount ?? window.WMSMoney.product(qty, price);
    row.querySelector('.material-amount').value = amount.toFixed(2);
    if (!suspended) calcTotal();
}

function calcTotal() {
    if (typeof WMS !== 'undefined' && WMS.refreshQuantityTotals) WMS.refreshQuantityTotals('materialTable');
    let total = 0;
    document.querySelectorAll('#materialTableBody tr').forEach(row => {
        total += parseFloat(row.querySelector('.material-amount').value) || 0;
    });
    document.getElementById('totalAmount').textContent = '¥' + total.toFixed(2);
}

function deleteRow(btn) {
    btn.closest('tr').remove();
    ensureIssueEntryRow();
    renumberRows();
    calcTotal();
}

let currentMaterialRow = null;
function rememberMaterialRow(event) {
    const row = event.target.closest && event.target.closest('#materialTableBody tr');
    if (row) currentMaterialRow = row;
}
;(globalThis.WmsSheet?.events(document) || document).addEventListener('focusin', rememberMaterialRow);
;(globalThis.WmsSheet?.events(document) || document).addEventListener('pointerdown', rememberMaterialRow);

function copyValuesToRow(source, target) {
    if (!source || !target) return;
    ['material-code', 'material-brand', 'material-name', 'material-spec', 'material-unit',
     'material-stock', 'material-qty', 'material-price', 'line-contract-no', 'line-project-name',
     'material-remark', 'line-source-in-item-id'].forEach(cls => {
        const input = source.querySelector('.' + cls);
        const output = target.querySelector('.' + cls);
        if (input && output) output.value = input.value;
    });
    target.dataset.salesSourceId = source.dataset.salesSourceId || '';
    target.dataset.outOrderItemId = source.dataset.outOrderItemId || '';
    calcAmount(target);
    ensureIssueEntryRow();
}

function copyPreviousRow() {
    const tbody = document.getElementById('materialTableBody');
    const target = currentMaterialRow;
    if (!target || !tbody.contains(target)) {
        showToast('请先点击要填写的明细行', 'warning');
        return;
    }
    const source = target.previousElementSibling;
    if (!source || !source.querySelector('.material-code').value.trim()) {
        showToast('上一行没有物料，无法复制', 'warning');
        return;
    }
    copyValuesToRow(source, target);
    target.querySelector('.material-qty').focus();
    target.querySelector('.material-qty').select();
}

function copyRowAfter(row) {
    if (!row) {
        copyPreviousRow();
        return;
    }
    const nextRow = row.nextElementSibling;
    const target = nextRow ? insertRowBefore(nextRow) : addNewRow();
    copyValuesToRow(row, target);
    target.querySelector('.material-qty').focus();
    target.querySelector('.material-qty').select();
}

function addRowAfterCurrent() {
    const row = findEmptyRow() || addNewRow();
    row.querySelector('.material-code')?.focus();
}

function insertRowBefore(btn) {
    const tbody = document.getElementById('materialTableBody');
    const currentRow = btn.closest('tr');
    const newRow = tbody.insertRow(currentRow.rowIndex - 1);
    _initOutOrderRow(newRow, currentRow.rowIndex);

    renumberRows();
    if (window.outOrderColumnController) {
        window.outOrderColumnController.applyOrder();
    }
    if (window.WMS && window.WMS.ContractAutocomplete) {
        window.WMS.ContractAutocomplete.bindRow(newRow);
    }
    newRow.querySelector('.material-code').focus();
    return newRow;
}

function renumberRows() {
    const rows = document.querySelectorAll('#materialTableBody tr');
    rows.forEach((row, index) => {
        const numCell = row.querySelector('.row-num');
        if (numCell) {
            numCell.textContent = index + 1;
        }
    });
}

// 其他出库工具栏动作分发
function handleOtherOrderToolbar(action, ev) {
    if (action === 'new') {
        if (window.WmsDocumentBrowse?.newOther) return window.WmsDocumentBrowse.newOther();
        location.href = '/other_out_order/add';
        return;
    }
    if (action === 'save') {
        submitForm(false, true);
        return;
    }
    if (action === 'save-and-new') {
        submitForm(true, true);
        return;
    }
    if (action === 'delete') {
        const orderId = document.querySelector('[name="order_id"]')?.value;
        if (!orderId) {
            showToast('当前为新增单据，没有可删除内容', 'info');
            return;
        }
        if (typeof deleteOrderFromPage === 'function') {
            deleteOrderFromPage();
            return;
        }
        const doDelete = function(confirmed) {
            if (!confirmed) return;
            WMS.api.post('/out_order/' + orderId + '/delete', {})
                .then(function() { location.href = outAddConfig.returnListUrl; })
                .catch(function(err) { showToast('删除失败：' + ((err && err.msg) || '未知错误'), 'danger'); });
        };
        if (typeof WMS !== 'undefined' && typeof WMS.confirm === 'function') {
            WMS.confirm('确定删除当前单据吗？', { title: '删除出库单', okText: '确认删除' }).then(doDelete);
        } else {
            doDelete(confirm('确定删除当前单据吗？'));
        }
        return;
    }
    if (action === 'print') {
        window.print();
        return;
    }
    if (action === 'import') {
        showPasteModal();
        return;
    }
    if (action === 'export') {
        exportDetailRows();
        return;
    }
    if (action === 'smart-share') {
        // BUG-2026-09-15-002：原提示引导用户去列表页找分享入口，但列表页并无该按钮。
        // 真实能力：①单据详情页全局操作栏「智能分享」生成图片；
        // ②系统管理 → 微信分享（/wechat_share）配置定时自动推送。
        showToast('单据保存后可在单据详情页使用「智能分享」生成图片；定时自动分享请到 系统管理 → 微信分享 配置', 'info');
        return;
    }
}
window.handleOtherOrderToolbar = handleOtherOrderToolbar;

// 导出当前明细行为 CSV（参考期初库存单的导出实现）
function exportDetailRows() {
    const headers = ['物料编码','品牌','物料名称','规格','单位','数量','单价','金额','合同编号','工程名称','备注'];
    const lines = [headers.join(',')];
    document.querySelectorAll('#materialTableBody tr').forEach(function(row) {
        const code = row.querySelector('.material-code')?.value || '';
        if (!code) return;
        const values = [
            code,
            row.querySelector('.material-brand')?.value || '',
            row.querySelector('.material-name')?.value || '',
            row.querySelector('.material-spec')?.value || '',
            row.querySelector('.material-unit')?.value || '',
            row.querySelector('.material-qty')?.value || '',
            row.querySelector('.material-price')?.value || '',
            row.querySelector('.material-amount')?.value || '',
            row.querySelector('.line-contract-no')?.value || '',
            row.querySelector('.line-project-name')?.value || '',
            row.querySelector('.material-remark')?.value || ''
        ];
        lines.push(values.map(function(v) { return '"' + String(v).replace(/"/g, '""') + '"'; }).join(','));
    });
    if (lines.length === 1) {
        showToast('当前没有可导出的物料明细', 'info');
        return;
    }
    const blob = new Blob(['\ufeff' + lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = '其他出库单明细.csv';
    a.click();
    URL.revokeObjectURL(url);
}

let outOrderSubmitting = false;
function submitForm(saveAndNew = false, completeAfterSave = false, confirmedDuplicates, onPosted) {
    if (outOrderSubmitting) return;
    const rows = document.querySelectorAll('#materialTableBody tr');

    // ==================== 必填项检查 ====================
    const date = document.querySelector('[name="date"]').value;
    if (!date) {
        showToast('请填写日期', 'danger');
        document.querySelector('[name="date"]').focus();
        return;
    }

    const departmentId = document.querySelector('[name="department_id"]').value;
    const customerInput = document.querySelector('[name="customer"]');
    const customer = customerInput ? customerInput.value.trim() : '';
    if (isSaleOrder || isPurchaseReturn) {
        if (!customer) {
            showToast(isPurchaseReturn ? '请选择退货供应商' : '请输入客户名称', 'danger');
            if (customerInput) customerInput.focus();
            return;
        }
    }

    // P1-7 采购退货出库：开关开启时必须关联来源采购入库单。
    const sourceInOrderNoInput = document.getElementById('sourceInOrderNo');
    const sourceInOrderIdInput = document.getElementById('sourceInOrderId');
    const sourceInOrderNo = sourceInOrderNoInput ? sourceInOrderNoInput.value.trim() : '';
    const sourceInOrderId = sourceInOrderIdInput ? sourceInOrderIdInput.value.trim() : '';
    if (isPurchaseReturn && purchaseReturnRequiresOrder && !sourceInOrderNo && !sourceInOrderId) {
        showToast('请填写来源采购入库单号（如需免关联，请在系统设置关闭「采购退货必须关联订单」）', 'danger');
        if (sourceInOrderNoInput) sourceInOrderNoInput.focus();
        return;
    }

    const items = [];
    const submittedRows = [];
    let emptyQtyCount = 0;
    let firstInvalidQuantity = null;
    let largeQtyCount = 0;

    for (const [index, row] of rows.entries()) {
        const code = row.querySelector('.material-code').value.trim();
        if (code) {
            if ((!isSaleOrder || !row.dataset.salesSourceId) && !WMS.recordedStockRow?.(row, 'quantity')) WMS.normalizeDecimalInput(row.querySelector('.material-qty'));
            if (!salesQuantityOnly && !WMS.recordedStockRow?.(row, 'price')) WMS.normalizeDecimalInput(row.querySelector('.material-price'), '单价');
        }
        const qty = parseFloat(row.querySelector('.material-qty').value);
        const rawPriceStr = salesQuantityOnly ? '' : (row.querySelector('.material-price').value || '').trim();
        const price = rawPriceStr === '' ? 0 : parseFloat(rawPriceStr);

        if (!code) {
            if (outboundRowHasDetails(row)) {
                showToast('第 ' + (index + 1) + ' 行已填写明细，请选择物料或清空该行。', 'danger');
                row.querySelector('.material-code').focus();
                return;
            }
            continue;
        }

        if (!qty || qty <= 0) {
            emptyQtyCount++;
            if (!firstInvalidQuantity) firstInvalidQuantity = row.querySelector('.material-qty');
            row.querySelector('.material-qty').style.borderColor = '#ff4d4f';
        } else {
            row.querySelector('.material-qty').style.borderColor = '';
        }

        if (rawPriceStr !== '' && (!Number.isFinite(price) || price < 0)) {
            row.querySelector('.material-price').style.borderColor = '#ff4d4f';
            showToast('第 ' + (index + 1) + ' 行单价不能为负数或非数字', 'danger');
            row.querySelector('.material-price').focus();
            return;
        } else {
            row.querySelector('.material-price').style.borderColor = '';
        }

        // 数量异常大检查（超过10000）
        if (qty > 10000) {
            largeQtyCount++;
        }

        submittedRows.push(row);
        items.push({ code, quantity: qty, ...WMS.packInput?.(row), ...WMS.originalQuantity?.(row.querySelector('.material-qty')),
            ...(salesQuantityOnly ? {out_order_item_id: Number(row.dataset.outOrderItemId) || null} : {price: price || 0, line_id: Number(row.dataset.outOrderItemId) || null}),
            ...(isSaleOrder && row.dataset.salesSourceId ? {source_sales_order_item_id: row.dataset.salesSourceId} : {}), contract_no: (row.querySelector('.line-contract-no')?.value || '').trim(), project_name: (row.querySelector('.line-project-name')?.value || '').trim(), remark: (row.querySelector('.material-remark')?.value || '').trim(), ...(isPurchaseReturn && row.querySelector('.line-source-in-item-id')?.value ? { source_in_order_item_id: row.querySelector('.line-source-in-item-id').value } : {}) });
    }

    if (emptyQtyCount > 0) {
        showToast('有 ' + emptyQtyCount + ' 行物料数量未填写或无效，请检查标红的行', 'danger');
        firstInvalidQuantity?.focus?.();
        return;
    }

    if (items.length === 0) {
        showToast('请至少添加一条物料', 'danger');
        document.querySelector('#materialTableBody .material-code')?.focus?.();
        return;
    }

    const warehouseValue = document.querySelector('[name="warehouse_id"]').value.trim();
    if (!warehouseValue) {
        showToast('仓库不能为空，请选择仓库', 'danger');
        document.querySelector('[name="warehouse_id"]')?.focus?.();
        return;
    }
    // 库位管理启用时库位为必填（AGENTS.md 规则二）
    const locationInput = document.querySelector('[name="location"]');
    if (document.querySelector('[name="warehouse_id"]').selectedOptions?.[0]?.disabled ||
        document.querySelector('select[name="department_id"]')?.selectedOptions?.[0]?.disabled) {
        showToast('所选仓库或部门已失效，请重新选择', 'danger');
        return;
    }
    const locationValue = locationInput ? locationInput.value.trim() : '';
    if (locationInput?.required && !locationValue) {
        showToast('库位不能为空，请输入库位', 'danger');
        locationInput.focus();
        return;
    }

    const proceedSubmit = function() {
    const purposeInput = document.querySelector('[name="purpose"]');
    const data = {
        order_id: document.querySelector('[name="order_id"]').value,
        prices_visible: !salesQuantityOnly,
        order_no: document.querySelector('[name="order_no"]').value,
        date: date,
        business_type: document.querySelector('[name="business_type"]').value,
        department_id: departmentId,
        customer: customer,
        picker: document.querySelector('[name="picker"]')?.value || '',
        warehouse_id: document.querySelector('[name="warehouse_id"]').value,
        location: locationValue,
        ...(purposeInput ? { purpose: purposeInput.value.trim() } : {}),
        contract_id: document.getElementById('headerContractId')?.value || '',
        contract_no: (document.getElementById('headerContractNo')?.value || '').trim(),
        project_name: (document.getElementById('headerProjectName')?.value || '').trim(),
        remark: document.querySelector('[name="remark"]').value,
        items: items
    };

    // P1-7 / D-01 采购退货出库：带上来源采购入库单（单号或 id）与稳定供应商 ID。
    if (isPurchaseReturn) {
        data.source_in_order_no = sourceInOrderNo;
        data.source_in_order_id = sourceInOrderId;
        data.purchase_return_disposition = document.getElementById('purchaseReturnDisposition')?.value || '';
        const supplierIdInput = document.getElementById('supplierId');
        if (supplierIdInput && supplierIdInput.value.trim()) {
            data.supplier_id = supplierIdInput.value.trim();
        }
    }

    outOrderSubmitting = true;
    const buttons = Array.from(document.querySelectorAll('button[data-order-click^="submit"], [data-wms-save-complete-proxy], .other-order-toolbar [data-action="save"], .other-order-toolbar [data-action="save-and-new"], [data-wms-save-complete="other"], [data-wms-save-and-new="other"]'));
    const restoreButtons = documentButtonsBusy(buttons, '保存中…');
    if (confirmedDuplicates) data.confirmed_duplicate_order_nos = confirmedDuplicates;
    let savedOrderId = null;
    if (completeAfterSave) data.save_and_complete = true;
    return WMS.api.postRaw('/out_order/add', data, { handlesErrors: true })
        .then(saved => {
            if (saved.code === 'DUPLICATE_DOCUMENT') {
                showDocumentDuplicateIssue('/out_order', saved, numbers => submitForm(saveAndNew, completeAfterSave, numbers, onPosted));
                return;
            }
            if (saved.status !== 'success') {
                showToast(saved.msg || '保存失败', 'danger');
                return;
            }
            savedOrderId = saved.id;
            document.querySelector('[name="order_id"]').value = saved.id;
            if (saved.order_no) document.querySelector('[name="order_no"]').value = saved.order_no;
            if (window.WMS && window.WMS.activeDocumentDraft) window.WMS.activeDocumentDraft.clear();
            if (!completeAfterSave) {
                showToast('草稿保存成功', 'success');
                if (window.WmsDocumentBrowse?.saved) return window.WmsDocumentBrowse.saved(saveAndNew ? (saved.return_add_url || returnAddUrl) : '/out_order/' + saved.id);
                const destination = saveAndNew ? (saved.return_add_url || returnAddUrl) : `/out_order/${saved.id}`;
                window.location.href = typeof preserveEmbeddedUrl === 'function'
                    ? preserveEmbeddedUrl(destination) : destination;
                return;
            }
            return (saved.completed === true ? Promise.resolve(saved) : WMS.api.postRaw('/out_order/' + saved.id + '/complete', {
                confirmed_duplicate_order_nos: confirmedDuplicates
            }, { handlesErrors: true, headers: saved.revision ? { 'X-WMS-Document-Revision': saved.revision } : {} })).then(done => {
                if (done && done.status === 'success') {
                    showDocumentSavedToast('已完成 ' + (saved.order_no || ''));
                    if (typeof onPosted === 'function') return onPosted();
                    if (window.WmsDocumentBrowse?.saved) return window.WmsDocumentBrowse.saved(saveAndNew ? (saved.return_add_url || returnAddUrl) : '/out_order/' + saved.id);
                    if (!isSaleOrder && !isOtherOut && !isPurchaseReturn && data.business_type === '领料单') {
                        window.location.href = typeof preserveEmbeddedUrl === 'function'
                            ? preserveEmbeddedUrl(returnAddUrl) : returnAddUrl;
                        return;
                    }
                    const detailUrl = saveAndNew ? (saved.return_add_url || returnAddUrl) : `/out_order/${saved.id}`;
                    window.location.href = typeof preserveEmbeddedUrl === 'function'
                        ? preserveEmbeddedUrl(detailUrl) : detailUrl;
                } else {
                    // Keep the saved ID and write lock until the operator opens the recovery link.
                    showDocumentCompletionIssue(`/out_order/${saved.id}`, done);
                }
            });
        })
        .catch(error => {
            if (savedOrderId) showDocumentCompletionIssue(`/out_order/${savedOrderId}`, error);
            else {
                if (error.message === '请选择库位') WMS.selectOptions.showRequiredLocation();
                if (!error.status || error.status >= 500 || error.status === 408) {
                    showDocumentSaveUncertain('/out_order', data);
                } else {
                    // 请求只含非空明细。按本次提交的行对象定位，不能用料号反查同料多行。
                    const detail = error.data;
                    let message = error.message || '保存失败';
                    if (Number.isInteger(detail?.line_number)) {
                        const offset = detail.line_number - 1;
                        const row = submittedRows[offset];
                        const selector = {code: '.material-code', quantity: '.material-qty', price: '.material-price'}[detail.field];
                        const target = typeof selector === 'string' && row?.querySelector(selector);
                        if (target?.isConnected && row.querySelector('.material-code').value.trim() === items[offset].code &&
                            (detail.field === 'code' || Number(target.value) === items[offset][detail.field])) {
                            const line = row.querySelector('.row-num')?.textContent.trim();
                            if (line) message = message.replace(/第\s*\d+\s*行/, '第 ' + line + ' 行');
                            target.scrollIntoView({block: 'center', inline: 'nearest'});
                            target.focus();
                        } else {
                            message = '提交后明细已变化，请核对后再保存。' + message;
                        }
                    }
                    showToast(message, 'danger');
                }
            }
        })
        .finally(() => {
            restoreButtons(Boolean(savedOrderId));
            if (!savedOrderId) outOrderSubmitting = false;
        });
    };
    // 数量异常大时二次确认；库存只在完成单据时校验。
    if (largeQtyCount > 0) {
        const msg = '有 ' + largeQtyCount + ' 行物料数量超过10000，是否确认提交？';
        if (typeof WMS !== 'undefined' && typeof WMS.confirm === 'function') {
            return WMS.confirm(msg, { title: '大数量确认' }).then(ok => { if (ok) return proceedSubmit(); });
        }
        if (!confirm(msg)) return;
    }
    return proceedSubmit();
}

;(globalThis.WmsSheet?.events(document) || document).addEventListener('click', function(e) {
    if (activeDropdown && !e.target.closest('.material-input')) {
        activeDropdown.style.display = 'none';
        activeDropdown = null;
    }
});

;(globalThis.WmsSheet?.events(document) || document).addEventListener('DOMContentLoaded', function() {
    const materialTbody = document.getElementById('materialTableBody');
    if (materialTbody && materialTbody.dataset.rowEventsDelegated !== '1') {
        materialTbody.dataset.rowEventsDelegated = '1';
        const showPrice = typeof priceDimensionEnabled === 'undefined' ? true : !!priceDimensionEnabled;
        const onTbody = globalThis.WmsSheet?.events(materialTbody) || materialTbody;
        onTbody.addEventListener('input', function(event) {
            const target = event.target;
            const row = target?.closest?.('tr');
            if (!row) return;
            if (target.classList.contains('material-code')) {
                handleMaterialCodeInput(row);
            } else if (target.classList.contains('line-contract-no') || target.classList.contains('line-project-name')) {
                delete target.dataset.headerSynced;
            } else if (target.classList.contains('material-qty') || target.classList.contains('material-price')) {
                calcAmount(row);
            }
        });
        onTbody.addEventListener('keydown', function(event) {
            const target = event.target;
            const row = target?.closest?.('tr');
            if (!row) return;
            if (target.classList.contains('material-code')) {
                handleKeydown(event, row);
            } else if (target.classList.contains('material-qty')) {
                if (event.key === 'Enter') {
                    event.preventDefault();
                    if (showPrice) {
                        row.querySelector('.material-price').focus();
                        row.querySelector('.material-price').select();
                    } else {
                        let nextRow = row.nextElementSibling;
                        if (!nextRow) {
                            addNewRow();
                            nextRow = document.querySelector('#materialTableBody tr:last-child');
                        }
                        nextRow.querySelector('.material-code').focus();
                        nextRow.querySelector('.material-code').select();
                    }
                }
            } else if (target.classList.contains('material-price')) {
                if (event.key === 'Enter') {
                    event.preventDefault();
                    let nextRow = row.nextElementSibling;
                    if (!nextRow) {
                        addNewRow();
                        nextRow = document.querySelector('#materialTableBody tr:last-child');
                    }
                    nextRow.querySelector('.material-code').focus();
                    nextRow.querySelector('.material-code').select();
                }
            }
        });
        onTbody.addEventListener('focusin', function(event) {
            const target = event.target;
            if (target && target.dataset && target.dataset.lazyNumber === '1' && target.type !== 'number') {
                target.type = 'number';
            }
        });
        onTbody.addEventListener('focusout', function(event) {
            const target = event.target;
            const row = target?.closest?.('tr');
            if (!row) return;
            if (target.classList.contains('material-qty')) {
                if (isSaleOrder && row.dataset.salesSourceId) {
                    calcAmount(row);
                    return;
                }
                if (WMS.recordedStockRow?.(row, 'quantity')) return;
                if (WMS.normalizeDecimalInput(target) === false) return;
                if (target.value) {
                    target.value = parseFloat(target.value).toFixed(2);
                    calcAmount(row);
                }
            } else if (target.classList.contains('material-price')) {
                if (WMS.recordedStockRow?.(row, 'price')) return;
                WMS.normalizeDecimalInput(target, '单价');
                if (target.value) {
                    target.value = parseFloat(target.value).toFixed(2);
                    calcAmount(row);
                }
            }
        });
    }
    WMS.materialCache.bindWarehouse(materials, null, {quantityOnly: salesQuantityOnly});
    if (!isOtherOut && !isSaleOrder && !isPurchaseReturn) {
    WMS.bindQuantityColumnPaste('materialTableBody', '.material-qty', () => !outOrderSubmitting);
    }
    if (!isSaleOrder && !isPurchaseReturn) WMS.bindMaterialCodePaste({
        bodyId: 'materialTableBody', materials,
        enabled: () => !outOrderSubmitting,
        createRow: addNewRow, renumberRows, quantitySelector: '.material-qty',
        fillRow: (row, material) => { fillMaterialFields(row, material, {forcePrice: true}); calcAmount(row); }
    });
    const editItems = outAddConfig.editItems;
    const materialTableEl = document.getElementById('materialTable');
    WMS.registerStockRows?.(materialTableEl, editItems);
    if (editItems.length) {
        if (materialTableEl?.dataset) materialTableEl.dataset.detailSortSuspend = '1';
        const editBatch = { blank: null };
        try {
            editItems.forEach((item) => {
                const row = addNewRow(true, editBatch);
                row.dataset.salesSourceId = item.source_sales_order_item_id || '';
                if (row.dataset.salesSourceId && item.legacy_quantity) {
                    row.querySelector('.material-qty').step = '0.0001';
                    row.querySelector('.material-qty').setAttribute('data-legacy-quantity', '');
                }
                row.dataset.outOrderItemId = item.out_order_item_id || item.line_id || '';
                row.querySelector('.material-code').value = item.material_code;
                const matchedMaterial = findMaterialByCode(item.material_code);
                if (matchedMaterial) {
                    fillMaterialFields(row, matchedMaterial, { deferEntryRow: true });
                }
                row.querySelector('.material-qty').value = item.quantity;
                if (!salesQuantityOnly) row.querySelector('.material-price').value = item.price;
                row.querySelector('.line-contract-no').value = item.contract_no;
                row.querySelector('.line-project-name').value = item.project_name;
                row.querySelector('.material-remark').value = item.remark;
                // P1-7：回填行级来源采购入库明细，否则重建明细后丢失来源关联、防超退闸失效。
                if (isPurchaseReturn && item.source_in_order_item_id) {
                    const sourceInput = row.querySelector('.line-source-in-item-id');
                    if (sourceInput) sourceInput.value = item.source_in_order_item_id;
                }
                calcAmount(row);
            });
        } finally {
            if (materialTableEl?.dataset) delete materialTableEl.dataset.detailSortSuspend;
        }
        calcTotal();
    }
    const currentOrderId = (document.querySelector('[name="order_id"]')?.value || '').trim();
    if (!isSaleOrder && !isOtherOut && !isPurchaseReturn) {
        ensureIssueEntryRow();
    } else if (!editItems.length) {
        for (var i = 0; i < 6; i++) { addNewRow(); }
    }
    if (window.WMS && window.WMS.ContractAutocomplete) {
        window.WMS.ContractAutocomplete.bindAll();
    }
    registerDetailRowActions({
        tableSelector: '#materialTable',
        rowSelector: '#materialTableBody tr',
        add: function() { addRowAfterCurrent(); },
        insert: function(row) { insertRowBefore(row); },
        copy: function(row) { copyRowAfter(row); },
        remove: function(row) { deleteRow(row); }
    });

    // ==================== 明细表字段位置和列宽 ====================
    if (typeof setupDynamicDetailColumnControls === 'function') {
        window.outOrderColumnController = setupDynamicDetailColumnControls({
            tableSelector: '#materialTable',
            orderKey: 'out_order_col_order_v1',
            widthKey: 'out_order_col_widths_v3',
            lockedColumns: ['row_no', 'actions'],
            minWidths: {
                row_no: 42,
                actions: 92,
                material_code: 120,
                brand: 90,
                material_name: 140,
                spec: 80,
                unit: 60,
                quantity: 80,
                price: 80,
                amount: 90,
                stock: 90
            }
        });
    }

    if (window.WMS && window.WMS.DocumentGrid) {
        const lookup = WMS.DocumentGrid.createMaterialLookup({
            materials, requireWarehouse: true, quantityOnly: salesQuantityOnly
        });
        window.outOrderGridClipboard = WMS.DocumentGrid.attach({
            table: 'materialTable',
            bodyId: 'materialTableBody',
            batchInput: true,
            readonly: !!document.querySelector('#addForm fieldset[disabled]'),
            enabled: () => !outOrderSubmitting,
            columns: [
                { key: 'material_code', selector: '.material-code', label: '物料编码', headerAliases: ['编码', '物料代码'], maxLength: 100 },
                { key: 'brand', label: '品牌', readonly: true },
                { key: 'material_name', label: '物料名称', headerAliases: ['名称', '品名'], readonly: true },
                { key: 'spec', label: '规格', readonly: true },
                { key: 'unit', label: '单位', readonly: true },
                { key: 'quantity', selector: '.material-qty', label: '数量', type: 'number', numberRule: 'positive', allowFormula: true },
                { key: 'price', selector: '.material-price', label: '单价', type: 'number', numberRule: 'optional_nonnegative', allowFormula: true },
                { key: 'amount', label: '金额', readonly: true },
                { key: 'stock', label: '当前库存', readonly: true },
                { key: 'contract_no', selector: '.line-contract-no', label: '合同编号', headerAliases: ['合同号'], maxLength: 50 },
                { key: 'project_name', selector: '.line-project-name', label: '工程名称', headerAliases: ['项目名称'], maxLength: 200 },
                { key: 'remark', selector: '.material-remark', label: '备注', maxLength: 500 }
            ].filter(column => !salesQuantityOnly || !['price', 'amount'].includes(column.key)),
            isCellLocked: (row, colDef) => {
                if (colDef.key === 'material_code') {
                    if (isSaleOrder && row.dataset && row.dataset.salesSourceId) return true;
                    if (isPurchaseReturn && (row.querySelector('.line-source-in-item-id')?.value || '').trim()) return true;
                }
                return false;
            },
            beforeMaterialLookup: lookup.beforeMaterialLookup,
            captureContext: lookup.captureContext,
            contextUnchanged: lookup.contextUnchanged,
            lookupMaterials: lookup.lookupMaterials,
            createRow: addNewRow,
            renumberRows,
            rowActions: {
                add: function(row) {
                    const next = row && row.nextElementSibling ? row.nextElementSibling : null;
                    return next ? insertRowBefore(next) : addNewRow();
                },
                insert: function(row) { return insertRowBefore(row); },
                insertAbove: function(row, count) {
                    const n = Math.max(1, parseInt(count, 10) || 1);
                    const created = [];
                    for (let i = 0; i < n; i++) created.push(insertRowBefore(row));
                    return created;
                },
                insertBelow: function(row, count) {
                    const n = Math.max(1, parseInt(count, 10) || 1);
                    const next = row && row.nextElementSibling ? row.nextElementSibling : null;
                    const created = [];
                    for (let i = 0; i < n; i++) created.push(next ? insertRowBefore(next) : addNewRow());
                    return created;
                },
                copy: function(row) { copyRowAfter(row); },
                remove: function(row) { deleteRow(row); }
            },
            fillMaterial: (row, material) => { fillMaterialFields(row, material, { forcePrice: true }); calcAmount(row); },
            clearMaterial: (row) => {
                const input = row.querySelector('.material-code');
                if (input) input.value = '';
                handleMaterialCodeInput(row);
            },
            restoreMaterialCode: (row, code) => {
                const input = row.querySelector('.material-code');
                if (input) input.value = code || '';
                handleMaterialCodeInput(row);
            },
            captureRowMeta: (row) => {
                const srcIn = row.querySelector('.line-source-in-item-id');
                return {
                    salesSourceId: row.dataset ? (row.dataset.salesSourceId || '') : '',
                    outOrderItemId: row.dataset ? (row.dataset.outOrderItemId || '') : '',
                    sourceInItemId: srcIn ? (srcIn.value || '') : ''
                };
            },
            restoreRowMeta: (row, meta) => {
                if (!meta) return;
                if (row.dataset) row.dataset.salesSourceId = meta.salesSourceId || '';
                if (row.dataset) row.dataset.outOrderItemId = meta.outOrderItemId || '';
                const srcIn = row.querySelector('.line-source-in-item-id');
                if (srcIn) srcIn.value = meta.sourceInItemId || '';
            },
            recalcRow: (row) => calcAmount(row),
            recalcTotal: () => { if (typeof calcTotal === 'function') calcTotal(); }
        });
    }
    if (window.WMS && window.WMS.DocumentDraft) {
        const draftBusinessType = (document.querySelector('[name="business_type"]')?.value || '').trim() || 'default';
        window.outOrderDraftGuard = window.WMS.DocumentDraft.attach({
            scope: 'out_order:' + draftBusinessType + ':' + (currentOrderId || 'new') + (salesQuantityOnly ? ':quantity-only' : ''),
            form: 'addForm',
            bodyId: 'materialTableBody',
            readonly: !!document.querySelector('#addForm fieldset[disabled]'),
            batchRestore: true,
            createRow: addNewRow,
            renumberRows: renumberRows,
            recalcRow: (row) => calcAmount(row),
            recalcTotal: () => { if (typeof calcTotal === 'function') calcTotal(); },
            captureRowMeta: row => ({
                outOrderItemId: row.dataset.outOrderItemId || '',
                salesSourceId: row.dataset.salesSourceId || ''
            }),
            restoreRowMeta: (row, meta) => {
                if (meta) {
                    row.dataset.outOrderItemId = meta.outOrderItemId || '';
                    row.dataset.salesSourceId = meta.salesSourceId || '';
                }
            },
            restoreMaterialCode: (row, code) => {
                const input = row.querySelector('.material-code');
                if (input) input.value = code || '';
                handleMaterialCodeInput(row);
            }
        });
    }

    setupCustomerSearch();
    setupSourceInOrderSearch();
    setupHeaderContractSync();
    if (isPurchaseReturn) {
        const warehouseSelect = document.querySelector('[name="warehouse_id"]');
        if (warehouseSelect) {
            warehouseSelect.addEventListener('change', function() {
                checkPurchaseReturnHeaderConsistency();
            });
        }
        const initialSourceId = (document.getElementById('sourceInOrderId')?.value || '').trim();
        if (initialSourceId) {
            loadSourceInOrderById(initialSourceId, { syncHeader: !currentOrderId });
        }
    }

    // ==================== 监听基础资料更新广播 ====================
    try {
        if (typeof BroadcastChannel !== 'undefined') {
            const openChannel = globalThis.WmsSheet?.channel || (name => new BroadcastChannel(name));
            const bc = openChannel('wms_material_update');
            bc.onmessage = function(event) {
                if (event.data && event.data.type === 'material_updated') {
                    refreshMaterials({ silent: true });
                }
            };
            const masterBc = openChannel('wms_master_data_update');
            masterBc.onmessage = function(event) {
                const type = event.data && event.data.type;
                if (type === 'unit_updated' || type === 'material_updated') {
                    refreshMaterials({ silent: true });
                }
                if (type === 'customer_updated' && !isPurchaseReturn) {
                    refreshCustomers({ silent: true });
                }
                if (type === 'supplier_updated' && isPurchaseReturn) {
                    refreshSuppliers({ silent: true });
                }
                if (type === 'warehouse_updated') {
                    refreshWarehouses({ silent: true });
                }
                if (type === 'department_updated') {
                    refreshDepartments({ silent: true });
                }
            };
        }
    } catch (error) {
        showToast('基础资料更新通知不可用，请手动刷新物料', 'warning');
    }
});

// ==================== 刷新物料列表 ====================
function notifyMaterialRefresh(message, type, silent) {
    if (silent) return;
    if (window.showToast) {
        window.showToast(message, type || 'success', 2500);
    }
}

function refreshMaterials(options) {
    const silent = !!(options && options.silent);
    const btn = document.querySelector('button[data-order-click="refresh"]');
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="bi bi-arrow-clockwise"></i> 刷新中...';
    }
    return WMS.materialCache.refresh(materials, WMS.materialCache.warehouseFromForm(),
        {quantityOnly: salesQuantityOnly}).then(function(applied) {
        if (applied) notifyMaterialRefresh('物料列表已更新，共 ' + materials.length + ' 条', 'success', silent);
    }).catch(function(err) {
        notifyMaterialRefresh('刷新失败：' + err.message, 'danger', silent);
    }).finally(function() {
        if (WMS.materialCache.isRefreshing(materials)) return;
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<i class="bi bi-arrow-clockwise"></i> 刷新物料';
        }
    });
}

function getPartyList() {
    return isPurchaseReturn ? suppliers : customers;
}

function showCustomerDropdown(list) {
    const dropdown = document.getElementById('customerDropdown');
    const input = document.getElementById('customerSearch');
    const supplierIdInput = document.getElementById('supplierId');
    if (!dropdown || !input) return;
    if (!list.length) {
        dropdown.style.display = 'none';
        return;
    }
    dropdown.innerHTML = list.map(function(c) {
        const code = c.code ? '<span style="color:#999;margin-left:6px;">' + escapeHtml(c.code) + '</span>' : '';
        const phone = c.phone ? '<span style="color:#999;margin-left:6px;">' + escapeHtml(c.phone) + '</span>' : '';
        return '<div class="customer-item" data-id="' + escapeHtml(String(c.id || '')) + '" data-name="' + escapeHtml(c.name || '') + '" style="padding:8px 12px;cursor:pointer;border-bottom:1px solid #f0f0f0;font-size:13px;"><strong>' + escapeHtml(c.name || '') + '</strong>' + code + phone + '</div>';
    }).join('');
    dropdown.querySelectorAll('.customer-item').forEach(function(item) {
        item.addEventListener('mousedown', function(event) {
            event.preventDefault();
            input.value = this.dataset.name || '';
            if (isPurchaseReturn && supplierIdInput) {
                supplierIdInput.value = this.dataset.id || '';
                checkPurchaseReturnHeaderConsistency();
            }
            dropdown.style.display = 'none';
        });
    });
    dropdown.style.display = 'block';
}

function syncSupplierIdFromText(rawName) {
    const supplierIdInput = document.getElementById('supplierId');
    if (!isPurchaseReturn || !supplierIdInput) return;
    const name = String(rawName || '').trim();
    if (!name) {
        supplierIdInput.value = '';
        return;
    }
    const exact = suppliers.find(function(s) { return String(s.name || '').trim() === name; });
    supplierIdInput.value = exact ? String(exact.id) : '';
}

function setupCustomerSearch() {
    const input = document.getElementById('customerSearch');
    const dropdown = document.getElementById('customerDropdown');
    if (!input || !dropdown) return;
    input.addEventListener('focus', function() {
        const keyword = this.value.trim().toLowerCase();
        showCustomerDropdown(filterCustomers(keyword));
    });
    input.addEventListener('input', function() {
        syncSupplierIdFromText(this.value);
        if (isPurchaseReturn) checkPurchaseReturnHeaderConsistency();
        showCustomerDropdown(filterCustomers(this.value.trim().toLowerCase()));
    });
    input.addEventListener('keydown', function(event) {
        if (event.key === 'Escape') dropdown.style.display = 'none';
    });
    ;(globalThis.WmsSheet?.events(document) || document).addEventListener('click', function(event) {
        if (!event.target.closest('.customer-input')) dropdown.style.display = 'none';
    });
}

function filterCustomers(keyword) {
    const partyList = (typeof getPartyList === 'function')
        ? getPartyList()
        : ((typeof isPurchaseReturn !== 'undefined' && isPurchaseReturn && typeof suppliers !== 'undefined') ? suppliers : customers);
    return partyList.filter(function(c) {
        if (!keyword) return true;
        return String(c.name || '').toLowerCase().includes(keyword) ||
               String(c.code || '').toLowerCase().includes(keyword) ||
               String(c.phone || '').toLowerCase().includes(keyword) ||
               String(c.contact || '').toLowerCase().includes(keyword);
    });
}

function refreshCustomers(options) {
    const silent = !!(options && options.silent);
    return WMS.listCache.refresh(customers, '/api/customers')
        .then(function(applied) {
            if (applied) {
                notifyMaterialRefresh('客户列表已更新，共 ' + customers.length + ' 条', 'success', silent);
            }
            return applied;
        })
        .catch(function(err){ notifyMaterialRefresh('客户刷新失败：' + err.message, 'danger', silent); return false; });
}

function refreshSuppliers(options) {
    const silent = !!(options && options.silent);
    return WMS.listCache.refresh(suppliers, '/api/suppliers')
        .then(function(applied) {
            if (applied) {
                notifyMaterialRefresh('供应商列表已更新，共 ' + suppliers.length + ' 条', 'success', silent);
            }
            return applied;
        })
        .catch(function(err){ notifyMaterialRefresh('供应商刷新失败：' + err.message, 'danger', silent); return false; });
}

function refreshWarehouses(options) {
    const silent = !!(options && options.silent);
    const select = document.querySelector('[name="warehouse_id"]');
    if (!select) return;
    const markUnavailable = !!select.hasAttribute?.('data-master-active-only');
    return WMS.selectOptions.refresh({
        url: '/warehouse/api/list', itemsKey: 'warehouses',
        targets: [{select: select, placeholder: '请选择仓库', keepSelected: markUnavailable, markUnavailable: markUnavailable}]
    }).then(function(updated) {
        if (updated) notifyMaterialRefresh('仓库列表已更新', 'success', silent);
    }).catch(function(err) { notifyMaterialRefresh('仓库刷新失败：' + err.message, 'danger', silent); });
}

// ==================== P1-7 / D-05 采购退货出库：来源采购入库单联想与可退行选择 ====================
let sourceInOrderTimer = null;
let sourceInOrderSearchSeq = 0;
let sourceInOrderCache = [];
let selectedSourceInOrder = null;

function setWarehouseSelectForSource(orderObj) {
    const warehouseSelect = document.querySelector('[name="warehouse_id"]');
    if (!warehouseSelect || !orderObj) return false;
    let targetOption = null;
    if (orderObj.warehouse_id !== null && orderObj.warehouse_id !== undefined && String(orderObj.warehouse_id) !== '') {
        targetOption = Array.from(warehouseSelect.options).find(function(opt) {
            return String(opt.value) === String(orderObj.warehouse_id);
        });
    }
    if (!targetOption && orderObj.warehouse) {
        targetOption = Array.from(warehouseSelect.options).find(function(opt) {
            return String(opt.textContent || '').trim() === String(orderObj.warehouse).trim();
        });
    }
    if (!targetOption) return false;
    if (warehouseSelect.value !== targetOption.value) {
        warehouseSelect.value = targetOption.value;
        warehouseSelect.dispatchEvent(new Event('change', { bubbles: true }));
    }
    return true;
}

function checkPurchaseReturnHeaderConsistency() {
    const alertBox = document.getElementById('sourceInOrderMismatchAlert');
    const alertText = document.getElementById('sourceInOrderMismatchText');
    if (!alertBox || !alertText) return;
    const setAlertVisible = function(visible) {
        if (alertBox.classList) alertBox.classList.toggle('d-none', !visible);
        alertBox.style.display = visible ? 'flex' : 'none';
    };
    if (!isPurchaseReturn || !selectedSourceInOrder) {
        setAlertVisible(false);
        return;
    }
    const issues = [];
    const currentSupplierId = (document.getElementById('supplierId')?.value || '').trim();
    const currentSupplierName = (document.getElementById('customerSearch')?.value || '').trim();
    const srcSupId = selectedSourceInOrder.supplier_id ? String(selectedSourceInOrder.supplier_id) : '';
    const srcSupName = String(selectedSourceInOrder.supplier_name || '').trim();
    if (srcSupId) {
        if (currentSupplierId && currentSupplierId !== srcSupId) {
            issues.push('当前退货供应商（' + (currentSupplierName || '未选') + '）与原入库单供应商（' + (srcSupName || 'ID#' + srcSupId) + '）不一致');
        } else if (!currentSupplierId && currentSupplierName && srcSupName && currentSupplierName !== srcSupName) {
            issues.push('当前退货供应商（' + currentSupplierName + '）与原入库单供应商（' + srcSupName + '）不一致');
        }
    }
    const warehouseSelect = document.querySelector('[name="warehouse_id"]');
    const currentWhId = warehouseSelect ? String(warehouseSelect.value || '').trim() : '';
    const currentWhName = warehouseSelect && warehouseSelect.selectedOptions?.[0]
        ? String(warehouseSelect.selectedOptions[0].textContent || '').trim() : '';
    const srcWhId = selectedSourceInOrder.warehouse_id ? String(selectedSourceInOrder.warehouse_id) : '';
    const srcWhName = String(selectedSourceInOrder.warehouse || '').trim();
    if (srcWhName) {
        const whMismatch = srcWhId ? (currentWhId !== srcWhId) : (currentWhName !== srcWhName);
        if (whMismatch) {
            issues.push('当前仓库（' + (currentWhName || '未选') + '）与原入库单仓库（' + srcWhName + '）不一致');
        }
    }
    if (issues.length) {
        alertText.textContent = '退货核对提醒：' + issues.join('；') + '。保存与完成将被后台拒绝。';
        setAlertVisible(true);
    } else {
        setAlertVisible(false);
    }
}

function alignHeaderToSelectedSource() {
    if (!selectedSourceInOrder) return;
    const customerInput = document.getElementById('customerSearch');
    const supplierIdInput = document.getElementById('supplierId');
    if (customerInput && selectedSourceInOrder.supplier_name) {
        customerInput.value = selectedSourceInOrder.supplier_name;
    }
    if (supplierIdInput) {
        supplierIdInput.value = selectedSourceInOrder.supplier_id ? String(selectedSourceInOrder.supplier_id) : '';
    }
    setWarehouseSelectForSource(selectedSourceInOrder);
    checkPurchaseReturnHeaderConsistency();
}

function clearSelectedSourceInOrder() {
    selectedSourceInOrder = null;
    const input = document.getElementById('sourceInOrderNo');
    const hidden = document.getElementById('sourceInOrderId');
    const panel = document.getElementById('sourceInOrderPanel');
    const body = document.getElementById('sourceReturnableBody');
    if (input) input.value = '';
    if (hidden) hidden.value = '';
    if (body) body.innerHTML = '';
    if (panel) panel.style.display = 'none';
    checkPurchaseReturnHeaderConsistency();
}

function renderSelectedSourceInOrderPanel(orderObj) {
    const panel = document.getElementById('sourceInOrderPanel');
    const body = document.getElementById('sourceReturnableBody');
    if (!panel || !body || !orderObj) return;
    const metaNo = document.getElementById('sourceInOrderMetaNo');
    const metaSupplier = document.getElementById('sourceInOrderMetaSupplier');
    const metaWarehouse = document.getElementById('sourceInOrderMetaWarehouse');
    const metaDate = document.getElementById('sourceInOrderMetaDate');
    if (metaNo) metaNo.textContent = orderObj.order_no || '-';
    if (metaSupplier) metaSupplier.textContent = orderObj.supplier_name || '-';
    if (metaWarehouse) metaWarehouse.textContent = orderObj.warehouse || '-';
    if (metaDate) metaDate.textContent = orderObj.date || '-';

    const existingQtyBySourceId = {};
    document.querySelectorAll('#materialTableBody tr').forEach(function(tr) {
        const sid = (tr.querySelector('.line-source-in-item-id')?.value || '').trim();
        const qtyVal = (tr.querySelector('.material-qty')?.value || '').trim();
        if (sid && qtyVal) existingQtyBySourceId[sid] = qtyVal;
    });

    const items = Array.isArray(orderObj.items) ? orderObj.items : [];
    const hidePriceStyle = priceDimensionEnabled ? '' : ' style="display:none;"';
    body.innerHTML = items.map(function(item) {
        const sid = String(item.in_order_item_id || '');
        const remaining = Number(item.remaining_quantity || 0);
        const defaultQty = existingQtyBySourceId[sid] || String(Number(remaining.toFixed(2)));
        return '<tr data-source-item-id="' + escapeHtml(sid) + '">' +
            '<td class="text-center"><input type="checkbox" class="source-return-check" checked></td>' +
            '<td>' + escapeHtml(item.material_code || '') + '</td>' +
            '<td>' + escapeHtml(item.material_name || '') + '</td>' +
            '<td>' + escapeHtml(item.spec || '') + '</td>' +
            '<td>' + escapeHtml(item.unit || '') + '</td>' +
            '<td class="text-end">' + escapeHtml(Number(item.quantity || 0).toFixed(2)) + '</td>' +
            '<td class="text-end">' + escapeHtml(Number(item.returned_quantity || 0).toFixed(2)) + '</td>' +
            '<td class="text-end fw-semibold text-primary">' + escapeHtml(remaining.toFixed(2)) + '</td>' +
            '<td class="text-end"' + hidePriceStyle + '>' + escapeHtml(Number(item.price || 0).toFixed(2)) + '</td>' +
            '<td><input type="number" step="0.01" min="0.01" max="' + escapeHtml(remaining.toFixed(2)) + '" class="form-control form-control-sm source-return-qty" value="' + escapeHtml(defaultQty) + '"></td>' +
            '</tr>';
    }).join('');

    // A fresh response arrives in schema order even after the header was rearranged.
    Array.from(body.rows).forEach(row => Array.from(row.cells).forEach((cell, index) => {
        cell.dataset.columnKey = 'column_' + index;
    }));
    const selectAll = document.getElementById('sourceReturnSelectAll');
    if (selectAll) {
        selectAll.checked = items.length > 0;
        selectAll.onchange = function() {
            const checked = this.checked;
            body.querySelectorAll('.source-return-check').forEach(function(cb) { cb.checked = checked; });
        };
    }
    panel.style.display = 'block';
    checkPurchaseReturnHeaderConsistency();
}

function applySelectedSourceInOrder(orderObj, options) {
    if (!orderObj) return;
    const syncHeader = !!(options && options.syncHeader);
    selectedSourceInOrder = orderObj;
    const input = document.getElementById('sourceInOrderNo');
    const hidden = document.getElementById('sourceInOrderId');
    if (input) input.value = orderObj.order_no || '';
    if (hidden) hidden.value = orderObj.id ? String(orderObj.id) : '';
    if (syncHeader) {
        // 原入库仓库必须明确切换到来源单原仓，不能悄悄沿用默认仓
        setWarehouseSelectForSource(orderObj);
        const customerInput = document.getElementById('customerSearch');
        const supplierIdInput = document.getElementById('supplierId');
        const currentCustomer = customerInput ? customerInput.value.trim() : '';
        if (!currentCustomer && orderObj.supplier_name) {
            if (customerInput) customerInput.value = orderObj.supplier_name;
            if (supplierIdInput) supplierIdInput.value = orderObj.supplier_id ? String(orderObj.supplier_id) : '';
        }
    }
    renderSelectedSourceInOrderPanel(orderObj);
}

function applySelectedSourceReturnRows() {
    if (!selectedSourceInOrder || !Array.isArray(selectedSourceInOrder.items)) {
        showToast('请先选择来源采购入库单', 'warning');
        return;
    }
    const itemsById = {};
    selectedSourceInOrder.items.forEach(function(it) {
        itemsById[String(it.in_order_item_id)] = it;
    });
    const chosen = [];
    const tableRows = document.querySelectorAll('#sourceReturnableBody tr');
    for (const tr of tableRows) {
        const cb = tr.querySelector('.source-return-check');
        if (!cb || !cb.checked) continue;
        const sid = tr.dataset.sourceItemId || '';
        const item = itemsById[sid];
        if (!item) continue;
        const qtyInput = tr.querySelector('.source-return-qty');
        const qty = Number(qtyInput ? qtyInput.value : 0);
        const remaining = Number(item.remaining_quantity || 0);
        if (!Number.isFinite(qty) || qty <= 0) {
            showToast('物料 ' + (item.material_code || '') + ' 的本次退货数量必须大于 0', 'danger');
            qtyInput?.focus?.();
            return;
        }
        if (qty - remaining > 0.0001) {
            showToast('物料 ' + (item.material_code || '') + ' 的本次退货数量不能超过剩余可退量 ' + remaining.toFixed(2), 'danger');
            qtyInput?.focus?.();
            return;
        }
        chosen.push({ item: item, qty: Number(qty.toFixed(2)) });
    }
    if (!chosen.length) {
        showToast('请至少勾选一条可退明细行', 'warning');
        return;
    }
    const tbody = document.getElementById('materialTableBody');
    if (tbody) tbody.innerHTML = '';
    chosen.forEach(function(entry) {
        const item = entry.item;
        let mat = findMaterialByCode(item.material_code);
        if (!mat) {
            mat = {
                id: item.material_id,
                code: item.material_code,
                name: item.material_name,
                brand: '',
                spec: item.spec || '',
                unit: { name: item.unit || '' },
                stock: 0,
                price: Number(item.price || 0)
            };
            materials.push(mat);
        }
        const row = addNewRow();
        fillMaterialFields(row, mat);
        const srcInput = row.querySelector('.line-source-in-item-id');
        if (srcInput) srcInput.value = String(item.in_order_item_id || '');
        row.querySelector('.material-qty').value = String(entry.qty);
        row.querySelector('.material-price').value = Number(item.price || 0).toFixed(2);
        calcAmount(row);
    });
    renumberRows();
    calcTotal();
    showToast('已带入 ' + chosen.length + ' 条来源可退明细，可直接核对数量后保存', 'success');
}

function loadSourceInOrderById(orderId, options) {
    if (!orderId) return Promise.resolve(null);
    return WMS.api.getRaw('/api/purchase_in_order/selectable?in_order_id=' + encodeURIComponent(String(orderId)))
        .then(function(res) {
            if (!res || res.status !== 'success' || !Array.isArray(res.orders) || !res.orders.length) {
                return null;
            }
            applySelectedSourceInOrder(res.orders[0], options || { syncHeader: false });
            return res.orders[0];
        })
        .catch(function() { return null; });
}

function showSourceInOrderDropdown(list) {
    const dropdown = document.getElementById('sourceInOrderDropdown');
    const input = document.getElementById('sourceInOrderNo');
    if (!dropdown || !input) return;
    sourceInOrderCache = Array.isArray(list) ? list : [];
    if (!sourceInOrderCache.length) {
        dropdown.style.display = 'none';
        return;
    }
    dropdown.innerHTML = sourceInOrderCache.map(function(o, idx) {
        const supplier = o.supplier_name ? '<span style="color:#0d6efd;margin-left:6px;">' + escapeHtml(o.supplier_name) + '</span>' : '';
        const wh = o.warehouse ? '<span style="background:#eef5ff;color:#1d4ed8;padding:1px 6px;border-radius:3px;margin-left:6px;font-size:12px;">' + escapeHtml(o.warehouse) + '</span>' : '';
        const date = o.date ? '<span style="color:#999;margin-left:6px;">' + escapeHtml(o.date) + '</span>' : '';
        const lines = Array.isArray(o.items) ? '<span style="color:#666;margin-left:6px;">可退 ' + o.items.length + ' 行</span>' : '';
        return '<div class="source-in-order-item" data-idx="' + idx + '" data-id="' + escapeHtml(String(o.id)) + '" data-no="' + escapeHtml(o.order_no || '') + '" style="padding:8px 12px;cursor:pointer;border-bottom:1px solid #f0f0f0;font-size:13px;"><strong>' + escapeHtml(o.order_no || '') + '</strong>' + supplier + wh + date + lines + '</div>';
    }).join('');
    dropdown.querySelectorAll('.source-in-order-item').forEach(function(item) {
        item.addEventListener('mousedown', function(event) {
            event.preventDefault();
            const orderObj = sourceInOrderCache[parseInt(this.dataset.idx, 10)] || null;
            pickSourceInOrder(this.dataset.id, this.dataset.no, orderObj);
        });
    });
    const rect = input.getBoundingClientRect();
    dropdown.style.top = (input.offsetTop + input.offsetHeight + 2) + 'px';
    dropdown.style.left = input.offsetLeft + 'px';
    dropdown.style.minWidth = Math.max(rect.width, 340) + 'px';
    dropdown.style.display = 'block';
}

function pickSourceInOrder(id, orderNo, orderObj) {
    ++sourceInOrderSearchSeq;
    clearTimeout(sourceInOrderTimer);
    const input = document.getElementById('sourceInOrderNo');
    const hidden = document.getElementById('sourceInOrderId');
    const dropdown = document.getElementById('sourceInOrderDropdown');
    if (input) input.value = orderNo || '';
    if (hidden) hidden.value = id || '';
    if (dropdown) dropdown.style.display = 'none';
    if (orderObj) {
        applySelectedSourceInOrder(orderObj, { syncHeader: true });
    } else if (id) {
        loadSourceInOrderById(id, { syncHeader: true });
    }
}

function searchSourceInOrders() {
    const input = document.getElementById('sourceInOrderNo');
    const dropdown = document.getElementById('sourceInOrderDropdown');
    if (!input || !dropdown) return;
    const seq = ++sourceInOrderSearchSeq;
    dropdown.style.display = 'none';
    const keyword = (input.value || '').trim();
    const params = new URLSearchParams();
    if (keyword) params.set('search', keyword);
    const supplierInput = document.querySelector('[name="customer"]');
    const supplierName = supplierInput ? supplierInput.value.trim() : '';
    const isCurrent = () => seq === sourceInOrderSearchSeq && document.getElementById('sourceInOrderNo') === input &&
        document.getElementById('sourceInOrderDropdown') === dropdown && (input.value || '').trim() === keyword &&
        (document.querySelector('[name="customer"]')?.value || '').trim() === supplierName;
    // This autocomplete intentionally shows at most 30 matching source documents.
    params.set('limit', '30');
    return WMS.api.getRaw('/api/purchase_in_order/selectable?' + params.toString())
        .then(function(res) {
            if (!isCurrent()) return;
            if (!res || res.status !== 'success' || !Array.isArray(res.orders)) {
                dropdown.style.display = 'none';
                return;
            }
            let orders = res.orders || [];
            // 已选退货供应商时优先展示同一供应商的入库单（不强制，仅排序靠前）
            if (supplierName) {
                orders = orders.slice().sort(function(a, b) {
                    const am = a.supplier_name === supplierName ? 0 : 1;
                    const bm = b.supplier_name === supplierName ? 0 : 1;
                    return am - bm;
                });
            }
            showSourceInOrderDropdown(orders);
        })
        .catch(function(){ if (isCurrent()) dropdown.style.display = 'none'; });
}

function setupSourceInOrderSearch() {
    const input = document.getElementById('sourceInOrderNo');
    const hidden = document.getElementById('sourceInOrderId');
    const dropdown = document.getElementById('sourceInOrderDropdown');
    if (!input || !dropdown) return;
    input.addEventListener('focus', function() { searchSourceInOrders(); });
    input.addEventListener('input', function() {
        ++sourceInOrderSearchSeq;
        dropdown.style.display = 'none';
        // 手工改动单号即视为解除既有 id 绑定（以文本为准，后端按单号解析）
        if (hidden) hidden.value = '';
        if (!this.value.trim()) {
            selectedSourceInOrder = null;
            const panel = document.getElementById('sourceInOrderPanel');
            if (panel) panel.style.display = 'none';
            checkPurchaseReturnHeaderConsistency();
        }
        clearTimeout(sourceInOrderTimer);
        sourceInOrderTimer = setTimeout(searchSourceInOrders, 250);
    });
    input.addEventListener('keydown', function(event) {
        if (event.key === 'Escape') {
            ++sourceInOrderSearchSeq;
            clearTimeout(sourceInOrderTimer);
            dropdown.style.display = 'none';
        }
    });
    ;(globalThis.WmsSheet?.events(document) || document).addEventListener('click', function(event) {
        if (!event.target.closest('#sourceInOrderWrap')) {
            ++sourceInOrderSearchSeq;
            clearTimeout(sourceInOrderTimer);
            dropdown.style.display = 'none';
        }
    });
}

function refreshDepartments(options) {
    const silent = !!(options && options.silent);
    const select = document.querySelector('[name="department_id"]');
    if (!select || select.tagName !== 'SELECT') return;
    const markUnavailable = !!select.hasAttribute?.('data-master-active-only');
    return WMS.selectOptions.refresh({
        url: '/department/api/list', itemsKey: 'departments',
        targets: [{select: select, placeholder: '选填', keepSelected: markUnavailable, markUnavailable: markUnavailable}]
    }).then(function(updated) {
        if (updated) notifyMaterialRefresh('部门列表已更新', 'success', silent);
    }).catch(function(err) { notifyMaterialRefresh('部门刷新失败：' + err.message, 'danger', silent); });
}

// ==================== Excel粘贴导入 ====================
function showPasteModal() {
    if (document.getElementById('pasteModal')) return;
    const modal = document.createElement('div');
    modal.id = 'pasteModal';
    modal.style.cssText = 'position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,0.5);z-index:99999;display:flex;align-items:center;justify-content:center;';
    modal.innerHTML = `
        <div style="background:white;border-radius:8px;padding:24px;width:600px;max-width:90%;max-height:80vh;display:flex;flex-direction:column;">
            <h5 style="margin:0 0 16px 0;font-size:16px;font-weight:600;">Excel粘贴导入</h5>
            <p style="color:#666;font-size:13px;margin:0 0 12px 0;">从 Excel 复制数据后粘贴到下方，可以带模板表头。列顺序为${salesQuantityOnly ? '物料编码、数量。' : '物料编码、数量、单价，单价可留空。'}</p>
            <textarea id="pasteArea" style="flex:1;min-height:200px;border:1px solid #d9d9d9;border-radius:4px;padding:12px;font-size:13px;font-family:monospace;resize:vertical;" placeholder="示例：\nM001    100${salesQuantityOnly ? '' : '    5.50'}"></textarea>
            <div style="margin-top:16px;display:flex;justify-content:flex-end;gap:8px;">
                <button type="button" class="btn btn-secondary" data-order-click="cancel-paste">取消</button>
                <button type="button" class="btn btn-primary" data-order-click="import">确认导入</button>
            </div>
        </div>
    `;
    document.body.appendChild(modal);
    WmsFormAccessibility.openPasteDialog(modal);
}

globalThis.parsePastedData = parsePastedData;
async function parsePastedData() {
    const pasteArea = document.getElementById('pasteArea');
    const button = document.querySelector('#pasteModal button[data-order-click="import"]');
    if (!pasteArea || button?.disabled) return;
    const text = pasteArea.value.trim();
    if (!text) { showToast('请输入数据', 'warning'); return; }
    const warehouseContext = WMS.materialCache.warehouseFromForm();
    if (!warehouseContext || WMS.materialCache.isRefreshing(materials)) {
        showToast('请先选择仓库并等待库存刷新完成，再导入', 'warning'); return;
    }
    const lines = text.split(/\r?\n/).filter(line => line.trim());
    const splitRow = line => (line.includes('\t') ? line.split('\t') : line.split(/\s{2,}/)).map(s => s.trim());
    const headers = ['物料编码', '数量', '单价'];
    const firstRow = splitRow(lines[0]);
    const hasHeader = firstRow.length === headers.length && headers.every((label, index) => label === firstRow[index]) ||
        salesQuantityOnly && firstRow.length === 2 && headers.slice(0, 2).every((label, index) => label === firstRow[index]);
    if (hasHeader && lines.length === 1) {
        showToast('请填写物料明细后再粘贴', 'warning');
        return;
    }
    if (button) button.disabled = true;
    pasteArea.readOnly = true;
    const failedLines = [];
    const failList = [];
    const parsed = [];
    let successCount = 0;
    let writingRows = false;
    let needsManualReview = false;

    const reject = (line, idx, message) => {
        failedLines.push(line);
        failList.push('第' + (idx + 1) + '行：' + message);
    };
    try {
        lines.forEach((line, idx) => {
            if (idx === 0 && hasHeader) return;
            const parts = splitRow(line);
            if (parts.length < 2 || !parts[0]) { reject(line, idx, '请填写物料编码和数量'); return; }
            const code = parts[0];
            const qty = Number(parts[1]);
            const price = !salesQuantityOnly && parts.length >= 3 && parts[2] !== '' ? Number(parts[2]) : null;
            const decimal = /^(?:\d+(?:\.\d{1,2})?|\.\d{1,2})$/;
            if (!decimal.test(parts[1]) || !Number.isFinite(qty) || qty <= 0) {
                reject(line, idx, '数量必须大于0，最多两位小数'); return;
            }
            if (price !== null && (!decimal.test(parts[2]) || !Number.isFinite(price) || price < 0)) {
                reject(line, idx, '单价必须不小于0，最多两位小数'); return;
            }
            parsed.push({line, idx, code, qty, price});
        });
        const missing = [...new Set(parsed.map(entry => entry.code).filter(code => !materials.some(m => m.code === code)))];
        for (let offset = 0; offset < missing.length; offset += 200) {
            const params = new URLSearchParams();
            missing.slice(offset, offset + 200).forEach(code => params.append('code', code));
            params.set('warehouse', warehouseContext);
            if (salesQuantityOnly) params.set('quantity_only', '1');
            const found = await WMS.api.get('/material/api/by_codes?' + params.toString());
            if (!pasteArea.isConnected) return;
            if (warehouseContext !== WMS.materialCache.warehouseFromForm() || WMS.materialCache.isRefreshing(materials)) {
                throw new Error('仓库已变化或库存正在刷新，请核对仓库后重新导入');
            }
            found.forEach(material => {
                if (material && material.code && !materials.some(m => m.code === material.code)) materials.push(material);
            });
        }
        // Cancel may remove the modal while the material lookup is in flight.
        if (!pasteArea.isConnected) return;
        const byCode = new Map(materials.map(material => [material.code, material]));
        const tbody = document.getElementById('materialTableBody');
        const emptyRows = Array.from(tbody?.rows || [])
            .filter(row => !row.querySelector('.material-code').value.trim() && !outboundRowHasDetails(row));
        const table = document.getElementById('materialTable');
        const useFragment = typeof document.createDocumentFragment === 'function' && tbody && typeof tbody.appendChild === 'function';
        const baseRowCount = tbody?.rows?.length || 0;
        const batch = useFragment
            ? { blank: null, fragment: document.createDocumentFragment(), rowCount: baseRowCount }
            : { blank: null };
        const previousSuspend = table?.dataset?.detailSortSuspend;
        if (table?.dataset) table.dataset.detailSortSuspend = '1';
        let createdInFragment = 0;
        const createdRows = [];
        let fastIdx = null;
        let preordered = false;
        const headerContractNo = (document.getElementById('headerContractNo')?.value || '').trim();
        const headerProjectName = (document.getElementById('headerProjectName')?.value || '').trim();
        const matCache = new Map();
        const alignRowToHeader = (targetRow) => {
            const headerRow = table?.tHead?.rows?.[0];
            if (!headerRow?.cells?.length || !targetRow?.cells?.length) return false;
            const headOrder = Array.from(headerRow.cells, th => th.dataset?.columnKey).filter(Boolean);
            const currentKeys = Array.from(targetRow.cells, td => td.dataset?.columnKey);
            const same = headOrder.length === currentKeys.length && headOrder.every((k, i) => k === currentKeys[i]);
            if (!same) {
                const cellByKey = new Map();
                for (let i = 0; i < targetRow.cells.length; i++) {
                    const td = targetRow.cells[i];
                    if (td.dataset?.columnKey) cellByKey.set(td.dataset.columnKey, td);
                }
                const frag = document.createDocumentFragment();
                for (const key of headOrder) {
                    const td = cellByKey.get(key);
                    if (td) { frag.appendChild(td); cellByKey.delete(key); }
                }
                for (const td of cellByKey.values()) frag.appendChild(td);
                targetRow.appendChild(frag);
            }
            for (let i = 0; i < headerRow.cells.length; i++) {
                const th = headerRow.cells[i];
                const td = targetRow.cells[i];
                if (th && td && th.classList.contains('wms-field-column-hidden')) {
                    td.classList.add('wms-field-column-hidden');
                }
            }
            return true;
        };
        const getMatSnap = (material) => {
            let snap = matCache.get(material);
            if (!snap) {
                snap = {
                    code: material.code,
                    brand: material.brand || '',
                    name: material.name || '',
                    spec: material.spec || '',
                    unitName: typeof getMaterialUnit === 'function' ? getMaterialUnit(material) : (material.unit?.name || material.unit || ''),
                    stockStr: typeof formatStock === 'function' ? formatStock(material.stock) : String(material.stock ?? '0.00'),
                    defaultPrice: Number(material.price) || 0,
                };
                matCache.set(material, snap);
            }
            return snap;
        };
        try {
            parsed.forEach(entry => {
                const material = byCode.get(entry.code);
                if (!material) { reject(entry.line, entry.idx, '物料不存在或已停用：' + entry.code); return; }
                writingRows = true;
                const reused = emptyRows[successCount];
                const isFirstNew = !reused && useFragment && !batch.blank;
                const row = reused || addNewRow(true, batch);
                if (isFirstNew && batch.blank) {
                    preordered = alignRowToHeader(batch.blank);
                    if (preordered) alignRowToHeader(row);
                    fastIdx = {};
                    for (let i = 0; i < batch.blank.cells.length; i++) {
                        const k = batch.blank.cells[i].dataset?.columnKey;
                        if (k) fastIdx[k] = i;
                    }
                }
                if (!reused && batch.fragment) {
                    createdInFragment++;
                    createdRows.push(row);
                }
                if (!reused && fastIdx && row.cells?.length) {
                    const snap = getMatSnap(material);
                    const cells = row.cells;
                    const setInitVal = (el, val) => {
                        if (el.setAttribute) el.setAttribute('value', val);
                        else el.value = val;
                    };
                    setInitVal(cells[fastIdx.material_code].firstElementChild.firstElementChild, snap.code);
                    setInitVal(cells[fastIdx.brand].firstElementChild, snap.brand);
                    setInitVal(cells[fastIdx.material_name].firstElementChild, snap.name);
                    setInitVal(cells[fastIdx.spec].firstElementChild, snap.spec);
                    setInitVal(cells[fastIdx.unit].firstElementChild, snap.unitName);
                    setInitVal(cells[fastIdx.stock].firstElementChild, snap.stockStr);
                    const qtyVal = entry.qty;
                    setInitVal(cells[fastIdx.quantity].firstElementChild, String(Number(qtyVal.toFixed(2))));
                    let priceVal = 0;
                    if (!salesQuantityOnly) {
                        priceVal = entry.price === null ? snap.defaultPrice : entry.price;
                        setInitVal(cells[fastIdx.price].firstElementChild, priceVal.toFixed(2));
                    }
                    const amt = window.WMSMoney ? window.WMSMoney.product(qtyVal, priceVal) : (qtyVal * priceVal);
                    setInitVal(cells[fastIdx.amount].firstElementChild, amt.toFixed(2));
                    if (headerContractNo && fastIdx.contract_no !== undefined) {
                        const cIn = cells[fastIdx.contract_no].firstElementChild;
                        setInitVal(cIn, headerContractNo);
                        cIn.dataset.headerSynced = '1';
                    }
                    if (headerProjectName && fastIdx.project_name !== undefined) {
                        const pIn = cells[fastIdx.project_name].firstElementChild;
                        setInitVal(pIn, headerProjectName);
                        pIn.dataset.headerSynced = '1';
                    }
                } else {
                    fillMaterialFields(row, material, { forcePrice: true, deferEntryRow: true });
                    const sourceInput = row.querySelector('.line-source-in-item-id');
                    if (sourceInput) sourceInput.value = '';
                    row.querySelector('.material-qty').value = String(Number(entry.qty.toFixed(2)));
                    if (!salesQuantityOnly) {
                        const price = entry.price === null ? (Number(material.price) || 0) : entry.price;
                        row.querySelector('.material-price').value = price.toFixed(2);
                    }
                    calcAmount(row);
                }
                successCount++;
            });
            if (createdInFragment > 0) {
                if (!isSaleOrder && !isOtherOut && !isPurchaseReturn) {
                    const trailing = addNewRow(true, batch);
                    if (trailing && preordered) alignRowToHeader(trailing);
                }
                if (!failList.length) {
                    document.getElementById('pasteModal')?.remove();
                }
                if (table && preordered) {
                    table._wmsBulkMutating = true;
                }
                tbody.appendChild(batch.fragment);
                if (table && preordered) {
                    Promise.resolve().then(() => { table._wmsBulkMutating = false; });
                }
            }
        } finally {
            if (table?.dataset) {
                if (previousSuspend === undefined) delete table.dataset.detailSortSuspend;
                else table.dataset.detailSortSuspend = previousSuspend;
            }
        }
        if (successCount) {
            if (createdInFragment === 0 && typeof ensureIssueEntryRow === 'function') ensureIssueEntryRow(true);
            if (!preordered) {
                window.outOrderColumnController?.applyOrder();
                if (createdInFragment > 0 && window.WmsFieldSettings?.reconcileTable) {
                    window.WmsFieldSettings.reconcileTable(table);
                }
            }
        }
        calcTotal();
        if (failList.length) {
            pasteArea.value = failedLines.join('\n');
            let result = document.getElementById('pasteImportResult');
            if (!result) {
                result = document.createElement('div');
                result.id = 'pasteImportResult';
                result.style.cssText = 'white-space:pre-line;color:#b42318;max-height:150px;overflow:auto;margin-top:10px;';
                pasteArea.parentNode.appendChild(result);
            }
            result.textContent = '已导入 ' + successCount + ' 行，以下 ' + failList.length + ' 行未导入，修正后可重试：\n' + failList.join('\n');
            showToast('已导入 ' + successCount + ' 行，' + failList.length + ' 行待修正', 'warning');
        } else {
            document.getElementById('pasteModal')?.remove();
            showToast('成功导入 ' + successCount + ' 条记录', 'success');
        }
    } catch (error) {
        const changedWarehouse = error.message === '仓库已变化或库存正在刷新，请核对仓库后重新导入';
        if (writingRows) {
            needsManualReview = true;
            showToast('已尝试写入部分明细。请关闭导入框核对明细，再粘贴确认未导入的行。','warning');
        } else {
            showToast(changedWarehouse ? error.message : '物料查询失败，未导入，请重试。','danger');
        }
    } finally {
        // Pasting into an already present empty row does not create a child
        // list mutation or dispatch a user input event on the main form.
        if (writingRows) WMS.activeDocumentDraft?.scheduleSave?.();
        pasteArea.readOnly = false;
        if (button) button.disabled = needsManualReview;
    }
}

function outboundRowHasDetails(row) {
    return ['.material-qty', '.material-price', '.line-contract-no', '.line-project-name', '.material-remark']
        .some(selector => {
            const input = row.querySelector(selector);
            return input && (input.value.trim() !== '' || input.validity?.badInput);
        });
}

function findEmptyRow() {
    const rows = document.querySelectorAll('#materialTableBody tr');
    for (const row of rows) {
        const code = row.querySelector('.material-code').value.trim();
        if (!code && !outboundRowHasDetails(row)) return row;
    }
    return null;
}

// ==================== 扫码自动填充 ====================
function setupScanAutoFill() {
    ;(globalThis.WmsSheet?.events(document) || document).addEventListener('keydown', function(e) {
        if (e.defaultPrevented) return;
        if (e.isComposing || e.keyCode === 229) return;
        if (e.key === 'Enter' && e.target.classList.contains('material-code')) {
            const input = e.target;
            const code = input.value.trim();
            if (code.length >= 3) {
                const material = materials.find(m => m.code === code);
                if (material) {
                    const row = input.closest('tr');
                    fillMaterialFields(row, material, { forcePrice: true });
                    calcAmount(row);
                    calcTotal();
                    setTimeout(() => row.querySelector('.material-qty').focus(), 50);
                }
            }
        }
    });
}
setupScanAutoFill();

// ==================== 批量修改功能 ====================
// 批量修改：弹窗选择字段、填写值、预览影响行数，确认后再应用。
// R6 同类消费点：与 in_order_add 的同名函数同根因——原实现用串行 prompt，
// 输入非数字时 parseFloat 得 NaN、toFixed(2) 把 "NaN" 静默写进所有已填行，
// 并污染金额与合计；且无法预览改多少行。此处一并修复（出库明细无批次/
// 有效期列，字段集仅 单价 / 数量 / 仓库）。
function batchUpdateField() {
    const existing = document.getElementById('batchUpdateModal');
    if (existing) existing.remove();

    const rows = Array.from(document.querySelectorAll('#materialTableBody tr'))
        .filter(row => (row.querySelector('.material-code')?.value || '').trim());
    if (rows.length === 0) {
        showToast('请先录入至少一条物料明细', 'danger');
        document.querySelector('#materialTableBody .material-code')?.focus?.();
        return;
    }

    const warehouseSelect = document.querySelector('[name="warehouse_id"]');
    const warehouseOptions = warehouseSelect
        ? Array.from(warehouseSelect.options).filter(option => option.value)
        : [];
    if (warehouseOptions.length === 0) {
        showToast('没有可用仓库，请先维护仓库档案', 'danger');
        warehouseSelect?.focus?.();
        return;
    }

    const modal = document.createElement('div');
    modal.id = 'batchUpdateModal';
    modal.style.cssText = 'position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,0.5);z-index:19000;display:flex;align-items:center;justify-content:center;';
    modal.innerHTML = `
        <div style="background:white;border-radius:8px;padding:24px;width:440px;max-width:90%;">
            <h5 style="margin:0 0 16px 0;font-size:16px;font-weight:600;">批量修改</h5>
            <div style="margin-bottom:14px;">
                <label style="display:block;font-size:13px;color:#333;margin-bottom:6px;">修改字段</label>
                <select id="batchUpdateField" class="form-control">
                    ${typeof priceDimensionEnabled === 'undefined' || priceDimensionEnabled ? '<option value="price">单价</option>' : ''}
                    <option value="quantity">数量</option>
                    <option value="warehouse">仓库（整单）</option>
                </select>
            </div>
            <div id="batchUpdateValueWrap" style="margin-bottom:14px;">
                <label style="display:block;font-size:13px;color:#333;margin-bottom:6px;">新值</label>
                <input id="batchUpdateValue" type="number" step="0.01" min="0" class="form-control" autocomplete="off">
                <div id="batchUpdateHint" style="font-size:12px;color:#999;margin-top:6px;"></div>
            </div>
            <div id="batchUpdateWarehouseWrap" style="margin-bottom:14px;display:none;">
                <label style="display:block;font-size:13px;color:#333;margin-bottom:6px;">新仓库</label>
                <select id="batchUpdateWarehouse" class="form-control"></select>
                <div style="font-size:12px;color:#999;margin-top:6px;">仓库为整单属性，将修改单据表头。</div>
            </div>
            <div id="batchUpdatePreview" style="font-size:13px;color:#666;background:#f7f7f7;border-radius:4px;padding:10px;margin-bottom:16px;"></div>
            <div style="display:flex;justify-content:flex-end;gap:8px;">
                <button type="button" class="btn btn-secondary" data-order-click="cancel-batch">取消</button>
                <button type="button" class="btn btn-primary" data-order-click="apply-batch">应用</button>
            </div>
        </div>
    `;
    document.body.appendChild(modal);

    const fieldSelect = document.getElementById('batchUpdateField');
    const valueWrap = document.getElementById('batchUpdateValueWrap');
    const warehouseWrap = document.getElementById('batchUpdateWarehouseWrap');
    const valueInput = document.getElementById('batchUpdateValue');
    const hint = document.getElementById('batchUpdateHint');
    const preview = document.getElementById('batchUpdatePreview');
    const warehouseTarget = document.getElementById('batchUpdateWarehouse');

    warehouseOptions.forEach(option => {
        const opt = document.createElement('option');
        opt.value = option.value;
        opt.textContent = option.textContent;
        warehouseTarget.appendChild(opt);
    });

    const refreshPreview = () => {
        const field = fieldSelect.value;
        if (field === 'warehouse') {
            const name = warehouseTarget.selectedOptions[0]?.textContent || '';
            preview.textContent = `将把单据表头仓库修改为「${name}」。`;
            return;
        }
        const label = field === 'price' ? '单价' : '数量';
        preview.textContent = `将修改 ${rows.length} 行已录入明细的${label}${valueInput.value ? `为「${valueInput.value}」` : ''}。`;
    };

    fieldSelect.addEventListener('change', () => {
        const isWarehouse = fieldSelect.value === 'warehouse';
        valueWrap.style.display = isWarehouse ? 'none' : '';
        warehouseWrap.style.display = isWarehouse ? '' : 'none';
        hint.textContent = fieldSelect.value === 'price'
            ? '请输入不小于 0 的数字，最多两位小数。'
            : '请输入大于 0 的数字，最多两位小数。';
        valueInput.value = '';
        refreshPreview();
    });
    valueInput.addEventListener('input', refreshPreview);
    warehouseTarget.addEventListener('change', refreshPreview);

    fieldSelect.dispatchEvent(new Event('change'));
    setTimeout(() => valueInput.focus(), 100);
}

function applyBatchUpdate() {
    const field = document.getElementById('batchUpdateField').value;
    const valueInput = document.getElementById('batchUpdateValue');
    const raw = valueInput.value.trim();
    const rows = Array.from(document.querySelectorAll('#materialTableBody tr'))
        .filter(row => (row.querySelector('.material-code')?.value || '').trim());

    if (field === 'warehouse') {
        const warehouseTarget = document.getElementById('batchUpdateWarehouse');
        if (!warehouseTarget.value) {
            showToast('请选择仓库', 'danger');
            warehouseTarget.focus();
            return;
        }
        const warehouseSelect = document.querySelector('[name="warehouse_id"]');
        if (warehouseSelect) {
            warehouseSelect.value = warehouseTarget.value;
            warehouseSelect.dispatchEvent(new Event('change', { bubbles: true }));
        }
        document.getElementById('batchUpdateModal').remove();
        showToast('仓库已修改', 'success');
        return;
    }

    if (field !== 'price' && field !== 'quantity') {
        showToast('无效选择', 'danger');
        document.getElementById('batchUpdateField').focus();
        return;
    }
    // 关键修复：非数字输入必须被拒绝，不能把 NaN 写进明细。
    if (raw === '') {
        showToast('请输入新值', 'danger');
        valueInput.focus();
        return;
    }
    const num = Number(raw);
    if (!Number.isFinite(num)) {
        showToast('请输入有效的数字', 'danger');
        valueInput.focus();
        return;
    }
    if (field === 'quantity' && num <= 0) {
        showToast('数量必须大于 0', 'danger');
        valueInput.focus();
        return;
    }
    if (field === 'price' && num < 0) {
        showToast('单价不能小于 0', 'danger');
        valueInput.focus();
        return;
    }

    const selector = field === 'price' ? '.material-price' : '.material-qty';
    if (!/^(?:\d+(?:\.\d{1,2})?|\.\d{1,2})$/.test(raw)) {
        showToast('请输入最多两位小数的有效数字', 'danger');
        valueInput.focus();
        return;
    }
    const fixed = num.toFixed(2);
    let count = 0;
    rows.forEach(row => {
        row.querySelector(selector).value = fixed;
        calcAmount(row);
        count++;
    });
    calcTotal();
    document.getElementById('batchUpdateModal').remove();
    showToast('已修改 ' + count + ' 行', 'success');
}

// 按当前工作区绑定操作，动态选择框仅接受列出的动作。
;(globalThis.WmsSheet?.events(document) || document).addEventListener('click', event => {
    const button = event.target.closest('button[data-order-click]');
    if (!button || button.disabled) return;
    switch (button.dataset.orderClick) {
        case 'insert': return addRowAfterCurrent();
        case 'submit': return submitForm();
        case 'submit-complete': return submitForm(false, true);
        case 'submit-new': return submitForm(true, true);
        case 'paste': return showPasteModal();
        case 'import': return parsePastedData();
        case 'refresh': return refreshMaterials();
        case 'copy': return copyPreviousRow();
        case 'batch': return batchUpdateField();
        case 'apply-batch': return applyBatchUpdate();
        case 'align-source': return alignHeaderToSelectedSource();
        case 'clear-source': return clearSelectedSourceInOrder();
        case 'return-lines': return applySelectedSourceReturnRows();
        case 'cancel-batch': return document.getElementById('batchUpdateModal').remove();
        case 'cancel-paste': return document.getElementById('pasteModal').remove();
    }
});
}
