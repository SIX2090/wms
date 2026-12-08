document.addEventListener('DOMContentLoaded', function() {
    initCheckAll('employeeTable');
    var form = document.getElementById('addForm');
    if (!form) return;
    var modal = document.getElementById('addModal');
    var save = modal.querySelector('[form="addForm"]');
    var requestKey;
    modal.addEventListener('show.bs.modal', function() {
        form.reset();
        requestKey = window.crypto?.randomUUID?.() || Date.now() + '-' + Math.random();
    });
    modal.addEventListener('hide.bs.modal', function(event) {
        if (save.disabled) event.preventDefault();
    });
    form.addEventListener('submit', async function(event) {
        event.preventDefault();
        if (save.disabled) return;
        var data = new FormData(form);
        save.disabled = true;
        var saved = false;
        try {
            await WMS.api.post('/employee/add', data, {headers: {'X-Idempotency-Key': requestKey}});
            saved = true;
            notifyMasterDataChanged('employee_updated');
            showToast('新增成功', 'success');
            setTimeout(function(){ location.reload(); }, 800);
        } catch (err) {
            showToast('新增失败：' + err.message, 'danger', 3600);
        } finally {
            if (!saved) save.disabled = false;
        }
    });
    var editForm = document.getElementById('editForm');
    if (editForm) {
        editForm.addEventListener('submit', function(event) {
            event.preventDefault();
            submitEdit();
        });
    }
    var importForm = document.getElementById('importForm');
    if (importForm) {
        importForm.addEventListener('submit', function(event) {
            event.preventDefault();
            submitImport();
        });
    }
});

function showAddModal() {
    bootstrap.Modal.getOrCreateInstance(document.getElementById('addModal')).show();
}

function editEmployee(id) {
    return loadWmsMasterEditor('employee', id, function(e) {
        var form = document.getElementById('editForm');
        form.querySelector('[name="id"]').value = e.id;
        form.querySelector('[name="code"]').value = e.code;
        form.querySelector('[name="name"]').value = e.name;
        form.querySelector('[name="position"]').value = e.position;
        form.querySelector('[name="phone"]').value = e.phone;
        form.querySelector('[name="department_id"]').value = e.department_id || '';
        bootstrap.Modal.getOrCreateInstance(document.getElementById('editModal')).show();
    });
}

function submitEdit(btn) {
    if (isWmsMasterEditPending()) return;
    var form = document.getElementById('editForm');
    if (!form) return;
    if (typeof form.reportValidity === 'function' && !form.reportValidity()) return;
    var submitBtn = btn || document.querySelector('#editModal .modal-footer .btn-primary');
    return WMS.withActionLock('employeeEdit', submitBtn, function() {
        var formData = new FormData(form);
        var id = formData.get('id');
        return WMS.api.postRaw('/employee/' + id + '/edit', formData)
        .then(function(data) {
            if (data.status === 'success') {
                notifyMasterDataChanged('employee_updated');
                showToast('编辑成功', 'success');
                setTimeout(function(){ location.reload(); }, 800);
            } else {
                showToast(data.msg || '编辑失败', 'danger', 3600);
            }
        })
        .catch(function(err){ showToast('编辑失败：' + err.message, 'danger', 3600); });
    });
}

async function deleteEmployee(id, btn) {
    if (!(await showConfirm('确定要删除这个员工吗？'))) return;
    return WMS.withActionLock('employeeDelete:' + id, btn, function() {
        return WMS.api.postRaw('/employee/delete', {ids: [id]}, {headers: {'Content-Type': 'application/json'}})
        .then(function(data) {
            if (data.status === 'success') {
                notifyMasterDataChanged('employee_updated');
                showToast('删除成功', 'success');
                setTimeout(function(){ location.reload(); }, 800);
            } else {
                showToast(data.msg || '删除失败', 'danger', 3600);
            }
        })
        .catch(function(err){ showToast('删除失败：' + err.message, 'danger', 3600); });
    });
}

async function batchDelete(btn) {
    var ids = Array.from(document.querySelectorAll('.check-item:checked')).map(function(el){ return el.value; });
    if (!ids.length) {
        showToast('请先勾选要删除的员工', 'warning', 2400);
        return;
    }
    if (!(await showConfirm('确定要删除选中的 ' + ids.length + ' 条员工吗？'))) return;
    return WMS.withActionLock('employeeBatchDelete', btn, function() {
        return WMS.api.postRaw('/employee/delete', {ids: ids}, {headers: {'Content-Type': 'application/json'}})
        .then(function(data) {
            if (data.status === 'success') {
                notifyMasterDataChanged('employee_updated');
                showToast('删除成功', 'success');
                setTimeout(function(){ location.reload(); }, 800);
            } else {
                showToast(data.msg || '删除失败', 'danger', 3600);
            }
        })
        .catch(function(err){ showToast('删除失败：' + err.message, 'danger', 3600); });
    });
}

function showImportModal() {
    var form = document.getElementById('importForm');
    if (form) form.reset();
    var result = document.querySelector('#importModal .import-result');
    if (result) result.innerHTML = '';
    bootstrap.Modal.getOrCreateInstance(document.getElementById('importModal')).show();
}

function submitImport(btn) {
    var form = document.getElementById('importForm');
    if (!form) return;
    if (typeof form.reportValidity === 'function' && !form.reportValidity()) return;
    var submitBtn = btn || document.querySelector('#importModal .modal-footer .btn-primary');
    return WMS.withActionLock('employeeImport', submitBtn, function() {
        var formData = new FormData(form);
        var result = document.querySelector('#importModal .import-result');
        if (result) result.innerHTML = '<span class="text-muted">导入中...</span>';
        return WMS.api.postRaw('/employee/import', formData, {headers: { 'X-Requested-With': 'XMLHttpRequest' }})
        .then(function(data) {
            if (data.status === 'success') {
                if (result) result.innerHTML = '<div class="alert alert-success py-1 mb-0"><i class="bi bi-check-circle"></i> ' + escapeHtml(data.msg) + '</div>';
                setTimeout(function(){ location.reload(); }, 1200);
            } else {
                if (result) result.innerHTML = '<div class="alert alert-danger py-1 mb-0"><i class="bi bi-x-circle"></i> ' + escapeHtml(data.msg || '导入失败') + '</div>';
            }
        })
        .catch(function(err){
            if (result) result.innerHTML = '<div class="alert alert-danger py-1 mb-0"><i class="bi bi-x-circle"></i> 请求失败：' + escapeHtml(err.message) + '</div>';
        });
    });
}

function notifyMasterDataChanged(type) {
    try {
        if (typeof BroadcastChannel !== 'undefined') {
            var bc = new BroadcastChannel('wms_master_data_update');
            bc.postMessage({type: type, timestamp: Date.now()});
            bc.close();
        }
    } catch(e) {}
}
