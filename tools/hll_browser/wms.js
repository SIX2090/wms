(() => {
    'use strict';
    if (location.origin !== 'http://127.0.0.1:8080' || location.pathname !== '/sales/shipments/hll' ||
        Array.from(location.ancestorOrigins).some(origin => origin !== location.origin)) return;
    const el = id => document.getElementById(id);
    const panel = el('hllPanel');
    if (!panel || panel.dataset.browserSync !== '1' || panel.dataset.paused !== '0' ||
        panel.dataset.price !== '1' || !el('hllPortal') || el('hllPortal').hidden) return;
    // A single local administrator opts in. Other users only use the WMS page.
    const relay = el('hllRelay');
    if (relay) {
        if (relay.dataset.agent !== '1') return;
        const enable = document.createElement('button');
        enable.type = 'button';
        enable.className = 'btn btn-outline-secondary btn-sm';
        enable.textContent = '启用本机接单';
        el('hllDrop').before(enable);
        const agent = crypto.randomUUID().replaceAll('-', '');
        const {profile, scope} = panel.dataset;
        const hint = el('hllQueryHint');
        const current = () => panel.isConnected && panel.dataset.profile === profile &&
            panel.dataset.scope === scope && panel.dataset.paused === '0' && panel.dataset.price === '1';
        let enabled = false, active, pollTimer;
        function call(action, fields = {}) {
            if (!current()) return Promise.reject(Error());
            const seq = crypto.randomUUID();
            return new Promise((resolve, reject) => {
                const timer = setTimeout(() => end(), 20000);
                function end(data) {
                    clearTimeout(timer);
                    panel.removeEventListener('hll-agent-result', listen);
                    if (data && current()) resolve(data);
                    else reject(Error());
                }
                function listen(e) {
                    if (e.detail?.seq === seq) end(e.detail.data);
                }
                panel.addEventListener('hll-agent-result', listen);
                panel.dispatchEvent(new CustomEvent('hll-agent-call', {detail:{seq, action, payload:{agent, ...fields}}}));
            });
        }
        function disable() {
            enabled = false;
            clearTimeout(pollTimer);
            if (active) active.abort();
            enable.textContent = '启用本机接单';
            hint.textContent = '本机接单已停止。请检查管理员登录、连接和同步记录。';
        }
        async function run({job, start, end}) {
            const port = chrome.runtime.connect({name:'wms'});
            let closed = false, attempted = false;
            const heartbeat = setInterval(() => {
                if (!current()) return disable();
                port.postMessage({type:'ping'});
            }, 10000);
            function close() {
                closed = true;
                clearInterval(heartbeat);
                port.disconnect();
                active = null;
            }
            function stop(reason) {
                if (closed) return;
                close();
                hint.textContent = attempted ? '请核对同步记录，勿重复导出。' : '未创建导出，请查看同步结果。';
                call('stop', {job, reason}).catch(disable);
            }
            async function permission(action, fields) {
                for (let n = 0; n < 12 && enabled && !closed; n++) {
                    const reply = await call(action, fields);
                    if (reply.state !== 'waiting') return reply;
                    await new Promise(resolve => setTimeout(resolve, 1000));
                }
                throw Error();
            }
            active = {abort:() => stop('unknown')};
            port.onDisconnect.addListener(() => stop('unknown'));
            port.onMessage.addListener(async msg => {
                if (closed) return;
                try {
                    if (msg.type === 'end') {
                        if (msg.empty) {
                            close();
                            await call('empty', {job});
                            hint.textContent = '没有需要同步的已完成订单。';
                        } else stop(attempted ? 'unknown' : 'query');
                        return;
                    }
                    if (msg.type === 'check') {
                        if (msg.step === 'create') {
                            const info = await permission('authorize', {job, expected:msg.expected,
                                completed:msg.completed, prior:msg.prior});
                            if (info.state !== 'export') {
                                close();
                                hint.textContent = info.state === 'current' ? '已完成订单的单号和实付一致，未重复导出。' :
                                    '已有导出记录或订单有差异，请核对，未导出。';
                                return;
                            }
                            attempted = true;
                        } else if (msg.step === 'download' && attempted) {
                            if ((await permission('download', {job})).state !== 'download') return stop('unknown');
                        } else if (msg.step !== 'return' || !attempted) return stop('unknown');
                        if (closed || !enabled || !current()) return stop('unknown');
                        port.postMessage({type:'ok', step:msg.step});
                    } else if (msg.type === 'file' && attempted) {
                        close();
                        const bytes = Uint8Array.from(atob(msg.file), c => c.charCodeAt(0));
                        await call('file', {job, file:new File([bytes], 'orders.xlsx')});
                        hint.textContent = '已交给发起人页面自动核对入库，请查看同步结果。';
                    } else stop('unknown');
                } catch { if (closed) disable(); else stop('unknown'); }
            });
            hint.textContent = '已接单，正在核对货拉拉官网，登录失效时请本人验证。';
            port.postMessage({type:'begin', scope, start, end, relay:true});
        }
        async function poll() {
            try {
                const next = await call(active ? 'poll' : 'claim');
                if (!enabled) return;
                if (next.job && !active) await run(next);
                pollTimer = setTimeout(poll, active ? 15000 : 5000);
            } catch { disable(); }
        }
        enable.onclick = async e => {
            if (!e.isTrusted) return;
            if (enabled) return disable();
            enable.disabled = true;
            try {
                await call('poll');
                enabled = true;
                enable.textContent = '停止本机接单';
                hint.textContent = '已连接。请保留此页，本企业有权限的用户可以发起同步。';
                poll();
            } catch { disable(); }
            finally { enable.disabled = false; }
        };
        return;
    }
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
