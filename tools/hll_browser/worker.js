'use strict';
const site = 'https://bfe-epc-web-v.huolala.cn';
const orders = site + '/#/order-center/order-list';
const lost = '未能确认同步结果，请先核对官网导出记录和 WMS 同步记录，勿重复导出。';
let job = null;

// Observe only the official Excel request during this task's explicit download.
// Never request headers, browser credentials, local download history or filesystem access.
async function download(data, signal) {
    const res = await fetch(data, {signal, credentials:'omit', redirect:'error', cache:'no-store'});
    const limit = 8388608;
    if (res.status !== 200 || Number(res.headers.get('content-length')) > limit) throw Error();
    const reader = res.body.getReader();
    const chunks = [];
    let size = 0;
    for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        size += value.length;
        if (size > limit) { await reader.cancel(); throw Error(); }
        for (let i = 0; i < value.length; i += 16384)
            chunks.push(String.fromCharCode(...value.subarray(i, i + 16384)));
    }
    const bytes = chunks.join('');
    if (!bytes.startsWith('PK\x03\x04')) throw Error();
    return btoa(bytes);
}

function arm(j) {
    const children = new Set();
    const created = tab => { if (tab.openerTabId === j.tab) children.add(tab.id); };
    const stop = () => {
        chrome.tabs.onCreated.removeListener(created);
        chrome.webRequest.onBeforeRequest.removeListener(observe);
        clearTimeout(deadline);
    };
    const deadline = setTimeout(() => j.end(lost), 40000);
    function observe(r) {
        if (job !== j || r.initiator !== site ||
            !(r.tabId === j.tab && r.documentId === j.document || children.has(r.tabId))) return;
        if (j.captured || r.method !== 'GET' ||
            !/^https:\/\/oimg\.huolala\.cn\/excel\/\d{8}\/[\w-]+\.xlsx(?:\?[^#]*)?$/.test(r.url)) {
            j.end(lost);
            return;
        }
        j.captured = true;
        download(r.url, j.abort.signal).then(file => {
            if (job !== j || j.phase !== 'download') return;
            j.file = file;
            j.phase = 'verify';
            j.portal.postMessage({type:'verify'});
        }).catch(() => j.end(lost));
    }
    j.cleanup = stop;
    chrome.tabs.onCreated.addListener(created);
    chrome.webRequest.onBeforeRequest.addListener(observe, {urls:['https://oimg.huolala.cn/excel/*']});
}

function connect(wms) {
    const sender = wms.sender;
    const url = new URL(sender.url);
    if (url.origin !== 'http://127.0.0.1:8080' || url.pathname !== '/sales/shipments/hll' ||
        sender.origin !== url.origin || sender.tab?.incognito || !sender.documentId) return wms.disconnect();
    if (job) {
        wms.postMessage({type:'end', message:'另一个页面正在同步，请先处理原任务。'});
        return;
    }
    const j = job = {phase:'new', abort:new AbortController(), wms};
    const timeout = setTimeout(() => j.end(lost), 600000);
    j.end = (message, empty = false) => {
        if (job !== j) return;
        job = null;
        clearTimeout(timeout);
        clearInterval(j.poll);
        j.cleanup?.();
        j.abort.abort();
        j.portal?.disconnect();
        if (message) {
            try { wms.postMessage({type:'end', message, empty}); } catch { /* original page closed */ }
        }
    };
    wms.onDisconnect.addListener(() => j.end());
    wms.onMessage.addListener(async msg => {
        if (job !== j || msg.type === 'ping') return;
        try {
            if (msg.type === 'begin' && j.phase === 'new') {
                const {scope,start,end} = msg;
                if (!/^\d{1,32}$/.test(scope) || ![start,end].every(d => /^\d{4}-\d\d-\d\d$/.test(d)) ||
                    start > end) return j.end('请检查企业和日期。');
                j.range = {scope,start,end,relay:msg.relay === true};
                j.phase = 'login';
                const tab = await chrome.tabs.create({url:orders, active:true});
                if (job !== j) return;
                j.tab = tab.id;
                j.poll = setInterval(() => {
                    if (job !== j || j.phase !== 'login') return;
                    chrome.tabs.sendMessage(j.tab, {type:'ready'}, {frameId:0}).catch(() => {});
                }, 1200);
                return;
            }
            if (msg.type !== 'ok' || j.phase !== 'check-' + msg.step) return j.end(lost);
            j.phase = msg.step;
            if (msg.step === 'download') arm(j);
            if (msg.step === 'return') {
                j.phase = 'returning';
                await chrome.tabs.update(sender.tab.id, {active:true});
                if (job === j) j.portal.postMessage({type:'final'});
            } else j.portal.postMessage({type:msg.step});
        } catch { j.end(lost); }
    });
}

function attach(port) {
    const j = job, s = port.sender;
    if (!j || j.phase !== 'login' || s.tab?.id !== j.tab || s.frameId !== 0 ||
        s.url !== orders || s.origin !== site || !s.documentId) return port.disconnect();
    clearInterval(j.poll);
    j.document = s.documentId;
    j.portal = port;
    j.phase = 'read';
    port.onDisconnect.addListener(() => j.end(lost));
    port.onMessage.addListener(msg => {
        if (job !== j) return;
        try {
            if (msg.type === 'stop') return j.end(msg.message || lost, msg.empty === true && j.phase === 'read');
            const next = {read:'create', create:'download', verify:'return'}[j.phase];
            if (next && msg.type === next) {
                if (next === 'download') {
                    j.expected = msg.expected;
                    j.completed = msg.completed;
                }
                j.phase = 'check-' + next;
                j.wms.postMessage({type:'check', step:next, expected:msg.expected,
                    completed:msg.completed, prior:msg.prior});
            } else if (j.phase === 'returning' && msg.type === 'final') {
                j.wms.postMessage({type:'file', expected:j.expected, completed:j.completed, file:j.file});
                j.end();
            } else j.end(lost);
        } catch { j.end(lost); }
    });
    port.postMessage({type:'read', ...j.range});
}
chrome.runtime.onConnect.addListener(port => {
    if (port.sender?.id !== chrome.runtime.id) return port.disconnect();
    if (port.name === 'wms') connect(port);
    else if (port.name === 'portal') attach(port);
    else port.disconnect();
});
chrome.tabs.onRemoved.addListener(id => { if (job?.tab === id) job.end(lost); });
