"""P0-02（登录后无需刷新自动恢复同步）与 P0-03（下载直连与单次请求）回归测试。"""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_p0_02_spa_login_reuse_without_page_refresh():
    """P0-02：同文档断开/复用及登录后带参数 SPA 跳转到订单页，无需人工刷新即可恢复同步。"""
    js = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const code = fs.readFileSync('tools/hll_browser/portal.js', 'utf8');
let onReady, currentPort, connects = 0, exportsStarted = 0;
let currentHref = 'https://bfe-epc-web-v.huolala.cn/#/login';
let loggedIn = false;
const visible = {getClientRects: () => [1]};
const hashListeners = new Set();
const table = {
    ...visible, innerText: '企业ID 订单号',
    querySelectorAll(s) {
        if (s === 'th') return [{innerText: '企业ID'}, {innerText: '订单号'}];
        if (s === 'tbody tr.ant-table-row') return [{...visible, cells: [{innerText: '688038784'}]}];
        return [];
    }
};
const ctx = {
    URL,
    chrome: {
        runtime: {
            onMessage: {addListener(fn) { onReady = fn; }},
            connect() {
                connects++;
                let onDisc, onMsg;
                currentPort = {
                    onDisconnect: {addListener(fn) { onDisc = fn; }},
                    onMessage: {addListener(fn) { onMsg = fn; }},
                    postMessage() {},
                    fireDisconnect() { onDisc?.(); },
                    fireMessage(m) { onMsg?.(m); },
                };
                return currentPort;
            }
        }
    },
    window: {
        addEventListener(t, fn) { if (t === 'hashchange') hashListeners.add(fn); },
        removeEventListener(t, fn) { if (t === 'hashchange') hashListeners.delete(fn); },
    },
    document: {
        body: {get innerText() { return loggedIn ? '企业ID 订单号 广东惠电' : '请登录 验证码'; }},
        querySelectorAll(s) {
            if (!loggedIn && s.includes('password')) return [visible];
            if (!loggedIn) return [];
            if (s === 'table') return [table];
            if (s === '#useCarTimeRange') return [visible];
            return [];
        }
    },
    location: {
        get href() { return currentHref; },
        origin: 'https://bfe-epc-web-v.huolala.cn',
    },
    setInterval() { return 1; }, clearInterval() {},
    startBrowserExport() { exportsStarted++; ctx.window.wmsHllTask = {dispose() {}}; return true; }
};
vm.runInNewContext(code, ctx);

// 1. 登录页收到 ready -> 准确报告 login
let reply1 = null;
onReady({type: 'ready'}, {}, r => { reply1 = r; });
assert.equal(reply1?.login, true);
assert.equal(connects, 0);

// 2. 登录完成，SPA 路由切到带 query 参数的订单列表页（不刷新整页！）
loggedIn = true;
currentHref = 'https://bfe-epc-web-v.huolala.cn/?ticket=abc#/order-center/order-list?from=login';
onReady({type: 'ready'}, {}, () => {});
assert.equal(connects, 1, '登录后带参数跳转订单页无需刷新必须自动连接 portal');
currentPort.fireMessage({type: 'read', scope: '688038784', start: '2026-12-31', end: '2026-12-31', relay: true});
assert.equal(exportsStarted, 1);

// 3. 模拟该次连接断开（如重试/复用标签）-> 不刷新页面，下一轮 ready 必须能再次连接，且旧 hashchange 已清理
currentPort.fireDisconnect();
assert.equal(hashListeners.size, 0, 'cleanup 必须移除 hashchange 监听器');
onReady({type: 'ready'}, {}, () => {});
assert.equal(connects, 2, '同文档复用无需刷新页面必须能再次连接 portal');
"""
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=20)


def test_p0_02_post_login_home_route_and_tab_updated_recovery():
    """P0-02：登录后停在官网首页时 worker 自动跳回订单页，并通过 tabs.onUpdated 立即恢复查询且无监听器泄漏。"""
    js = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync('tools/hll_browser/worker.js', 'utf8');
const origin = 'http://127.0.0.1:8080', site = 'https://bfe-epc-web-v.huolala.cn';
const orders = site + '/#/order-center/order-list';
function ev() {
    const s = new Set();
    return {addListener: fn => s.add(fn), removeListener: fn => s.delete(fn),
        fire: async (...a) => { for (const fn of [...s]) await fn(...a); }, count: () => s.size};
}
function port(name, id, url) {
    const messages = [];
    return {name, sender: {tab: {id}, frameId: 0, url, origin: new URL(url).origin, documentId: 'd' + id, id: 'ext'},
        messages, postMessage: m => messages.push(m), onDisconnect: ev(), onMessage: ev(), disconnect() { this.closed = true; }};
}
(async () => {
    const runtime = {id: 'ext', onConnect: ev(), onMessage: ev(), onStartup: ev()};
    let tabUrl = site + '/#/home', readyReplies = [{route: 'other'}, {}], updates = [], sendCount = 0;
    const tabs = {
        onCreated: ev(), onRemoved: ev(), onUpdated: ev(),
        create: async ({url}) => { tabUrl = site + '/#/home'; return {id: 201, url: tabUrl}; },
        get: async id => ({id, url: tabUrl}),
        update: async (id, opts) => { updates.push({id, opts}); if (opts.url) tabUrl = opts.url; return {id, url: tabUrl}; },
        remove: async () => {},
        sendMessage: async () => { sendCount++; return readyReplies.shift() || {}; },
    };
    const ctx = {
        chrome: {runtime, tabs, webRequest: {onBeforeRequest: ev()}},
        URL, AbortController, btoa, setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {},
        fetch: async () => new Response(new Uint8Array([80, 75, 3, 4, 1]))
    };
    vm.runInNewContext(src, ctx);

    const wms = port('wms', 3, origin + '/sales/shipments/hll');
    await runtime.onConnect.fire(wms);
    await wms.onMessage.fire({type: 'begin', relay: true, scope: '688038784', start: '2026-12-31', end: '2026-12-31'});
    assert.equal(tabs.onUpdated.count(), 1, 'login 阶段必须注册 tabs.onUpdated 即时监听');

    // 模拟登录完成后页面停在 #/home，onUpdated(complete) 立即探测并自动导航回订单列表
    await tabs.onUpdated.fire(201, {status: 'complete'}, {id: 201, url: tabUrl});
    await new Promise(r => setImmediate(r));
    assert.ok(updates.some(u => u.id === 201 && u.opts.url === orders), '登录后停在官网首页必须自动导航回订单列表');

    // 订单页带 query 参数连接 portal，worker.attach 必须放行而非断连
    const portal = port('portal', 201, site + '/?t=1#/order-center/order-list?from=login');
    await runtime.onConnect.fire(portal);
    assert.ok(!portal.closed, '带参数官方订单页连接 portal 必须被接受');
    assert.equal(portal.messages[0].type, 'read');

    await portal.onMessage.fire({type: 'stop', empty: true, message: '无订单'});
    assert.equal(tabs.onUpdated.count(), 0, '任务结束后必须清理 tabs.onUpdated 监听器');
})().catch(e => { process.stderr.write(String(e.stack)); process.exit(1); });
"""
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=20)


def test_p0_02_export_and_open_excel_url_guard():
    """P0-02：hll-export.js 与 open-excel.js 放行带 query 的官方订单页，严拒其他路由与外域。"""
    js = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const exportCode = fs.readFileSync('tools/shipment_browser/hll-export.js', 'utf8');
const openCode = fs.readFileSync('tools/hll_browser/open-excel.js', 'utf8');

// 1. hll-export.js 放行带参数订单页、拒绝首页和外域
for (const [href, allowed] of [
    ['https://bfe-epc-web-v.huolala.cn/#/order-center/order-list', true],
    ['https://bfe-epc-web-v.huolala.cn/?ticket=1#/order-center/order-list?from=login', true],
    ['https://bfe-epc-web-v.huolala.cn/#/home', false],
    ['https://evil.example/#/order-center/order-list', false],
]) {
    const ctx = {
        URL, window: {addEventListener() {}}, document: {querySelectorAll: () => []},
        location: {href}, setTimeout: () => 1, Date, MouseEvent: class {}
    };
    const start = vm.runInNewContext(exportCode, ctx);
    assert.equal(start('688038784', '2026-12-31', '2026-12-31', false, true, true, true), allowed, href);
}

// 2. open-excel.js 在带参数订单页正常拦截官方 Excel URL，在非订单页绝不拦截
const posted = [];
const listeners = {};
const origOpen = () => 'orig';
const ctx2 = {
    URL,
    window: {
        open: origOpen,
        addEventListener(t, fn) { listeners[t] = fn; },
        postMessage(m, target) { posted.push({m, target}); }
    },
    location: {href: 'https://bfe-epc-web-v.huolala.cn/?x=1#/order-center/order-list?a=b', origin: 'https://bfe-epc-web-v.huolala.cn'},
    setTimeout: () => 1,
};
vm.runInNewContext(openCode, ctx2);
listeners['wms-hll-dl-start']();
const excelUrl = 'https://oimg.huolala.cn/excel/20270101/test_file_123.xlsx?sig=abc';
ctx2.window.open(excelUrl);
assert.equal(posted.length, 1, '带参数官方订单页必须能正常拦截官方 Excel 下载链接');
assert.equal(posted[0].m.url, excelUrl);
"""
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=20)


def test_p0_03_single_download_and_no_proxy_guard():
    """P0-03：start-relay.ps1 强制 --no-proxy-server，且下载发生连接关闭时只发 1 次 GET 不泄露 URL。"""
    ps1 = (ROOT / 'tools/hll_browser/start-relay.ps1').read_text(encoding='utf-8')
    assert '--no-proxy-server' in ps1

    js = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync('tools/hll_browser/worker.js', 'utf8');
const origin = 'http://127.0.0.1:8080', site = 'https://bfe-epc-web-v.huolala.cn';
const orders = site + '/#/order-center/order-list';
function ev() {
    const s = new Set();
    return {addListener: fn => s.add(fn), removeListener: fn => s.delete(fn),
        fire: async (...a) => { for (const fn of [...s]) await fn(...a); }};
}
function port(name, id, url) {
    const messages = [];
    return {name, sender: {tab: {id}, frameId: 0, url, origin: new URL(url).origin, documentId: 'd' + id, id: 'ext'},
        messages, postMessage: m => messages.push(m), onDisconnect: ev(), onMessage: ev(), disconnect() {}};
}
(async () => {
    const runtime = {id: 'ext', onConnect: ev(), onMessage: ev(), onStartup: ev()};
    let fetchCalls = 0;
    const tabs = {
        onCreated: ev(), onRemoved: ev(), onUpdated: ev(),
        create: async ({url}) => ({id: 301, url}),
        get: async id => ({id, url: orders}),
        update: async (id) => ({id}),
        remove: async () => {},
        sendMessage: async () => ({})
    };
    const ctx = {
        chrome: {runtime, tabs, webRequest: {onBeforeRequest: ev()}},
        URL, AbortController, btoa, setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {},
        fetch: async () => { fetchCalls++; throw new TypeError('Failed to fetch: ERR_CONNECTION_CLOSED'); }
    };
    vm.runInNewContext(src, ctx);

    const wms = port('wms', 3, origin + '/sales/shipments/hll');
    await runtime.onConnect.fire(wms);
    await wms.onMessage.fire({type: 'begin', relay: true, scope: '688038784', start: '2026-12-31', end: '2026-12-31'});
    const hll = port('portal', 301, orders);
    await runtime.onConnect.fire(hll);
    await hll.onMessage.fire({type: 'compare', expected: '1'.repeat(19), completed: '1'.repeat(19) + ':7061'});
    await wms.onMessage.fire({type: 'ok', step: 'compare'});
    await hll.onMessage.fire({type: 'create', expected: '1'.repeat(19), completed: '1'.repeat(19) + ':7061', prior: 0});
    await wms.onMessage.fire({type: 'ok', step: 'create'});
    await hll.onMessage.fire({type: 'download', expected: '1'.repeat(19), completed: '1'.repeat(19) + ':7061'});
    await wms.onMessage.fire({type: 'ok', step: 'download'});
    const secretUrl = 'https://oimg.huolala.cn/excel/20270101/secret_token_xyz.xlsx?Signature=TOPSECRET';
    await hll.onMessage.fire({type: 'download_url', url: secretUrl});
    await new Promise(r => setTimeout(r, 20));

    assert.equal(fetchCalls, 1, '一次性下载链接失败后绝不可重试发起第二次 GET');
    const endMsg = wms.messages.find(m => m.type === 'end');
    assert.ok(endMsg, '下载失败必须及时结束并通知 WMS 释放占用');
    assert.ok(!endMsg.message.includes('TOPSECRET') && !endMsg.message.includes('oimg.huolala.cn'), '报错严禁泄露下载地址或签名');
    assert.match(endMsg.message, /下载|代理|连接/, '下载失败必须给出明确可排查提示');
})().catch(e => { process.stderr.write(String(e.stack)); process.exit(1); });
"""
    subprocess.run(['node', '-e', js], cwd=ROOT, check=True, timeout=20)
