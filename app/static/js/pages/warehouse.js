document.addEventListener('DOMContentLoaded', function() {
    initCheckAll('warehouseTable');

    // 导入仓库
    var importForm = document.getElementById('importForm');
    if (importForm) {
        importForm.addEventListener('submit', function(e) {
            e.preventDefault();
            var btn = this.querySelector('button[type="submit"]');
            var formData = new FormData(this);
            var original = btn.innerHTML;
            btn.disabled = true;
            btn.innerHTML = '<span class="spinner-border spinner-border-sm"></span> 导入中...';
            WMS.api.postRaw('/warehouse/import', formData, {headers: { 'X-Requested-With': 'XMLHttpRequest' }})
            .then(function(res) {
                btn.disabled = false;
                btn.innerHTML = original;
                if (res.status === 'success') {
                    notifyMasterDataChanged('warehouse_updated');
                    showToast(res.msg || '导入成功', 'success');
                    setTimeout(function(){ location.reload(); }, 1000);
                } else {
                    showToast(res.msg || '导入失败', 'danger', 3600);
                }
            })
            .catch(function(err) {
                btn.disabled = false;
                btn.innerHTML = original;
                showToast('导入失败: ' + err.message, 'danger', 3600);
            });
        });
    }
});

function submitAdd() {
    const form = document.getElementById('addForm');
    if (!form.reportValidity()) return;
    const formData = new FormData(form);

    WMS.api.postRaw('/warehouse/add', formData)
    .then(data => {
        if (data.status === 'success') {
            notifyMasterDataChanged('warehouse_updated');
            showToast('新增成功', 'success');
            setTimeout(() => location.reload(), 800);
        } else {
            showToast(data.msg || '新增失败', 'danger', 3600);
        }
    })
    .catch(err => showToast('新增失败：' + err.message, 'danger', 3600));
}

function editWarehouse(id) {
    return loadWmsMasterEditor('warehouse', id, function(w) {
        const form = document.getElementById('editForm');
        form.originalWarehouse = { id: String(w.id), code: w.code, name: w.name };
        form.querySelector('[name="id"]').value = w.id;
        form.querySelector('[name="code"]').value = w.code;
        form.querySelector('[name="name"]').value = w.name;
        form.querySelector('[name="type"]').value = w.type || '';
        form.querySelector('[name="location"]').value = w.location || '';
        form.querySelector('[name="status"]').value = w.status;
        form.querySelector('[name="remark"]').value = w.remark || '';
        new bootstrap.Modal(document.getElementById('editModal')).show();
    });
}

function submitEdit() {
    if (isWmsMasterEditPending()) return;
    const form = document.getElementById('editForm');
    if (!form.reportValidity()) return;
    const formData = new FormData(form);
    const id = formData.get('id');

    const original = form.originalWarehouse;
    const name = formData.get('name').trim();
    const code = formData.get('code').trim();
    if (original && (name !== original.name || code !== original.code)) {
        return showConfirm('修改仓库名称或编码会同步更新相关历史单据中的仓库名称或编码，库存数量不变。确认保存吗？')
            .then(function (ok) {
                if (!ok || form.originalWarehouse !== original || isWmsMasterEditPending()) return;
                if (form.querySelector('[name="name"]').value.trim() !== name ||
                        form.querySelector('[name="code"]').value.trim() !== code) {
                    showToast('仓库信息已变化，请重新核对后保存', 'warning');
                    return;
                }
                return save();
            });
    }
    return save();

    function save() {
        return WMS.api.postRaw('/warehouse/' + id + '/edit', formData)
        .then(data => {
            if (data.status === 'success') {
                notifyMasterDataChanged('warehouse_updated');
                showToast('编辑成功', 'success');
                setTimeout(() => location.reload(), 800);
            } else {
                showToast(data.msg || '编辑失败', 'danger', 3600);
            }
        })
        .catch(err => showToast('编辑失败：' + err.message, 'danger', 3600));
    }
}

async function deleteWarehouse(id) {
    if (!(await showConfirm('确定要删除这个仓库吗？'))) return;

    WMS.api.postRaw('/warehouse/' + id + '/delete')
    .then(data => {
        if (data.status === 'success') {
            notifyMasterDataChanged('warehouse_updated');
            showToast('删除成功', 'success');
            setTimeout(() => location.reload(), 800);
        } else {
            showToast(data.msg || '删除失败', 'danger', 3600);
        }
    })
    .catch(err => showToast('删除失败：' + err.message, 'danger', 3600));
}

// M-03：设为默认仓
async function setDefaultWarehouse(id) {
    if (!(await showConfirm('确定将此仓库设为默认仓吗？同一时间仅一个默认仓。'))) return;
    WMS.api.postRaw('/warehouse/' + id + '/set_default', undefined, {headers: { 'X-Requested-With': 'XMLHttpRequest' }})
    .then(data => {
        if (data.status === 'success') {
            showToast(data.msg || '设置成功', 'success');
            setTimeout(() => location.reload(), 800);
        } else {
            showToast(data.msg || '设置失败', 'danger', 3600);
        }
    })
    .catch(err => showToast('设置失败：' + err.message, 'danger', 3600));
}

function notifyMasterDataChanged(type) {
    try {
        if (typeof BroadcastChannel !== 'undefined') {
            const bc = new BroadcastChannel('wms_master_data_update');
            bc.postMessage({type: type, timestamp: Date.now()});
            bc.close();
        }
    } catch(e) {}
}
