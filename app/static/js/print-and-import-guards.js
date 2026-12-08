/* WMS 打印防重复提交与 Excel 未知物料编码防误建档预览模块（从 app.js 拆分） */
// ==================== 打印任务重复提交拦截 ====================
// 入库单详情、出库单详情、物料列表三处「发送打印」都通过 WMS.api.post('/print_queue/jobs', ...)
// 提交，后端每收到一次请求就新建一条独立打印任务（无去重、无唯一约束），连点两下就出两张纸。
// 这里在统一客户端层对该路径加一层短时去重锁：
//   - 只拦截 POST /print_queue/jobs，其余路径原样透传，不影响其他接口；
//   - 指纹 = job_type + 目标集合（target_id，或归一化排序去重后的 target_ids），
//     因此 {job_type, target_id} 与 {job_type, target_ids} 两种载荷形态都能覆盖；
//   - 锁在 5 秒窗口后自动释放（用户确实需要给同一张单子再打一张时不会被永久禁止）；
//   - 请求失败立刻释放锁，允许用户直接重试。
(function(global) {
    var api = global.WMS && global.WMS.api;
    if (!api || typeof api.post !== 'function') return;
    if (api.post.__wmsPrintJobDuplicateGuard) return;  // 防止重复安装

    var PRINT_JOB_SUBMIT_PATH = '/print_queue/jobs';      // 仅拦截这一个提交路径
    var PRINT_JOB_DUPLICATE_WINDOW_MS = 5000;             // 同一任务的重复提交拦截窗口
    var lockedPrintJobKeys = {};                          // 指纹 -> 自动释放锁的 timer id

    // 去掉首尾空白，避免 "1, 2" 与 "1,2" 被当成两次不同提交。
    function trimText(value) {
        return value == null ? '' : String(value).replace(/^\s+|\s+$/g, '');
    }

    // target_ids 归一化：兼容数组与 "1,2,3" 逗号串，去空、去重、按数值排序后拼接。
    function normalizePrintJobTargetIds(value) {
        var rawItems = [];
        if (Object.prototype.toString.call(value) === '[object Array]') {
            rawItems = value;
        } else if (value != null) {
            rawItems = String(value).split(',');
        }
        var seen = {};
        var ids = [];
        for (var i = 0; i < rawItems.length; i++) {
            var text = trimText(rawItems[i]);
            if (!text || seen['#' + text]) continue;
            seen['#' + text] = true;
            ids.push(text);
        }
        ids.sort(function(left, right) {
            var leftNumber = Number(left);
            var rightNumber = Number(right);
            if (isFinite(leftNumber) && isFinite(rightNumber) && leftNumber !== rightNumber) {
                return leftNumber - rightNumber;
            }
            return left < right ? -1 : (left > right ? 1 : 0);
        });
        return ids.join(',');
    }

    // 构造提交指纹；缺少 job_type 或目标集合时返回空串（不做拦截，交由后端校验拒绝）。
    function buildPrintJobSubmitKey(data) {
        if (!data || typeof data !== 'object') return '';
        var jobType = trimText(data.job_type);
        if (!jobType) return '';
        var targets = [];
        if (trimText(data.target_id) !== '') {
            targets.push('id=' + trimText(data.target_id));
        }
        var normalizedIds = normalizePrintJobTargetIds(data.target_ids);
        if (normalizedIds) {
            targets.push('ids=' + normalizedIds);
        }
        if (!targets.length) return '';
        return jobType + '|' + targets.join('&');
    }

    function isPrintJobSubmitPath(url) {
        return trimText(url).split('?')[0] === PRINT_JOB_SUBMIT_PATH;
    }

    // 返回 true 表示本次可以提交；false 表示窗口内已有同指纹提交，需拦截。
    function acquirePrintJobKey(key) {
        if (lockedPrintJobKeys[key]) return false;
        lockedPrintJobKeys[key] = setTimeout(function() {
            delete lockedPrintJobKeys[key];
        }, PRINT_JOB_DUPLICATE_WINDOW_MS);
        return true;
    }

    function releasePrintJobKey(key) {
        var timerId = lockedPrintJobKeys[key];
        if (timerId) clearTimeout(timerId);
        delete lockedPrintJobKeys[key];
    }

    var originalPost = api.post;

    function postWithPrintJobGuard(url, data, options) {
        if (!isPrintJobSubmitPath(url)) {
            return originalPost.call(api, url, data, options);
        }
        var key = buildPrintJobSubmitKey(data);
        if (!key) {
            return originalPost.call(api, url, data, options);
        }
        if (!acquirePrintJobKey(key)) {
            // 重复点击：不再发第二次请求。提示由调用方既有的 .then(res => showToast(res.msg ...))
            // 弹出这一次，此处返回同文案，避免一次点击弹两个提示。
            return Promise.resolve({
                status: 'success',
                duplicate: true,
                msg: '已发送，请勿重复点击（' + Math.round(PRINT_JOB_DUPLICATE_WINDOW_MS / 1000) + ' 秒内不会重复提交）'
            });
        }
        var request;
        try {
            request = originalPost.call(api, url, data, options);
        } catch (error) {
            releasePrintJobKey(key);
            throw error;
        }
        if (!request || typeof request.then !== 'function') {
            releasePrintJobKey(key);
            return request;
        }
        // 成功时保留窗口锁（由 timer 到期释放）；失败立即解锁，允许用户马上重试。
        return request.then(function(result) {
            return result;
        }, function(error) {
            releasePrintJobKey(key);
            throw error;
        });
    }

    postWithPrintJobGuard.__wmsPrintJobDuplicateGuard = true;
    api.post = postWithPrintJobGuard;
})(window);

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
