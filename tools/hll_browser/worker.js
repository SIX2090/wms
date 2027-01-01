'use strict';
const site = 'https://bfe-epc-web-v.huolala.cn';
const orders = site + '/#/order-center/order-list';
const isOrderListUrl = raw => typeof raw === 'string' &&
    /^https:\/\/bfe-epc-web-v\.huolala\.cn\/(?:\?[^#]*)?#\/order-center\/order-list(?:\?[^#]*)?$/.test(raw);
const isPortalOriginUrl = raw => typeof raw === 'string' &&
    /^https:\/\/bfe-epc-web-v\.huolala\.cn(?:\/|$)/.test(raw);
const officialExcel = /^https:\/\/oimg\.huolala\.cn\/excel\/\d{8}\/[\w-]+\.xlsx(?:\?[^#]*)?$/;
const lost = '未能确认同步结果，请先核对官网导出记录和 WMS 同步记录，勿重复导出。';
const downloadLost = '下载官方文件失败（请确认专用浏览器直连未走系统代理），请核对官网导出记录和 WMS 同步记录，勿重复导出。';
let job = null;
// 仅追踪扩展创建的登录待恢复标签，绝不关闭或覆盖用户自行打开的标签。
let loginTabId = null;

// 标签 ID 不变时用户也可能已经换页。读不到当前地址时保留标签，绝不接管。
async function stillOrders(id) {
    try {
        const tab = await chrome.tabs.get(id);
        return isOrderListUrl(tab.pendingUrl || tab.url);
    } catch {
        return false;
    }
}

async function releaseOrders(id) {
    if (await stillOrders(id)) await chrome.tabs.remove(id).catch(() => {});
}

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

function capture(j, url) {
    if (job !== j || j.phase !== 'download' || j.captured ||
        typeof url !== 'string' || !officialExcel.test(url)) {
        j.end(lost);
        return;
    }
    j.captured = true;
    j.unwatch?.();
    download(url, j.abort.signal).then(file => {
        if (job !== j || j.phase !== 'download') return;
        j.file = file;
        j.phase = 'verify';
        j.portal.postMessage({type:'verify'});
    }).catch(() => j.end(downloadLost));
}

function arm(j) {
    const children = new Set();
    const created = tab => { if (tab.openerTabId === j.tab) children.add(tab.id); };
    const unwatch = () => {
        chrome.tabs.onCreated.removeListener(created);
        chrome.webRequest.onBeforeRequest.removeListener(observe);
    };
    const stop = () => {
        unwatch();
        clearTimeout(deadline);
    };
    const deadline = setTimeout(() => j.end(lost), 40000);
    function observe(r) {
        if (job !== j || r.initiator !== site ||
            !(r.tabId === j.tab && r.documentId === j.document || children.has(r.tabId))) return;
        if (r.method !== 'GET') {
            j.end(lost);
            return;
        }
        capture(j, r.url);
    }
    j.unwatch = unwatch;
    j.cleanup = stop;
    chrome.tabs.onCreated.addListener(created);
    chrome.webRequest.onBeforeRequest.addListener(observe, {urls:['https://oimg.huolala.cn/excel/*']});
}

// Store only the local administrator's opt-in, never cookies, files or a job.
const localPage = 'http://127.0.0.1:8080/sales/shipments/hll';
function preference(mode, value) {
    return new Promise((resolve, reject) => {
        const open = indexedDB.open('wms-relay', 1);
        open.onupgradeneeded = () => open.result.createObjectStore('preferences');
        open.onerror = () => reject(open.error);
        open.onsuccess = () => {
            const db = open.result;
            const tx = db.transaction('preferences', mode === 'read' ? 'readonly' : 'readwrite');
            const store = tx.objectStore('preferences');
            const request = store.get('enabled');
            request.onsuccess = () => {
                if (mode === 'enable') store.put(value, 'enabled');
                if (mode === 'stop' && request.result === value) store.delete('enabled');
            };
            tx.oncomplete = () => resolve(mode === 'enable' ? value : mode === 'stop' ? null : request.result);
            tx.onabort = () => reject(tx.error);
            db.close();
        };
    });
}

let localPageSeen = false;
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
    if (msg?.type !== 'relayPreference' || sender.id !== chrome.runtime.id ||
        sender.tab?.incognito || !Number.isInteger(sender.tab?.id) || !sender.documentId || sender.origin !== new URL(localPage).origin ||
        sender.url?.split(/[?#]/)[0] !== localPage || !['read','enable','stop'].includes(msg.mode) ||
        !/^[a-f0-9]{64}$/.test(msg.profile) || !/^\d{1,32}$/.test(msg.scope)) return;
    localPageSeen = true;
    const key = msg.profile + ':' + msg.scope;
    preference(msg.mode, key).then(v => reply({enabled:v === key,tab:sender.tab.id}), () => reply({error:true}));
    return true;
});

chrome.runtime.onStartup.addListener(async () => {
    // The dedicated launcher or a restored tab normally opens WMS first.
    // Do not request access to the user's tab list.
    await new Promise(resolve => setTimeout(resolve, 8000));
    if (!localPageSeen && await preference('read') && !localPageSeen)
        await chrome.tabs.create({url:localPage, active:false});
});

function connect(wms) {
    const sender = wms.sender;
    const url = new URL(sender.url);
    if (url.origin !== 'http://127.0.0.1:8080' || url.pathname !== '/sales/shipments/hll' ||
        sender.origin !== url.origin || sender.tab?.incognito || !sender.documentId) return wms.disconnect();
    if (job) {
        wms.postMessage({type:'end', message:'另一个页面正在同步，请先处理原任务。'});
        return;
    }
    const j = job = {phase:'new', abort:new AbortController(), wms, ownedTab:false};
    const timeout = setTimeout(() => j.end(lost), 600000);
    j.end = (message, empty = false, reason = 'query') => {
        if (job !== j) return;
        job = null;
        clearTimeout(timeout);
        clearInterval(j.poll);
        if (j.onTabUpdated) chrome.tabs.onUpdated?.removeListener(j.onTabUpdated);
        j.cleanup?.();
        j.abort.abort();
        j.portal?.disconnect();
        const tabToHandle = j.ownedTab ? j.tab : null;
        if (tabToHandle !== null && tabToHandle !== undefined) {
            if (reason === 'login') {
                loginTabId = tabToHandle;
            } else {
                if (loginTabId === tabToHandle) loginTabId = null;
                void releaseOrders(tabToHandle);
            }
        }
        if (message) {
            try { wms.postMessage({type:'end', message, empty, reason}); } catch { /* original page closed */ }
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
                let tab = null;
                const previous = loginTabId;
                loginTabId = null;
                if (previous !== null && await stillOrders(previous)) {
                    if (job !== j) return;
                    try {
                        tab = await chrome.tabs.update(previous, {active:true});
                    } catch { /* 已由用户关闭，重新创建 */ }
                }
                if (job !== j) return;
                if (!tab) {
                    tab = await chrome.tabs.create({url:orders, active:true});
                    if (job !== j) return releaseOrders(tab.id);
                }
                j.tab = tab.id;
                j.ownedTab = true;
                const probeReady = () => {
                    if (job !== j || j.phase !== 'login') return;
                    chrome.tabs.sendMessage(j.tab, {type:'ready'}, {frameId:0}).then(async reply => {
                        if (job !== j || j.phase !== 'login') return;
                        if (reply?.login) {
                            j.end('请管理员在服务器完成货拉拉登录。', false, 'login');
                        } else if (reply?.route === 'other' && !j.routedBack) {
                            try {
                                const cur = await chrome.tabs.get(j.tab);
                                if (job === j && j.phase === 'login' && isPortalOriginUrl(cur.pendingUrl || cur.url)) {
                                    j.routedBack = true;
                                    await chrome.tabs.update(j.tab, {url:orders});
                                }
                            } catch { /* 标签不可用时忽略，等待自然结束 */ }
                        }
                    }).catch(() => {});
                };
                j.onTabUpdated = (tabId, info) => {
                    if (job !== j || j.phase !== 'login' || tabId !== j.tab) return;
                    if (info.status === 'complete' || isPortalOriginUrl(info.url)) probeReady();
                };
                chrome.tabs.onUpdated?.addListener(j.onTabUpdated);
                j.poll = setInterval(probeReady, 1200);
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
        !isOrderListUrl(s.url) || s.origin !== site || !s.documentId) return port.disconnect();
    clearInterval(j.poll);
    if (j.onTabUpdated) {
        chrome.tabs.onUpdated?.removeListener(j.onTabUpdated);
        j.onTabUpdated = null;
    }
    j.document = s.documentId;
    j.portal = port;
    j.phase = 'read';
    port.onDisconnect.addListener(() => j.end(lost));
    port.onMessage.addListener(msg => {
        if (job !== j) return;
        try {
            if (msg.type === 'stop') return j.end(msg.message || lost, msg.empty === true && j.phase === 'read', msg.reason);
            if (msg.type === 'download_url') return capture(j, msg.url);
            const next = {read:j.range.relay ? 'compare' : 'create', compare:'create', create:'download', verify:'return'}[j.phase];
            if (next && msg.type === next) {
                if (next === 'download') {
                    j.expected = msg.expected;
                    j.completed = msg.completed;
                }
                j.phase = 'check-' + next;
                j.wms.postMessage({type:'check', step:next, expected:msg.expected,
                    completed:msg.completed, prior:msg.prior, orders:msg.orders});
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
chrome.tabs.onRemoved.addListener(id => {
    if (loginTabId === id) loginTabId = null;
    if (job?.tab === id) job.end(lost);
});
