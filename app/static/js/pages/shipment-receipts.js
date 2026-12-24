(() => {
    'use strict';
    const byId = id => document.getElementById(id);
    const table = byId('salesShipmentGroupedTable');
    const rail = byId('shipmentScroll');
    const dialog = byId('receiptDialog');
    document.querySelectorAll('#receiptDialog [data-close], dialog[id^=notes-] [data-close]').forEach(b => {
        if (b.closest('dialog')) b.onclick = () => b.closest('dialog').close();
    });
    document.querySelectorAll('[data-notes]').forEach(b => {
        b.onclick = () => byId('notes-' + b.dataset.notes).showModal();
    });
    if (table) {
        const key = '[data-column-key="order_no"]';
        const pin = () => {
            const header = table.querySelector('th' + key);
            const enable = rail.clientWidth > 720 && header.offsetWidth < rail.clientWidth / 3;
            table.querySelectorAll(key).forEach(cell => {
                cell.style.position = enable ? 'sticky' : '';
                cell.style.left = enable ? '0' : '';
                cell.style.zIndex = enable ? '2' : '';
                cell.style.backgroundColor = 'var(--bs-body-bg)';
            });
        };
        new ResizeObserver(pin).observe(rail);
        new ResizeObserver(pin).observe(table.querySelector('th' + key));
        document.querySelectorAll('[data-jump]').forEach(b => {
            b.onclick = () => {
                const th = table.querySelector('th[data-column-key="' + b.dataset.jump + '"]');
                const pinned = table.querySelector('th' + key);
                const offset = pinned.style.position ? pinned.offsetWidth : 0;
                if (b.dataset.jump === 'shipped_date') rail.scrollLeft = 0;
                else if (th.offsetWidth) rail.scrollLeft += th.getBoundingClientRect().left - rail.getBoundingClientRect().left - offset;
                else window.showToast('请先在栏目设置中显示此列', 'warning');
            };
        });
    }
    if (!dialog) return;
    const el = suffix => byId('receipt' + suffix);
    const image = el('Image');
    const save = el('Save');
    const message = el('Message');
    const sourceName = {manual:'手工上传', kye:'跨越速运', sandbox:'跨越沙盒'};
    let selected, stored, entries, mode, index, generation = 0;
    function zoom(large) {
        image.style.maxWidth = large ? 'none' : '100%';
        image.style.maxHeight = large ? 'none' : '49vh';
        image.style.width = large ? '180%' : 'auto';
        el('Zoom').textContent = large ? '还原' : '放大';
    }
    function display(i) {
        index = i;
        const item = entries[i];
        el('Viewer').hidden = !item;
        save.hidden = !item || !mode;
        save.textContent = '确认归档（' + entries.length + ' 份）';
        if (!item) {
            image.removeAttribute('src');
            el('Download').removeAttribute('href');
            return;
        }
        zoom(false);
        el('Prev').disabled = i === 0;
        el('Next').disabled = i === entries.length - 1;
        el('Label').textContent = (i+1) + ' / ' + entries.length + ' · ' +
            (item.kind === 'electronic' ? '电子回单' : '回单照片') + ' · ' + sourceName[item.source] +
            ' · ' + (item.created || '待归档');
        if (item.carrier) el('Label').textContent = '旧运单 · ' + item.carrier + ' · ' +
            (item.waybill || '未登记单号') + ' · ' + el('Label').textContent;
        image.src = item.url || ('data:' + item.mime + ';base64,' + item.content);
        el('Download').href = item.url ? item.url + (item.url.includes('?') ? '&' : '?') + 'download=1' : image.src;
        el('Download').download = item.url ? '' : 'receipt-' + (i+1) + (item.mime === 'image/png' ? '.png' : '.jpg');
    }
    function show(files, action, notice) {
        entries = files;
        mode = action;
        message.textContent = notice;
        display(0);
    }
    function busy(value) {
        for (const id of ['Query','Upload','Save','Stored','History']) { if (el(id)) el(id).disabled = value; }
        dialog.querySelectorAll('[data-close]').forEach(b => {b.disabled = value;});
    }
    function label(files) {
        const count = files.filter(f => f.kind === 'photo').length;
        return count ? '查看 ' + count + ' 张' : '查看电子回单';
    }
    async function run(task) {
        const seq = ++generation;
        busy(true);
        try { await task(); }
        catch (error) {
            message.textContent = error.message || '操作失败，请重新尝试';
            if (stored && !stored.files.length && !mode) {
                selected.textContent = message.textContent.includes('权限') ? '无查询权限' : '重试';
            }
        } finally { if (seq === generation) busy(false); }
    }
    async function query() {
        show([], '', '正在查询跨越回单…');
        const data = await WMS.api.post(selected.dataset.openReceipts,
            {action:'query',version:stored.version},{handlesErrors:true});
        const text = data.failed ? data.failed + ' 份未能获取，请重查或手工补传。' :
            data.files.length ? '请核对单号与图片，确认后保存。' : '暂无照片，可重新查询。';
        if (!stored.files.length) selected.textContent = data.files.length ? '待归档' : data.failed ? '重试' : '暂无照片 / 重查';
        show(data.files, 'archive', (data.sandbox ? '沙盒样本 · ' : '') + text);
    }
    document.querySelectorAll('[data-open-receipts]').forEach(button => {
        button.onclick = () => run(async () => {
            selected = button;
            stored = null;
            el('History').hidden = true;
            el('Context').textContent = '';
            if (el('Query')) el('Query').hidden = button.dataset.kye !== '1';
            show([], '', '正在读取已归档回单…');
            dialog.showModal();
            const data = await WMS.api.get(button.dataset.openReceipts, {handlesErrors:true});
            if (data.version !== Number(button.dataset.version)) throw new Error('记录已更新，请刷新页面');
            stored = data;
            el('Context').textContent = [data.carrier,data.waybill,...data.notes.map(n => (n.number || '手工单')+' · '+n.customer)].join(' / ');
            el('History').hidden = !data.history.length;
            if (data.files.length) show(data.files,'',label(data.files));
            else if (data.history.length) el('History').onclick();
            else if (el('Query') && !el('Query').hidden && button.textContent.trim() !== '无查询权限') await query();
            else show([], '', '尚无归档，可手工上传照片。');
        });
    });
    dialog.oncancel = e => { if (save.disabled) e.preventDefault(); };
    dialog.onclose = () => {
        if (stored && selected.textContent.trim() === '待归档') selected.textContent = '查回单';
        show([], '', '');
        stored = null;
    };
    image.onerror = () => { if (image.hasAttribute('src')) message.textContent = '图片无法读取，请核对归档或重新查询'; };
    if (el('Query')) el('Query').onclick = () => { if (stored) run(query); };
    el('History').onclick = () => {
        if (stored) show(stored.history, '', '历史回单 · 仅供追溯，不属于当前运单');
    };
    el('Stored').onclick = () => { if (stored) show(stored.files,'',stored.files.length ? label(stored.files) : '尚无归档'); };
    el('Zoom').onclick = () => zoom(el('Zoom').textContent === '放大');
    el('Prev').onclick = () => display(index-1);
    el('Next').onclick = () => display(index+1);
    if (el('Upload')) el('Upload').onchange = e => run(async () => {
        const files = Array.from(e.target.files);
        e.target.value = '';
        if (!stored || !files.length) return;
        if (files.length > 12 || files.reduce((n,f) => n+f.size,0) > 24*1024*1024 ||
            files.some(f => !['image/jpeg','image/png'].includes(f.type) || f.size > 8*1024*1024)) {
            throw new Error('请选择 JPEG 或 PNG，最多 12 张，每张不超过 8 MB，合计不超过 24 MB');
        }
        const pending = await Promise.all(files.map(f => new Promise((resolve,reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve({kind:'photo',source:'manual',mime:f.type,content:reader.result.split(',')[1]});
            reader.onerror = () => reject(new Error('图片读取失败'));
            reader.readAsDataURL(f);
        })));
        show(pending, 'upload', '请核对本次发货的照片，确认后归档。');
    });
    save.onclick = () => run(async () => {
        if (!stored || !entries.length || !mode) return;
        const data = await WMS.api.post(selected.dataset.openReceipts, {
            action:mode,version:stored.version,files:entries.map(({content,proof}) => ({content,proof}))
        },{handlesErrors:true});
        stored = data;
        selected.dataset.version = data.version;
        selected.textContent = label(data.files);
        show(data.files,'',data.added ? '已归档 ' + data.added + ' 份，纸质签回状态未改变。' : '回单已归档，无重复保存。');
    });
})();
