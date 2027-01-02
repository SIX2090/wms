// ==================== 草稿自动保存 ====================
(function() {
    const _draftBusinessType = (document.querySelector('[name="business_type"]')?.value || '采购入库').trim();
    const _draftOrderId = (document.querySelector('[name="order_id"]')?.value || '').trim() || 'new';
    const workspaceDraft = !!document.getElementById('wmsDocumentPage');
    // The server omits the price header in quantity mode. A hidden-by-preference header still exists.
    const draftLayout = document.querySelector('#materialTable thead th[data-column-key="price"]')
        ? ':v2:priced' : ':v2:quantity';
    const getDraftKey = () => {
        const tabId = (window.frameElement && (window.frameElement.dataset?.wmsTabId || window.frameElement.wmsTabId)) || '';
        return 'wms:in_order_draft:' + _draftBusinessType + ':' + _draftOrderId + (tabId ? ':' + tabId : '') + draftLayout;
    };
    const draftLineIds = new Set();
    function restoreDraftLineId(row, value) {
        const id = String(value || '');
        row.dataset.lineId = draftLineIds.has(id) ? id : '';
    }
    const AUTO_SAVE_INTERVAL = 30000; // 30秒自动保存
    let autoSaveTimer = null;
    let isDirty = false;

    // 名称不能唯一确定往来单位。只保存当前选择，其他隐藏字段仍不参与恢复。
    function captureDraftParty() {
        const input = document.getElementById('supplierSearch');
        const hidden = document.getElementById('supplierIdHidden');
        if (!input || input.readOnly || input.disabled || !hidden || hidden.disabled) return {};
        return { receiptParty: hidden.value ? JSON.stringify([hidden.name, hidden.value, input.value]) : '' };
    }

    function restoreDraftParty(header) {
        if (!Object.hasOwn(header, 'receiptParty')) return;
        const input = document.getElementById('supplierSearch');
        const hidden = document.getElementById('supplierIdHidden');
        if (!input || input.readOnly || input.disabled || !hidden || hidden.disabled) return;
        hidden.value = '';
        if (!header.receiptParty) return;
        const page = JSON.parse(document.getElementById('in-order-add-data').textContent);
        const party = page.partyField === hidden.name && page.suppliers.find(item =>
            item.name === input.value && JSON.stringify([page.partyField, String(item.id), item.name]) === header.receiptParty);
        if (party) hidden.value = String(party.id);
        else if (typeof showToast === 'function') showToast('原往来单位已变化，请重新选择。', 'warning');
    }

    function hasDraftContent(formData) {
        return !!(
            (formData.rows && formData.rows.length > 0) ||
            (formData.supplier && formData.supplier.trim()) ||
            (formData.remark && formData.remark.trim())
        );
    }

    // 保存草稿到 localStorage
    function saveDraft(force) {
        if (workspaceDraft) return window.inOrderDraftGuard?.saveNow();
        if (!force && !isDirty) return;
        const formData = collectFormData();
        if (!force && !hasDraftContent(formData)) return;
        try {
            localStorage.setItem(getDraftKey(), JSON.stringify({
                data: formData,
                timestamp: Date.now()
            }));
            showDraftSavedTip();
        } catch (e) {
            // localStorage 满或禁用时静默降级
        }
    }

    // 收集表单数据
    function collectFormData() {
        const isProductIn = document.querySelector?.('[name="business_type"]')?.value === '产品入库';
        const rows = [];
        document.querySelectorAll('#materialTable tbody tr').forEach(function(row) {
            const numberInput = row.querySelector('.line-contract-no');
            const rowData = {
                line_id: row.dataset.lineId || '',
                material_code: row.querySelector('.material-code')?.value || '',
                material_name: row.querySelector('.material-name')?.value || '',
                spec: row.querySelector('.material-spec')?.value || '',
                unit: row.querySelector('.material-unit')?.value || '',
                quantity: row.querySelector('.material-qty')?.value || '',
                price: row.querySelector('.material-price')?.value || '',
                box_no: row.querySelector('.material-box-no')?.value || '',
                batch_no: row.querySelector('.material-batch-no')?.value || '',
                expiry_date: row.querySelector('.material-expiry')?.value || '',
                contract_no: numberInput?.value || '',
                project_name: row.querySelector('.line-project-name')?.value || '',
                is_customer_supplied: !!row.querySelector('.line-customer-supplied')?.checked,
                source_purchase_order_item_id: row.dataset.sourcePurchaseOrderItemId || '',
                source_purchase_order_no: row.dataset.sourcePurchaseOrderNo || '',
                remark: row.querySelector('.material-remark')?.value || ''
            };
            if (WMS.purchaseReceiptContractLookup && numberInput?.dataset.archiveContractNo === rowData.contract_no.trim()) {
                rowData.contract_id = numberInput.dataset.archiveContractId || '';
                rowData.archive_project = numberInput.dataset.archiveProject || '';
            }
            if (rowData.material_code || rowData.material_name || (isProductIn && (rowData.box_no || rowData.quantity || rowData.spec || rowData.unit))) {
                const pack = window.WMS?.capturePackDraft?.(row);
                if (pack) rowData.packDraft = pack;
                rows.push(rowData);
            }
        });

        return {
            customer_id: document.querySelector('#productCustomer')?.value || '',
            contract_no: document.querySelector('[name="contract_no"]')?.value || '',
            project_name: document.querySelector('[name="project_name"]')?.value || '',
            supplier: document.querySelector('#supplierSearch')?.value || '',
            supplier_id: document.querySelector('#supplierIdHidden')?.value || '',
            // BUG-2026-09-27-002：'#warehouseSelect' 元素在本模板中不存在，
            // 取值恒为 undefined→''，导致自动草稿永远存不到仓库、恢复也回填不了。
            // 统一改用真实存在的 [name="warehouse_id"]。
            warehouse_id: document.querySelector('[name="warehouse_id"]')?.value || '',
            location: document.querySelector('[name="location"]')?.value || '',
            auto_push_requisition: !!document.querySelector('[name="auto_push_requisition"]')?.checked,
            // BUG-2026-09-27-002：'#remarkInput' 同样不存在，改用 [name="remark"]
            // （与 1465/1633 行提交路径、2181/2427 行读取路径保持一致）。
            remark: document.querySelector('[name="remark"]')?.value || '',
            rows: rows
        };
    }

    // 恢复草稿
    function restoreDraft() {
        if (workspaceDraft) return window.inOrderDraftGuard?.restore();
        try {
            const stored = localStorage.getItem(getDraftKey());
            if (!stored) return;

            const draft = JSON.parse(stored);
            const data = draft.data;

            if (document.querySelector('#productCustomer')) {
                ['customer_id', 'contract_no', 'project_name'].forEach(function(field) {
                    const input = document.querySelector('[name="' + field + '"]');
                    if (input && data[field] !== undefined) input.value = data[field];
                });
            }
            // 恢复供应商
            if (data.supplier) {
                const supplierInput = document.querySelector('#supplierSearch');
                if (supplierInput) supplierInput.value = data.supplier;
            }
            if (data.supplier_id) {
                const supplierHidden = document.querySelector('#supplierIdHidden');
                if (supplierHidden) supplierHidden.value = data.supplier_id;
            }

            // 恢复仓库（BUG-2026-09-27-002：改用真实存在的 [name="warehouse_id"]）
            if (data.warehouse_id) {
                const warehouseSelect = document.querySelector('[name="warehouse_id"]');
                if (warehouseSelect) warehouseSelect.value = data.warehouse_id;
            }

            if (data.location) {
                const locationInput = document.querySelector('[name="location"]');
                if (locationInput) locationInput.value = data.location;
            }
            if (data.auto_push_requisition !== undefined) {
                const autoPushEl = document.querySelector('[name="auto_push_requisition"]');
                if (autoPushEl) autoPushEl.checked = !!data.auto_push_requisition;
            }

            // 恢复备注（BUG-2026-09-27-002：改用真实存在的 [name="remark"]）
            if (data.remark) {
                const remarkInput = document.querySelector('[name="remark"]');
                if (remarkInput) remarkInput.value = data.remark;
            }

            // 恢复明细行
            if (data.rows && data.rows.length > 0) {
                // 清空现有空行
                const tbody = document.querySelector('#materialTable tbody');
                if (tbody) tbody.innerHTML = '';

                // 添加草稿中的行
                data.rows.forEach(function(rowData) {
                    addNewRow();
                    const lastRow = document.querySelector('#materialTable tbody tr:last-child');
                    if (lastRow) {
                        restoreDraftLineId(lastRow, rowData.line_id);
                        if (rowData.material_code) {
                            const codeInput = lastRow.querySelector('.material-code');
                            if (codeInput) codeInput.value = rowData.material_code;
                            const cached = typeof findMaterialByCode === 'function' ? findMaterialByCode(rowData.material_code) : null;
                            if (cached && typeof fillMaterialFields === 'function') fillMaterialFields(lastRow, cached);
                        }
                        if (rowData.material_name) {
                            const nameInput = lastRow.querySelector('.material-name');
                            if (nameInput) nameInput.value = rowData.material_name;
                        }
                        if (rowData.spec) {
                            const specInput = lastRow.querySelector('.material-spec');
                            if (specInput) specInput.value = rowData.spec;
                        }
                        if (rowData.unit) {
                            const unitInput = lastRow.querySelector('.material-unit');
                            if (unitInput) unitInput.value = rowData.unit;
                        }
                        if (rowData.quantity) {
                            const qtyInput = lastRow.querySelector('.material-qty');
                            if (qtyInput) qtyInput.value = rowData.quantity;
                        }
                        if (rowData.price) {
                            const priceInput = lastRow.querySelector('.material-price');
                            if (priceInput) priceInput.value = rowData.price;
                        }
                        const boxInput = lastRow.querySelector('.material-box-no');
                        if (boxInput) boxInput.value = rowData.box_no || '';
                        if (rowData.batch_no) {
                            const batchInput = lastRow.querySelector('.material-batch-no');
                            if (batchInput) batchInput.value = rowData.batch_no;
                        }
                        if (rowData.expiry_date) {
                            const expiryInput = lastRow.querySelector('.material-expiry');
                            if (expiryInput) expiryInput.value = rowData.expiry_date;
                        }
                        if (rowData.contract_no) {
                            const cInput = lastRow.querySelector('.line-contract-no');
                            if (cInput) cInput.value = rowData.contract_no;
                        }
                        if (rowData.project_name) {
                            const pInput = lastRow.querySelector('.line-project-name');
                            if (pInput) pInput.value = rowData.project_name;
                        }
                        if (WMS.purchaseReceiptContractLookup && rowData.contract_id) {
                            WMS.ContractAutocomplete.setReceiptSelection(lastRow.querySelector('.line-contract-no'),
                                rowData.contract_id, rowData.contract_no.trim(), rowData.archive_project);
                        }
                        if (rowData.is_customer_supplied) {
                            const csInput = lastRow.querySelector('.line-customer-supplied');
                            if (csInput) csInput.checked = true;
                        }
                        if (rowData.source_purchase_order_item_id) {
                            lastRow.dataset.sourcePurchaseOrderItemId = rowData.source_purchase_order_item_id;
                        }
                        if (rowData.source_purchase_order_no) {
                            lastRow.dataset.sourcePurchaseOrderNo = rowData.source_purchase_order_no;
                        }
                        if (rowData.remark) {
                            const remarkInput = lastRow.querySelector('.material-remark');
                            if (remarkInput) remarkInput.value = rowData.remark;
                        }
                        window.WMS?.restorePackDraft?.(lastRow, rowData.packDraft);
                        if (typeof calcAmount === 'function') calcAmount(lastRow);
                    }
                });

                // 计算金额
                if (typeof calcTotal === 'function') {
                    calcTotal();
                }
            }

            showDraftRestoredTip();
        } catch (e) {
            // 草稿损坏时忽略
        }
    }

    // 显示保存提示
    function showDraftSavedTip() {
        const tip = document.createElement('div');
        tip.className = 'draft-saved-tip';
        tip.innerHTML = '<i class="bi bi-check-circle"></i> 草稿已自动保存';
        tip.style.cssText = 'position:fixed;bottom:20px;right:20px;background:#52c41a;color:#fff;padding:8px 16px;border-radius:4px;z-index:9999;font-size:13px;opacity:0;transition:opacity 0.3s;';
        document.body.appendChild(tip);
        setTimeout(() => tip.style.opacity = '1', 10);
        setTimeout(() => {
            tip.style.opacity = '0';
            setTimeout(() => tip.remove(), 300);
        }, 2000);
    }

    // 显示恢复提示
    function showDraftRestoredTip() {
        if (typeof showToast === 'function') {
            showToast('已恢复上次未保存的草稿', 'info');
        }
    }

    // 清除草稿
    function clearDraft() {
        isDirty = false;
        const form = document.querySelector('#addForm');
        if (form) form.dataset.modified = 'false';
        try {
            if (!workspaceDraft) localStorage.removeItem(getDraftKey());
        } catch (e) {
            // 忽略存储清理异常
        }
        if (window.WMS && window.WMS.activeDocumentDraft && typeof window.WMS.activeDocumentDraft.clear === 'function') {
            window.WMS.activeDocumentDraft.clear();
        }
    }

    // 页面加载后绑定 #addForm 脏状态、统一草稿恢复横幅与离开保护
    ;(globalThis.WmsSheet?.events(document) || document).addEventListener('DOMContentLoaded', function() {
        const form = document.querySelector('#addForm');
        const clearManagedInterval = globalThis.WmsSheet?.clearInterval || (typeof clearInterval === 'function' ? clearInterval : function() {});
        const scheduleAutoSave = function() {
            if (workspaceDraft) return;
            clearManagedInterval(autoSaveTimer);
            autoSaveTimer = (globalThis.WmsSheet?.interval || setInterval)(function() { saveDraft(false); }, AUTO_SAVE_INTERVAL);
        };
        const markDirty = function() {
            isDirty = true;
            if (form) form.dataset.modified = 'true';
            scheduleAutoSave();
        };

        scheduleAutoSave();

        if (form) {
            ;(globalThis.WmsSheet?.events(form) || form).addEventListener('input', markDirty);
            ;(globalThis.WmsSheet?.events(form) || form).addEventListener('change', markDirty);
            // 仅显式保存并收到回执后清草稿，阻止扫码回车触发浏览器原生提交。
            ;(globalThis.WmsSheet?.events(form) || form).addEventListener('submit', function(event) { event.preventDefault(); });
        }

        document.querySelectorAll('#materialTableBody tr').forEach(row => {
            if (row.dataset.lineId) draftLineIds.add(row.dataset.lineId);
        });
        // 接入全站统一 DocumentDraft（顶部非侵入恢复横幅 + 与 DocumentGrid 右键删行/粘贴联动）
        if (window.WMS && window.WMS.DocumentDraft && form) {
            const draftBusinessType = (document.querySelector('[name="business_type"]')?.value || '').trim() || 'default';
            const editOrderId = (document.querySelector('[name="order_id"]')?.value || '').trim();
            window.inOrderDraftGuard = window.WMS.DocumentDraft.attach({
                scope: 'in_order:' + draftBusinessType + ':' + (editOrderId || 'new') + draftLayout,
                form: 'addForm',
                bodyId: 'materialTableBody',
                readonly: !!document.querySelector('#addForm fieldset[disabled]'),
                batchRestore: true,
                captureHeaderExtras: captureDraftParty,
                restoreHeaderExtras: restoreDraftParty,
                createRow: typeof addNewRow === 'function' ? addNewRow : undefined,
                renumberRows: typeof renumberRows === 'function' ? renumberRows : undefined,
                captureRowMeta: row => ({...captureReceiptRowMeta(row), lineId: row.dataset.lineId || ''}),
                restoreRowMeta: (row, meta) => {
                    restoreReceiptRowMeta(row, meta);
                    restoreDraftLineId(row, meta?.lineId);
                },
                recalcRow: function(row) { if (typeof calcAmount === 'function') calcAmount(row); },
                recalcTotal: function() { if (typeof calcTotal === 'function') calcTotal(); },
                restoreMaterialCode: function(row, code) {
                    const input = row.querySelector('.material-code');
                    if (input) input.value = code || '';
                    const cached = typeof findMaterialByCode === 'function' ? findMaterialByCode(code) : null;
                    if (cached && typeof fillMaterialFields === 'function') {
                        fillMaterialFields(row, cached);
                    }
                }
            });
        }

        // 离开页面前提示（仅在真实编辑且非提交跳转时触发）
        ;(globalThis.WmsSheet?.events(window) || window).addEventListener('beforeunload', function(e) {
            if (!workspaceDraft && form && form.dataset.modified === 'true' && !inOrderSubmitting) {
                e.preventDefault();
                e.returnValue = '';
            }
        });
    });

    // 暴露全局方法（submitForm 直接调用 clearDraft）
    window.clearDraft = clearDraft;
    window.WmsDraft = {
        save: function() { saveDraft(true); },
        restore: restoreDraft,
        clear: clearDraft
    };
})();
