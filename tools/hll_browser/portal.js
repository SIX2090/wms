(() => {
    'use strict';
    const orders = 'https://bfe-epc-web-v.huolala.cn/#/order-center/order-list';
    const isOrderListUrl = raw => typeof raw === 'string' &&
        /^https:\/\/bfe-epc-web-v\.huolala\.cn\/(?:\?[^#]*)?#\/order-center\/order-list(?:\?[^#]*)?$/.test(raw);
    const officialExcel = /^https:\/\/oimg\.huolala\.cn\/excel\/\d{8}\/[\w-]+\.xlsx(?:\?[^#]*)?$/;
    const visible = selector => [...document.querySelectorAll(selector)].filter(e => e.getClientRects().length);
    let started = false;
    chrome.runtime.onMessage.addListener((msg, sender, reply) => {
        if (msg.type !== 'ready' || started) return;
        const bodyText = document.body?.innerText || '';
        const hasLoginForm = visible('input[type="password"],input[autocomplete="one-time-code"]').length > 0 ||
            (/^#\/login(?:[/?]|$)/.test(location.hash || '') && /登录|验证码|扫码/.test(bodyText));
        if (hasLoginForm && /登录|验证码|扫码/.test(bodyText)) {
            reply({login:true});
            return;
        }
        if (!isOrderListUrl(location.href)) {
            if (location.origin === 'https://bfe-epc-web-v.huolala.cn' && !hasLoginForm &&
                /订单中心|订单列表|货拉拉|企业/.test(bodyText)) {
                reply({route:'other'});
            }
            return;
        }
        if (!visible('#useCarTimeRange').length || visible('.ant-spin-spinning').length) {
            reply({loading:true});
            return;
        }
        const tables = visible('table').filter(t => t.innerText.includes('企业ID') && t.innerText.includes('订单号'));
        if (tables.length !== 1) {
            reply({loading:true});
            return;
        }
        started = true;
        const port = chrome.runtime.connect({name:'portal'});
        let timer, box, task, state, attempted = false, done = false, dlListener = null;
        const clearDlListener = () => {
            if (!dlListener) return;
            window.removeEventListener('message', dlListener);
            dlListener = null;
        };
        const onHashChange = () => {
            delete window.__wmsHllVerifiedScope;
            stop('官网页面已切换，已停止同步。');
        };
        const cleanup = () => {
            clearInterval(timer);
            clearDlListener();
            window.removeEventListener('hashchange', onHashChange);
            if (box) box.remove();
            task?.dispose?.();
            if (window.wmsHllTask === task) delete window.wmsHllTask;
            done = true;
            started = false;
        };
        function stop(reason, empty = false, code = 'query') {
            if (done) return;
            cleanup();
            port.postMessage({type:'stop',empty,reason:attempted ? 'owner' : code,message:attempted ? '已尝试导出，请核对官网记录，不要再次导出。' : reason});
        }
        const current = () => !done && isOrderListUrl(location.href) && task && window.wmsHllTask === task;
        function show(text, label, accept) {
            box?.remove();
            box = document.createElement('div');
            box.style.cssText = 'position:fixed;z-index:2147483647;bottom:20px;left:50%;transform:translateX(-50%);width:min(650px,92vw)';
            const root = box.attachShadow({mode:'closed'});
            const section = document.createElement('div');
            section.style.cssText = 'background:#fff;color:#17345b;box-shadow:0 4px 24px #19304638;border:1px solid #86afe3;border-radius:12px;font:15px/1.6 system-ui;padding:16px';
            section.textContent = text;
            section.append(document.createElement('br'));
            function action(name, fn, primary) {
                const button = document.createElement('button');
                button.textContent = name;
                button.style.cssText = 'cursor:pointer;margin:10px 12px 0 0;border:0;border-radius:6px;padding:9px 14px;' +
                    (primary ? 'color:white;background:#175acb' : 'color:#274469;background:#edf3fc');
                button.onclick = e => {
                    if (!e.isTrusted || !document.hasFocus() || !button.isConnected || done) return;
                    button.disabled = true;
                    fn();
                };
                section.append(button);
            }
            if (label) action(label,accept,true);
            action('取消同步',()=>stop('已取消，本次没有创建导出。'));
            root.append(section);
            document.body.append(box);
        }
        port.onDisconnect.addListener(cleanup);
        window.addEventListener('hashchange', onHashChange, {once:true});
        port.onMessage.addListener(async msg => {
            try {
                if (msg.type === 'read') {
                    const {scope,start,end} = msg;
                    const table = tables[0];
                    const index = [...table.querySelectorAll('th')].findIndex(e=>e.innerText.trim()==='企业ID');
                    if (index < 0) return stop('无法识别官网订单表结构，已停止。');
                    const rows = [...table.querySelectorAll('tbody tr.ant-table-row')].filter(e=>e.getClientRects().length);
                    if (rows.some(r=>r.cells[index]?.innerText.trim()!==scope))
                        return stop('官网企业与配置不一致。', false, 'company');
                    // 仅接受结构化企业 ID 节点或当前订单行逐行校验，绝不扫描 document.body.innerText。
                    const companyNodes = [...document.querySelectorAll('[data-company-id]')].filter(e => e.getClientRects?.().length);
                    const structuredIds = [...new Set(companyNodes.map(e => (e.getAttribute?.('data-company-id') || '').trim()).filter(Boolean))];
                    if (structuredIds.length && (structuredIds.length !== 1 || structuredIds[0] !== scope))
                        return stop('官网企业与配置不一致。', false, 'company');
                    const initialVerified = rows.length > 0 || (structuredIds.length === 1 && structuredIds[0] === scope) ||
                        window.__wmsHllVerifiedScope === scope;
                    if (rows.length > 0) window.__wmsHllVerifiedScope = scope;
                    if (!startBrowserExport(scope,start,end,false,initialVerified,true,msg.relay === true)) return stop('订单页已变化，请重新检查。');
                    task = window.wmsHllTask;
                    const range = '企业 ' + scope + ' · 同城发货单 · ' + start + ' 至 ' + end;
                    show(range + '，正在逐页核对订单。');
                    state = 'query';
                    timer = setInterval(() => {
                        if (!current() || task.error) return stop(task.error || '官网页面已变，停止同步。', false,
                            task.code === 'company_mismatch' ? 'company' : (task.syncStep || 'query'));
                        if (task.empty) return stop('该范围没有已完成订单，未创建导出。', true);
                        if (msg.relay && task.compareReady && state === 'query') {
                            state = 'comparing';
                            window.__wmsHllVerifiedScope = scope;
                            show(range + '，正在核对已保存订单和实付。');
                            port.postMessage({type:'compare',expected:task.numbers,completed:task.completed,orders:task.orders || ''});
                        } else if (task.readyCount && state === 'query') {
                            state = 'review';
                            if (msg.relay) {
                                if (!task.reviewExport()) return stop('列表已变化，未导出。');
                                state = 'approved';
                                show(range + '，正在再次核对全量单号和实付。');
                                return;
                            }
                            const paid = task.completed ? task.completed.split(',') : [];
                            const sum = paid.reduce((n, item) => n + Number(item.split(':')[1]), 0);
                            show(range + '，官网将导出全部 ' + task.readyCount + ' 单，仅导入已完成 ' + paid.length +
                                ' 单，实付 ' + (sum/100).toFixed(2) + ' 元。已有相同任务请取消。核对成功后会自动下载并返回预览。',
                                '确认导出一次并自动下载', () => {
                                    if (!current() || !task.reviewExport()) return stop('列表或导出记录已变化，未导出。');
                                    state = 'approved';
                                    show('正在复核单号、实付和权限。');
                                });
                        } else if (task.canCreate && state === 'approved') {
                            state = 'checking';
                            port.postMessage({type:'create', expected:task.numbers, completed:task.completed, prior:task.prior, orders:task.orders || ''});
                        } else if (attempted && task.download && state === 'checking') {
                            state = 'download';
                            const download = () => {
                                if (!current()) return stop();
                                show('正在核实下载权限与文件归属。');
                                port.postMessage({type:'download',expected:task.expected,completed:task.completed});
                            };
                            if (task.ownerVerified === true) download();
                            else if (msg.relay) return stop('无法确认文件归属，已停止。');
                            else show(range + '。官网没有提供可匹配的任务编号。请核对 ' + task.time +
                                ' 的记录，确认是你这次生成的文件后程序会自动下载。如有其他人同时导出或无法确认，请取消。',
                                '确认是我这次的文件', download);
                        }
                    }, 400);
                } else if (!current()) stop();
                else if (msg.type === 'compare' && state === 'comparing') {
                    if (!task.checkHistory()) return stop();
                    state = 'query';
                    show('存在未保存的订单，正在核对官网导出记录。');
                } else if (msg.type === 'create' && !attempted) {
                    attempted = true;
                    if (!task.createExport()) return stop();
                    show('正在等待本次任务完成，请勿重复点击官网导出。');
                } else if (msg.type === 'download' && attempted) {
                    clearDlListener();
                    dlListener = e => {
                        if (done || e.source !== window || e.origin !== location.origin ||
                            e.data?.type !== 'wms-hll-dl-url' || typeof e.data.url !== 'string' ||
                            !officialExcel.test(e.data.url)) return;
                        clearDlListener();
                        port.postMessage({type:'download_url', url:e.data.url});
                    };
                    window.addEventListener('message', dlListener);
                    let ok = false;
                    if (typeof task.downloadVerified === 'function') {
                        ok = await task.downloadVerified(
                            () => window.dispatchEvent(new Event('wms-hll-dl-start')),
                            () => window.dispatchEvent(new Event('wms-hll-dl-end'))
                        );
                    } else {
                        window.dispatchEvent(new Event('wms-hll-dl-start'));
                        try { ok = task.download(); } finally { window.dispatchEvent(new Event('wms-hll-dl-end')); }
                    }
                    if (!ok) { clearDlListener(); stop(); }
                } else if (['verify','final'].includes(msg.type)) {
                    const verified = typeof task.verifyDownloadVerified === 'function'
                        ? await task.verifyDownloadVerified()
                        : task.verifyDownload();
                    if (!verified) return stop();
                    port.postMessage({type:msg.type === 'verify' ? 'return' : 'final'});
                } else stop();
            } catch { stop('无法核对页面，已停止。'); }
        });
    });
})();
