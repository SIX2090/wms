/**
 * 销售订单新增/编辑共用前端模块（列宽列序控制、DocumentGrid 剪贴板与行操作、草稿防丢）。
 * 由 sales_order_add.html 与 sales_order_edit.html 共同加载，消除双表单配置漂移，
 * 并通过 WmsSheet 生命周期在翻单卸载时统一释放实例与监听。
 */
(function(global) {
    'use strict';

    var SALES_GRID_COLUMNS = [
        { key: 'material_code', label: '物料编码', headerAliases: ['编码', '料号'] },
        { key: 'material_name', label: '物料名称', readonly: true },
        { key: 'spec', label: '规格', readonly: true },
        { key: 'unit', label: '单位', readonly: true },
        { key: 'quantity', label: '数量', type: 'number', numberRule: 'positive', allowFormula: true },
        { key: 'price', label: '含税单价', type: 'number', numberRule: 'optional_nonnegative', allowFormula: true, headerAliases: ['单价'] },
        { key: 'tax_rate', label: '税率', type: 'tax_rate' },
        { key: 'untaxed', label: '未税金额', readonly: true },
        { key: 'tax', label: '税额', readonly: true },
        { key: 'included', label: '含税金额', readonly: true, headerAliases: ['金额'] },
        { key: 'batch_no', label: '批次号', maxLength: 100, allowSeries: true },
        { key: 'serial_no', label: '序列号', maxLength: 100, allowSeries: true },
        { key: 'contract_no', label: '合同编号', maxLength: 50 },
        { key: 'project_name', label: '工程名称', maxLength: 200 },
        { key: 'line_delivery', label: '行交期', type: 'date', headerAliases: ['交期', '明细交期'] },
        { key: 'remark', label: '备注', maxLength: 500 }
    ];

    var SALES_COLUMN_MIN_WIDTHS = {
        row_no: 42,
        actions: 92,
        material_code: 120,
        material_name: 140,
        spec: 80,
        unit: 60,
        quantity: 80,
        price: 80,
        tax_rate: 70,
        untaxed: 90,
        tax: 90,
        included: 90,
        batch_no: 100,
        serial_no: 120,
        contract_no: 120,
        project_name: 140,
        line_delivery: 120,
        remark: 120
    };

    function applyPriceVisibility() {
        var table = global.document && global.document.getElementById('materialTable');
        if (!table || table.dataset.prices !== '0') return;
        var priceKeys = ['price', 'tax_rate', 'untaxed', 'tax', 'included'];
        var styleId = 'wms-sales-order-unpriced-style';
        if (!global.document.getElementById(styleId) && global.document.head) {
            var style = global.document.createElement('style');
            style.id = styleId;
            style.textContent = priceKeys.map(function(k) {
                return '#materialTable[data-prices="0"] [data-column-key="' + k + '"]';
            }).join(', ') + ' { display:none !important; }';
            global.document.head.appendChild(style);
        }
    }

    function attachColumnControls() {
        applyPriceVisibility();
        if (typeof global.setupDynamicDetailColumnControls !== 'function') return null;
        global.salesOrderColumnController = global.setupDynamicDetailColumnControls({
            tableSelector: '#materialTable',
            orderKey: 'sales_order_col_order_v1',
            widthKey: 'sales_order_col_widths_v1',
            lockedColumns: ['row_no', 'actions'],
            minWidths: Object.assign({}, SALES_COLUMN_MIN_WIDTHS)
        });
        return global.salesOrderColumnController;
    }

    function buildRowActions(opts) {
        var body = opts.body;
        return {
            add: function() {
                var newRow = opts.addRow();
                var codeInput = newRow && newRow.querySelector('.material-code');
                if (codeInput) codeInput.focus();
            },
            insert: function(row) {
                var newRow = opts.addRow();
                if (row && body.contains(row)) body.insertBefore(newRow, row);
                opts.renumber();
                opts.recalc();
                var codeInput = newRow && newRow.querySelector('.material-code');
                if (codeInput) codeInput.focus();
            },
            copy: opts.copyRow || function(row) {
                var newRow = opts.addRow(row || null);
                if (row && row.nextElementSibling && body.contains(row.nextElementSibling)) {
                    body.insertBefore(newRow, row.nextElementSibling);
                }
                opts.renumber();
                opts.recalc();
                var qtyInput = newRow && newRow.querySelector('.qty');
                if (qtyInput) { qtyInput.focus(); qtyInput.select(); }
            },
            remove: function(row) {
                if (body.querySelectorAll('tr').length <= 1) {
                    if (typeof global.showToast === 'function') global.showToast('至少保留一行', 'warning');
                    return;
                }
                if (row) row.remove();
                opts.renumber();
                opts.recalc();
            }
        };
    }

    function buildGridOptions(opts) {
        var lookup = global.WMS.DocumentGrid.createMaterialLookup({
            materials: opts.materials || [],
            requireWarehouse: false
        });
        var gridOptions = {
            table: 'materialTable',
            bodyId: 'materialTableBody',
            columns: SALES_GRID_COLUMNS.map(function(col) { return Object.assign({}, col); }),
            createRow: function() { return opts.addRow(); },
            renumberRows: opts.renumber,
            recalcRow: opts.recalcRow,
            recalcTotal: opts.recalc,
            beforeMaterialLookup: lookup.beforeMaterialLookup,
            captureContext: lookup.captureContext,
            contextUnchanged: lookup.contextUnchanged,
            lookupMaterials: lookup.lookupMaterials,
            fillMaterial: function(row, mat) {
                row.querySelector('.material-code').value = mat.code || '';
                opts.fillRow(row, mat);
                if (opts.rememberRecent) opts.rememberRecent(mat.code);
            },
            clearMaterial: function(row) {
                row.querySelector('.material-code').value = '';
                opts.fillRow(row, null);
            },
            restoreMaterialCode: opts.restoreMaterialCode || function(row, code) {
                row.querySelector('.material-code').value = code || '';
                opts.fillRow(row, code ? opts.findMaterial(code) : null);
            },
            rowActions: opts.rowActions || buildRowActions(opts)
        };
        if (opts.captureRowMeta) gridOptions.captureRowMeta = opts.captureRowMeta;
        if (opts.restoreRowMeta) gridOptions.restoreRowMeta = opts.restoreRowMeta;
        return gridOptions;
    }

    function attachDocumentGrid(opts) {
        if (!global.WMS || !global.WMS.DocumentGrid) return null;
        global.salesOrderDocumentGrid = global.WMS.DocumentGrid.attach(buildGridOptions(opts));
        return global.salesOrderDocumentGrid;
    }

    function buildDraftOptions(opts) {
        var draftOptions = {
            scope: opts.scope,
            form: opts.form || 'addForm',
            bodyId: opts.bodyId || 'materialTableBody',
            createRow: opts.createRow || function() { return opts.addRow(); },
            renumberRows: opts.renumberRows || opts.renumber,
            recalcRow: opts.recalcRow,
            recalcTotal: opts.recalcTotal || opts.recalc,
            restoreMaterialCode: opts.restoreMaterialCode || function(row, code) {
                row.querySelector('.material-code').value = code || '';
                opts.fillRow(row, code ? opts.findMaterial(code) : null);
            }
        };
        if (opts.captureRowMeta) draftOptions.captureRowMeta = opts.captureRowMeta;
        if (opts.restoreRowMeta) draftOptions.restoreRowMeta = opts.restoreRowMeta;
        return draftOptions;
    }

    function attachDocumentDraft(opts) {
        if (!global.WMS || !global.WMS.DocumentDraft) return null;
        var guard = global.WMS.DocumentDraft.attach(buildDraftOptions(opts));
        if (opts.guardKey === 'salesOrderDraftGuard') global.salesOrderDraftGuard = guard;
        else if (opts.guardKey === 'salesOrderEditDraftGuard') global.salesOrderEditDraftGuard = guard;
        return guard;
    }

    // 兼容原七列（最后一列备注），完整十列追加合同、工程、行交期、备注。
    async function pasteLines(text, options) {
        var {body, findMaterial, addRow, fillRow, unitName, defaultTaxRate, recalc, renumber} = options;
        var status = document.getElementById('entryStatus');
        var changes = [], missing = [], records = [];
        var lines = String(text || '').split(/\r?\n/);
        for (var index = 0; index < lines.length; index++) {
            if (!lines[index].trim()) continue;
            var parts = lines[index].split(lines[index].includes('\t') ? '\t' : ',').map(value => value.trim());
            var line = '第' + (index + 1) + '行';
            var material = parts[0] ? findMaterial(parts[0]) : null;
            if (!parts[0]) missing.push(index + 1);
            var delivery = parts.length >= 10 ? parts[8] : '';
            if (parts.length > 10 || (parts.length > 7 && parts.length < 10)) {
                status.textContent = line + '列数不符，请使用原七列或含合同、工程、行交期和备注的十列格式';
                return;
            }
            if (delivery && (!/^\d{4}-\d{2}-\d{2}$/.test(delivery) ||
                !Number.isFinite(Date.parse(delivery)) || new Date(delivery).toISOString().slice(0, 10) !== delivery)) {
                status.textContent = line + '的行交期无效，请使用年-月-日';
                return;
            }
            for (var col of [1, 2]) {
                var raw = parts[col];
                if (!raw) continue;
                var label = col === 1 ? '数量' : '单价';
                if (!Number.isFinite(Number(raw)) || Number(raw) < 0 || (col === 1 && !Number(raw))) {
                    status.textContent = line + label + '无效'; return;
                }
                if (col === 1 && !Number.isInteger(Number(raw)) &&
                    (material?.whole_device || unitName(material) === '台')) {
                    status.textContent = line + '设备必须整台'; return;
                }
                if (!/^\d*\.?\d+$/.test(raw)) { status.textContent = line + label + '格式错误'; return; }
                if (!/\.\d{3,}$/.test(raw)) continue;
                if (col === 1 && !material) { status.textContent = line + '请先核对物料再确认数量'; return; }
                var value = global.WMSMoney.round(raw).toFixed(2);
                if (col === 1 && !Number(value)) { status.textContent = line + '数量舍入后为零'; return; }
                if (Number(value) !== Number(raw)) changes.push(line + label + ' ' + raw + ' → ' + value);
                parts[col] = value;
            }
            records.push({parts, material, delivery});
        }
        if (!records.length) return;
        if (changes.length && !await global.WMS.confirmDecimalReview(changes.join('\n'), '粘贴')) return;
        if (body.isConnected === false) return;
        records.forEach(({parts, material, delivery}, i) => {
            var row = i === 0 && !body.querySelector('tr .material-code').value ? body.querySelector('tr') : addRow(undefined, true);
            row.querySelector('.material-code').value = parts[0];
            row.querySelector('.qty').value = parts[1] || '1';
            row.querySelector('.price').value = parts[2] || '';
            row.querySelector('.tax-rate').value = parts[3] || defaultTaxRate;
            row.querySelector('.batch-no').value = parts[4] || '';
            row.querySelector('.serial-no').value = parts[5] || '';
            row.querySelector('.line-contract-no').value = parts.length >= 10 ? parts[6] : '';
            row.querySelector('.line-project-name').value = parts[7] || '';
            row.querySelector('.line-delivery').value = delivery;
            row.querySelector('.line-remark').value = parts[parts.length >= 10 ? 9 : 6] || '';
            fillRow(row, material, true);
        });
        renumber();
        recalc();
        global.WMS?.activeDocumentDraft?.scheduleSave?.();
        status.textContent = missing.length ? '第' + missing.join('、') + '行缺物料编码，已保留原行，请补全后保存' :
            '已导入 ' + records.length + ' 行明细，请核对后保存';
    }

    global.WmsSalesOrderShared = {
        pasteLines: pasteLines,
        columns: SALES_GRID_COLUMNS,
        minWidths: SALES_COLUMN_MIN_WIDTHS,
        attachColumnControls: attachColumnControls,
        buildRowActions: buildRowActions,
        buildGridOptions: buildGridOptions,
        buildDraftOptions: buildDraftOptions,
        attachDocumentGrid: attachDocumentGrid,
        attachDocumentDraft: attachDocumentDraft
    };
})(window);
