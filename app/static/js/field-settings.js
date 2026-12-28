// Unified document-grid field settings, modelled after mainstream Chinese ERP column settings.
(function() {
    'use strict';
    var activeController = null;
    var fieldSettingsReturnFocus = null;
    var adapterReturnFocus = null;

    function settingsEscapeHtml(value) {
        return String(value || '').replace(/[&<>"']/g, function(ch) {
            return ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'})[ch];
        });
    }

    function closeFieldSettings(host) {
        host.hidden = true;
        activeController = null;
        var focusTarget = fieldSettingsReturnFocus?.isConnected ? fieldSettingsReturnFocus : adapterReturnFocus?.();
        focusTarget?.focus();
        fieldSettingsReturnFocus = null;
        adapterReturnFocus = null;
    }

    function fieldSettingsControls(host) {
        return Array.from(host.querySelectorAll('button,input,select,textarea,a[href],[tabindex]')).filter(function(control) {
            return !control.disabled && control.tabIndex >= 0 && control.getClientRects().length > 0;
        });
    }

    function legacySettingsKey(table) {
        const key = 'wms:field-settings:v3:' + (table.dataset?.fieldSettingsKey || location.pathname + ':' + (table.id || 'document-grid'));
        return globalThis.wmsPreferenceStorageKey?.(key,table) || key;
    }

    function storageKey(table) {
        if (table.dataset?.wmsLayoutScope && globalThis.wmsPreferenceStorageKey) {
            // 仅新键按已查询的业务和仓库区分。旧个人键仍作为首次读取的后备。
            return globalThis.wmsPreferenceStorageKey('wms:field-settings:v3:' + table.dataset.wmsLayoutScope, table);
        }
        if (table.dataset?.wmsColumnContext === 'source' && table.id && globalThis.wmsPreferenceStorageKey) {
            return globalThis.wmsPreferenceStorageKey('wms:field-settings:v3:source:' + table.id, table);
        }
        const legacy = legacySettingsKey(table);
        if (!table.dataset?.wmsColumnContext) return legacy;
        const actor = document.querySelector('meta[name=wms-preference-actor]');
        return actor?.content && actor.dataset.role && !legacy.startsWith('wms:personal-layout:')
            ? 'wms:personal-layout:' + JSON.stringify([actor.content,actor.dataset.role,legacy])
            : legacy;
    }

    function isDocumentFormAnchor(node) {
        return !!node?.matches?.('form[data-sheet-form][data-wms-doc-fields-only]');
    }

    function prepareTable(table) {
        if (isDocumentFormAnchor(table)) return true;
        if (!table || table.dataset?.disableFieldSettings === 'true' || !table.tHead || !table.tHead.rows.length) return false;
        var headers = Array.from(table.tHead.rows[table.tHead.rows.length - 1].cells);
        if (!headers.length) return false;
        if (table.dataset?.wmsColumnLayout === 'grouped') {
            // Rowspan rows carry explicit keys; assigning by ordinal would shift group cells.
            return headers.every(function(th) { return !!th.dataset.columnKey; });
        }
        headers.forEach(function(th, index) {
            if (!th.dataset.columnKey) th.dataset.columnKey = th.dataset.col || 'column_' + index;
        });
        Array.from(table.rows).forEach(function(row) {
            if (row.cells.length !== headers.length) return;
            Array.from(row.cells).forEach(function(cell, index) {
                if (!cell.dataset.columnKey) cell.dataset.columnKey = headers[index].dataset.columnKey;
            });
        });
        return true;
    }

    function columnsOf(table) {
        if (isDocumentFormAnchor(table)) return [];
        var headers = Array.from(table.querySelectorAll('thead th[data-column-key]'));
        rememberWmsColumnDefaults(table, headers);
        return headers.map(function(th, index) {
            var key = th.dataset.columnKey;
            // BUG-2026-07-28-006 修复：checkbox 列（仅含 <input type="checkbox"> 及可选 .visually-hidden 辅助标签，无可见文本节点）
            // 不要回退到 key 作为 label，否则会显示「COLU...」或与复选框重叠的「选择□」。
            var contentChildren = Array.from(th.children).filter(function(child) {
                return !(child.classList && (child.classList.contains('cb-col-resizer') || child.classList.contains('wms-fill-down-btn') || child.classList.contains('visually-hidden')));
            });
            var hasOnlyCheckbox = contentChildren.length === 1
                && contentChildren[0].tagName === 'INPUT'
                && (contentChildren[0].type || '').toLowerCase() === 'checkbox';
            var rawText = Array.from(th.childNodes).filter(function(n) { return n.nodeType === 3; }).map(function(n) { return n.textContent; }).join('').trim();
            var label = hasOnlyCheckbox ? '' : (th.dataset.defaultLabel || rawText || key);
            th.dataset.defaultLabel = label;
            // Business fields, including newly added columns, are configurable by default.
            // Only the row-number and action columns are structural controls.
            var structural = hasOnlyCheckbox || ['row_no','actions','chk'].includes(key);
            var identity = (table.dataset.wmsColumnContext === 'list' && key === 'order_no') ||
                (table.dataset.wmsColumnContext === 'master' && ['id','code','name'].includes(key));
            var required = th.dataset.fieldSettingsRequired === 'true';
            return { key: key, label: label, defaultLabel: label, selection: hasOnlyCheckbox, defaultIndex: Number(th.dataset.wmsDefaultColumnIndex),
                initiallyHidden: !required && th.dataset.initiallyHidden === 'true',
                unavailable: th.dataset.fieldSettingsExcluded === 'true' ||
                    (table.dataset.quantityOnly === '1' && (key === 'price' || key === 'amount')) ||
                    (table.dataset.hideSalesBrand !== undefined && key === 'brand'),
                locked: structural || identity || required,
                lockReason: structural ? '表格操作或定位所需' : identity ? '识别记录所需' : required ? '业务显示或操作所需' : '' };
        }).sort(function(a, b) { return a.defaultIndex - b.defaultIndex; });
    }

    function readPreferenceRecord(table) {
        var ownedKey = storageKey(table);
        var raw = localStorage.getItem(ownedKey);
        if (raw !== null) return JSON.parse(raw || 'null');
        var oldKey = legacySettingsKey(table);
        if (oldKey === ownedKey) return null;
        var legacy = JSON.parse(localStorage.getItem(oldKey) || 'null');
        // An unnamed execution page could save either currency totals or the main grid.
        // Only reuse a complete matching legacy shape; never overwrite the old key.
        var count = Number(table.dataset?.wmsLegacyColumnCount);
        if (count && (!Array.isArray(legacy?.order) || legacy.order.length !== count ||
            !Array.from({length:count}, function(_, index) { return 'column_' + index; })
                .every(function(key) { return legacy.order.includes(key); }))) return null;
        return legacy;
    }

    function readState(table, columns) {
        var fallback = { order: columns.map(function(c) { return c.key; }), hidden: columns.filter(c => c.initiallyHidden).map(c => c.key), labels: {} };
        try {
            var saved = readPreferenceRecord(table);
            if (!saved && table._wmsLegacyColumnOrder) saved = { order: table._wmsLegacyColumnOrder.slice() };
            if (!saved || !Array.isArray(saved.order)) return globalThis.WmsSheet?.preferences?.(table,fallback) || fallback;
            if (table.id === 'salesShipmentGroupedTable' && !saved.order.includes('photos')) {
                // 旧合并表只能设置显隐与名称，新增列按横表顺序插入。
                saved.order = fallback.order.slice();
            }
            // 旧报表布局只补入新增的档案库位，保留已保存的栏目顺序及显隐。
            if (table.id === 'reportTable' && !saved.order.includes('storage_location') &&
                columns.some(c => c.key === 'storage_location')) {
                const index = saved.order.findIndex(key => ['stock', 'ending_quantity', 'balance_quantity'].includes(key));
                if (index >= 0) saved.order.splice(index + 1, 0, 'storage_location');
            }
            if (table.dataset.sheetColumns?.startsWith('in_order:') && !saved.order.includes('storage_location') &&
                saved.order.includes('material_code') && columns.some(c => c.key === 'storage_location')) {
                saved.order.splice(saved.order.indexOf('material_code') + 1, 0, 'storage_location');
            }
            columns.forEach(function(c) { if (saved.order.indexOf(c.key) === -1) saved.order.push(c.key); });
            saved.order = saved.order.filter(function(key) { return columns.some(function(c) { return c.key === key; }); });
            saved.hidden = Array.isArray(saved.hidden) ? saved.hidden : [];
            saved.hidden = saved.hidden.filter(function(key) {
                var column = columns.find(function(item) { return item.key === key; });
                return column && !column.locked;
            });
            saved.labels = saved.labels && typeof saved.labels === 'object' ? saved.labels : {};
            columns.forEach(function(column) {
                if (column.selection || (column.label && saved.labels[column.key] === column.key &&
                    table.querySelector('thead th[data-column-key="' + CSS.escape(column.key) + '"] input[type="checkbox"]'))) {
                    delete saved.labels[column.key];
                }
            });
            return globalThis.WmsSheet?.preferences?.(table,saved) || saved;
        } catch (e) { return fallback; }
    }

    function setHeaderLabel(th, label) {
        // BUG-2026-07-28-006 修复：checkbox 列无可见 label（允许保留 .visually-hidden 无障碍文本），
        // 不要插入可见文本节点，否则 44-50px 窄列会显示「选择□」或「COLU...」。
        var contentChildren = Array.from(th.children).filter(function(child) {
            return !(child.classList && (child.classList.contains('cb-col-resizer') || child.classList.contains('wms-fill-down-btn') || child.classList.contains('visually-hidden')));
        });
        var hasOnlyCheckbox = contentChildren.length === 1
            && contentChildren[0].tagName === 'INPUT'
            && (contentChildren[0].type || '').toLowerCase() === 'checkbox';
        if (hasOnlyCheckbox) {
            Array.from(th.childNodes).filter(function(node) { return node.nodeType === 3; }).forEach(function(node) { node.textContent = ''; });
            return;
        }
        var textNode = Array.from(th.childNodes).find(function(node) { return node.nodeType === 3; });
        if (textNode) textNode.textContent = label;
        else th.insertBefore(document.createTextNode(label), th.firstChild);
    }

    function applyState(controller) {
        var table = controller.table;
        if (isDocumentFormAnchor(table)) return;
        var state = controller.state;
        // 当表格已由 setupDynamicDetailColumnControls 接管列顺序（拖动调整）时，
        // 跳过"字段设置"系统的行重排，避免其 MutationObserver 在拖动后把列顺序改回默认。
        if (table.dataset.dynamicDetailColumnsReady !== 'true' && table.dataset.wmsColumnLayout !== 'grouped') {
            Array.from(table.rows).forEach(function(row) {
                var keyedCells = Array.from(row.children).filter(function(item) { return item.dataset && item.dataset.columnKey; });
                var current = keyedCells.map(function(item) { return item.dataset.columnKey; }).join('|');
                var desired = state.order.filter(function(key) { return keyedCells.some(function(item) { return item.dataset.columnKey === key; }); }).join('|');
                if (current !== desired) {
                    state.order.forEach(function(key) {
                        var cell = keyedCells.find(function(item) { return item.dataset.columnKey === key; });
                        if (cell) row.appendChild(cell);
                    });
                }
            });
        }
        var hiddenSet = new Set(state.hidden || []);
        var hasNativeRows = !!(table.rows && table.rows.length);
        var needToggleCells = hiddenSet.size > 0 || !!table.querySelector('.wms-field-column-hidden');
        if (hasNativeRows) {
            if (needToggleCells) {
                var rows = table.rows;
                for (var r = 0; r < rows.length; r++) {
                    var cells = rows[r].cells;
                    if (!cells) continue;
                    for (var c = 0; c < cells.length; c++) {
                        var cell = cells[c];
                        var key = cell.dataset && cell.dataset.columnKey;
                        if (!key) continue;
                        var shouldHide = hiddenSet.has(key);
                        if (cell.classList.contains('wms-field-column-hidden') !== shouldHide) {
                            cell.classList.toggle('wms-field-column-hidden', shouldHide);
                        }
                    }
                }
            }
        }
        var headerRow = table.tHead && table.tHead.rows && table.tHead.rows[0];
        var thByKey = new Map();
        if (headerRow && headerRow.cells && headerRow.cells.length) {
            for (var h = 0; h < headerRow.cells.length; h++) {
                var thCell = headerRow.cells[h];
                if (thCell.dataset && thCell.dataset.columnKey) thByKey.set(thCell.dataset.columnKey, thCell);
            }
        }
        controller.columns.forEach(function(column) {
            if (!hasNativeRows) {
                var hidden = hiddenSet.has(column.key);
                table.querySelectorAll('[data-column-key="' + CSS.escape(column.key) + '"]').forEach(function(cell) {
                    cell.classList.toggle('wms-field-column-hidden', hidden);
                });
            }
            var th = thByKey.size ? thByKey.get(column.key) : table.querySelector('thead th[data-column-key="' + CSS.escape(column.key) + '"]');
            if (th) setHeaderLabel(th, state.labels[column.key] || column.defaultLabel);
        });
        if (table.dataset.wmsColumnLayout === 'grouped') {
            var count = controller.columns.filter(function(column) { return !state.hidden.includes(column.key); }).length;
            table.querySelectorAll('[data-wms-empty-fullspan]').forEach(function(cell) { cell.colSpan = Math.max(1,count); });
        }
    }

    // 关价时部分页面整列缺席。保存当前列时保留原来缺席列的位置、显隐和名称。
    function withMissingColumns(state, previous) {
        if (!Array.isArray(previous?.order)) return state;
        const order = state.order.slice();
        const active = new Set(order);
        const missing = key => typeof key === 'string' && !active.has(key);
        previous.order.forEach(function(key, index) {
            if (missing(key) && !order.includes(key)) order.splice(index, 0, key);
        });
        const hidden = Array.isArray(previous.hidden) ? previous.hidden.filter(missing) : [];
        const labels = Object.entries(previous.labels || {}).filter(([key, label]) => missing(key) && typeof label === 'string');
        return {
            order,
            hidden: Array.from(new Set(state.hidden.concat(hidden))),
            labels: { ...Object.fromEntries(labels), ...state.labels }
        };
    }

    function save(controller) {
        var dynamic = controller.table._wmsDetailColumnController;
        if (controller.orderIntent && dynamic && typeof dynamic.setOrder === 'function') {
            dynamic.setOrder(controller.state.order);
            controller.state.order = Array.from(controller.table.querySelectorAll('thead th[data-column-key]')).map(function(th) { return th.dataset.columnKey; });
        }
        var stateToStore = controller.state;
        const table = controller.table;
        if (table.dataset?.wmsColumnContext || table.dataset?.sheetColumns) {
            try {
                stateToStore = withMissingColumns(controller.state, readPreferenceRecord(table));
            } catch (e) { /* Ignore corrupt older preference; save the current visible layout. */ }
        }
        localStorage.setItem(storageKey(table), JSON.stringify(stateToStore));
        globalThis.WmsSheet?.preferences?.(table,controller.state,true,withMissingColumns);
        applyState(controller);
        if (controller.table.dataset?.mobileCardsReady === 'true' && typeof initMobileListCards === 'function') {
            initMobileListCards(controller.table);
        }
    }

    function refreshSavedFieldSettings(controller) {
        // The modal edits a separate working copy. Observe the saved configuration,
        // rather than restoring the stale state captured when the table was initialized.
        if (controller.table.tHead) controller.columns = columnsOf(controller.table);
        controller.state = readState(controller.table, controller.columns);
        applyState(controller);
    }

    function findGrid(button) {
        if (button._wmsFieldSettingsGrid?.isConnected) return prepareTable(button._wmsFieldSettingsGrid) ? button._wmsFieldSettingsGrid : null;
        var tableId = button.getAttribute('data-field-settings-table');
        if (tableId) {
            var target = document.getElementById(tableId);
            if (prepareTable(target)) return target;
            // A conditional report may omit the default table while retaining its peers.
            if (!button.dataset?.fieldSettingsGroup) return null;
            return Array.from(document.querySelectorAll('table[data-field-settings-group]')).find(function(grid) {
                return grid.dataset.fieldSettingsGroup === button.dataset.fieldSettingsGroup && prepareTable(grid);
            }) || null;
        }
        var selector = button.getAttribute('data-field-settings-selector');
        if (selector === '[data-report-primary-columns]' || selector === '[data-report-execution-summary]') {
            var reportTable = document.querySelector(selector);
            return prepareTable(reportTable) ? reportTable : null;
        }
        var scope = button.closest('form,.card,.content-card,.main-content') || document;
        var tables = Array.from(scope.querySelectorAll('table')).filter(prepareTable);
        return tables.find(function(table) { return table.querySelector('tbody'); }) || tables[0] || null;
    }


    var summaryLabels = { lines:'有效行数', quantity: '数量合计', amount: '金额合计' };
    // 有些必填项由业务校验决定（如供应商、日期），不能只看 HTML required。
    var optionalFields = {
        remark:'备注', purpose:'用途', contract_no:'合同编号', project_name:'工程名称', location:'库位',
        department_id:'领料部门', picker:'领料人', auto_push_requisition:'入库时同时完成领料出库',
        project_no:'项目号', expected_date:'预计到货', department:'申请部门', delivery_date:'交货日期',
        contact:'联系人', phone:'联系电话', responsibility:'责任归属', salesperson_id:'业务员',
        settlement_method:'结算方式', deadline:'交货期限', planned_start_date:'计划开始日期',
        planned_end_date:'计划结束日期', applicant:'申请人', urgency:'紧急程度',
        production_order:'工单', notes:'条款备注', waybill:'物流单号', payment:'付款方式'
    };

    function regionCaption(label) {
        if (!label) return null;
        // 只改标题的文本节点，保留必填标记、提示、链接、嵌套控件和 for 关联。
        var texts = Array.from(label.childNodes).filter(function(n) { return n.nodeType === 3 && n.textContent.trim(); });
        if (texts.length !== 1) return null;
        if (label.dataset.wmsCaptionText === undefined) label.dataset.wmsCaptionText = texts[0].textContent;
        return {text:texts[0], original:label.dataset.wmsCaptionText};
    }

    function extraColumns(table) {
        if (['list', 'master', 'source'].includes(table.dataset?.wmsColumnContext)) return null;
        var head = [], summary = [], foot = [], keys = new Map();
        function add(list, node, labelNode, key, label, locked, reason) {
            if (!key || !label) return;
            var caption = regionCaption(labelNode);
            var existing = keys.get(key);
            if (existing) {
                if (!existing.nodes.includes(node)) existing.nodes.push(node);
                if (caption) existing.captions.push(caption);
                existing.locked = existing.locked || locked;
                if (reason) existing.lockReason = reason;
                return;
            }
            if (!node.dataset.wmsRegionDefaultOrder) node.dataset.wmsRegionDefaultOrder = String(list.length + 1);
            var field = {key:key, defaultLabel:label, nodes:[node], locked:locked, lockReason:reason,
                captions:caption ? [caption] : [], defaultIndex:Number(node.dataset.wmsRegionDefaultOrder)};
            list.push(field);
            keys.set(key,field);
        }
        if (table.dataset?.wmsColumnContext === 'report') {
            // 报表中心、独立销售/库存报表和补货分析只读取查询区，排除打印、导航搜索和分页。
            if (!table.ownerDocument) return null;
            var filters = table.ownerDocument.querySelector(
                'form#filterForm,form[method="get"]:has(select[name="warehouse_id"],select#daysInput)'
            );
            filters?.querySelectorAll('label').forEach(function(label) {
                var node = label.closest('.row > [class*="col-"]');
                // 日期选择器的可见输入框没有 name，原控件仍持有提交值。
                var control = label.control?.name ? label.control : node?.querySelector(
                    'select[name],input[name]:not([type="hidden"]),input.flatpickr-input[name]'
                );
                // “未设置库位”与输入框共用一个筛选栏位，统一移动及显隐。
                if (!node || !control?.name || control.name === 'storage_location_empty') return;
                var caption = regionCaption(label);
                if (!caption) return;
                var locked = control.name === 'warehouse_id' || control.required || control.disabled ||
                    (control.name === 'business_type' && control.readOnly) ||
                    control.getAttribute?.('aria-required') === 'true';
                add(head, node, label, control.name, caption.original.trim(), locked, '报表必选或固定条件');
            });
            return {report:true, head:head.sort(defaultOrder), summary:[], foot:[]};
        }
        var body = table.closest?.('#wmsDocumentBody');
        var form = table.closest?.('form[data-sheet-form],form.doc-form,#sales-quote-form,#shipmentForm');
        if (!form && table.matches?.('table[data-sheet-lines],table[data-wms-doc-primary-grid]')) form = body;
        if (!form) return null;
        var selector = form.matches('#sales-quote-form,#shipmentForm')
            ? 'label' : '[data-sheet-fields] label,[data-sheet-fields] .info-label,[data-sheet-fields] span.form-label';
        form.querySelectorAll(selector + ',[data-wms-note-label]').forEach(function(label) {
            var node = label.closest('[data-sheet-fields] > *') || label.parentElement;
            if (node.querySelectorAll('label,.info-label').length > 1) node = label.parentElement;
            if (label.querySelector('input,textarea,select')) node = label;
            if (node.closest('table') || node.querySelectorAll('label,.info-label').length > 1) return;
            var direct = Array.from(label.childNodes).filter(function(n){return n.nodeType===3;}).map(function(n){return n.textContent;}).join('').trim();
            var original = label.dataset.wmsFieldOriginalLabel || (node===label ? direct || label.querySelector('span')?.textContent.trim() : label.textContent.trim());
            label.dataset.wmsFieldOriginalLabel = original;
            var controls = Array.from(node.querySelectorAll('input:not([type=hidden]),textarea,select'));
            // 日期控件将真实表单值藏在 Flatpickr 的代理输入框后面。
            var dateInput = Array.from(node.querySelectorAll('input[type=hidden]')).find(function(c) { return c._flatpickr && optionalFields[c.name]; });
            if (dateInput) controls = controls.map(function(c) {
                return c === dateInput._flatpickr.altInput || c === dateInput._flatpickr.mobileInput ? dateInput : c;
            }).filter(function(c,i,list) { return list.indexOf(c) === i; });
            var named = controls.find(function(c) { return c.name && optionalFields[c.name]; });
            var known = Object.keys(optionalFields).find(function(k) { return optionalFields[k] === original.replace(/[：:]$/, ''); });
            var name = (named && named.name) || (controls.some(function(c){return c.id === 'headerRemark';}) ? 'remark' : known);
            var editable = controls.length > 0;
            var optionalReason = original === '申请原因' && controls[0]?.name === 'reason';
            var optionalSource = ['source_sales_order_id_label','source_out_order_id_label'].includes(controls[0]?.id);
            var optionalParty = controls[0]?.id === 'productCustomer' ||
                (controls[0]?.name === 'customer' && original === '客户/领用单位') ||
                (controls[0]?.id === 'supplier_id' && original === '加工厂商' && body?.dataset.sheet === 'subcontract');
            var safe = optionalSource || optionalReason || optionalParty || name && (!editable || (controls.length === 1 && name !== 'location' && (named || controls[0].id === 'headerRemark')));
            var required = original.includes('*') || controls.some(function(c) { return c.required || c.getAttribute('aria-required') === 'true'; });
            var linked = name === 'auto_push_requisition' && named?.checked;
            var inactive = name === 'department_id' && named?.selectedOptions?.[0]?.disabled && named.value;
            var reason = linked ? '已勾选联动出库，必须显示' : inactive ? '已选部门停用，请重新选择' : required ? '必填信息，必须显示' : '';
            // Required business fields are not necessarily marked required in read mode.
            if (!safe && !reason) {
                if (/^(单据编号|单号|订单号|编号)/.test(original)) reason = '用于识别当前单据';
                else if (/日期$/.test(original)) reason = '用于核对单据业务日期';
                else if (original === '供应商' || original === '退货客户') reason = '办理时需核对往来单位';
                else if (original.includes('有客供料时必填')) reason = '客供料须指定客户';
                else if (/仓库|库位/.test(original)) reason = '用于核对库存归属';
                else if (/来源|业务类型/.test(original)) reason = '决定单据办理方式和来源';
                else reason = '单据识别或办理所需';
            }
            var locked = !safe || !!reason;
            var isFooter = name === 'remark' || name === 'notes' || /^(制单人|操作人|审核人|审核时间|创建人|创建时间|修改人|修改时间)[：:]?$/.test(original);
            add(isFooter ? foot : head, node, label, (isFooter ? 'foot:' : 'head:') +
                (name || (controls[0] && controls[0].name) || original), original, locked && (!isFooter || editable), reason);
        });
        form.querySelectorAll('[data-wms-field-summary]').forEach(function(node) {
            var key = node.dataset.wmsFieldSummary;
            var bar = node.closest?.('[data-quantity-summary]');
            if (bar && bar.dataset.quantitySummary !== table.id) return;
            if (node.hidden || (key === 'amount' && table.dataset.quantityOnly === '1')) return;
            add(summary, node, node, 'summary:' + key, summaryLabels[key], false);
        });
        // 表格合计和吸底汇总是两个显示位置。整行显隐，只改固定标题，不改数值单元格。
        var totals = table.tFoot;
        if (totals && !totals.querySelector('input,textarea,select,button,a')) {
            var cells = Array.from(totals.querySelectorAll('td,th')).filter(function(cell) {
                return !cell.closest('[hidden],.d-none') && cell.textContent.trim();
            });
            var title = cells.map(function(cell) { return cell.querySelector('strong') || cell; }).find(function(label) {
                var text = label.dataset.wmsCaptionText || Array.from(label.childNodes)
                    .filter(function(n) { return n.nodeType === 3; }).map(function(n) { return n.textContent; }).join('');
                return /^(合计|总计|子件行数)[：:]?$/.test(text.trim());
            });
            var count = totals.querySelector('#totalQty');
            var hasQty = count || totals.querySelector('[data-quantity-value]');
            var hasValue = hasQty || (cells.length > 1 && table.dataset.quantityOnly !== '1' &&
                !body?.querySelector?.('.footer-bar [hidden] #footerTotal'));
            if (title && hasValue) {
                add(summary, totals, title, 'summary:totals', count && title.contains(count) ? '子件行数' : '明细合计', false);
            }
        }
        if (table.id === 'openingGrid') {
            var gridTotal = form.querySelector?.('.grid-footer #totalAmount')?.parentElement;
            if (gridTotal && !gridTotal.hidden) add(summary, gridTotal, gridTotal.querySelector('.label'), 'summary:amount', '金额合计', false);
        }
        if (table.id === 'materialTable') {
            var salesTotal = body?.querySelector?.('.footer-bar #footerTotal')?.parentElement;
            if (salesTotal && !salesTotal.hidden) add(summary, salesTotal, salesTotal, 'summary:taxed', '含税金额合计', false);
        }
        function defaultOrder(a,b) { return a.defaultIndex - b.defaultIndex; }
        return {head:head.sort(defaultOrder), summary:summary.sort(defaultOrder), foot:foot.sort(defaultOrder)};
    }

    function extraKey(table) {
        // 同一报表的多张结果表共用筛选区，明细仍按各表独立保存。
        if (table.dataset?.wmsColumnContext === 'report') {
            var actor = document.querySelector('meta[name=wms-preference-actor]');
            return 'wms:report-filters:v1:' + JSON.stringify([actor?.content, actor?.dataset.role, location.pathname]);
        }
        var body = table.closest?.('[data-sheet]');
        var page = table.closest?.('#wmsDocumentPage');
        var family = table.dataset.sheetColumns || (body?.dataset.sheet && body.dataset.sheet + ':' + (page?.dataset.kind || ''));
        var key = family ? 'wms:field-settings:regions:v1:' + family : storageKey(table) + ':regions:v1';
        return family ? (globalThis.wmsPreferenceStorageKey?.(key, table) || key) : key;
    }

    function extraState(table, regions) {
        var saved = {};
        try { saved = JSON.parse(localStorage.getItem(extraKey(table)) || '{}') || {}; } catch (e) {}
        var result = {};
        ['head','summary','foot'].forEach(function(part) {
            var cols = regions[part], previous = saved[part] || {};
            var available = cols.map(function(c) { return c.key; });
            var order = Array.isArray(previous.order) ? previous.order.slice() : [];
            if (regions.report && available.includes('storage_location') && !order.includes('storage_location') &&
                order.includes('warehouse_id')) {
                order.splice(order.indexOf('warehouse_id') + 1, 0, 'storage_location');
            }
            order = order.concat(available);
            result[part] = {
                order:order.filter(function(k,i) { return available.includes(k) && order.indexOf(k) === i; }),
                hidden:(Array.isArray(previous.hidden) ? previous.hidden : []).filter(function(k) {
                    return cols.some(function(c) { return c.key === k && !c.locked; });
                }),
                labels:Object.fromEntries(available.filter(function(k) {
                    return typeof previous.labels?.[k] === 'string' && previous.labels[k].trim();
                }).map(function(k) { return [k, previous.labels[k].trim().slice(0,30)]; }))
            };
        });
        return result;
    }

    function applyRegions(regions, states) {
        ['head','summary','foot'].forEach(function(part) {
            var cols = regions[part], state = states[part];
            cols.forEach(function(c) {
                c.nodes.forEach(function(node){node.classList.toggle('wms-field-region-hidden', !c.locked && state.hidden.includes(c.key));});
                c.captions.forEach(function(caption) {
                    var alias = state.labels[c.key];
                    var value = caption.original;
                    if (alias && alias !== c.defaultLabel) {
                        value = value.replace(/^(\s*).*?([：:*\s]*)$/s, function(_, start, end) { return start + alias + end; });
                    }
                    if (caption.text.textContent !== value) caption.text.textContent = value;
                });
            });
            // Reorder only marked sibling fields, without moving controls across layout groups.
            var items = cols.flatMap(function(c){return c.nodes.map(function(node){return {key:c.key,node:node};});});
            var parents = new Set(items.map(function(c) { return c.node.parentElement; }));
            parents.forEach(function(parent) {
                if (!parent) return;
                var group = items.filter(function(c) { return c.node.parentElement === parent; });
                var current = Array.from(parent.children).filter(function(child) { return group.some(function(c){return c.node === child;}); });
                var desired = state.order.flatMap(function(k) { return group.filter(function(c){return c.key===k;}).map(function(c){return c.node;}); });
                if (desired.length !== current.length) return;
                if (group.some(function(c){return c.node.style.order !== ''; })) {
                    var slotsOrder = group.map(function(c) {
                        if (c.node.dataset.wmsRegionOriginalOrder === undefined) c.node.dataset.wmsRegionOriginalOrder = c.node.style.order;
                        return Number(c.node.dataset.wmsRegionOriginalOrder || 0);
                    }).sort(function(a,b){return a-b;});
                    desired.forEach(function(n,i){var v=String(slotsOrder[i]); if(n.style.order!==v)n.style.order=v;});
                }
                if (current.every(function(n,i){return n===desired[i];})) return;
                var slots = current.map(function(n) { var slot = document.createComment('field'); parent.insertBefore(slot,n); return slot; });
                slots.forEach(function(slot,i) { parent.insertBefore(desired[i],slot); slot.remove(); });
            });
        });
    }

    function saveRegions(controller) {
        var table = controller.table, saved = {};
        try { saved = JSON.parse(localStorage.getItem(extraKey(table)) || '{}') || {}; } catch (e) {}
        Object.keys(controller.regionDirty).forEach(function(part) {
            if (part === 'detail') return;
            var state = controller.regionDraft[part], old = saved[part] || {};
            var keys = controller.regions[part].map(function(c) { return c.key; });
            var unknown = function(list) { return Array.isArray(list) ? list.filter(function(k){return typeof k === 'string' && !keys.includes(k);}) : []; };
            var labels = Object.assign({}, old.labels);
            keys.forEach(function(k) { delete labels[k]; });
            saved[part] = {order:state.order.concat(unknown(old.order)), hidden:state.hidden.concat(unknown(old.hidden)),
                labels:Object.assign(labels, state.labels)};
        });
        try { localStorage.setItem(extraKey(table),JSON.stringify(saved)); } catch (e) { return; }
        applyRegions(controller.regions,controller.regionDraft);
    }

    function currentRegion(controller) {
        if (controller.tab === 'detail' || !controller.regions) return controller;
        // 同一弹窗切换结果表时，表头共用第一张报表的草稿，确定时只保存一次。
        var first = controller.targets?.[0];
        var owner = controller.regions.report && first?.regions?.report ? first : controller;
        return {columns:owner.regions[controller.tab], state:owner.regionDraft[controller.tab], region:true, part:controller.tab, owner:owner};
    }

    function ensureModal() {
        var existing = document.getElementById('wmsFieldSettingsBackdrop');
        if (existing) return existing;
        var host = document.createElement('div');
        host.id = 'wmsFieldSettingsBackdrop';
        host.className = 'wms-field-settings-backdrop';
        host.hidden = true;
        host.innerHTML = '<section class="wms-field-settings" role="dialog" aria-modal="true" aria-labelledby="wmsFieldSettingsTitle" aria-describedby="wmsFieldSettingsScope">' +
            '<header class="wms-field-settings__title"><span id="wmsFieldSettingsTitle">栏目设置</span><button type="button" class="wms-field-settings__icon-btn" data-fs-close aria-label="关闭">&times;</button></header>' +
            '<nav class="wms-field-settings__tabs"><button type="button" class="wms-field-settings__tab active" data-fs-tab="head" hidden>表头</button><button type="button" class="wms-field-settings__tab active" data-fs-tab="detail">明细</button><button type="button" class="wms-field-settings__tab" data-fs-tab="summary" hidden>汇总</button><button type="button" class="wms-field-settings__tab" data-fs-tab="foot" hidden>表尾</button></nav>' +
            '<div class="wms-field-settings__scope" data-fs-scope id="wmsFieldSettingsScope"></div>' +
            '<div class="wms-field-settings__tools"><input class="wms-field-settings__search" data-fs-search aria-label="搜索字段名称" placeholder="请输入字段名称"><button class="wms-field-settings__btn" type="button" data-fs-locate>定位</button></div>' +
            '<div class="wms-field-settings__content">' +
            '<div class="wms-field-settings__panel" data-fs-panel="detail"><div class="wms-field-settings__table-wrap"><table class="wms-field-settings__table" data-disable-field-settings="true"><thead><tr><th style="width:52px">序号</th><th>字段名称</th><th>显示名称</th><th style="width:66px">显示</th></tr></thead><tbody data-fs-body></tbody></table><div class="wms-field-settings__empty" data-fs-empty hidden>当前区域暂无可设置字段</div></div>' +
            '<div class="wms-field-settings__move"><button type="button" data-fs-move="top" title="置顶" aria-label="字段置顶">⇈</button><button type="button" data-fs-move="up" title="上移" aria-label="字段上移">↑</button><button type="button" data-fs-move="down" title="下移" aria-label="字段下移">↓</button><button type="button" data-fs-move="bottom" title="置底" aria-label="字段置底">⇊</button></div></div>' +
            '</div>' +
            '<div class="wms-field-settings__options" data-fs-options hidden></div>' +
            '<div class="wms-field-settings__hint" role="status" data-fs-hint>仅改变栏目显示，不改变业务数据或权限。</div>' +
            '<footer class="wms-field-settings__footer"><button type="button" class="wms-field-settings__btn" data-fs-reset>恢复默认</button><div class="wms-field-settings__footer-right"><button type="button" class="wms-field-settings__btn primary" data-fs-ok>确定</button><button type="button" class="wms-field-settings__btn" data-fs-close>取消</button></div></footer></section>';
        document.body.appendChild(host);
        host.querySelectorAll('[data-fs-close]').forEach(function(btn) { btn.addEventListener('click', function() { closeFieldSettings(host); }); });
        host.addEventListener('click', function(e) { if (e.target === host) closeFieldSettings(host); });
        host.querySelector('[data-fs-ok]').addEventListener('click', function() { if (activeController) {
            var dirty = activeController.regionDirty;
            if (activeController.adapter) {
                if (dirty.detail) activeController.adapter.apply(activeController.state, {
                    reset: !!activeController.resetRequested, sorted: activeController.orderIntent,
                    options: {...activeController.adapterOptions}
                });
            } else {
                (activeController.targets || [activeController]).forEach(function(draft) {
                    if (draft.regionDirty.detail) save(draft);
                    if (draft.regions && Object.keys(draft.regionDirty).some(function(part){return part !== 'detail';})) saveRegions(draft);
                });
            }
        } closeFieldSettings(host); });
        document.addEventListener('keydown', function(event) {
            if (host.hidden || (typeof activeConfirm !== 'undefined' && activeConfirm)) return;
            if (event.key === 'Escape') {
                event.preventDefault();
                event.stopImmediatePropagation();
                closeFieldSettings(host);
            } else if (event.key === 'Tab') {
                var controls = fieldSettingsControls(host);
                var index = controls.indexOf(document.activeElement);
                if (controls.length && (index < 0 || (!event.shiftKey && index === controls.length - 1) || (event.shiftKey && index === 0))) {
                    event.preventDefault();
                    controls[event.shiftKey ? controls.length - 1 : 0].focus();
                }
            }
        }, true);
        document.addEventListener('focusin', function(event) {
            if (!host.hidden && !host.contains(event.target) && !(typeof activeConfirm !== 'undefined' && activeConfirm)) {
                host.querySelector('[data-fs-search]').focus();
            }
        });
        host.querySelector('[data-fs-reset]').addEventListener('click', function() {
            if (!activeController) return;
            var region = currentRegion(activeController);
            // 业务禁用列仍占表格位置，重置只影响当前有权调整的列。
            const fixed = unavailableKeys(region);
            const defaults = region.columns.filter(c => !c.unavailable).map(c => c.key);
            region.state.order = fixed.size ? region.state.order.map(k => fixed.has(k) ? k : defaults.shift()) : defaults;
            region.state.hidden = region.state.hidden.filter(k => fixed.has(k));
            region.columns.forEach(c => { if (c.initiallyHidden && !fixed.has(c.key)) region.state.hidden.push(c.key); });
            region.state.labels = Object.fromEntries(Object.entries(region.state.labels).filter(([k]) => fixed.has(k)));
            (region.owner || activeController).regionDirty[activeController.tab] = true;
            if (!region.region) activeController.orderIntent = true;
            var hint = host.querySelector('[data-fs-hint]');
            if (hint) hint.textContent = '已将当前页签恢复为默认预览；确定后生效，取消则保留原设置。';
            if (activeController.adapter) {
                activeController.resetRequested = true;
                region.state.hidden = (activeController.adapter.defaults.hidden || []).filter(function(key) {
                    return activeController.columns.some(function(c) { return c.key === key && !c.locked; });
                });
                activeController.adapterOptions = {...activeController.adapter.defaults.options};
                renderAdapterOptions(host);
            }
            renderRows(host, activeController);
        });
        host.querySelectorAll('[data-fs-tab]').forEach(function(tab) { tab.addEventListener('click', function() {
            host.querySelectorAll('[data-fs-tab]').forEach(function(item) { item.classList.toggle('active', item === tab); item.setAttribute('aria-pressed', String(item === tab)); });
            var tabName = tab.dataset.fsTab;
            if (!activeController) return;
            activeController.tab = tabName;
            if (activeController.table?.dataset?.wmsColumnLayout === 'grouped') {
                host.querySelector('.wms-field-settings__move').hidden = tabName === 'detail';
            }
            host.querySelector('[data-fs-search]').value = '';
            renderRows(host, activeController);
        }); });
        host.querySelector('[data-fs-search]').addEventListener('input', function() { if (activeController) renderRows(host, activeController); });
        host.querySelector('[data-fs-search]').addEventListener('keydown', function(event) {
            if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) {
                event.preventDefault();
                host.querySelector('[data-fs-locate]').click();
            }
        });
        host.querySelector('[data-fs-locate]').addEventListener('click', function() { var row = host.querySelector('[data-fs-body] tr:not([hidden])'); if (row) { row.click(); row.scrollIntoView({block:'nearest'}); } });
        host.querySelectorAll('[data-fs-move]').forEach(function(btn) { btn.addEventListener('click', function() { moveSelected(host, btn.dataset.fsMove); }); });
        return host;
    }

    function renderRows(modal, controller) {
        controller = currentRegion(controller);
        var tbody = modal.querySelector('[data-fs-body]');
        var keyword = modal.querySelector('[data-fs-search]').value.trim().toLowerCase();
        tbody.innerHTML = '';
        var empty = modal.querySelector('[data-fs-empty]'); if(empty) empty.hidden = true;
        controller.state.order.forEach(function(key, index) {
            // 历史批次查询条件由报表模板决定，批次开关仅限制结果列。
            if (!controller.owner?.regions?.report && (key === 'batch_no' || key === 'colBatchNo') &&
                document.documentElement?.dataset?.batchManagement === 'off') return;
            var column = controller.columns.find(function(c) { return c.key === key; });
            if (!column || column.unavailable) return;
            var label = controller.state.labels[key] || column.defaultLabel;
            var row = document.createElement('tr');
            row.dataset.key = key;
            row.hidden = !!keyword && (column.defaultLabel + ' ' + label).toLowerCase().indexOf(keyword) === -1;
            var reason = column.locked ? (column.lockReason || (controller.region ? '单据页面固定信息' : '此栏目必须保留')) : '';
            var reasonId = 'wmsFieldLockNote' + index;
            var lockNote = reason ? '<small class="wms-field-settings__lock-note" id="' + reasonId + '">' + settingsEscapeHtml(reason) + '</small>' : '';
            row.innerHTML = '<td>' + (tbody.children.length + 1) + '</td><td>' + settingsEscapeHtml(column.defaultLabel) + lockNote + '</td><td><input type="text" maxlength="30"></td><td><input type="checkbox"' + (reason ? ' disabled title="' + settingsEscapeHtml(reason) + '" aria-describedby="' + reasonId + '"' : '') + '></td>';
            Array.from(row.cells).forEach(function(cell, cellIndex) { cell.dataset.fsLabel = ['序号', '字段名称', '显示名称', '显示'][cellIndex]; });
            row.querySelector('input[type=text]').setAttribute('aria-label', (column.defaultLabel || '选择列') + '显示名称');
            row.querySelector('input[type=text]').value = column.selection ? '选择列' : label;
            row.querySelector('input[type=text]').disabled = !!column.selection || (!!controller.adapter && !controller.adapter.labels) ||
                (!!controller.region && !column.captions.length);
            row.querySelector('input[type=text]').addEventListener('input', function() {
                controller.state.labels[key] = this.value.trim() || column.defaultLabel;
                if (controller.region) controller.owner.regionDirty[controller.part] = true;
                else if (controller.regionDirty) controller.regionDirty.detail = true;
            });
            var checkbox = row.querySelector('input[type=checkbox]');
            checkbox.setAttribute('aria-label', '显示' + (column.defaultLabel || '选择列'));
            checkbox.checked = controller.state.hidden.indexOf(key) === -1;
            checkbox.addEventListener('change', function() { if (controller.region) controller.owner.regionDirty[controller.part] = true; else if (controller.regionDirty) controller.regionDirty.detail = true; controller.state.hidden = this.checked ? controller.state.hidden.filter(function(item) { return item !== key; }) : controller.state.hidden.concat(key).filter(function(item, i, arr) { return arr.indexOf(item) === i; }); });
            function selectRow() { tbody.querySelectorAll('tr').forEach(function(r) { r.classList.remove('selected'); }); row.classList.add('selected'); }
            row.addEventListener('click', selectRow);
            row.addEventListener('focusin', selectRow);
            tbody.appendChild(row);
        });
        if (empty) empty.hidden = Array.from(tbody.children).some(function(row){return !row.hidden;});
    }

    function unavailableKeys(region) {
        return new Set(region.columns.filter(c => c.unavailable).map(c => c.key));
    }

    function moveSelected(modal, direction) {
        if (!activeController) return;
        var selected = modal.querySelector('[data-fs-body] tr.selected');
        if (!selected) return;
        var region = currentRegion(activeController);
        if ((activeController.adapter && !activeController.adapter.allowOrder) || (!region.region && activeController.table?.dataset?.wmsColumnLayout === 'grouped')) return;
        const fixed = unavailableKeys(region);
        var order = region.state.order.filter(key => !fixed.has(key));
        var from = order.indexOf(selected.dataset.key);
        if (activeController.adapter && region.columns.find(function(c) { return c.key === selected.dataset.key; })?.locked) return;
        var to = direction === 'top' ? 0 : direction === 'bottom' ? order.length - 1 : direction === 'up' ? Math.max(0, from - 1) : Math.min(order.length - 1, from + 1);
        if (from === to) return;
        order.splice(to, 0, order.splice(from, 1)[0]);
        region.state.order = fixed.size ? region.state.order.map(k => fixed.has(k) ? k : order.shift()) : order;
        (region.owner || activeController).regionDirty[activeController.tab] = true;
        if (!region.region) activeController.orderIntent = true;
        renderRows(modal, activeController);
        var next = modal.querySelector('[data-fs-body] tr[data-key="' + CSS.escape(selected.dataset.key) + '"]');
        if (next) next.classList.add('selected');
    }

    function open(button) {
        var table = findGrid(button);
        if (!table) { if (window.showToast) showToast('当前页面没有可设置的明细栏目', 'warning'); return; }
        // Each table edits its own working copy. Switching targets cannot save or reset a draft.
        var tables = [table];
        var group = button.dataset?.fieldSettingsGroup;
        if (group) {
            document.querySelectorAll('table[data-field-settings-group]').forEach(function(candidate) {
                if (candidate !== table && candidate.dataset.fieldSettingsGroup === group && prepareTable(candidate)) tables.push(candidate);
            });
        }
        var targets = tables.map(function(grid) {
            var columns = columnsOf(grid);
            var draft = { table: grid, columns: columns, state: readState(grid, columns), orderIntent: false, regionDirty: {} };
            if (grid.dataset?.dynamicDetailColumnsReady === 'true') {
                draft.state.order = Array.from(grid.querySelectorAll('thead th[data-column-key]')).map(function(th) { return th.dataset.columnKey; });
            }
            return draft;
        });
        activeController = targets[0];
        if (targets.length > 1) targets.forEach(function(draft) { draft.targets = targets; });
        showController(button);
    }

    function openAdapter(button, config) {
        if (!button || !config?.columns?.length || typeof config.apply !== 'function') return false;
        var keys = config.columns.map(function(c) { return c.key; });
        var order = Array.from(new Set((config.current.order || []).concat(keys))).filter(function(key) { return keys.includes(key); });
        activeController = {
            columns: config.columns, orderIntent: false, adapter: config,
            adapterOptions: {...config.current.options},
            state: {order: order, hidden: (config.current.hidden || []).filter(function(key) {
                return config.columns.some(function(c) { return c.key === key && !c.locked; });
            }), labels: {...config.labels}}
        };
        showController(button);
        return true;
    }

    function renderAdapterOptions(host) {
        var box = host.querySelector('[data-fs-options]');
        if (!box) return;
        box.replaceChildren();
        var config = activeController?.adapter;
        box.hidden = !config?.toggles?.length;
        if (box.hidden) return;
        config.toggles.forEach(function(option) {
            var label = document.createElement('label');
            var control = document.createElement('input');
            control.type = 'checkbox';
            control.checked = !!activeController.adapterOptions[option.key];
            control.addEventListener('change', function() {
                if (!activeController) return;
                activeController.adapterOptions[option.key] = control.checked;
                activeController.regionDirty.detail = true;
            });
            label.append(control, document.createTextNode(' ' + option.label));
            box.appendChild(label);
        });
    }

    function showController(button) {
        var modal = ensureModal();
        activeController.tab = 'detail';
        activeController.regionDirty ||= {};
        activeController.regions = activeController.adapter ? null : extraColumns(activeController.table);
        if (activeController.regions && !activeController.regionDraft) activeController.regionDraft = extraState(activeController.table, activeController.regions);
        var detailTab = modal.querySelector('[data-fs-tab=detail]');
        if (detailTab) detailTab.textContent = activeController.regions ? '明细' : '栏目';
        var hint = modal.querySelector('.wms-field-settings__hint');
        var report = activeController.regions?.report;
        if (hint) {
            if (report) hint.textContent = '表头设置适用于本报表，隐藏的条件仍参与查询。明细设置仅用于当前表格。';
            else hint.textContent = activeController.regions
                ? '个人显示偏好保存在当前浏览器，不改变单据数据或权限。'
                : '调整内容保存在当前浏览器，仅应用于当前表格。';
        }
        var headerTab = modal.querySelector('[data-fs-tab=head]'); if (headerTab) headerTab.hidden = !activeController.regions;
        var summaryTab = modal.querySelector('[data-fs-tab=summary]'); if (summaryTab) summaryTab.hidden = !activeController.regions || !!report;
        var footerTab = modal.querySelector('[data-fs-tab=foot]'); if (footerTab) footerTab.hidden = !activeController.regions || !!report;
        // Keep focus inside an enclosing Bootstrap modal's own focus boundary.
        var target = modal.querySelector('[data-fs-scope]');
        if (target) {
            var explicit = button.getAttribute?.('data-field-settings-caption') || button.getAttribute?.('aria-label') || '';
            var name = explicit.replace(/(?:栏目|字段)设置$/, '').trim();
            if (!name) {
                var ownCaption = activeController.table?.querySelector?.('caption')?.textContent?.trim();
                var shell = document.getElementById?.('wmsDocumentPage');
                var docName = shell?.dataset?.kind?.trim() || document.getElementById?.('wmsDocumentName')?.textContent?.trim();
                var pageName = document.querySelector?.('#wmsDocumentBody .page-header h2,.main-content .page-header h2,main h2,main h3,main h4')?.textContent?.trim();
                name = (activeController.regions && !report ? docName : ownCaption) || pageName ||
                    (report ? '当前报表' : activeController.regions ? '当前单据' : '当前表格');
            }
            target.textContent = '当前设置：' + name;
            var targets = activeController.targets;
            if (targets) {
                var picker = document.createElement('select');
                picker.setAttribute('aria-label', '选择设置表格');
                picker.dataset.fsTarget = '';
                targets.forEach(function(draft, index) {
                    var caption = draft.table.dataset.fieldSettingsCaption || (draft.regions ? '单据明细' : draft.table.id);
                    picker.add(new Option(caption, String(index), false, draft === activeController));
                });
                picker.addEventListener('change', function() {
                    activeController = targets[Number(picker.value)];
                    showController(button);
                    target.querySelector('[data-fs-target]').focus();
                });
                target.textContent = '当前设置：';
                target.appendChild(picker);
            }
        }
        var dialogParent = button.closest('.modal.show') || document.body;
        if (modal.parentElement !== dialogParent) dialogParent.appendChild(modal);
        modal.querySelector('[data-fs-search]').value = '';
        var fieldsOnly = activeController.regions && !activeController.columns?.length;
        if (detailTab) detailTab.hidden = !!fieldsOnly;
        modal.querySelector(fieldsOnly ? '[data-fs-tab="head"]' : '[data-fs-tab="detail"]').click();
        var move = modal.querySelector('.wms-field-settings__move');
        if (move) move.hidden = (!!activeController.adapter && !activeController.adapter.allowOrder) || activeController.table?.dataset?.wmsColumnLayout === 'grouped';
        renderAdapterOptions(modal);
        renderRows(modal, activeController);
        if (modal.hidden) fieldSettingsReturnFocus = button._wmsFieldSettingsFocusTarget || button;
        adapterReturnFocus = activeController.adapter?.returnFocus || null;
        modal.hidden = false;
        modal.querySelector('[data-fs-search]').focus();
    }

    function installDocumentSettingsEntry() {
        var header = document.getElementById('wmsDocumentPage');
        var body = document.getElementById('wmsDocumentBody');
        var heading = header?.querySelector('.wms-document-heading');
        if (!body || !heading) return;
        var grid = body.querySelector('table[data-sheet-lines],table[data-wms-doc-primary-grid]') || body.querySelector('table#materialTable,table#docTable,table#adjustmentTable,table#openingGrid,table#openingStockReadTable,table#mrpRequirements');
        grid ||= body.querySelector('form[data-sheet-form][data-wms-doc-fields-only]');
        if (!grid || grid.dataset.disableFieldSettings === 'true' || !prepareTable(grid)) return;
        // Hidden iframes have no layout boxes. The stable grid and control IDs are the source of truth.
        var button = document.querySelector('[data-wms-sheet-field-settings]') || document.getElementById('columnSettingsBtn');
        if (!button && grid.id) {
            button = Array.from(body.querySelectorAll('button[data-field-settings-table]')).find(function(el) {
                return el.dataset.fieldSettingsTable === grid.id && !el.closest('.modal,dialog');
            });
        }
        if (!button) {
            button = document.createElement('button');
            button.type = 'button';
            button.textContent = '栏目设置';
        }
        button.classList.remove('dropdown-item');
        button.classList.add('btn', 'btn-sm', 'btn-outline-secondary');
        button.dataset.wmsSheetFieldSettings = '';
        button.dataset.fieldSettingsGroup = 'sheet';
        button._wmsFieldSettingsGrid = grid;
        if (grid.id) button.dataset.fieldSettingsTable = grid.id;
        var actions = document.getElementById('wmsDocumentActions');
        var parent = actions || heading;
        if (button.parentElement !== parent) {
            var item = button.closest('li');
            if (actions) actions.insertBefore(button, actions.querySelector(':scope > [data-doc-more]'));
            else heading.appendChild(button);
            if (item && !item.children.length) item.remove();
        }
    }

    const configurableWorkbenchSections = new Map([
        ['pending_arrival', ['待到货', '供应商']],
        ['pending_shipment', ['待发货', '客户']],
        ['today_inbound_pending', ['今日待收', '供应商']],
        ['today_outbound_pending', ['今日待出', '部门']]
    ]);

    function mountWorkbenchTables(root) {
        root.querySelectorAll('[data-wms-ai-workbench-section]').forEach(function(section) {
            const key = section.dataset?.wmsAiWorkbenchSection;
            const labels = configurableWorkbenchSections.get(key);
            if (!labels) return;
            const table = section.querySelector('table');
            if (!table || table.dataset.wmsWorkbenchReady) return;
            const detail = section.dataset.wmsAiWorkbenchDetail === 'true';
            const headers = [
                ['reference', '单据或跟进对象', true],
                ['party', labels[1], false],
                ['description', '业务明细', true]
            ];
            if (!detail) headers.push(['actions', '操作', true]);
            const head = table.tHead?.rows[0] || table.createTHead().insertRow();
            if (head.cells.length && head.cells.length !== headers.length) return;
            headers.forEach(function([field, label, required], index) {
                const existing = head.cells[index];
                const th = existing || document.createElement('th');
                th.dataset.columnKey = field;
                th.dataset.fieldSettingsRequired = String(required);
                if (!existing) {
                    th.scope = 'col';
                    th.textContent = label;
                    head.appendChild(th);
                }
            });
            table.tBodies[0]?.querySelectorAll('tr').forEach(function(row) {
                if (row.cells.length !== headers.length) {
                    if (row.cells.length === 1 && row.cells[0].colSpan === headers.length) row.cells[0].dataset.wmsEmptyFullspan = '';
                    return;
                }
                headers.forEach(function([field], index) { row.cells[index].dataset.columnKey = field; });
            });
            table.id = 'wms-ai-' + key + (detail ? '-detail' : '-preview');
            table.dataset.fieldSettingsKey = table.id;
            table.dataset.wmsColumnContext = 'list';
            table.dataset.wmsColumnLayout = 'grouped';
            table.dataset.mobileLiveTable = '';
            table.dataset.disableAutoResize = 'true';
            table.dataset.wmsWorkbenchReady = 'true';
            table.dataset.fieldSettingsGroup = 'ai-workbench';
            table.dataset.fieldSettingsCaption = labels[0];
            if (document.querySelector('button[data-field-settings-group="ai-workbench"]')) return;
            const toolbar = document.createElement('div');
            toolbar.className = 'd-flex p-2 no-print';
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'btn btn-outline-secondary btn-sm';
            button.dataset.fieldSettingsTable = table.id;
            button.dataset.fieldSettingsGroup = 'ai-workbench';
            button.textContent = '栏目设置';
            toolbar.appendChild(button);
            const wrapper = table.closest('.table-responsive') || table;
            wrapper.parentNode.insertBefore(toolbar, wrapper);
        });
    }

    function initializeTables(scope) {
        scope = scope?.querySelectorAll ? scope : document;
        // A standalone sheet (e.g. project BOM) owns its columns via openAdapter.
        if (document.body?.dataset?.wmsFieldSettingsAdapterOnly !== undefined) return;
        mountWorkbenchTables(scope);
        scope.querySelectorAll('table').forEach(function(table) {
            if (table.dataset && table.dataset.disableFieldSettings === 'true') return;
            // 异步报表首次加载尚无结果列，也要恢复表头并监听首批明细（包括空结果）。
            if (!prepareTable(table) && !(table.dataset?.wmsColumnContext === 'report' && table.tHead && table.tBodies[0])) return;
            var regions = extraColumns(table);
            if (regions) applyRegions(regions, extraState(table,regions));
            if (table.dataset.fieldSettingsReady) return;
            table.dataset.fieldSettingsReady = '1';
            var columns = columnsOf(table);
            var controller = { table: table, columns: columns, state: readState(table, columns) };
            table._wmsFieldSettingsController = controller;
            applyState(controller);
            // The mobile card pass can precede the field-settings bootstrap on first load.
            if (table.dataset.mobileCardsReady === 'true' && typeof initMobileListCards === 'function') {
                initMobileListCards(table);
            }
            var fsObserver = new MutationObserver(function() {
                if (table._wmsBulkMutating || (table.dataset && table.dataset.detailSortSuspend === '1')) return;
                if (table.isConnected !== false) refreshSavedFieldSettings(controller);
            });
            fsObserver.observe(table.tBodies[0] || table, { childList: true, subtree: false });
            if (window.WmsSheet && window.WmsSheet.signal) {
                window.WmsSheet.signal.addEventListener('abort', function() { fsObserver.disconnect(); }, { once: true });
            }
        });
        scope.querySelectorAll('form[data-sheet-form][data-wms-doc-fields-only]').forEach(function(form) {
            if (form.closest('#wmsDocumentBody')?.querySelector('table[data-sheet-lines],table[data-wms-doc-primary-grid]')) return;
            var regions = extraColumns(form);
            if (regions) applyRegions(regions, extraState(form, regions));
        });
        if (scope === document) installDocumentSettingsEntry();
    }

    // 落点处理内同步保存。等 drop 冒泡到表格时，明细观察器可能已经恢复旧顺序。
    function saveListOrder(table) {
        const controller = table._wmsFieldSettingsController;
        if (!controller || !table.dataset.wmsLayoutScope) return false;
        const order = Array.from(table.tHead.rows[0].cells, th => th.dataset.columnKey);
        const state = readState(table, controller.columns);
        if (order.some((key, index) => key !== state.order[index])) {
            controller.state = { ...state, order };
            save(controller);
        }
        return true;
    }

    function reconcileTable(table) {
        const controller = table?._wmsFieldSettingsController;
        if (!controller) {
            if (table?.parentElement) initializeTables(table.parentElement);
            return;
        }
        controller.columns = columnsOf(table);
        refreshSavedFieldSettings(controller);
    }

    document.addEventListener('click', function(event) {
        var button = event.target.closest('button,a');
        if (!button || button.closest('#wmsFieldSettingsBackdrop') || button.hasAttribute?.('data-field-settings-adapter')) return;
        var text = (button.textContent || '').replace(/\s+/g, '');
        if (text !== '字段设置' && text !== '栏目设置' && button.id !== 'columnSettingsBtn' && !button.hasAttribute('data-field-settings-table') && !button.hasAttribute('data-field-settings-selector')) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        open(button);
    }, true);
    document.addEventListener('DOMContentLoaded', initializeTables);
    window.WmsFieldSettings = { open: open, openAdapter: openAdapter,
        withMissingColumns: withMissingColumns, mountWorkbench: function(root) {
        try { initializeTables(root); }
        catch (error) { console.warn('Workbench column settings unavailable', error); }
    }, saveListOrder: saveListOrder, reconcile: reconcileTable, refresh: initializeTables, isOpen: function() { return !!activeController; } };
})();
