// Capture the employee handler before the later shared batchDelete definition.
window.deleteSelectedEmployees = window.batchDelete;

if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
document.addEventListener('click', function (event) {
    var btn = event.target.closest('.js-unbind-picker-device');
    if (!btn) {
        return;
    }
    var empId = btn.getAttribute('data-employee-id');
    var empName = btn.getAttribute('data-employee-name') || '该员工';
    if (!empId || !window.confirm('确定解绑 ' + empName + ' 的微信领料设备吗？解绑后下次领料需由仓管重新选人扫码绑定。')) {
        return;
    }
    var csrfMeta = document.querySelector('meta[name="csrf-token"]');
    var csrfInput = document.querySelector('input[name="csrf_token"]');
    var csrfToken = (csrfMeta && csrfMeta.getAttribute('content')) || (csrfInput && csrfInput.value) || '';
    btn.disabled = true;
    var notifyError = function (msg) {
        if (typeof window.showToast === 'function') {
            window.showToast(msg, 'danger');
            return;
        }
        var oldBanner = document.getElementById('employeeUnbindErrorBanner');
        if (oldBanner) {
            oldBanner.remove();
        }
        var banner = document.createElement('div');
        banner.id = 'employeeUnbindErrorBanner';
        banner.className = 'alert alert-danger py-2 px-3 small mt-2';
        banner.textContent = msg;
        var table = document.getElementById('employeeTable');
        if (table && table.parentNode) {
            table.parentNode.insertBefore(banner, table);
        }
    };
    window.WMS.api.post('/employee/' + encodeURIComponent(empId) + '/unbind_picker_device', {})
        .then(function (data) {
            if (data && data.status === 'success') {
                window.location.reload();
            } else {
                btn.disabled = false;
                notifyError((data && data.msg) || '解绑失败');
            }
        })
        .catch(function (err) {
            btn.disabled = false;
            notifyError((err && err.message) || '网络异常，解绑失败');
        });
});
}
