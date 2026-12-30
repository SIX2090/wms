(() => {
    'use strict';
    const el = id => document.getElementById(id);
    const panel = el('hllPanel');
    if (!panel) return;
    const cfg = panel.dataset, modal = el('hllPreview'), status = el('syncStatus');
    const buttons = [...panel.querySelectorAll('[data-hll]')];
    const login = buttons.find(b => b.dataset.hll === 'login'), state = el('loginState');
    const query = buttons.find(b => b.dataset.hll === 'query');
    const host = window.wmsHllSync && window.chrome?.webview;
    const supported = host && window.wmsHllSyncVersion === 2;
    const portal = el('hllPortal');
    const canBrowse = supported && window.wmsHllCheck === true && window.wmsHllBrowse === true;
    const canQuery = supported && window.wmsHllCheck === true && window.wmsHllQuery === true;
    const canExport = supported && window.wmsHllCheck === true && window.wmsHllConfirmExport === true;
    const fallback = cfg.price !== '1' ? '发货运费显示已关闭，请用「导入文件」核对非价格信息。' :
        !canExport ? '请更新发货工作台后再同步，仍可用「导入文件」。' : '';
    const recovery = '请先核对官网导出记录和 WMS 同步记录，勿重复导出。可用已有文件手动导入。';
    let busy = false, pending, upload, timer, frameObserver, view = 0;
    function lock(value) {
        busy = value;
        if (portal) portal.disabled = value || cfg.paused === '1' || Boolean(host && !canBrowse);
        for (const b of buttons) b.disabled = value || !supported || cfg.paused === '1' ||
            (b.dataset.hll === 'query' && (!canQuery || cfg.price !== '1')) ||
            (b.dataset.hll === 'sync' && (!canExport || cfg.price !== '1'));
        el('hllFile').disabled = value;
        for (const input of [el('syncStart'), el('syncEnd')]) {
            input.disabled = value;
            const picker = input._flatpickr;
            const visible = picker?.mobileInput || picker?.altInput;
            if (visible) visible.disabled = value;
        }
    }
    function clearLive() {
        if (!query) return;
        view++;
        frameObserver?.disconnect();
        frameObserver = null;
        el('hllLive').hidden = true;
        el('hllLiveTitle').textContent = el('hllLivePages').textContent = '';
        el('hllLiveBody').replaceChildren();
        el('hllLivePrev').onclick = el('hllLiveNext').onclick = null;
    }
    if (query) {
        el('hllQueryHint').textContent = cfg.paused === '1' ? '外部操作已暂停。' :
            cfg.price !== '1' ? '发货运费显示已关闭，无法查询含价格信息的官网订单。' :
            !canQuery ? '当前没有工作台直查功能，请在官网查看历史订单。' : '';
        el('hllLiveClear').onclick = clearLive;
        document.addEventListener('visibilitychange', () => {
            // 工作台弹出官网窗口也可能暂时隐藏页面，保留尚未完成的查询。
            if (document.hidden && !el('hllLive').hidden) clearLive();
        });
        function clearOnBlur() {
            const owner = window.frameElement ? window.parent : window;
            if (!el('hllLive').hidden && !owner.document.hasFocus()) clearLive();
        }
        window.addEventListener('blur', clearOnBlur);
        if (window.frameElement && window.parent) {
            window.parent.addEventListener('blur', clearOnBlur);
            window.addEventListener('pagehide', () => window.parent.removeEventListener('blur', clearOnBlur));
        }
        for (const input of [el('syncStart'), el('syncEnd')]) {
            input.addEventListener('change', clearLive);
            input.addEventListener('input', clearLive);
        }
        for (const event of ['pagehide', 'hashchange', 'popstate']) {
            window.addEventListener(event, () => {
                clearLive();
                if (pending?.action !== 'query') return;
                clearTimeout(timer);
                pending = null;
                lock(false);
                status.textContent = '';
            });
        }
    }
    function validDay(day) {
        if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return false;
        const date = new Date(day);
        return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === day;
    }
    function showOrders(orders, start, end) {
        if (document.hidden || !Array.isArray(orders) || orders.length > 10000) return false;
        const frame = window.frameElement;
        const inTab = frame?.classList.contains('tab-frame');
        if (inTab && !frame.classList.contains('active')) return false;
        const seen = new Set(), known = new Set(JSON.parse(query.dataset.statuses));
        for (const row of orders) {
            if (!Array.isArray(row) || row.length !== 3) return false;
            const [id, pickup, label] = row;
            if (typeof id !== 'string' || !/^\d{19}$/.test(id) || seen.has(id) ||
                typeof pickup !== 'string' || !/^\d{4}-\d\d-\d\d(?: (?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)?$/.test(pickup) ||
                (label !== '' && !known.has(label))) return false;
            const day = pickup.slice(0, 10);
            if (!validDay(day) || day < start || day > end) return false;
            seen.add(id);
        }
        const body = el('hllLiveBody'), next = el('hllLiveNext'), prev = el('hllLivePrev');
        const pageSize = 30;
        let offset = 0;
        function render() {
            body.replaceChildren();
            for (const row of orders.slice(offset, offset + pageSize)) {
                const tr = document.createElement('tr');
                for (const value of row) {
                    const td = document.createElement('td');
                    td.textContent = value || '—';
                    tr.append(td);
                }
                body.append(tr);
            }
            prev.disabled = offset === 0;
            next.disabled = offset + pageSize >= orders.length;
            el('hllLivePages').textContent = orders.length ?
                '第 ' + (1 + offset / pageSize) + ' / ' + Math.ceil(orders.length / pageSize) + ' 页' :
                '该日期范围内没有官网订单';
        }
        prev.onclick = () => { if (!prev.disabled) { offset -= pageSize; render(); } };
        next.onclick = () => { if (!next.disabled) { offset += pageSize; render(); } };
        el('hllLiveTitle').textContent = '官网历史订单 · ' + start + ' 至 ' + end + ' · 共 ' +
            orders.length + ' 单 · 本次查询未导入 WMS';
        render();
        el('hllLive').hidden = false;
        // WMS 内部切换标签页仅切换 iframe 的 active 类，不触发文档可见性事件。
        if (inTab) {
            frameObserver = new MutationObserver(() => {
                if (!frame.classList.contains('active')) clearLive();
            });
            frameObserver.observe(frame, {attributes:true, attributeFilter:['class']});
        }
        return true;
    }
    function counts(data) {
        return '读取 ' + data.total + ' 单，新增 ' + data.added + '，更新 ' + data.updated +
            '，跳过 ' + data.skipped + '，待核对 ' + data.review +
            (data.partial ? '（其中仅更新非价格信息 ' + data.partial + '）' : '') + '，异常 ' + data.errors;
    }
    function renderChoices(data) {
        const rows = data.differences, list = el('hllChanges'), filter = el('hllFilter');
        const selected = upload.selected, kept = upload.kept;
        const pendingReview = d => d.kind === 'review' || d.can_keep || d.restricted ||
            d.kind === 'unknown' || d.kind === 'conflict';
        const modes = {
            all: () => true, review: pendingReview, added: d => d.kind === 'added',
            skipped: d => d.kind === 'skipped', risk: d => d.risk, change: d => d.changes.length > 0,
            error: d => d.kind === 'conflict' || d.kind === 'unknown'
        };
        let offset = 0, matches = [];
        const pageSize = 30;
        function add(parent, tag, text, style) {
            const node = document.createElement(tag);
            if (style) node.className = style;
            if (text !== undefined) node.textContent = text;
            parent.append(node);
            return node;
        }
        function count() {
            el('hllChosen').textContent = '采用 ' + selected.size + ' · 保留原值 ' + kept.size;
        }
        function choose(row, action) {
            selected.delete(row.bill);
            kept.delete(row.bill);
            if (action === 'apply') selected.add(row.bill);
            if (action === 'keep') kept.add(row.bill);
            count();
        }
        function changeCell(tr, change, field) {
            const td = add(tr, 'td', undefined, 'text-break');
            const value = change[field] ?? '（空）';
            if (change[field + '_full']) {
                const detail = add(td, 'details');
                add(detail, 'summary', value);
                add(detail, 'span', change[field + '_full']);
            } else td.textContent = value;
        }
        function render() {
            const page = matches.slice(offset, offset + pageSize);
            list.replaceChildren();
            list.scrollTop = 0;
            for (const d of page) {
                const box = add(list, 'section', undefined, 'border-top py-2');
                const line = add(box, 'div', undefined, 'd-flex flex-wrap align-items-center gap-2');
                add(line, 'strong', d.bill);
                if (d.risk) add(line, 'span', '高风险', 'badge text-bg-danger');
                if (d.selectable || d.can_keep) {
                    const choice = add(line, 'select', undefined, 'form-select form-select-sm ms-auto w-auto');
                    choice.setAttribute('aria-label', '处理订单 ' + d.bill);
                    add(choice, 'option', '跳过 · 待核对').value = '';
                    if (d.selectable) add(choice, 'option', d.restricted ? '仅采用非价格变更' : '采用本次变更').value = 'apply';
                    if (d.can_keep) add(choice, 'option', '保留原值').value = 'keep';
                    choice.value = selected.has(d.bill) ? 'apply' : kept.has(d.bill) ? 'keep' : '';
                    choice.onchange = () => choose(d, choice.value);
                }
                add(box, 'div', d.reason, 'text-muted small my-1');
                if (!d.changes.length) continue;
                const table = add(box, 'table', undefined, 'table table-sm table-bordered mb-0');
                const head = add(add(table, 'thead'), 'tr');
                for (const name of ['字段', '原值', '本次导入值']) add(head, 'th', name);
                const body = add(table, 'tbody');
                for (const change of d.changes) {
                    const tr = add(body, 'tr');
                    add(tr, 'td', (change.position ? '同号第 ' + change.position + ' 条 · ' : '') + change.field);
                    changeCell(tr, change, 'before');
                    changeCell(tr, change, 'after');
                }
            }
            if (!page.length) add(list, 'p', '没有符合条件的订单');
            el('hllPages').textContent = (page.length ? offset + 1 : 0) + '–' + (offset + page.length) + ' / ' + matches.length;
            el('hllPrev').disabled = offset === 0;
            el('hllNext').disabled = offset + pageSize >= matches.length;
            el('hllSelect').disabled = !page.some(d => d.selectable && !d.risk && !d.restricted);
            el('hllSelect').onclick = () => {
                for (const d of page) if (d.selectable && !d.risk && !d.restricted && !kept.has(d.bill)) choose(d, 'apply');
                render();
            };
            el('hllReset').onclick = () => { for (const d of page) choose(d, ''); render(); };
            count();
        }
        el('hllPrev').onclick = () => { offset -= pageSize; render(); };
        el('hllNext').onclick = () => { offset += pageSize; render(); };
        filter.onchange = () => { matches = rows.filter(modes[filter.value]); offset = 0; render(); };
        filter.value = rows.some(pendingReview) ? 'review' : 'all';
        filter.onchange();
    }
    // 仅发送约定事件码。断网时只保留本标签页最后一条未送达的通知，严禁重放导出。
    const eventKey = 'hll-issue-' + cfg.profile + '-' + cfg.scope;
    async function record(code, range = {}, replay = false) {
        if (!cfg.event) return;
        const event = {profile:cfg.profile, scope:cfg.scope, code, start:range.start || null, end:range.end || null};
        try {
            await WMS.api.post(cfg.event, event, {handlesErrors:true});
            if (replay) sessionStorage.removeItem(eventKey);
        } catch (err) {
            if (!err.status || err.status >= 500) sessionStorage.setItem(eventKey, JSON.stringify(event));
            status.textContent += ' 同步记录未确认送达，请核对记录。';
        }
    }
    async function send(file, extra = {}) {
        const data = new FormData();
        data.set('file', file);
        data.set('profile', cfg.profile);
        for (const [key, value] of Object.entries(extra)) data.set(key, value);
        return WMS.api.post(cfg.url, data, {handlesErrors:true});
    }
    async function save() {
        if (!upload || el('hllApply').disabled) return;
        modal.inert = el('hllApply').disabled = el('hllCancel').disabled = true;
        status.textContent = '正在保存';
        try {
            const {file, extra, token} = upload;
            const result = await send(file, {...extra, token, selected:[...upload.selected].join(','),
                kept:[...upload.kept].join(',')});
            const note = result.outcome + ' · 批次 #' + result.batch + '。' + counts(result) + '。' + (result.review ? '未处理的订单请核对后重新导入。' : '');
            status.textContent = note;
            sessionStorage.setItem('hll-result-' + cfg.profile, note);
            window.location.reload();
        } catch (e) {
            status.textContent = (e.message || '未确认保存结果，请查同步记录。') + (upload.extra.expected ? ' ' + recovery : '');
            if (!e.status) await record('network', upload.extra);
        } finally {
            modal.close();
            upload = null;
            lock(false);
            modal.inert = el('hllApply').disabled = el('hllCancel').disabled = false;
        }
    }
    async function preview(file, extra = {}) {
        if (!file || busy) return;
        clearLive();
        lock(true);
        status.textContent = '正在解析并校验文件…';
        try {
            if (file.size > 8388608 || !/\.xlsx$/i.test(file.name)) throw Error('请选择 8 MiB 以内的官方 XLSX 文件');
            const data = await send(file, extra);
            upload = {file, extra, token:data.token, selected:new Set(), kept:new Set()};
            if (extra.expected && !extra.completed && !data.review && !data.differences.some(d => d.can_keep)) return await save();
            el('hllSummary').textContent = data.company + '（' + data.scope + '） ' + data.start + ' 至 ' + data.end + ' · ' + counts(data);
            if (extra.completed) el('hllSummary').textContent += ' · 仅已完成，排除其他状态 ' +
                data.excluded + ' 单，已完成实付合计 ' + (data.paid_cents / 100).toFixed(2) + ' 元（含跳过订单）';
            renderChoices(data);
            status.textContent = '等待核对。未确认的变更不写入。';
            modal.showModal();
        } catch (e) {
            upload = null;
            status.textContent = (e.message || '文件预览失败') + (extra.expected ? ' ' + recovery : '');
            if (!e.status && extra.expected) await record('network', extra);
            lock(false);
        }
    }
    el('hllApply').onclick = save;
    el('hllCancel').onclick = () => modal.close();
    modal.oncancel = e => { if (el('hllApply').disabled) e.preventDefault(); };
    modal.onclose = () => {
        if (upload) {
            status.textContent = '已取消，未保存。' + (upload.extra.expected ? recovery : '');
            if (upload.extra.expected) record('cancelled', upload.extra);
        }
        for (const name of ['hllFilter','hllPrev','hllNext','hllSelect','hllReset']) {
            el(name).onchange = el(name).onclick = null;
        }
        el('hllChanges').replaceChildren();
        upload = null;
        lock(false);
    };
    el('hllFile').onchange = e => { preview(e.target.files[0]); e.target.value = ''; };
    el('hllDrop').ondragover = e => e.preventDefault();
    el('hllDrop').ondrop = e => {
        e.preventDefault();
        if (e.dataTransfer.files.length === 1) preview(e.dataTransfer.files[0]);
        else status.textContent = '一次请选择一个文件。';
    };
    lock(false);
    const key = 'hll-result-' + cfg.profile;
    status.textContent = sessionStorage.getItem(key) || '';
    sessionStorage.removeItem(key);
    const missed = sessionStorage.getItem(eventKey);
    if (missed) {
        try {
            const event = JSON.parse(missed);
            record(event.code, event, true);
        } catch { sessionStorage.removeItem(eventKey); }
    }
    if (cfg.paused !== '1' && portal && !host) {
        for (const b of buttons) b.hidden = true;
        portal.hidden = false;
        portal.textContent = '登录货拉拉 / 查看官网订单';
        state.textContent = '登录状态以官网为准';
        el('hllLoginHint').textContent = '在浏览器新标签页登录和退出。共用电脑请使用各自的浏览器配置，离开前退出官网。';
        el('hllSyncHelp').hidden = true;
        if (query && cfg.price === '1' && panel.addEventListener) {
            el('hllQueryHint').textContent = '仅打开官网不会带入日期。按日期同步需配套浏览器扩展或发货工作台。';
            panel.dataset.browserSync = '1';
            panel.addEventListener('wms-hll-extension-file', async event => {
                const {file, start, end, expected, completed, profile, scope} = event.detail || {};
                if (busy || !(file instanceof File) || !expected || !completed) return;
                const current = () => profile === cfg.profile && scope === cfg.scope &&
                    start === el('syncStart').value && end === el('syncEnd').value &&
                    validDay(start) && validDay(end) && start <= end && end <= el('syncEnd').max;
                if (!current()) return;
                lock(true);
                try {
                    const s = await WMS.api.get(cfg.session, {cache:'no-store', handlesErrors:true});
                    if (!current() || s.browserSync !== 1 || s.paused !== false || s.price !== true ||
                        s.profile !== profile || s.scope !== scope) throw Error();
                } catch {
                    status.textContent = '无法确认账号、企业、日期或运费权限，未导入。' + recovery;
                    return;
                } finally {
                    lock(false);
                }
                await preview(file, {start, end, expected, completed});
            });
        }
        portal.onclick = async () => {
            if (busy || portal.disabled) return;
            lock(true);
            try {
                const s = await WMS.api.get(cfg.session, {cache:'no-store', handlesErrors:true});
                if (s.paused !== false || s.profile !== cfg.profile || s.scope !== cfg.scope) {
                    status.textContent = '账号、企业或操作权限已变化，请重新打开页面。';
                    return;
                }
                window.open('https://bfe-epc-web-v.huolala.cn/#/order-center/order-list',
                    '_blank', 'noopener,noreferrer');
                status.textContent = '若浏览器拦截新标签页，请展开「手动查询官网」复制地址。';
            } catch {
                status.textContent = '无法核对访问权限，请检查登录和网络后重试。';
            } finally {
                lock(false);
            }
        };
    }
    if (!supported || cfg.paused === '1') {
        if (host && !supported) el('loginState').textContent = '请更新发货工作台后自动同步，仍可手动导入';
        if (cfg.paused === '1') el('loginState').textContent = '外部操作已暂停';
        return;
    }
    state.textContent = fallback || '尚未检查登录';
    if (canBrowse && portal && login) {
        portal.hidden = false;
        portal.onclick = () => login.onclick();
        el('hllLoginHint').textContent = '登录后可继续查看订单，点「返回制造业务」结束浏览。关闭窗口不会退出登录或同步订单。';
    }
    function showState(value) {
        state.textContent = value === '已登录' ? '已登录，企业已核对' : value;
        if (login) login.textContent = state.textContent === '已登录，企业已核对' ? '重新核验' :
            value === '登录已失效' ? '重新登录' : value === '无法确认登录状态' ? '核验登录' : '登录货拉拉';
    }
    function interrupt(request, timeout) {
        if (pending?.request !== request) return;
        const {action, start, end, checks} = pending;
        clearTimeout(timer);
        pending = null;
        lock(false);
        showState('无法确认登录状态');
        const error = timeout ? '工作台响应超时。' : '工作台通信失败。';
        if (action === 'query') {
            status.textContent = error + '官网查询未完成，请重新查询。';
        } else if (action === 'sync' && checks.size) {
            status.textContent = error + '导出结果未知。' + recovery;
            record('export_unknown', {start, end});
        } else if (action === 'sync') {
            status.textContent = error + '未完成查询，请核对工作台连接。';
            record('workbench_error', {start, end});
        } else {
            status.textContent = error + (action === 'login' ? '请重新核验登录。' : '无法确认是否退出，请重新核验。');
            record(action === 'login' ? 'login_network' : 'workbench_error');
        }
    }
    for (const b of buttons) b.onclick = async () => {
        if (busy || b.disabled) return;
        clearLive();
        const action = b.dataset.hll, sync = action === 'sync', lookup = action === 'query';
        const version = view;
        const start = sync || lookup ? el('syncStart').value : '', end = sync || lookup ? el('syncEnd').value : '';
        if ((sync || lookup) && (!validDay(start) || !validDay(end) || start > end || end > el('syncEnd').max)) {
            status.textContent = '请核对用车起止日期';
            return;
        }
        lock(true);
        const browsing = canBrowse && action === 'login';
        let profile = cfg.profile;
        status.textContent = lookup ? '正在查询官网历史订单。需要登录时请在工作台完成验证。' :
            sync ? '先查询订单和官网导出记录。点击「确认新建一次导出」后才会创建任务。' :
            browsing ? '请在官网完成验证，核验后窗口保持打开。' :
            action === 'login' ? '请在官网完成登录，核对企业后会自动返回。' : '正在清除本机货拉拉登录资料。';
        try {
            const session = await WMS.api.get(cfg.session, {cache:'no-store', handlesErrors:true});
            if (canBrowse && session.browserProfile) profile = session.browserProfile;
            if (lookup && (session.price !== true || session.paused !== false || version !== view ||
                start !== el('syncStart').value || end !== el('syncEnd').value)) {
                throw Error('查询权限或日期已变化，请重新核对。');
            }
            if (sync && !session.price) {
                throw Error('发货运费显示已关闭，请手动导入文件核对非价格信息。');
            }
            if (session.paused || session.profile !== cfg.profile || session.scope !== cfg.scope) {
                if (!lookup && session.profile !== cfg.profile) record('account_changed', {start, end});
                throw Error('账号、企业或同步权限已变化，请重新打开页面。');
            }
        } catch (e) {
            showState('无法确认登录状态');
            const expired = e?.status === 401 || e?.status === 419 || e?.code === 'SESSION_EXPIRED';
            status.textContent = expired ? '请重新登录制造业务系统后再试。' :
                e?.message || '无法核实制造业务系统会话，请检查网络连接后重试。';
            lock(false);
            return;
        }
        const request = crypto.randomUUID().replaceAll('-', '');
        pending = {request, start, end, action, version, browsing, profile, checks:new Set()};
        state.textContent = sync || lookup ? '正在检查登录' : action === 'login' ? '正在核验登录' : '正在退出登录';
        timer = setTimeout(() => interrupt(request, true), 660000);
        try {
            window.chrome.webview.postMessage(['hll', browsing ? 'browse' : action, profile, request, cfg.scope, start, end].join(':'));
        } catch {
            interrupt(request, false);
        }
    };
    // 官网只读查询只复核一次。文件同步仍必须先独立核验创建和下载，再核验文件回传。
    async function checkSession(task, reply) {
        const lookup = task.action === 'query';
        const early = Object.hasOwn(reply, 'challenge');
        const id = early ? reply.challenge : task.request;
        if (early && (typeof id !== 'string' || !/^[a-f0-9]{32}$/.test(id) || id === task.request)) {
            task.denied = true;
            return;
        }
        const inOrder = task.browsing ? early && !task.checks.has(id) : lookup ? !early && reply.check === true :
            early ? task.checks.size < 2 && !task.checks.has(id) : task.checks.size === 2;
        let allowed = false;
        if (inOrder && !task.checking && !task.denied && !task.approved) {
            task.checking = true;
            try {
                const s = await WMS.api.get(cfg.session, {cache:'no-store', handlesErrors:true});
                allowed = !task.denied && s.paused === false &&
                    s.profile === cfg.profile && s.scope === cfg.scope &&
                    (!canBrowse || (s.browserProfile || s.profile) === task.profile) &&
                    (task.browsing || (s.price === true && cfg.price === '1' &&
                        (!lookup || task.version === view) &&
                        task.start === el('syncStart').value && task.end === el('syncEnd').value));
            } catch {
                allowed = false;
            } finally {
                task.checking = false;
            }
        }
        if (pending !== task) return;
        if (!allowed) {
            task.denied = true;
            status.textContent = '无法核对当前账号、企业、权限或日期。' + (task.checks.size ? recovery : '请重新打开页面。');
        } else if (early) {
            task.checks.add(id);
            if (task.browsing) {
                clearTimeout(timer);
                timer = setTimeout(() => interrupt(task.request, true), 660000);
            }
        }
        else task.approved = true;
        try {
            window.chrome.webview.postMessage(['hll-check', id, Number(allowed)].join(':'));
        } catch {
            interrupt(task.request, false);
        }
    }
    window.chrome.webview.addEventListener('message', async e => {
        const r = e.data;
        if (!pending || pending.request !== r?.request) return;
        if (r.check) {
            if (r.carrier === 'hll' && (pending.browsing || pending.action === 'sync' || pending.action === 'query')) {
                await checkSession(pending, r);
            }
            return;
        }
        if (pending.action === 'query') {
            if (r.done === false && r.queryFailure && r.code !== 'success') {
                status.textContent = '官网查询未完成，请查看官网窗口上方的原因，再点「返回工作台」。';
                return;
            }
            if (r.done !== true) return;
            const task = pending;
            clearTimeout(timer);
            pending = null;
            lock(false);
            const verified = r.state === '已登录' && !task.denied && !task.checking &&
                task.version === view && task.start === el('syncStart').value && task.end === el('syncEnd').value &&
                !Object.hasOwn(r, 'file') && !Object.hasOwn(r, 'expected');
            if (r.code === 'success' && task.approved && verified && showOrders(r.orders, task.start, task.end)) {
                showState('已登录');
                status.textContent = '';
            } else if (r.code === 'query_failed' && verified) {
                showState('已登录');
                status.textContent = '未能核实官网页面或完整订单数量，请按「手动查询官网」的说明核对订单。';
            } else {
                showState(r.code === 'login_expired' ? '登录已失效' : '无法确认登录状态');
                status.textContent = r.code === 'query_cancelled' || r.code === 'login_cancel' ? '已取消官网查询。' :
                    r.code === 'company_mismatch' ? '企业不符，请核对货拉拉登录账号。' :
                    r.code === 'login_expired' ? '请重新登录货拉拉后查询。' :
                    r.code === 'query_failed' ? '未能核实登录企业、官网页面或完整订单数量。请按「手动查询官网」的说明核对订单。' :
                    r.code === 'workbench_error' ? '工作台连接中断，请重新打开发货工作台后查询。' :
                    r.code === 'login_network' ? '官网连接中断，请检查网络后重新查询。' :
                    r.code === 'network' ? '权限复核超时，请检查网络后重新查询。' :
                    r.code === 'account_changed' ? '账号、企业或权限已变化，请重新打开页面后查询。' :
                    '未能核对官网订单，请检查工作台连接、登录企业、权限和用车日期后重新查询。';
            }
            return;
        }
        if (pending.browsing && (pending.denied || pending.checking || !pending.checks.size ||
            Object.hasOwn(r, 'file') || Object.hasOwn(r, 'orders'))) {
            if (!r.done) return;
            interrupt(pending.request, false);
            return;
        }
        if (r.state) showState(r.state);
        status.textContent = r.message || '';
        if (!r.done) return;
        clearTimeout(timer);
        const {start, end, action, checks, approved, denied} = pending;
        pending = null;
        lock(false);
        if (action !== 'sync') {
            if (r.code === 'success' && action === 'login' && r.state === '已登录') {
                status.textContent = '已返回工作台，本次未同步订单。' +
                    (query && canQuery && cfg.price === '1' ? '选好用车日期后点击「查询官网历史订单」。' :
                        fallback || '请核对用车日期，点击「同步订单」查询。');
            } else if (r.code === 'success' && action === 'logout' && r.state === '未登录') {
                status.textContent = '已清除本机当前账号的货拉拉登录资料。';
            } else {
                const code = r.code === 'network' ? 'login_network' : r.code;
                if (code === 'login_expired') showState('登录已失效');
                else if (code !== 'company_mismatch') showState('无法确认登录状态');
                if (code === 'login_cancel') status.textContent = (r.message || '已取消登录。') + '本次未同步订单。';
                else if (code === 'login_network') status.textContent = '登录核验中断，请检查网络后重新核验。';
                else if (code === 'login_expired') status.textContent = '登录已失效，请重新登录货拉拉。';
                else if (!r.message) status.textContent = '无法确认登录状态，请重新核验。';
                record(code && code !== 'success' ? code : 'workbench_error');
            }
            return;
        }
        if (r.code === 'success' && approved && !denied && r.file && r.expected && cfg.price === '1') {
            try {
                const bytes = Uint8Array.from(atob(r.file), c => c.charCodeAt(0));
                return preview(new File([bytes], 'orders.xlsx'), {start, end, expected:r.expected});
            } catch {
                status.textContent = '下载内容不完整。' + recovery;
                record('file_invalid', {start, end});
            }
        } else if (r.code && r.code !== 'success') {
            if (checks.size && !status.textContent.includes('勿重复')) status.textContent += ' ' + recovery;
            record(r.code, {start, end});
        } else {
            status.textContent = '未收到完整文件，导出结果未知。' + recovery;
            record('export_unknown', {start, end});
        }
    });
})();
