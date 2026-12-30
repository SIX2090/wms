(() => {
    'use strict';
    if (location.origin !== 'http://127.0.0.1:8080' || location.pathname !== '/sales/shipments/hll' ||
        Array.from(location.ancestorOrigins).some(origin => origin !== location.origin)) return;
    const el = id => document.getElementById(id);
    const panel = el('hllPanel');
    if (!panel || panel.dataset.browserSync !== '1' || panel.dataset.paused !== '0' ||
        panel.dataset.price !== '1' || !el('hllPortal') || el('hllPortal').hidden) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn btn-primary btn-sm';
    button.textContent = '同步货拉拉订单';
    // The date picker inserts a visible input after the hidden syncEnd field.
    el('hllDrop').before(button);
    const hint = el('hllQueryHint');
    hint.textContent = '已连接浏览器扩展。确认导出后自动核对并下载，仅预览已完成订单。无法识别文件归属时会提示核对。';
    const {profile, scope} = panel.dataset;
    let active = false;
    button.addEventListener('click', async event => {
        if (!event.isTrusted || active || el('hllFile').disabled) return;
        const start = el('syncStart').value, end = el('syncEnd').value;
        const valid = v => /^\d{4}-\d\d-\d\d$/.test(v) && Number.isFinite(Date.parse(v)) &&
            new Date(v).toISOString().slice(0, 10) === v;
        if (!valid(start) || !valid(end) || start > end || end > el('syncEnd').max) {
            hint.textContent = '请核对用车日期。';
            return;
        }
        const url = location.href;
        const current = () => location.href === url && panel.isConnected && panel.getClientRects().length &&
            (!window.frameElement || window.frameElement.classList.contains('active')) &&
            !el('hllFile').disabled && panel.dataset.scope === scope && panel.dataset.profile === profile &&
            el('syncStart').value === start && el('syncEnd').value === end;
        const check = async () => {
            const r = await fetch('/sales/shipments/hll/session', {
                cache:'no-store', redirect:'error', signal:AbortSignal.timeout(10000),
                headers:{'X-Requested-With':'XMLHttpRequest'}
            });
            if (!r.ok) return false;
            const {data:s} = await r.json();
            return current() && s?.browserSync === 1 && s.scope === scope && s.profile === profile &&
                s.price === true && s.paused === false;
        };
        button.disabled = active = true;
        let port, heartbeat;
        const finish = message => {
            if (!active) return;
            active = button.disabled = false;
            clearInterval(heartbeat);
            port?.disconnect();
            hint.textContent = message;
        };
        const stopped = '连接已中断，请核对官网导出记录和同步记录，勿重复提交。';
        try {
            if (!await check()) return finish('账号、企业、运费权限或日期无法确认，请刷新后重试。');
            port = chrome.runtime.connect({name:'wms'});
            port.onDisconnect.addListener(() => finish(stopped));
            port.onMessage.addListener(async msg => {
                try {
                    if (!active || !current()) return finish(stopped);
                    if (msg.type === 'check') {
                        if (!await check()) return finish(stopped);
                        port.postMessage({type:'ok', step:msg.step});
                    } else if (msg.type === 'file') {
                        if (!await check()) return finish(stopped);
                        const bytes = Uint8Array.from(atob(msg.file), c => c.charCodeAt(0));
                        const file = new File([bytes], 'orders.xlsx');
                        finish('已收到官网文件，核对预览后确认导入。');
                        panel.dispatchEvent(new CustomEvent('wms-hll-extension-file', {detail:{
                            file, expected:msg.expected, completed:msg.completed, profile, scope, start, end
                        }}));
                    } else if (msg.type === 'end') finish(msg.message);
                } catch { finish(stopped); }
            });
            heartbeat = setInterval(() => {
                if (!current()) return finish(stopped);
                port.postMessage({type:'ping'});
            }, 10000);
            hint.textContent = '请在新打开的官网核对订单和导出记录。请保持当前页面和日期不变。';
            port.postMessage({type:'begin', scope, start, end});
        } catch { finish(stopped); }
    });
})();
