// BUG-2026-10-24-015: a toast is lost on navigation after a saved document fails to complete.
function documentSaveNotice(id) {
    var content = document.querySelector('.embedded-content') || document.body;
    var panel = document.getElementById(id);
    if (!panel) {
        panel = document.createElement('section');
        panel.id = id;
        panel.className = 'alert alert-warning mt-3';
        panel.setAttribute('role', 'alert');
        panel.setAttribute('tabindex', '-1');
        panel.style.scrollMarginTop = '80px';
        content.insertBefore(panel, content.firstChild);
    }
    return panel;
}

function documentNoticeLink(url, text) {
    var link = document.createElement('a');
    link.className = 'btn btn-outline-primary';
    link.href = preserveEmbeddedUrl(url);
    link.textContent = text;
    return link;
}

function documentDuplicateLink(root, item) {
    if (!Number.isSafeInteger(item.existing_id) || item.existing_id <= 0) return null;
    var state = item.existing_status === 'completed' ? '已完成' : '草稿';
    return documentNoticeLink(root + '/' + item.existing_id,
        '查看 ' + item.existing_order + '（' + state + '）');
}

function appendSimilarDocuments(panel, root, anomalies) {
    if (!Array.isArray(anomalies)) return;
    anomalies.forEach(function(item) {
        var row = document.createElement('p');
        row.textContent = (item.msg || '') + ' ';
        var link = documentDuplicateLink(root, item);
        if (link) row.appendChild(link);
        panel.appendChild(row);
    });
}

function showDocumentDuplicateIssue(root, result, confirmSeparate) {
    var panel = documentSaveNotice('wmsCompletionIssue');
    var title = document.createElement('h5');
    title.textContent = result.msg || '发现疑似重复单据，请先核对';
    panel.replaceChildren(title);
    appendSimilarDocuments(panel, root, result.anomalies);
    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn btn-outline-secondary';
    button.textContent = root === '/in_order' ? '这是另一批，继续办理' : '这是另一笔，继续办理';
    button.addEventListener('click', function() {
        panel.remove();
        confirmSeparate(result.anomalies.map(function(item) { return item.existing_order; }));
    }, { once: true });
    panel.appendChild(button);
    panel.focus();
}

function showDocumentSaveUncertain(root, data) {
    var panel = documentSaveNotice('wmsCompletionIssue');
    var heading = document.createElement('h5');
    heading.textContent = '保存结果待核对，请先查看原单状态';
    panel.replaceChildren(heading);
    if (Number(data.order_id) > 0) {
        panel.appendChild(documentNoticeLink(root + '/' + Number(data.order_id), '查看原单状态'));
    } else {
        var button = document.createElement('button');
        var hint = document.createElement('p');
        button.type = 'button';
        button.className = 'btn btn-outline-primary';
        button.textContent = '查看原单状态';
        button.addEventListener('click', function() {
            button.disabled = true;
            WMS.api.documentSaveResult(root + '/add', data).then(function(order) {
                if (!order) {
                    hint.textContent = '暂未查到结果。可在当前页面按原内容重试或再次核对。';
                    return;
                }
                var isReceipt = root === '/in_order';
                var status = order.order_status === 'completed'
                    ? (isReceipt ? '已入库。' : '已完成。')
                    : (isReceipt ? '单据已保留，尚未入库。' : '单据已保留，尚未出库。');
                hint.textContent = order.order_no + ' ' + status;
                var saved = order.saved_result;
                if (isReceipt && saved && saved.auto_requisition_id && saved.auto_requisition_no) {
                    hint.textContent += ' 首次办理关联领料单 ' + saved.auto_requisition_no + '。';
                }
                button.replaceWith(documentNoticeLink(root + '/' + order.id, '查看 ' + order.order_no));
            }).catch(function() {
                hint.textContent = '暂时无法核对，请恢复网络后再试。';
            }).finally(function() { button.disabled = false; });
        });
        panel.append(hint, button);
    }
    panel.focus();
}

// 只在人工点击保存且取得服务端单据号后执行。失败或丢包时锁定原单，避免再次建单。
async function completeSavedStockDocument(root, saved, detailUrl, container) {
    const id = saved && saved.id;
    const valid = Number.isSafeInteger(id) && id > 0;
    if (valid && saved.completed === true) return true;
    const target = valid ? root + '/' + id : root;
    let result;
    try {
        if (!valid) throw new Error('未收到有效单据编号，请到列表核对');
        const options = { handlesErrors: true };
        if (saved.revision) options.headers = { 'X-WMS-Document-Revision': saved.revision };
        result = await WMS.api.postRaw(target + '/complete', {}, options);
        if (result && result.status === 'success') return true;
    } catch (error) {
        result = error;
    }
    showDocumentCompletionIssue(valid && detailUrl || target, result, container);
    return false;
}

function showDocumentCompletionIssue(detailUrl, result, container) {
    var panel = documentSaveNotice('wmsCompletionIssue');
    if (container) container.prepend(panel);
    var status = result && result.status;
    // A rejected request does not prove the document's current state (e.g. a repeat completion).
    var rejected = status === 'error' || status === 'warning' || status === 'confirm' ||
        (typeof status === 'number' && status >= 400 && status < 500 && status !== 408);
    var heading = document.createElement('h5');
    heading.textContent = result && result.order_status === 'pending'
        ? (detailUrl.indexOf('/in_order/') === 0 ? '单据已保留，尚未入库' : '单据已保留，尚未过账')
        : rejected ? '单据已保存，本次完成请求未成功' : '单据已保存，完成结果待核对';
    var reference = document.createElement('p');
    var number = document.querySelector('[name="order_no"], [name="adjustment_no"]');
    reference.textContent = number && number.value ? '单据编号：' + number.value : '已保存的单据可通过下方链接查看。';
    var reason = document.createElement('p');
    reason.style.whiteSpace = 'pre-wrap';
    var message = result && (result.message || result.msg);
    reason.textContent = typeof message === 'string' && message ? message : '未收到有效完成结果，请先核对单据状态。';
    var guidance = document.createElement('p');
    guidance.textContent = '请打开已保存单据核对状态或修改后再完成；核对前请勿重复提交。';
    var inventoryOrder = /^\/(?:in|out)_order\//.test(detailUrl);
    var link = documentNoticeLink(detailUrl, rejected || !inventoryOrder ? '查看已保存单据' : '查看原单状态');
    panel.replaceChildren(heading, reference, reason, guidance, link);
    appendSimilarDocuments(panel, detailUrl.replace(/\/\d+$/, ''), result && result.anomalies);
    panel.focus({ preventScroll: true });
    panel.scrollIntoView({ block: 'start' });
}

function documentButtonsBusy(buttons, text) {
    var previous = buttons.map(function(button) {
        var label = document.createElement('span');
        label.textContent = text;
        var children = Array.from(button.childNodes);
        var disabled = button.disabled;
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        button.replaceChildren(label);
        return { button: button, children: children, disabled: disabled };
    });
    return function(keepLocked) {
        previous.forEach(function(state) {
            state.button.disabled = !!keepLocked || state.disabled;
            state.button.removeAttribute('aria-busy');
            state.button.replaceChildren(...state.children);
        });
    };
}

function showDocumentSavedToast(message) {
    var host = window.parent;
    try {
        if (host !== window && typeof host.showToast === 'function') {
            host.showToast(message, 'success');
            return;
        }
    } catch (_) { /* The standalone form uses its own notification. */ }
    showToast(message, 'success');
}
