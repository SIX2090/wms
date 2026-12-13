/* WMS Excel 导入未知物料编码逐行预览与防误建档确认模块（从 app.js 拆分） */
// ==================== D-07: Excel 导入未知物料编码逐行预览与防误建档确认 ====================
(function(global) {
    'use strict';
    global.WMS = global.WMS || {};
    if (typeof global.WMS.handleImportUnknownMaterialsConfirm === 'function') return;

    function esc(text) {
        if (typeof global.escapeHtml === 'function') return global.escapeHtml(String(text == null ? '' : text));
        return String(text == null ? '' : text).replace(/[&<>"']/g, function(ch) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
        });
    }

    function showUnknownMaterialsModal(data) {
        return new Promise(function(resolve) {
            var old = document.getElementById('wmsUnknownMaterialImportOverlay');
            if (old && old.parentNode) old.parentNode.removeChild(old);

            var unknowns = Array.isArray(data && data.unknown_materials) ? data.unknown_materials : [];
            var docLabel = (data && data.doc_label) || '单据';
            var rowsHtml = unknowns.map(function(row) {
                var nameText = row.material_name ? esc(row.material_name) : '<span class="text-danger">（空，将误用编码作名称）</span>';
                var unitText = row.unit ? esc(row.unit) : '<span class="text-danger">（空）</span>';
                return '<tr>'
                    + '<td class="text-center">' + esc(row.row_no) + '</td>'
                    + '<td>' + esc(row.order_no || '-') + '</td>'
                    + '<td><code class="text-danger">' + esc(row.material_code) + '</code></td>'
                    + '<td>' + nameText + '</td>'
                    + '<td>' + esc(row.spec || '-') + '</td>'
                    + '<td>' + unitText + '</td>'
                    + '<td class="text-danger small">' + esc(row.reason || '系统中不存在该编码') + '</td>'
                    + '</tr>';
            }).join('');

            var overlay = document.createElement('div');
            overlay.id = 'wmsUnknownMaterialImportOverlay';
            overlay.setAttribute('role', 'dialog');
            overlay.setAttribute('aria-modal', 'true');
            overlay.style.cssText = 'position:fixed;inset:0;z-index:10060;background:rgba(15,23,42,.55);display:flex;align-items:center;justify-content:center;padding:16px;';
            overlay.innerHTML = ''
                + '<div class="card shadow-lg" style="width:min(920px,96vw);max-height:88vh;display:flex;flex-direction:column;">'
                + '  <div class="card-header bg-warning-subtle d-flex justify-content-between align-items-center">'
                + '    <strong class="text-dark"><i class="bi bi-exclamation-triangle-fill text-warning me-1"></i>'
                + esc(docLabel) + '导入预检：发现 ' + unknowns.length + ' 行未知物料编码</strong>'
                + '    <button type="button" class="btn-close" id="wmsUnknownMatCloseBtn" aria-label="关闭"></button>'
                + '  </div>'
                + '  <div class="card-body" style="overflow:auto;">'
                + '    <div class="alert alert-warning py-2 mb-2 small">'
                + '      系统已暂停本次导入，<strong>尚未创建任何物料或单据</strong>。默认建议点击「取消并回去修正编码」核对是否有输错的物料编码（或先到「物料管理」建档）；如确认需要随单自动新建以下物料档案，请逐行核对后勾选下方确认项。'
                + '    </div>'
                + '    <div class="table-responsive" style="max-height:46vh;overflow:auto;">'
                + '      <table class="table table-sm table-bordered align-middle mb-2">'
                + '        <thead class="table-light"><tr>'
                + '          <th class="text-center" style="width:72px;">Excel行号</th>'
                + '          <th>单据编号</th>'
                + '          <th>未知物料编码</th>'
                + '          <th>表格物料名称</th>'
                + '          <th>规格</th>'
                + '          <th>单位</th>'
                + '          <th>问题说明</th>'
                + '        </tr></thead>'
                + '        <tbody>' + rowsHtml + '</tbody>'
                + '      </table>'
                + '    </div>'
                + '    <div class="form-check mt-2">'
                + '      <input class="form-check-input" type="checkbox" id="wmsUnknownMatConfirmCheck">'
                + '      <label class="form-check-label small" for="wmsUnknownMatConfirmCheck">'
                + '        我已逐行核对以上未知编码无误，确认按表格信息自动新建这些物料档案并继续导入'
                + '      </label>'
                + '    </div>'
                + '  </div>'
                + '  <div class="card-footer d-flex justify-content-end gap-2">'
                + '    <button type="button" class="btn btn-primary btn-sm" id="wmsUnknownMatCancelBtn">取消，回去修正编码（推荐）</button>'
                + '    <button type="button" class="btn btn-outline-danger btn-sm" id="wmsUnknownMatConfirmBtn" disabled>确认自动建档并继续导入</button>'
                + '  </div>'
                + '</div>';
            document.body.appendChild(overlay);

            var check = document.getElementById('wmsUnknownMatConfirmCheck');
            var confirmBtn = document.getElementById('wmsUnknownMatConfirmBtn');
            var cancelBtn = document.getElementById('wmsUnknownMatCancelBtn');
            var closeBtn = document.getElementById('wmsUnknownMatCloseBtn');

            function finish(confirmed) {
                if (overlay && overlay.parentNode) overlay.parentNode.removeChild(overlay);
                resolve(!!confirmed);
            }

            if (check && confirmBtn) {
                check.addEventListener('change', function() {
                    confirmBtn.disabled = !check.checked;
                });
            }
            if (cancelBtn) cancelBtn.addEventListener('click', function() { finish(false); });
            if (closeBtn) closeBtn.addEventListener('click', function() { finish(false); });
            if (confirmBtn) confirmBtn.addEventListener('click', function() {
                if (check && check.checked) finish(true);
            });
        });
    }

    global.WMS.retrySalesImport = async function(error, url, file) {
        if (url !== '/sales/import' || !error?.data?.requires_confirm) throw error;
        const result = await global.WMS.handleImportUnknownMaterialsConfirm(error, { url, file });
        if (!result) throw error;
        return result;
    };

    global.WMS.handleImportUnknownMaterialsConfirm = async function(error, options) {
        var payload = error && error.data;
        if (!payload || !payload.requires_confirm || !Array.isArray(payload.unknown_materials)) {
            return null;
        }
        var confirmed = await showUnknownMaterialsModal(payload);
        if (!confirmed) {
            if (typeof global.showToast === 'function') {
                global.showToast('已取消导入，请核对并修正 Excel 中的物料编码后重试', 'warning', 4500);
            }
            return { cancelled: true };
        }
        var url = options && options.url;
        var file = options && options.file;
        var form = options && options.form;
        if (!url || !file) return { status: 'error', msg: '导入文件已失效，请重新选择文件' };
        var formData = new FormData();
        if (form) {
            var csrfInput = form.querySelector('input[name="csrf_token"]');
            if (csrfInput && csrfInput.value) formData.append('csrf_token', csrfInput.value);
        }
        formData.append('file', file);
        formData.append('confirm_create_materials', '1');
        formData.append('strict_unknown_material_check', '1');
        return global.WMS.api.postRaw(url, formData);
    };
})(window);

// 统一按钮防连点 Loading 态工具（异步请求期间禁用按钮并显示微调加载动画，结束自动恢复）
function withButtonLoading(button, taskFn, loadingText) {
    if (typeof taskFn !== 'function') return Promise.resolve();
    if (!button || button.disabled || button.dataset.wmsLoading === '1') {
        return button && button.disabled ? Promise.resolve() : Promise.resolve().then(taskFn);
    }
    var origHtml = button.innerHTML;
    var origWidth = button.style.minWidth;
    try {
        var rect = button.getBoundingClientRect();
        if (rect && rect.width > 0) button.style.minWidth = Math.ceil(rect.width) + 'px';
    } catch (_e) {}
    button.dataset.wmsLoading = '1';
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    button.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>' +
        escapeHtml(loadingText || '处理中...');
    return Promise.resolve().then(taskFn).finally(function() {
        button.disabled = false;
        button.removeAttribute('aria-busy');
        delete button.dataset.wmsLoading;
        button.innerHTML = origHtml;
        button.style.minWidth = origWidth || '';
    });
}
if (typeof window !== 'undefined') { window.WMS = window.WMS || {}; window.WMS.withButtonLoading = withButtonLoading; }

// 声明式 data-wms-confirm 表单/按钮全局拦截 + 表单提交防连点守卫
function initDeclarativeConfirmAndSubmitGuard() {
    if (document._wmsDeclarativeConfirmBound) return;
    document._wmsDeclarativeConfirmBound = true;

    document.addEventListener('submit', function(event) {
        var form = event.target;
        if (!form || form.tagName !== 'FORM') return;
        var submitter = event.submitter || null;
        var msg = (submitter && submitter.getAttribute('data-wms-confirm')) || form.getAttribute('data-wms-confirm');
        if (msg && form.dataset.wmsConfirmed !== '1') {
            event.preventDefault();
            showConfirm(msg, {
                title: (submitter && submitter.getAttribute('data-wms-confirm-title')) || form.getAttribute('data-wms-confirm-title') || '请确认操作'
            }).then(function(ok) {
                if (!ok) return;
                form.dataset.wmsConfirmed = '1';
                if (typeof form.requestSubmit === 'function') {
                    form.requestSubmit(submitter || undefined);
                } else {
                    form.submit();
                }
            });
            return;
        }
        delete form.dataset.wmsConfirmed;
    }, true);

    // 仅对未被 AJAX 拦截（!defaultPrevented）的普通同步 POST 表单在冒泡阶段防连点锁定
    document.addEventListener('submit', function(event) {
        if (event.defaultPrevented) return;
        var form = event.target;
        if (!form || form.tagName !== 'FORM') return;
        var method = String(form.getAttribute('method') || 'get').toLowerCase();
        if (method === 'post' && !form.hasAttribute('data-wms-no-submit-lock')) {
            var btn = event.submitter || form.querySelector('button[type="submit"]:not(:disabled)');
            if (btn && btn.dataset.wmsLoading !== '1') {
                btn.dataset.wmsLoading = '1';
                btn.disabled = true;
                btn.setAttribute('aria-busy', 'true');
                setTimeout(function() {
                    if (btn.isConnected && btn.dataset.wmsLoading === '1') {
                        btn.disabled = false;
                        btn.removeAttribute('aria-busy');
                        delete btn.dataset.wmsLoading;
                    }
                }, 12000);
            }
        }
    }, false);
}
if (typeof document !== 'undefined') {
    initDeclarativeConfirmAndSubmitGuard();
}
