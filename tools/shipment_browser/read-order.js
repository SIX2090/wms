// WebView2 executes this only when the operator clicks "选取当前订单".
// Only the five recognised fields can leave the carrier view.
(() => {
    'use strict';
    function parse(text) {
        if (!text || text.length > 30000) return null;
        const values = {};
        const labels = /^(运单号码|运单编号|运单号|订单编号|订单号码|订单号|物流单号|寄件地址|寄方地址|发货地址|装货地址|上车地址|起点|收件地址|收方地址|收货地址|卸货地址|下车地址|终点|实际运费|实付金额|实付运费|结算运费|实付|签收状态|物流状态|运单状态)(?:[：:\s]+|$)(.*)$/;
        const lines = text.split(/[\r\n\t]+/).map(s => s.trim()).filter(Boolean);
        const add = (key, value) => {
            if (!values[key]) values[key] = new Set();
            values[key].add(value);
        };
        if (lines.length === 1 && /^KY\d{6,30}$/i.test(lines[0])) add('waybill', lines[0]);
        for (let i = 0; i < lines.length; i++) {
            const match = labels.exec(lines[i]);
            if (!match) continue;
            const label = match[1];
            let value = match[2].trim();
            if (!value && lines[i + 1] && !labels.test(lines[i + 1])) value = lines[++i];
            if (/号/.test(label)) {
                value = value.replace(/\s*复制$/, '');
                if (!/^(?=.*\d)[a-zA-Z0-9][a-zA-Z0-9_-]{5,99}$/.test(value)) return null;
                add('waybill', value);
            } else if (/地址|起点|终点/.test(label)) {
                const key = /收|卸|下车|终点/.test(label) ? 'destination' : 'origin';
                add(key, value.length <= 200 && !/[＊*]|电话|联系人|1\d{10}/.test(value) ? value : '');
            } else if (/状态/.test(label)) {
                add('signed', value === '已签收' ? '1' : '');
            } else {
                const money = /^[￥¥]?\s*((?:\d{1,10}|\d{1,3}(?:,\d{3}){1,3})(?:\.\d{1,2})?)\s*元?$/.exec(value);
                const amount = money && money[1].replace(/,/g, '');
                add('freight', amount && Number(amount) <= 9999999999.99 ? amount : '');
            }
        }
        const order = {};
        for (const [key, options] of Object.entries(values)) {
            const [value] = options;
            if (options.size === 1 && value) order[key] = value;
        }
        return order.waybill ? order : null;
    }

    if (typeof document === 'undefined') {
        module.exports = parse;
        return;
    }
    if (Array.from(document.querySelectorAll('input[type=password],input[autocomplete=one-time-code]'))
        .some(el => el.getClientRects().length)) return null;
    const selection = window.getSelection();
    const selected = selection.toString().trim();
    if (selected) {
        const row = node => (node.nodeType === 1 ? node : node.parentElement).closest('tr');
        const tr = row(selection.anchorNode);
        if (tr) {
            if (tr !== row(selection.focusNode)) return null;
            const headers = tr.closest('table').querySelectorAll('thead tr:last-child th');
            if (headers.length && headers.length === tr.cells.length) {
                const lines = Array.from(headers, (th, i) => th.innerText.trim() + '：' +
                    tr.cells[i].innerText.trim().replace(/\s+/g, ' '));
                return parse(lines.join('\n'));
            }
        }
        return parse(selected);
    }
    const dialogs = Array.from(document.querySelectorAll('dialog[open],[role=dialog],.ant-drawer-content'))
        .filter(el => el.getClientRects().length);
    // Do not silently take the first row of a list.
    const detail = dialogs.at(-1) || document.body;
    if (!detail || detail.querySelectorAll('tbody tr').length > 1 && !/订单详情|运单详情/.test(detail.innerText)) return null;
    return parse(detail.innerText);
})();
