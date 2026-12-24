/* WMS 表格列宽拖拽与明细表排序/搜索/列显隐增强模块（从 app.js 拆分） */
// 可调整表格
function setupResizableTable(config) {
    config = config || {};
    const table = typeof config.tableSelector === 'string'
        ? document.querySelector(config.tableSelector)
        : config.tableSelector;
    if (!table || (table.dataset.colResizeReady === 'true' && !config.replaceHeaders)) return null;

    const headerCells = Array.from(table.querySelectorAll('thead th'));
    if (!headerCells.length) return null;

    const key = config.storageKey || 'cb_resizable_table_' + (config.tableId || table.id || window.location.pathname);
    const legacyKey = globalThis.wmsPreferenceStorageKey?.(key,table) || key;
    const scope = table.dataset?.wmsLayoutScope;
    const storageKey = scope && globalThis.wmsPreferenceStorageKey
        ? globalThis.wmsPreferenceStorageKey('cb_resizable_table_' + scope, table) : legacyKey;
    const excludedColumns = new Set(config.excludeColumns || []);
    const minWidth = config.minWidth || 60;
    const enableColumnReorder = config.enableColumnReorder !== false;
    let state = { widths: {}, columnOrder: [] };

    try {
        let raw = localStorage.getItem(storageKey);
        if (raw === null && storageKey !== legacyKey) raw = localStorage.getItem(legacyKey);
        const saved = JSON.parse(raw || '{}');
        state = { widths: {}, columnOrder: [], ...saved };
    } catch (error) {
        state = { widths: {}, columnOrder: [] };
    }

    const persistState = function() {
        localStorage.setItem(storageKey, JSON.stringify(state));
    };

    const columns = headerCells.map(function(th, index) {
        const key = th.dataset.columnKey || th.dataset.col || th.textContent.trim() || 'column_' + index;
        th.dataset.columnKey = key;
        return { index: index, key: key, th: th, excluded: excludedColumns.has(key) };
    });
    rememberWmsColumnDefaults(table, headerCells);

    const getColumnMinWidth = function(column) {
        const th = column && column.th;
        const key = String((column && column.key) || '').trim();
        if (th && th.classList.contains('action-col')) return 92;
        if (th && th.classList.contains('row-num')) return 42;
        if (/^(操作|动作|Action)$/i.test(key)) return 92;
        if (/^(序号|行号|#)$/i.test(key)) return 42;
        return minWidth;
    };

    const applyColumnOrder = function() {
        if (!state.columnOrder || state.columnOrder.length === 0) return;
        const theadRow = table.querySelector('thead tr');
        if (!theadRow) return;
        const ths = Array.from(theadRow.querySelectorAll('th'));
        const ordered = [];
        const remaining = [];
        state.columnOrder.forEach(function(key) {
            const th = ths.find(function(t) { return t.dataset.columnKey === key; });
            if (th) ordered.push(th);
        });
        ths.forEach(function(th) {
            if (ordered.indexOf(th) === -1) remaining.push(th);
        });
        const finalOrder = ordered.concat(remaining);
        const frag = document.createDocumentFragment();
        finalOrder.forEach(function(th) { frag.appendChild(th); });
        theadRow.appendChild(frag);
        const rows = table.querySelectorAll('tbody tr');
        const rowFrags = [];
        rows.forEach(function(row) {
            const cells = Array.from(row.querySelectorAll('td'));
            const cellMap = {};
            finalOrder.forEach(function(th, idx) {
                const key = th.dataset.columnKey;
                if (cells[idx]) cellMap[key] = cells[idx];
            });
            const rowFrag = document.createDocumentFragment();
            finalOrder.forEach(function(th) {
                const key = th.dataset.columnKey;
                if (cellMap[key]) rowFrag.appendChild(cellMap[key]);
            });
            rowFrags.push({ row: row, frag: rowFrag });
        });
        rowFrags.forEach(function(item) { item.row.appendChild(item.frag); });
    };

    // BUG-2026-08-19-002: 列宽按当前表头顺序(data-column-key)应用，并跳过被字段设置隐藏的列；
    // colgroup 每次按当前可见表头重建，避免字段设置重排/隐藏后 col 索引错位导致部分列拖不动。
    const applyWidths = function() {
        const theadRow = table.querySelector('thead tr');
        if (!theadRow) return;
        const ths = Array.from(theadRow.querySelectorAll('th')).filter(function(th) {
            return !th.classList.contains('wms-field-column-hidden');
        });
        let colgroup = table.querySelector('colgroup');
        if (!colgroup) {
            colgroup = document.createElement('colgroup');
            table.insertBefore(colgroup, table.firstChild);
        }
        while (colgroup.children.length > ths.length) colgroup.removeChild(colgroup.lastChild);
        while (colgroup.children.length < ths.length) colgroup.appendChild(document.createElement('col'));
        const cols = Array.from(colgroup.children);
        ths.forEach(function(th, index) {
            const key = th.dataset.columnKey;
            const column = columns.find(function(item) { return item.key === key; });
            const columnMinWidth = column ? getColumnMinWidth(column) : minWidth;
            let width = state.widths && state.widths[key];
            if (width && width < columnMinWidth) {
                width = columnMinWidth;
                state.widths[key] = width;
            }
            const col = cols[index];
            // 月报含金额时按标题留足列宽，允许横向滚动，优先保留用户拖动后的宽度。
            if (!width && table.classList.contains('monthly-stock-table')) {
                width = Math.max(104, (th.dataset.defaultLabel || '').length * 14 + 42);
            }
            // Default widths only. Dragging a column keeps the operator's saved width.
            if (!width && ['purchaseRequestTable', 'purchaseOrderTable', 'inOrderTable', 'outOrderTable'].includes(table.id)) {
                const field = th.dataset.sortable || key;
                if (field === 'actions' || key === '操作') width = table.id === 'purchaseOrderTable' ? 136 : 150;
                else if (field === 'order_no' || field === 'request_no') width = 140;
                else if (field === 'date' || field === 'expected_date') width = 114;
                else if (field === 'row_no' || key === '序号') width = 48;
                else if (field === 'chk' || th.querySelector('input[type="checkbox"]')) width = 64;
                else width = 100;
            }
            if (width) {
                col.style.width = width + 'px';
                th.style.width = width + 'px';
            } else {
                col.style.width = '';
                th.style.width = '';
            }
            th.style.minWidth = columnMinWidth + 'px';
            col.style.minWidth = columnMinWidth + 'px';
        });
    };

    table.classList.add('cb-resizable-table');
    table.dataset.colResizeReady = 'true';
    table.style.setProperty('table-layout', 'fixed', 'important');

    // 列拖拽重排
    let dragColumn = null;
    let dragOverColumn = null;

    if (enableColumnReorder) {
        headerCells.forEach(function(th) {
            if (th.querySelector(':scope > .cb-col-resizer')) return;
            const key = th.dataset.columnKey;
            if (excludedColumns.has(key)) return;

            th.setAttribute('draggable', 'true');
            th.style.cursor = 'grab';

            th.addEventListener('dragstart', function(e) {
                dragColumn = this;
                this.style.opacity = '0.5';
                e.dataTransfer.effectAllowed = 'move';
                e.dataTransfer.setData('text/plain', key);
            });

            th.addEventListener('dragend', function() {
                this.style.opacity = '1';
                dragColumn = null;
                dragOverColumn = null;
                document.querySelectorAll('.cb-col-drag-over').forEach(function(el) { el.classList.remove('cb-col-drag-over'); });
            });

            th.addEventListener('dragover', function(e) {
                e.preventDefault();
                e.dataTransfer.dropEffect = 'move';
                if (dragColumn && dragColumn !== this) {
                    document.querySelectorAll('.cb-col-drag-over').forEach(function(el) { el.classList.remove('cb-col-drag-over'); });
                    this.classList.add('cb-col-drag-over');
                    dragOverColumn = this;
                }
            });

            th.addEventListener('dragleave', function() {
                this.classList.remove('cb-col-drag-over');
            });

            th.addEventListener('drop', function(e) {
                e.preventDefault();
                this.classList.remove('cb-col-drag-over');
                if (!dragColumn || dragColumn === this) return;

                const theadRow = table.querySelector('thead tr');
                const allThs = Array.from(theadRow.querySelectorAll('th'));
                const fromIndex = allThs.indexOf(dragColumn);
                const toIndex = allThs.indexOf(this);

                if (fromIndex < toIndex) {
                    theadRow.insertBefore(dragColumn, this.nextSibling);
                } else {
                    theadRow.insertBefore(dragColumn, this);
                }

                const rows = Array.from(table.querySelectorAll('tbody tr'));
                rows.forEach(function(row) {
                    const cells = Array.from(row.querySelectorAll('td'));
                    if (cells[fromIndex] && cells[toIndex]) {
                        const dragCell = cells[fromIndex];
                        const targetCell = cells[toIndex];
                        if (fromIndex < toIndex) {
                            row.insertBefore(dragCell, targetCell.nextSibling);
                        } else {
                            row.insertBefore(dragCell, targetCell);
                        }
                    }
                });

                if (!scope || !globalThis.WmsFieldSettings?.saveListOrder?.(table)) {
                    state.columnOrder = Array.from(theadRow.querySelectorAll('th')).map(function(th) { return th.dataset.columnKey; });
                    persistState();
                }
            });
        });
    }

    // 添加拖拽样式
    if (!document.getElementById('cb-col-drag-style')) {
        const style = document.createElement('style');
        style.id = 'cb-col-drag-style';
        style.textContent =
            '.cb-resizable-table th[draggable="true"] { cursor: grab !important; position: relative; user-select: none; }' +
            '.cb-resizable-table th[draggable="true"]:hover { background: #e9ecef !important; }' +
            '.cb-resizable-table th[draggable="true"]:active { cursor: grabbing !important; }' +
            '.cb-resizable-table th[draggable="true"]::before { content: "\\2807"; position: absolute; right: 4px; top: 50%; transform: translateY(-50%); color: #adb5bd; font-size: 14px; pointer-events: none; opacity: 0; transition: opacity 0.2s; }' +
            '.cb-resizable-table th[draggable="true"]:hover::before { opacity: 1; }' +
            '.cb-col-drag-over { border-left: 3px solid #0d6efd !important; position: relative; }' +
            '.cb-col-drag-over::after { content: ""; position: absolute; left: -3px; top: 0; bottom: 0; width: 3px; background: #0d6efd; }';
        document.head.appendChild(style);
    }

    if (enableColumnReorder && Array.isArray(state.columnOrder) && state.columnOrder.length > 0) {
        if (scope && globalThis.WmsFieldSettings) {
            // 旧拖动顺序只作后备，由栏目控制器按字段键同时排列头、身。
            table._wmsLegacyColumnOrder = [...new Set(state.columnOrder)];
            if (table._wmsFieldSettingsController) globalThis.WmsFieldSettings.reconcile(table);
        } else {
            applyColumnOrder();
        }
    }

    columns.forEach(function(column) {
        if (column.excluded) return;
        if (column.th.querySelector(':scope > .cb-col-resizer')) return;

        const resizer = document.createElement('span');
        resizer.className = 'cb-col-resizer';
        column.th.appendChild(resizer);

        resizer.addEventListener('mousedown', function(event) {
            event.preventDefault();
            event.stopPropagation();
            const startX = event.clientX;
            const startWidth = column.th.getBoundingClientRect().width;
            document.body.classList.add('cb-col-resize-active');

            const onMouseMove = function(moveEvent) {
                const nextWidth = Math.max(getColumnMinWidth(column), startWidth + moveEvent.clientX - startX);
                state.widths = state.widths || {};
                state.widths[column.key] = Math.round(nextWidth);
                applyWidths();
            };

            const onMouseUp = function() {
                document.body.classList.remove('cb-col-resize-active');
                persistState();
                document.removeEventListener('mousemove', onMouseMove);
                document.removeEventListener('mouseup', onMouseUp);
            };

            document.addEventListener('mousemove', onMouseMove);
            document.addEventListener('mouseup', onMouseUp);
        });
    });

    // BUG-2026-08-19-002: 字段设置重排/隐藏表头后重建 colgroup 与列宽，避免 col 索引错位。
    if (table.tHead && typeof MutationObserver !== 'undefined') {
        // 报表每次查询都会替换所有 th，解除旧监听，避免保留旧表头和过期列宽。
        table._wmsWidthObserver?.disconnect();
        table._wmsWidthObserver = new MutationObserver(function() { applyWidths(); });
        table._wmsWidthObserver.observe(table.tHead, {
            childList: true, subtree: true, attributes: true, attributeFilter: ['class']
        });
    }

    applyWidths();
    return {
        applyWidths: applyWidths,
        reset: function() {
            state = { widths: {}, columnOrder: [] };
            persistState();
            applyWidths();
        }
    };
}

// 明细表增强
function setupDetailTable(config) {
    config = config || {};
    const defaultState = {
        search: '',
        sortKey: '',
        sortDirection: 'asc',
        hiddenColumns: [],
        widths: {}
    };

    let state = Object.assign({}, defaultState);
    try {
        state = Object.assign({}, defaultState, JSON.parse(localStorage.getItem(config.storageKey) || '{}'));
    } catch (error) {
        state = Object.assign({}, defaultState);
    }

    const persistState = function() {
        localStorage.setItem(config.storageKey, JSON.stringify(state));
    };

    const table = typeof config.tableSelector === 'string'
        ? document.querySelector(config.tableSelector)
        : config.tableSelector;
    if (!table) return null;

    table.classList.add('cb-detail-table-enhanced');
    table.dataset.enhanced = 'true';

    const headerCells = Array.from(table.querySelectorAll('thead th'));
    const tbody = table.querySelector('tbody');
    if (!tbody) return null;
    const allRows = Array.from(tbody.querySelectorAll('tr'));
    const staticRows = allRows.filter(function(row) { return row.dataset.static === 'true'; });
    const dataRows = allRows.filter(function(row) { return row.dataset.static !== 'true'; });

    const wrapper = table.closest('.table-responsive, .table-responsive-wrapper') || table.parentElement;
    const hostCard = table.closest('.card');
    if (!wrapper || !hostCard) return null;

    const excludedColumns = new Set(config.excludeColumns || []);
    const sortableColumns = config.sortableColumns || [];
    const searchableColumns = config.searchableColumns || [];
    const columnLabels = config.columnLabels || {};

    const toolbar = document.createElement('div');
    toolbar.className = 'cb-detail-toolbar';
    toolbar.innerHTML =
        '<div class="cb-detail-toolbar-left">' +
        '<div class="input-group input-group-sm cb-detail-search">' +
        '<span class="input-group-text"><i class="bi bi-search"></i></span>' +
        '<input type="text" class="form-control" placeholder="搜索明细字段内容">' +
        '</div><span class="cb-detail-count"></span></div>' +
        '<div class="cb-detail-toolbar-right">' +
        '<div class="position-relative">' +
        '<button type="button" class="btn btn-sm btn-outline-secondary cb-column-toggle-btn">' +
        '<i class="bi bi-layout-three-columns"></i> 自定义字段</button>' +
        '<div class="cb-column-panel"><div class="cb-column-panel-title">选择显示字段</div>' +
        '<div class="cb-column-options"></div></div></div>' +
        '<button type="button" class="btn btn-sm btn-outline-secondary cb-reset-table-btn">' +
        '<i class="bi bi-arrow-counterclockwise"></i> 重置</button></div>';

    hostCard.insertBefore(toolbar, wrapper);

    const searchInput = toolbar.querySelector('.cb-detail-search input');
    const countNode = toolbar.querySelector('.cb-detail-count');
    const columnBtn = toolbar.querySelector('.cb-column-toggle-btn');
    const columnPanel = toolbar.querySelector('.cb-column-panel');
    const columnOptionsNode = toolbar.querySelector('.cb-column-options');
    const resetBtn = toolbar.querySelector('.cb-reset-table-btn');

    const columns = headerCells.map(function(th, index) {
        const key = th.dataset.columnKey || th.dataset.col || th.textContent.trim() || 'column_' + index;
        th.dataset.columnKey = key;
        return {
            index: index,
            key: key,
            label: columnLabels[key] || th.textContent.trim() || '字段' + (index + 1),
            th: th,
            excluded: excludedColumns.has(key)
        };
    });

    const getCellText = function(row, columnIndex) {
        const cell = row.children[columnIndex];
        return cell ? cell.textContent.trim() : '';
    };

    const normalizeForCompare = function(value) {
        if (value == null) return '';
        return String(value).replace(/[¥,]/g, '').trim();
    };

    const compareValues = function(a, b) {
        const normalizedA = normalizeForCompare(a);
        const normalizedB = normalizeForCompare(b);
        const numA = parseFloat(normalizedA);
        const numB = parseFloat(normalizedB);
        if (!Number.isNaN(numA) && !Number.isNaN(numB)) {
            return numA - numB;
        }
        return normalizedA.localeCompare(normalizedB, 'zh-CN');
    };

    const updateCount = function() {
        const visibleRows = dataRows.filter(function(row) { return !row.classList.contains('cb-row-hidden'); }).length;
        countNode.textContent = '已显示 ' + visibleRows + ' / ' + dataRows.length + ' 条明细';
    };

    const applyColumnVisibility = function() {
        const hidden = new Set(state.hiddenColumns || []);
        columns.forEach(function(column) {
            const hiddenColumn = hidden.has(column.key);
            if (column.excluded) return;
            column.th.classList.toggle('cb-detail-hidden', hiddenColumn);
            Array.from(table.querySelectorAll('tr')).forEach(function(row) {
                const cell = row.children[column.index];
                if (cell) {
                    cell.classList.toggle('cb-detail-hidden', hiddenColumn);
                }
            });
        });
    };

    const filterRows = function() {
        const keyword = (state.search || '').trim().toLowerCase();
        dataRows.forEach(function(row) {
            const rowText = searchableColumns.length
                ? searchableColumns.map(function(key) {
                    const column = columns.find(function(item) { return item.key === key; });
                    return column ? getCellText(row, column.index) : '';
                }).join(' ')
                : row.textContent;
            const matched = !keyword || rowText.toLowerCase().includes(keyword);
            row.classList.toggle('cb-row-hidden', !matched);
        });
        updateCount();
    };

    const applySortIndicators = function() {
        columns.forEach(function(column) {
            column.th.classList.remove('sorted-asc', 'sorted-desc', 'cb-detail-sortable');
            const existingIndicator = column.th.querySelector('.cb-sort-indicator');
            if (existingIndicator) existingIndicator.remove();
            if (sortableColumns.indexOf(column.key) !== -1) {
                column.th.classList.add('cb-detail-sortable');
                const indicator = document.createElement('span');
                indicator.className = 'cb-sort-indicator';
                indicator.innerHTML = '<i class="bi bi-arrow-down-up"></i>';
                column.th.appendChild(indicator);
                if (state.sortKey === column.key) {
                    column.th.classList.add(state.sortDirection === 'asc' ? 'sorted-asc' : 'sorted-desc');
                    indicator.innerHTML = state.sortDirection === 'asc'
                        ? '<i class="bi bi-sort-down"></i>'
                        : '<i class="bi bi-sort-up"></i>';
                }
            }
        });
    };

    const sortRows = function() {
        if (!state.sortKey) return;
        const targetColumn = columns.find(function(column) { return column.key === state.sortKey; });
        if (!targetColumn) return;
        dataRows.sort(function(rowA, rowB) {
            const result = compareValues(getCellText(rowA, targetColumn.index), getCellText(rowB, targetColumn.index));
            return state.sortDirection === 'asc' ? result : -result;
        });
        const anchorRow = staticRows.length ? staticRows[0] : null;
        dataRows.forEach(function(row) { tbody.insertBefore(row, anchorRow); });
    };

    const buildColumnOptions = function() {
        columnOptionsNode.innerHTML = '';
        columns.filter(function(column) { return !column.excluded; }).forEach(function(column) {
            const option = document.createElement('label');
            option.className = 'cb-column-option';
            if (typeof renderDetailColumnOptionHtml === 'function') {
                renderDetailColumnOptionHtml(option, column);
            } else {
                option.innerHTML = '<input type="checkbox" class="form-check-input" data-column-key="' + escapeHtml(column.key) + '"><span>' + escapeHtml(column.label) + '</span>';
            }
            const checkbox = option.querySelector('input');
            checkbox.checked = (state.hiddenColumns || []).indexOf(column.key) === -1;
            checkbox.addEventListener('change', function() {
                if (!this.checked) {
                    state.hiddenColumns = Array.from(new Set((state.hiddenColumns || []).concat(column.key)));
                } else {
                    state.hiddenColumns = (state.hiddenColumns || []).filter(function(key) { return key !== column.key; });
                }
                persistState();
                applyColumnVisibility();
            });
            columnOptionsNode.appendChild(option);
        });
    };

    const rerender = function() {
        sortRows();
        filterRows();
        applySortIndicators();
        applyColumnVisibility();
    };

    searchInput.value = state.search || '';
    searchInput.addEventListener('input', function() {
        state.search = this.value;
        persistState();
        filterRows();
    });

    columnBtn.addEventListener('click', function(event) {
        event.stopPropagation();
        columnPanel.classList.toggle('show');
    });

    if (setupDetailTable._columnPanelClickHandler) {
        document.removeEventListener('click', setupDetailTable._columnPanelClickHandler);
    }
    setupDetailTable._columnPanelClickHandler = function(event) {
        if (!columnPanel.contains(event.target) && !columnBtn.contains(event.target)) {
            columnPanel.classList.remove('show');
        }
    };
    document.addEventListener('click', setupDetailTable._columnPanelClickHandler);

    resetBtn.addEventListener('click', function() {
        state = Object.assign({}, defaultState);
        persistState();
        searchInput.value = '';
        buildColumnOptions();
        rerender();
        showToast('明细表设置已重置', 'success', 1800);
    });

    columns.forEach(function(column) {
        if (sortableColumns.indexOf(column.key) !== -1) {
            column.th.addEventListener('click', function(event) {
                if (event.target.closest('.cb-col-resizer')) return;
                state.sortDirection = state.sortKey === column.key && state.sortDirection === 'asc' ? 'desc' : 'asc';
                state.sortKey = column.key;
                persistState();
                rerender();
            });
        }
    });

    buildColumnOptions();
    rerender();
    return { rerender: rerender };
}

// Saved document details sort existing row nodes so controls keep their item IDs.
function setupDetailRowSorting(table) {
    if (!table || table.dataset.detailSortReady || !table.tHead || !table.tBodies.length) return;
    table.dataset.detailSortReady = '1';
    const body = table.tBodies[0];
    const headers = Array.from(table.tHead.rows[table.tHead.rows.length - 1].cells);
    const excluded = new Set(['seq', 'row_no', 'chk', 'selection', 'action', 'actions', 'label']);
    const numberLabels = new Set(['数量', '当前库存', '系统库存', '实际库存', '差异', '调整数量', '用量',
        '冻结账面', '本行实盘', '物料实盘合计', '物料净差异',
        '单价', '金额', '成本', '期初余额', '采购数量', '已下推', '已入库', '申请数量', '已采购',
        '已出库', '未出库', '本次出库', '未税单价', '未税金额', '税率', '税额', '含税单价', '含税金额',
        '待入库', '未下推', '本次入库', '本次下推', '预估单价', '预估金额', '已发数量', '已收数量',
        '订单数量', '已出数量', '未出数量', '已出库数量', '未出库数量', '已发货', '未发货',
        '收货数量', '报废数量', '税率(%)']);
    const collator = new Intl.Collator('zh-CN', {numeric: true, sensitivity: 'base'});
    let active = null, direction = 1, dragging = false;
    const keyOf = header => header.dataset.columnKey || header.dataset.col;
    const numberHeader = headers.find(header => ['seq', 'row_no'].includes(keyOf(header)) ||
        ['序', '序号'].includes(header.textContent.trim()));
    const dataRows = () => Array.from(body.rows).filter(row =>
        row.cells.length === headers.length && !row.classList.contains('total-row') &&
        Array.from(row.cells).every(cell => cell.colSpan <= 1));

    function cellFor(row, header) {
        const key = keyOf(header);
        return (key && Array.from(row.cells).find(cell => cell.dataset.columnKey === key)) ||
            row.cells[Array.from(header.parentNode.cells).indexOf(header)];
    }
    function value(row, header) {
        const cell = cellFor(row, header);
        if (!cell) return null;
        const control = cell.querySelector('input:not([type="hidden"]):not([type="checkbox"]),select,textarea');
        const raw = String(control ? control.value : (cell.dataset.value ?? cell.textContent)).trim();
        if (!raw || raw === '-') return null;
        if (header.dataset.detailSortType !== 'number') return raw;
        const number = Number(raw.replace(/[¥￥,%\s]/g, ''));
        return Number.isFinite(number) ? number : null;
    }
    function applySort() {
        if (!active || table.dataset.detailSortSuspend === '1') return;
        const rows = dataRows(), original = new Map(rows.map((row, index) => [row, index]));
        const sorted = rows.slice().sort(function(left, right) {
            const a = value(left, active), b = value(right, active);
            if (a === null || b === null) return a === b ? original.get(left) - original.get(right) : (a === null ? 1 : -1);
            const compared = active.dataset.detailSortType === 'number' ? a - b : collator.compare(a, b);
            return direction * compared || original.get(left) - original.get(right);
        });
        // Leave merged summaries and empty-state rows outside the sortable set.
        if (sorted.some((row, index) => row !== rows[index])) {
            const anchor = rows.length ? rows[rows.length - 1].nextSibling : null;
            sorted.forEach(row => body.insertBefore(row, anchor));
        }
        sorted.forEach(function(row, index) {
            const number = row.querySelector('.row-num,.row-no') || (numberHeader && cellFor(row, numberHeader));
            if (number && !number.querySelector('input,button')) number.textContent = String(index + 1);
        });
    }
    function activate(header) {
        direction = active === header ? -direction : 1;
        active = header;
        applySort();
        headers.forEach(function(th) {
            const indicator = th.querySelector('.cb-sort-indicator');
            if (!indicator) return;
            th.setAttribute('aria-sort', th === active ? (direction === 1 ? 'ascending' : 'descending') : 'none');
            indicator.textContent = th === active ? (direction === 1 ? ' ↑' : ' ↓') : ' ↕';
        });
    }
    headers.forEach(function(header) {
        const label = (header.dataset.defaultLabel || header.textContent).trim();
        if (excluded.has(keyOf(header)) || ['序', '序号', '操作', '标签', '选择'].includes(label) || header.querySelector('input,button')) return;
        if (numberLabels.has(label)) header.dataset.detailSortType = 'number';
        if (!header.dataset.defaultLabel) header.dataset.defaultLabel = label;
        header.style.cursor = 'pointer';
        header.classList.add('cb-detail-sortable');
        header.tabIndex = 0;
        header.setAttribute('aria-sort', 'none');
        const indicator = document.createElement('span');
        indicator.className = 'cb-sort-indicator';
        indicator.setAttribute('aria-hidden', 'true');
        indicator.textContent = ' ↕';
        header.appendChild(indicator);
        header.addEventListener('click', function(event) {
            if (dragging || event.defaultPrevented || event.target.closest('a,button,input,select,textarea,.resize-handle,.cb-col-resizer,.col-resize,.wms-fill-down-btn')) return;
            activate(header);
        });
        header.addEventListener('keydown', function(event) {
            if (event.target === header && (event.key === 'Enter' || event.key === ' ')) {
                event.preventDefault();
                activate(header);
            }
        });
    });
    table.addEventListener('dragstart', function() { dragging = true; });
    table.addEventListener('dragend', function() { setTimeout(function() { dragging = false; }, 0); });
    // Re-rendered grids (including opening stock) keep their original data-index.
    new MutationObserver(applySort).observe(body, {childList: true});
}
