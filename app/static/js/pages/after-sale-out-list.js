// Page code for the migrated after_sale_out list.
// 表头排序统一由 app.js 的 setupSortableHeaders() 绑定（PC-P2-07 / R6）

function toggleAll() {
    const checkAll = document.getElementById('checkAll');
    document.querySelectorAll('.order-check').forEach(cb => cb.checked = checkAll.checked);
}

function completeOrder(id, revision) {
    return WMS.runDocumentAction('completeOrder', function() {
        return showConfirm('确认完成此售后出库单？完成后将扣减库存。').then(function(ok) {
            if (!ok) return;
            var reqOpts = revision ? { headers: { 'X-WMS-Document-Revision': String(revision) } } : undefined;
            return WMS.api.postRaw(`/after_sale_out/${id}/complete`, {}, reqOpts)
            .then(data => {
                if (data.status === 'success') {
                    showToast('操作成功', 'success');
                    location.reload();
                } else {
                    showToast('操作失败：' + data.msg, 'danger');
                }
            });
        });
    });
}

function revertOrder(id, btn) {
    return WMS.withActionLock('afterSaleRevert:' + id, btn, function() {
        return showConfirm('确认反提交该售后出库单？反提交后库存将恢复。').then(function(ok) {
            if (!ok) return;
            return WMS.api.postRaw(`/after_sale_out/${id}/revert`)
            .then(data => {
                if (data.status === 'success') {
                    showToast(data.msg || '反提交成功', 'success');
                    location.reload();
                } else {
                    showToast('反提交失败：' + (data.msg || '未知错误'), 'danger');
                }
            });
        }).catch(function(error) { showToast('操作失败：' + error.message, 'danger'); });
    });
}

function deleteOrder(id, btn) {
    return WMS.withActionLock('afterSaleDelete:' + id, btn, function() {
        return showConfirm('确认删除此售后出库单？').then(function(ok) {
            if (!ok) return;
            return WMS.api.postRaw(`/after_sale_out/${id}/delete`)
            .then(data => {
                if (data.status === 'success') {
                    showToast('删除成功', 'success');
                    location.reload();
                } else {
                    showToast('删除失败：' + (data.msg || '未知错误'), 'danger');
                }
            });
        }).catch(function(error) { showToast('操作失败：' + error.message, 'danger'); });
    });
}

function printAfterSaleOutList() {
    var checked = document.querySelectorAll('.order-check:checked');
    var ids = Array.from(checked).map(function(cb){ return cb.value; });
    if (ids.length === 0) {
        showToast('请先勾选要打印的售后出库单', 'warning');
        return;
    }
    if (ids.length === 1) {
        window.open('/after_sale_out/' + ids[0] + '/print_options', '_blank');
        return;
    }
    showToast('当前仅支持逐单打印，已打开第一张', 'info', 3000);
    window.open('/after_sale_out/' + ids[0] + '/print_options', '_blank');
}

async function submitDocumentImport(formId, fileId) {
    if (submitDocumentImport.pending) return;
    const form = document.getElementById(formId);
    const fileInput = document.getElementById(fileId);
    if (!form || !fileInput || !fileInput.files.length) return;
    const selectedFile = fileInput.files[0];
    const button = document.getElementById('afterSaleOutImportFileButton');
    const wasDisabled = fileInput.disabled;
    const buttonWasDisabled = button && button.disabled;
    let refreshing = false;
    submitDocumentImport.pending = true;
    try {
        // Capture the file before disabling its form control.
        const formData = new FormData(form);
        fileInput.disabled = true;
        if (button) button.disabled = true;
        await WMS.api.postRaw(form.action, formData)
        .then(function(data) {
            if (data.status === 'success') {
                refreshing = true;
                showToast(data.msg || '导入成功', 'success', 3600);
                (globalThis.WmsSheet?.timeout || setTimeout)(function(){ location.reload(); }, 900);
            } else {
                showToast(data.msg || '导入失败', 'danger', 5000);
            }
        });
    } catch (error) {
        if (typeof WMS !== 'undefined' && typeof WMS.handleImportUnknownMaterialsConfirm === 'function'
            && error && error.data && error.data.requires_confirm) {
            try {
                const confirmedData = await WMS.handleImportUnknownMaterialsConfirm(error, {
                    url: form.action,
                    form: form,
                    file: selectedFile
                });
                if (confirmedData && confirmedData.cancelled) return;
                if (confirmedData && confirmedData.status === 'success') {
                    refreshing = true;
                    showToast(confirmedData.msg || '导入成功', 'success', 3600);
                    (globalThis.WmsSheet?.timeout || setTimeout)(function(){ location.reload(); }, 900);
                } else {
                    showToast((confirmedData && confirmedData.msg) || '导入失败', 'danger', 5000);
                }
            } catch (confirmError) {
                showToast('导入失败：' + ((confirmError && confirmError.message) || '请求失败，请稍后重试'), 'danger', 5000);
            }
            return;
        }
        showToast('导入失败：' + ((error && error.message) || '请求失败，请稍后重试'), 'danger', 5000);
    } finally {
        if (fileInput.files[0] === selectedFile) fileInput.value = '';
        if (!refreshing) {
            submitDocumentImport.pending = false;
            fileInput.disabled = wasDisabled;
            if (button) button.disabled = buttonWasDisabled;
        }
    }
}
