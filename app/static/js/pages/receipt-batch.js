// 待打只记在当前用户的会话，不勾选跨页的删除或完成操作。
(function () {
    'use strict';
    const byId = id => document.getElementById(id);
    const open = byId('receiptBatch');
    if (!open) return;
    const key = 'receipt-print:' + open.dataset.user + ':' + open.dataset.scope;
    const rows = Array.from(document.querySelectorAll('.receipt-print-pick'));
    const all = byId('receiptPrintAll');
    const dialog = byId('receiptPreview');
    const print = byId('receiptPrint');
    const retry = byId('receiptRetry');
    let frame;
    const picked = new Set();
    try {
        JSON.parse(sessionStorage.getItem(key) || '[]').forEach(id => picked.add(String(id)));
    } catch (_) { open.title = '浏览器暂不支持跨页保存'; }
    function sync() {
        rows.forEach(el => { el.checked = picked.has(el.value); });
        all.checked = !!rows.length && rows.every(el => el.checked);
        all.indeterminate = !all.checked && rows.some(el => el.checked);
        open.textContent = '跨页批打（' + picked.size + '）';
        try { sessionStorage.setItem(key, JSON.stringify(Array.from(picked))); }
        catch (_) { open.title = '浏览器暂不支持跨页保存'; }
    }
    function update(elements, value) {
        elements.forEach(el => value ? picked.add(el.value) : picked.delete(el.value));
        sync();
    }
    rows.forEach(el => el.addEventListener('change', () => update([el], el.checked)));
    all.addEventListener('change', () => update(rows, all.checked));
    byId('receiptClear').onclick = () => { picked.clear(); sync(); };
    sync();

    let generation = 0;
    let pending = [];
    let total = 0;
    async function loadFailed() {
        const version = ++generation;
        print.disabled = true;
        retry.disabled = true;
        const failed = [];
        const target = frame.contentDocument;
        for (const doc of pending) {
            if (version !== generation) return;
            const timer = new AbortController();
            const timeout = setTimeout(() => timer.abort(), 15000);
            try {
                const response = await WMS.api.getResponse(doc.url, {signal: timer.signal, cache: 'no-store'});
                if (!response.ok || response.redirected) throw new Error('预览不可用');
                const html = new DOMParser().parseFromString(await response.text(), 'text/html');
                if (version !== generation) return;
                if (!html.body.textContent.includes(doc.number)) throw new Error('单号不匹配');
                html.querySelectorAll('script, .no-print, iframe, object, embed').forEach(el => el.remove());
                html.querySelectorAll('head style, head link[rel="stylesheet"]').forEach(el => {
                    if (![...target.head.children].some(existing => existing.isEqualNode(el))) {
                        target.head.appendChild(target.importNode(el, true));
                    }
                });
                const sheet = target.getElementById('sheet-' + doc.id);
                sheet.replaceChildren(...Array.from(html.body.childNodes, el => target.importNode(el, true)));
            } catch (_) { failed.push(doc); }
            finally { clearTimeout(timeout); }
        }
        if (version !== generation) return;
        pending = failed;
        byId('receiptProgress').textContent = failed.length
            ? '预览失败：' + failed.map(d => d.number).join('、') : total + ' 张预览就绪（内置版式）';
        retry.disabled = !failed.length;
        print.disabled = !!failed.length;
    }
    dialog.onclose = () => { ++generation; frame?.remove(); };
    byId('receiptClose').onclick = () => dialog.close();
    retry.onclick = loadFailed;
    print.onclick = () => {
        frame.contentWindow.print();
        print.textContent = '再次打印全部';
    };
    open.onclick = async () => {
        const ids = [...picked];
        if (!ids.length || ids.length > 100) return showToast('请在待打列选择 1 至 100 张入库单', 'warning');
        open.disabled = true;
        try {
            const data = await WMS.api.postRaw('/in_order/batch_print', {ids});
            if (!data || data.status !== 'success' || data.documents?.length !== ids.length ||
                data.documents.some((d, i) => String(d.id) !== ids[i])) {
                return showToast(data?.msg || '返回单号与选择不一致，请刷新后核对', 'danger');
            }
            total = ids.length;
            pending = data.documents;
            frame = document.createElement('iframe');
            frame.title = '入库单批量预览';
            frame.style.cssText = 'width:100%;height:68vh';
            byId('receiptSheets').replaceChildren(frame);
            dialog.showModal();
            print.textContent = '打印全部';
            byId('receiptProgress').textContent = '正在准备 ' + total + ' 张预览';
            byId('receiptNumbers').textContent = pending.map(d => d.number).join('、');
            const target = frame.contentDocument;
            target.head.replaceChildren();
            target.body.replaceChildren();
            pending.forEach((d, i) => {
                const section = target.createElement('section');
                section.id = 'sheet-' + d.id;
                if (i) section.style.breakBefore = 'page';
                section.textContent = '等待预览 ' + d.number;
                target.body.appendChild(section);
            });
            await loadFailed();
        } catch (_) { showToast('无法读取待打清单，请重新查询后核对', 'danger'); }
        finally { open.disabled = false; }
    };
}());
