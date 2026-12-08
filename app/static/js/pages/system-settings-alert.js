(function () {
    'use strict';

    if (typeof window === 'undefined' || typeof document === 'undefined') {
        return;
    }

    document.addEventListener('DOMContentLoaded', function () {
        var btn = document.getElementById('settingsTestDigestBtn');
        if (!btn) return;
        var busy = false;
        btn.addEventListener('click', async function () {
            if (busy) return;
            busy = true;
            var origHtml = btn.innerHTML;
            btn.disabled = true;
            btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>检测中';
            try {
                var res = await window.WMS.api.postRaw('/alert/send_low_stock_digest', {});
                if (res && res.status === 'success') {
                    if (typeof window.showToast === 'function') {
                        window.showToast(res.msg || '已完成缺货检测与提醒', 'success', 4200);
                    }
                    setTimeout(function () { window.location.reload(); }, 900);
                    return;
                }
                if (typeof window.showToast === 'function') {
                    window.showToast((res && res.msg) || '触发提醒失败', 'danger', 4200);
                }
            } catch (err) {
                if (typeof window.showToast === 'function') {
                    window.showToast('触发提醒失败：' + ((err && err.message) || '请稍后重试'), 'danger', 4200);
                }
            } finally {
                busy = false;
                btn.disabled = false;
                btn.innerHTML = origHtml;
            }
        });
    });
})();
