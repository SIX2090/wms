window.initKyeDetails = function (lookup) {
    'use strict';
    const byId = id => document.getElementById(id);
    const receipts = byId('kyeReceipts');
    const files = byId('kyeFiles');
    const trackingPage = lookup.id === 'trackWaybill';
    let receiptVersion = 0;
    function clear() {
        receiptVersion++;
        files.replaceChildren();
        receipts.onclick = null;
        if (trackingPage) {
            receipts.hidden = true;
            byId('kyeTimeline').hidden = byId('kyeNotice').hidden = true;
            byId('kyeEvents').replaceChildren();
            byId('kyeNotice').textContent = '';
        }
    }
    function showKyeDetails(order) {
        if (!trackingPage) clear();
        const messages = [...order.warnings];
        if (order.sandbox) messages.unshift('沙盒测试，仅供预览。');
        if (order.freight) messages.push('当前账单金额可能调整。收回单时请再次查单，按跨越最新对账单确认实际运费。');
        byId('kyeNotice').textContent = messages.join(' ');
        byId('kyeNotice').hidden = !messages.length;
        byId('kyeTimeline').hidden = !order.tracking.length;
        byId('kyeTimeline').open = false;
        byId('kyeEvents').replaceChildren(...order.tracking.map(step => {
            const li = document.createElement('li');
            li.textContent = step;
            return li;
        }));
        if (trackingPage) return;
        receipts.hidden = receipts.disabled = false;
        receipts.onclick = () => loadReceipts(order.waybill, order.sandbox);
    }
    async function loadReceipts(waybill, sandbox) {
        const version = ++receiptVersion;
        receipts.disabled = true;
        files.textContent = '正在查询回单…';
        try {
            const result = await WMS.api.post(lookup.dataset.url,
                {waybill, action:'receipt'}, {handlesErrors: true});
            if (version !== receiptVersion) return;
            if (result.waybill !== waybill || (sandbox !== undefined && result.sandbox !== sandbox)) {
                throw new Error('回单与当前查询不符，请重新查单。');
            }
            files.replaceChildren();
            if (result.sandbox) files.append('沙盒预览 ');
            for (const {kind,value} of result.entries) {
                const link = document.createElement('a');
                link.href = value;
                link.rel = 'noopener noreferrer';
                link.target = '_blank';
                link.textContent = kind === 'electronic' ? '电子回单' : '回单照片';
                if (value.startsWith('data:image/')) {
                    const index = files.querySelectorAll('a').length + 1;
                    link.download = waybill + '-' + index + (value.startsWith('data:image/png') ? '.png' : '.jpg');
                    if (trackingPage) {
                        const preview = document.createElement('details');
                        const title = document.createElement('summary');
                        title.textContent = '预览' + link.textContent + ' ' + index;
                        const image = document.createElement('img');
                        image.alt = title.textContent;
                        image.src = value;
                        image.className = 'img-fluid';
                        preview.append(title, image);
                        files.append(preview);
                        link.textContent = '下载 ' + index;
                    }
                }
                files.append(link);
            }
            files.append(result.entries.length ? '已绑定送货单的运单可在发货信息中归档。' :
                result.skipped ? '未取得可识别的回单文件，请核实文件类型。' : '暂无照片');
        } catch (err) {
            if (version === receiptVersion) files.textContent = err.message || '未查询到回单。';
        } finally {
            if (version === receiptVersion) receipts.disabled = false;
        }
    }
    async function receipt(waybill) {
        byId('kyeDetails').hidden = false;
        receipts.hidden = true;
        await loadReceipts(waybill);
    }
    return {clear, show:showKyeDetails, receipt};
};
