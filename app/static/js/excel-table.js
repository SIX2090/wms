/**
 * Excel风格可编辑表格组件
 * 提供类似Excel的编辑体验：键盘导航、快速编辑、批量操作
 */

class ExcelTable {
    constructor(tableId, options = {}) {
        this.table = document.getElementById(tableId);
        if (!this.table) {
            console.error('Table not found:', tableId);
            return;
        }

        this.options = {
            editableFields: options.editableFields || ['quantity', 'price'],
            onSave: options.onSave || null,
            onError: options.onError || null,
            autoSave: options.autoSave !== false,
            enableKeyboard: options.enableKeyboard !== false,
            enableCopyPaste: options.enableCopyPaste !== false,
            ...options
        };

        this.currentCell = null;
        this.isEditing = false;
        this.editHistory = [];

        this.init();
    }

    init() {
        // _boundListeners 收集所有由本实例注册到外部 DOM 节点（table/cell/document）
        // 的事件监听器，destroy() 时统一 removeEventListener，避免实例销毁后仍残留
        // 监听器导致内存泄漏和重复触发（多次 init 时旧实例的 handler 还在）。
        this._boundListeners = [];
        this.setupEditableCells();
        if (this.options.enableKeyboard) {
            this.setupKeyboardNavigation();
        }
        if (this.options.enableCopyPaste) {
            this.setupCopyPaste();
        }
        this.setupCellSelection();
    }

    /**
     * 注册事件监听器并记录到 _boundListeners，便于 destroy() 时统一移除。
     */
    _on(target, event, handler, options) {
        target.addEventListener(event, handler, options);
        this._boundListeners.push({ target, event, handler, options });
    }

    /**
     * 设置可编辑单元格
     */
    setupEditableCells() {
        const cells = this.table.querySelectorAll('.editable-cell');
        cells.forEach(cell => {
            if (cell._excelTableHandlers) {
                cell.removeEventListener('dblclick', cell._excelTableHandlers.dblclick);
                cell.removeEventListener('click', cell._excelTableHandlers.click);
                cell.removeEventListener('keydown', cell._excelTableHandlers.keydown);
            }

            const handlers = {
                dblclick: (e) => {
                    e.stopPropagation();
                    this.startEdit(cell);
                },
                click: (e) => {
                    e.stopPropagation();
                    this.selectCell(cell);
                },
                keydown: (e) => {
                    if (!this.isEditing && this.isNumberKey(e.key)) {
                        this.startEdit(cell, e.key);
                        e.preventDefault();
                    }
                }
            };
            cell._excelTableHandlers = handlers;
            // 走 _on 以便 destroy() 时统一回收
            this._on(cell, 'dblclick', handlers.dblclick);
            this._on(cell, 'click', handlers.click);
            this._on(cell, 'keydown', handlers.keydown);
        });
    }

    /**
     * 判断是否为数字键
     */
    isNumberKey(key) {
        return /^[0-9.]$/.test(key);
    }

    /**
     * 选中单元格
     */
    selectCell(cell) {
        // 移除之前的选中状态
        const prevSelected = this.table.querySelector('.cell-selected');
        if (prevSelected) {
            prevSelected.classList.remove('cell-selected');
        }

        // 添加选中状态
        cell.classList.add('cell-selected');
        this.currentCell = cell;
        cell.focus();
    }

    /**
     * 开始编辑
     */
    startEdit(cell, initialValue = null) {
        if (this.isEditing) return;
        if (cell.querySelector('input')) return;

        const field = cell.dataset.field;
        const value = cell.dataset.value || cell.textContent.replace(/[¥,]/g, '').trim();
        const itemId = cell.closest('tr').dataset.id;

        // 区分文本字段与数字字段：remark 等文本字段用 text 输入框且不做数字校验，
        // 否则用户双击备注单元格会弹出数字框，输入文本必然 parseFloat 失败
        const isTextField = (field === 'remark' || field === 'remarks' || field === 'note' || field === 'box_no');
        const input = document.createElement('input');
        input.type = isTextField ? 'text' : 'number';
        if (field === 'box_no') input.maxLength = 100;
        input.step = isTextField ? undefined : (cell.hasAttribute?.('data-legacy-quantity') ? '0.0001' : '0.01');
        input.className = 'excel-edit-input';
        // 文本字段应使用原始文本内容，而非去除货币符号后的数值
        input.value = initialValue !== null ? initialValue : (isTextField ? cell.textContent.trim() : value);

        // 保存原始内容
        const originalContent = cell.innerHTML;
        const originalValue = value;

        // 替换为输入框
        cell.innerHTML = '';
        cell.appendChild(input);
        cell.classList.add('cell-editing');
        this.isEditing = true;
        this.currentCell = cell;

        // 聚焦并选中
        input.focus();
        if (initialValue === null) {
            input.select();
        }

        // 保存函数
        const saveEdit = () => {
            // 文本字段直接取输入值，不做数字校验
            if (isTextField) {
                const newText = input.value.trim();
                if (newText === originalValue) {
                    this.cancelEdit(cell, originalContent, originalValue);
                    return;
                }
                this.saveCell(cell, itemId, field, newText, originalContent, originalValue);
                return;
            }

            const newValue = parseFloat(input.value);

            // 验证
            if (isNaN(newValue) || newValue < 0) {
                this.showError('请输入有效的数值');
                this.cancelEdit(cell, originalContent, originalValue);
                return;
            }

            // 如果值没变，直接取消
            if (newValue === parseFloat(originalValue)) {
                this.cancelEdit(cell, originalContent, originalValue);
                return;
            }

            // 保存
            this.saveCell(cell, itemId, field, newValue, originalContent, originalValue);
        };

        // 取消函数
        const cancelEdit = () => {
            this.cancelEdit(cell, originalContent, originalValue);
        };

        // 事件监听
        input.addEventListener('blur', saveEdit);
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                input.blur(); // 触发保存
                // Enter后移动到下一行同列
                setTimeout(() => {
                    if (!this.isEditing) {
                        this.moveToNextRow(cell);
                    }
                }, 100);
            } else if (e.key === 'Escape') {
                e.preventDefault();
                cancelEdit();
            } else if (e.key === 'Tab') {
                e.preventDefault();
                input.blur(); // 触发保存
                // Tab后移动到下一列
                setTimeout(() => {
                    if (!this.isEditing) {
                        if (e.shiftKey) {
                            this.moveToPrevCell(cell);
                        } else {
                            this.moveToNextCell(cell);
                        }
                    }
                }, 100);
            }
        });
    }

    /**
     * 取消编辑
     */
    cancelEdit(cell, originalContent, originalValue) {
        cell.innerHTML = originalContent;
        cell.dataset.value = originalValue;
        cell.classList.remove('cell-editing');
        this.isEditing = false;
        this.selectCell(cell);
    }

    /**
     * 保存单元格
     */
    saveCell(cell, itemId, field, newValue, originalContent, originalValue) {
        const row = cell.closest('tr');
        const quantityCell = row.querySelector('[data-field="quantity"]');
        const priceCell = row.querySelector('[data-field="price"]');
        const remarkCell = row.querySelector('[data-field="remark"], [data-field="remarks"], [data-field="note"]');

        // 区分文本字段（remark/remarks/note）与数字字段
        const isTextField = (field === 'remark' || field === 'remarks' || field === 'note' || field === 'box_no');

        const formData = new FormData();
        formData.append('id', itemId);
        formData.append('quantity', field === 'quantity' ? newValue : (quantityCell?.dataset.value || 0));
        if (field === 'quantity' && cell.dataset.salesSource) {
            const preview = window.WMS?.reviewedQuantity?.(cell.querySelector('input'));
            if (preview !== undefined) formData.append('quantity_preview', preview);
        }
        formData.append('price', field === 'price' ? newValue : (priceCell?.dataset.value || 0));
        // 后端通过 request.form.get('remark') 读取备注，必须显式 append，
        // 否则文本字段的编辑值不会发送到服务端，导致 remark 始终保存为旧值
        if (field === 'box_no') {
            formData.append('box_no', newValue);
            if (remarkCell) formData.append('remark', remarkCell.dataset.value || remarkCell.textContent.trim());
        } else if (isTextField) {
            formData.append('remark', newValue);
        } else if (remarkCell) {
            // 编辑数字字段时也要把当前备注回传，避免后端把 remark 置空
            formData.append('remark', remarkCell.dataset.value || remarkCell.textContent.trim());
        }

        // 显示保存中状态
        cell.innerHTML = '<span class="spinner-border spinner-border-sm"></span>';

        // 调用保存回调或默认保存
        const savePromise = this.options.onSave
            ? this.options.onSave(itemId, field, newValue, formData)
            : this.defaultSave(formData);

        savePromise
            .then(res => {
                if (res.status === 'success') {
                    this.showSuccess('保存成功');
                    // 更新显示
                    if (field === 'quantity' && Number.isFinite(res.quantity)) newValue = res.quantity;
                    cell.dataset.value = newValue;
                    // 文本字段直接显示原值，数字字段按货币/数值格式化
                    const displayValue = isTextField
                        ? newValue
                        : (field === 'price' ? '¥' + newValue.toFixed(2)
                            : cell.dataset.salesSource ? String(Number(newValue.toFixed(4))) : newValue.toFixed(2));
                    cell.textContent = displayValue;
                    cell.classList.remove('cell-editing');
                    this.isEditing = false;

                    // 文本字段不涉及金额计算，无需 updateAmount
                    if (!isTextField) {
                        this.updateAmount(row);
                    }

                    // 重新选中单元格
                    this.selectCell(cell);
                } else {
                    const error = new Error(res.msg || '保存失败');
                    error.code = res.code;
                    throw error;
                }
            })
            .catch(err => {
                this.showError(err.message || '保存失败');
                this.cancelEdit(cell, originalContent, originalValue);
                if (err.code === 'DOCUMENT_EDIT_CONFLICT' || err.data?.code === 'DOCUMENT_EDIT_CONFLICT') {
                    // Keep the pending value available to copy/check before refresh.
                    // Dataset and totals still represent the last accepted value.
                    this.startEdit(cell, String(newValue));
                }
                if (this.options.onError) {
                    this.options.onError(err);
                }
            });
    }

    /**
     * 默认保存方法（优先走统一传输层 WMS.api.postRaw，独立测试无 WMS.api 时降级 csrfFetch）
     */
    defaultSave(formData) {
        if (typeof window !== 'undefined' && window.WMS && window.WMS.api && typeof window.WMS.api.postRaw === 'function') {
            return window.WMS.api.postRaw('/in_order/item/update', formData);
        }
        return csrfFetch('/in_order/item/update', {
            method: 'POST',
            body: formData
        }).then(r => {
            if (!r.ok) {
                return r.json().catch(() => ({})).then(err => {
                    const msg = (err && err.msg) || ('保存失败 (' + r.status + ')');
                    const error = new Error(msg);
                    if (err && err.code) error.code = err.code;
                    error.data = err;
                    throw error;
                });
            }
            return r.json();
        });
    }

    /**
     * 更新金额列
     */
    updateAmount(row) {
        const quantityCell = row.querySelector('[data-field="quantity"]');
        const priceCell = row.querySelector('[data-field="price"]');
        const amountCell = row.querySelector('.text-end.fw-bold');

        if (quantityCell && priceCell && amountCell) {
            const quantity = parseFloat(quantityCell.dataset.value || 0);
            const price = parseFloat(priceCell.dataset.value || 0);
            const amount = window.WMSMoney.product(quantity, price);
            amountCell.textContent = '¥' + amount.toFixed(2);
        }

        // 更新合计
        this.updateTotal();
    }

    /**
     * 更新合计行
     */
    updateTotal() {
        const tbody = this.table.querySelector('tbody');
        const rows = tbody.querySelectorAll('tr[data-id]');
        let totalQty = 0;
        let hasSalesSource = false;
        let totalAmount = 0;

        rows.forEach(row => {
            const qtyCell = row.querySelector('[data-field="quantity"]');
            const priceCell = row.querySelector('[data-field="price"]');
            if (qtyCell && qtyCell.dataset.salesSource) hasSalesSource = true;
            if (qtyCell && priceCell) {
                const qty = parseFloat(qtyCell.dataset.value || 0);
                const price = parseFloat(priceCell.dataset.value || 0);
                totalQty += qty;
                totalAmount += window.WMSMoney.product(qty, price);
            }
        });

        // 更新合计行（PC-P2-08：真实 DOM 支持 data-total 定位，兼容严格 mock tfoot）
        const tfoot = this.table.querySelector('tfoot');
        if (tfoot) {
            const hasDataTotal = typeof tfoot.querySelectorAll === 'function'
                && tfoot.querySelectorAll('[data-total]').length > 0;
            const qtyTotal = hasDataTotal
                ? (tfoot.querySelector('[data-total="quantity"]') || tfoot.querySelector('td:nth-last-child(3)'))
                : tfoot.querySelector('td:nth-last-child(3)');
            const amountTotal = hasDataTotal
                ? (tfoot.querySelector('[data-total="amount"]') || tfoot.querySelector('td:nth-last-child(2)'))
                : tfoot.querySelector('td:nth-last-child(2)');
            if (qtyTotal) qtyTotal.textContent = hasSalesSource
                ? String(Number(totalQty.toFixed(4))) : totalQty.toFixed(2);
            if (amountTotal) amountTotal.textContent = '¥' + totalAmount.toFixed(2);
        }
        if (typeof document !== 'undefined' && typeof document.getElementById === 'function') {
            const headerAmount = document.getElementById('detailHeaderTotalAmount');
            if (headerAmount) headerAmount.textContent = '¥' + totalAmount.toFixed(2);
        }
    }

    /**
     * 键盘导航
     */
    setupKeyboardNavigation() {
        this._on(this.table, 'keydown', (e) => {
            if (this.isEditing) return;
            if (!this.currentCell) return;

            switch(e.key) {
                case 'ArrowRight':
                    e.preventDefault();
                    this.moveToNextCell(this.currentCell);
                    break;
                case 'ArrowLeft':
                    e.preventDefault();
                    this.moveToPrevCell(this.currentCell);
                    break;
                case 'ArrowDown':
                    e.preventDefault();
                    this.moveToNextRow(this.currentCell);
                    break;
                case 'ArrowUp':
                    e.preventDefault();
                    this.moveToPrevRow(this.currentCell);
                    break;
                case 'Enter':
                    e.preventDefault();
                    this.startEdit(this.currentCell);
                    break;
                case 'F2':
                    e.preventDefault();
                    this.startEdit(this.currentCell);
                    break;
            }
        });
    }

    /**
     * 移动到下一个单元格
     */
    moveToNextCell(cell) {
        const row = cell.closest('tr');
        const cells = Array.from(row.querySelectorAll('.editable-cell'));
        const currentIndex = cells.indexOf(cell);

        if (currentIndex < cells.length - 1) {
            this.selectCell(cells[currentIndex + 1]);
        } else {
            // 移动到下一行第一个可编辑单元格
            this.moveToNextRow(cell, true);
        }
    }

    /**
     * 移动到上一个单元格
     */
    moveToPrevCell(cell) {
        const row = cell.closest('tr');
        const cells = Array.from(row.querySelectorAll('.editable-cell'));
        const currentIndex = cells.indexOf(cell);

        if (currentIndex > 0) {
            this.selectCell(cells[currentIndex - 1]);
        } else {
            // 移动到上一行最后一个可编辑单元格
            this.moveToPrevRow(cell, true);
        }
    }

    /**
     * 移动到下一行
     */
    moveToNextRow(cell, toFirst = false) {
        const row = cell.closest('tr');
        const nextRow = row.nextElementSibling;

        if (nextRow && nextRow.dataset.id) {
            const cells = Array.from(nextRow.querySelectorAll('.editable-cell'));
            if (cells.length > 0) {
                if (toFirst) {
                    this.selectCell(cells[0]);
                } else {
                    // 移动到同列
                    const currentIndex = Array.from(row.querySelectorAll('.editable-cell')).indexOf(cell);
                    this.selectCell(cells[Math.min(currentIndex, cells.length - 1)]);
                }
            }
        }
    }

    /**
     * 移动到上一行
     */
    moveToPrevRow(cell, toLast = false) {
        const row = cell.closest('tr');
        const prevRow = row.previousElementSibling;

        if (prevRow && prevRow.dataset.id) {
            const cells = Array.from(prevRow.querySelectorAll('.editable-cell'));
            if (cells.length > 0) {
                if (toLast) {
                    this.selectCell(cells[cells.length - 1]);
                } else {
                    // 移动到同列
                    const currentIndex = Array.from(row.querySelectorAll('.editable-cell')).indexOf(cell);
                    this.selectCell(cells[Math.min(currentIndex, cells.length - 1)]);
                }
            }
        }
    }

    /**
     * 设置单元格选择
     */
    setupCellSelection() {
        // 点击表格外取消选中
        // 必须用 _on 注册到 document，destroy() 时才能正确 removeEventListener，
        // 否则实例销毁后 document 上仍残留 click handler，每次点击页面都会
        // 触发对已销毁实例 table 的访问，导致报错或内存泄漏。
        this._on(document, 'click', (e) => {
            if (!this.table.contains(e.target)) {
                const selected = this.table.querySelector('.cell-selected');
                if (selected) {
                    selected.classList.remove('cell-selected');
                }
                this.currentCell = null;
            }
        });
    }

    /**
     * 复制粘贴支持
     */
    setupCopyPaste() {
        this._on(this.table, 'keydown', async (e) => {
            if (this.isEditing) return;

            // Ctrl+C 复制：成功提示必须等待写入确认。
            // 若统一表格引擎处于多格选区态，则让权由其输出完整矩形 TSV。
            if (e.ctrlKey && e.key.toLowerCase() === 'c' && this.currentCell) {
                const gridInst = this.table && this.table._wmsDocumentGridInstance;
                const sel = gridInst && typeof gridInst.getSelectionRect === 'function'
                    ? gridInst.getSelectionRect() : null;
                if (sel && (sel.rows > 1 || sel.cols > 1)) return;
                e.preventDefault();
                const value = this.currentCell.dataset.value || this.currentCell.textContent.replace(/[¥,]/g, '').trim();
                let copied = false;
                try {
                    if (navigator.clipboard && navigator.clipboard.writeText) {
                        await navigator.clipboard.writeText(value);
                        copied = true;
                    }
                } catch (error) {
                    // 权限拒绝时尝试兼容复制；两种方式均失败则交由人工复制。
                }
                if (!copied) {
                    const target = document.createElement('textarea');
                    const previousFocus = document.activeElement;
                    target.value = value;
                    target.style.cssText = 'position:fixed;left:-9999px';
                    document.body.appendChild(target);
                    try {
                        target.select();
                        copied = document.execCommand('copy') === true;
                    } catch (error) {
                        copied = false;
                    } finally {
                        document.body.removeChild(target);
                        if (previousFocus && previousFocus.focus) previousFocus.focus();
                    }
                }
                if (copied) this.showSuccess('已复制');
                else {
                    this.showError('复制失败，请手动复制');
                    window.prompt('复制失败，请手动复制以下内容：', value);
                }
            }

            // Ctrl+V 粘贴：异步返回期间换格或进入编辑时，丢弃过期结果。
            if (e.ctrlKey && e.key === 'v' && this.currentCell) {
                e.preventDefault();
                const cell = this.currentCell;
                try {
                    if (!navigator.clipboard || !navigator.clipboard.readText) throw new Error('clipboard unavailable');
                    const text = await navigator.clipboard.readText();
                    if (this.currentCell !== cell || this.isEditing) return;
                    const field = (cell.dataset && cell.dataset.field) || '';
                    if (field === 'remark' || field === 'box_no') {
                        const maxLen = field === 'box_no' ? 100 : 500;
                        const cleaned = String(text || '').replace(/[\r\n]+/g, ' ').trim();
                        if (!cleaned) {
                            this.showError('粘贴内容无效');
                        } else {
                            this.startEdit(cell, cleaned.slice(0, maxLen));
                        }
                    } else {
                        const value = parseFloat(text);
                        if (!isNaN(value) && value >= 0) {
                            this.startEdit(cell, value.toString());
                        } else {
                            this.showError('粘贴内容无效');
                        }
                    }
                } catch (error) {
                    this.showError('无法读取剪贴板，请双击单元格后手动粘贴');
                }
            }
        });
    }

    /**
     * 显示成功消息
     */
    showSuccess(msg) {
        if (typeof showToast === 'function') {
            showToast(msg, 'success');
        } else {
            console.log('Success:', msg); // allow-console: showToast 未加载时的 fallback
        }
    }

    /**
     * 显示错误消息
     */
    showError(msg) {
        if (typeof showToast === 'function') {
            showToast(msg, 'danger');
        } else {
            console.error('Error:', msg);
        }
    }

    /**
     * 刷新表格
     */
    refresh() {
        this.setupEditableCells();
    }

    /**
     * 销毁实例
     *
     * 必须真正 removeEventListener，否则：
     * - table 上的 keydown handler 残留，导致后续实例的 keydown 被旧实例吞掉；
     * - document 上的 click handler 残留，每次点击页面都会访问已销毁实例的 table；
     * - cell 上的 dblclick/click/keydown 残留，造成内存泄漏。
     */
    destroy() {
        // 移除所有由 _on 注册的事件监听器
        if (Array.isArray(this._boundListeners)) {
            this._boundListeners.forEach(({ target, event, handler, options }) => {
                try {
                    target.removeEventListener(event, handler, options);
                } catch (err) {
                    // removeEventListener 不应抛异常，但 target 可能已被外部移除
                    console.warn('ExcelTable.destroy removeEventListener failed:', err);
                }
            });
            this._boundListeners = [];
        }
        // 清理 cell._excelTableHandlers 引用，避免下次 init 时重复 remove
        const cells = this.table ? this.table.querySelectorAll('.editable-cell') : [];
        cells.forEach(cell => {
            try {
                delete cell._excelTableHandlers;
            } catch (err) {
                cell._excelTableHandlers = undefined;
            }
        });
        this.currentCell = null;
        this.isEditing = false;
    }
}

// 导出到全局
window.ExcelTable = ExcelTable;
