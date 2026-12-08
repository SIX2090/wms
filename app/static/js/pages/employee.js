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
        new bootstrap.Modal(document.getElementById('editModal')).show();
    });
}

function submitEdit() {
    if (isWmsMasterEditPending()) return;
    var form = document.getElementById('editForm');
    var formData = new FormData(form);
    var id = formData.get('id');
    WMS.api.postRaw('/employee/' + id + '/edit', formData)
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
}

async function deleteEmployee(id) {
    if (!(await showConfirm('确定要删除这个员工吗？'))) return;
    WMS.api.postRaw('/employee/delete', {ids: [id]}, {headers: {'Content-Type': 'application/json'}})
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
}

async function batchDelete() {
    var ids = Array.from(document.querySelectorAll('.check-item:checked')).map(function(el){ return el.value; });
    if (!ids.length) {
        showToast('请先勾选要删除的员工', 'warning', 2400);
        return;
    }
    if (!(await showConfirm('确定要删除选中的 ' + ids.length + ' 条员工吗？'))) return;
    WMS.api.postRaw('/employee/delete', {ids: ids}, {headers: {'Content-Type': 'application/json'}})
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
}

function showImportModal() {
    var form = document.getElementById('importForm');
    if (form) form.reset();
    var result = document.querySelector('#importModal .import-result');
    if (result) result.innerHTML = '';
    new bootstrap.Modal(document.getElementById('importModal')).show();
}

function submitImport() {
    var form = document.getElementById('importForm');
    var formData = new FormData(form);
    var result = document.querySelector('#importModal .import-result');
    result.innerHTML = '<span class="text-muted">导入中...</span>';
    WMS.api.postRaw('/employee/import', formData, {headers: { 'X-Requested-With': 'XMLHttpRequest' }})
    .then(function(data) {
        if (data.status === 'success') {
            result.innerHTML = '<div class="alert alert-success py-1 mb-0"><i class="bi bi-check-circle"></i> ' + escapeHtml(data.msg) + '</div>';
            setTimeout(function(){ location.reload(); }, 1200);
        } else {
            result.innerHTML = '<div class="alert alert-danger py-1 mb-0"><i class="bi bi-x-circle"></i> ' + escapeHtml(data.msg || '导入失败') + '</div>';
        }
    })
    .catch(function(err){
        result.innerHTML = '<div class="alert alert-danger py-1 mb-0"><i class="bi bi-x-circle"></i> 请求失败：' + escapeHtml(err.message) + '</div>';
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
