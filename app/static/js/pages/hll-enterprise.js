(() => {
    'use strict';
    const el = id => document.getElementById(id);
    const panel = el('hllPanel');
    if (!panel) return;
    const cfg = panel.dataset, modal = el('hllPreview'), status = el('syncStatus');
    const buttons = [...panel.querySelectorAll('[data-hll]')];
    const host = window.wmsHllSync && window.chrome?.webview;
    const supported = host && window.wmsHllSyncVersion === 2 && window.wmsHllCheck === true;
    let busy = false, pending, upload, timer;
    function lock(value) {
        busy = value;
        for (const b of buttons) b.disabled = value || !supported || cfg.paused === '1' ||
            (b.dataset.hll === 'sync' && cfg.price !== '1');
        el('hllFile').disabled = value;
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
            status.textContent = e.message || '未确认保存结果，请查同步记录。';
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
        lock(true);
        status.textContent = '正在解析并校验文件…';
        try {
            if (file.size > 8388608 || !/\.xlsx$/i.test(file.name)) throw Error('请选择 8 MiB 以内的官方 XLSX 文件');
            const data = await send(file, extra);
            upload = {file, extra, token:data.token, selected:new Set(), kept:new Set()};
            if (extra.expected && !data.review && !data.differences.some(d => d.can_keep)) return await save();
            el('hllSummary').textContent = data.company + '（' + data.scope + '） ' + data.start + ' 至 ' + data.end + ' · ' + counts(data);
            renderChoices(data);
            status.textContent = '等待核对。未确认的变更不写入。';
            modal.showModal();
        } catch (e) {
            upload = null;
            status.textContent = e.message || '文件预览失败';
            if (!e.status && extra.expected) await record('network', extra);
            lock(false);
        }
    }
    el('hllApply').onclick = save;
    el('hllCancel').onclick = () => modal.close();
    modal.oncancel = e => { if (el('hllApply').disabled) e.preventDefault(); };
    modal.onclose = () => {
        if (upload) {
            status.textContent = '已取消，未保存。';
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
    if (!supported || cfg.paused === '1') {
        if (host && !supported) el('loginState').textContent = '请更新发货工作台后自动同步，仍可手动导入';
        if (cfg.paused === '1') el('loginState').textContent = '外部操作已暂停';
        return;
    }
    const state = el('loginState');
    state.textContent = cfg.price === '1' ? '尚未检查登录' : '价格已关闭，请手动导入文件核对非价格信息';
    for (const b of buttons) b.onclick = async () => {
        if (busy) return;
        const start = el('syncStart').value, end = el('syncEnd').value;
        if (b.dataset.hll === 'sync' && (!start || !end || start > end || end > el('syncEnd').max)) {
            status.textContent = '请核对同步起止日期';
            return;
        }
        lock(true);
        try {
            const session = await WMS.api.get(cfg.session, {cache:'no-store', handlesErrors:true});
            if (b.dataset.hll === 'sync' && (cfg.price !== '1' || !session.price)) {
                throw Error('价格显示已关闭，请手动导入文件核对非价格信息。');
            }
            if (session.paused || session.profile !== cfg.profile || session.scope !== cfg.scope) {
                if (session.profile !== cfg.profile) record('account_changed', {start, end});
                throw Error('账号、企业或同步权限已变化，请重新打开页面。');
            }
        } catch (e) {
            state.textContent = '无法确认登录状态';
            status.textContent = e.message || '请重新登录制造业务系统';
            lock(false);
            return;
        }
        const request = crypto.randomUUID().replaceAll('-', '');
        pending = {request, start, end, action:b.dataset.hll};
        state.textContent = b.dataset.hll === 'login' ? '正在登录' : '正在检查登录';
        timer = setTimeout(() => {
            pending = null;
            state.textContent = '无法确认登录状态';
            status.textContent = '工作台响应超时，请检查导出记录，勿重复导出。';
            record(b.dataset.hll === 'sync' ? 'export_unknown' : 'network', {start, end});
            lock(false);
        }, 660000);
        try {
            window.chrome.webview.postMessage(['hll', b.dataset.hll, cfg.profile, request, cfg.scope, start, end].join(':'));
        } catch {
            clearTimeout(timer);
            pending = null;
            state.textContent = '工作台通信失败';
            status.textContent = '请查导出记录或手动导入，勿重复导出。';
            record('network', {start, end});
            lock(false);
        }
    };
    window.chrome.webview.addEventListener('message', async e => {
        const r = e.data;
        if (!pending || pending.request !== r?.request) return;
        if (r.check && r.carrier === 'hll' && pending.action === 'sync') {
            let allowed = false;
            try {
                const session = await WMS.api.get(cfg.session, {cache:'no-store', handlesErrors:true});
                allowed = session.price === true && cfg.price === '1' && !session.paused &&
                    session.profile === cfg.profile && session.scope === cfg.scope;
            } catch {
                status.textContent = '无法核对当前账号和权限，请先查导出记录。';
            }
            if (pending?.request === r.request) {
                pending.approved = allowed;
                window.chrome.webview.postMessage(['hll-check', r.request, Number(allowed)].join(':'));
            }
            return;
        }
        if (r.state) state.textContent = r.state;
        status.textContent = r.message || '';
        if (!r.done) return;
        clearTimeout(timer);
        const {start, end, action, approved} = pending;
        pending = null;
        lock(false);
        if (state.textContent === '登录已失效') buttons[0].textContent = '重新登录';
        if (action === 'sync' && approved && r.file && r.expected && cfg.price === '1') {
            try {
                const bytes = Uint8Array.from(atob(r.file), c => c.charCodeAt(0));
                preview(new File([bytes], 'orders.xlsx'), {start, end, expected:r.expected});
            } catch {
                status.textContent = '下载内容不完整，请核对导出记录后手动导入。';
                record('file_invalid', {start, end});
            }
        } else if (r.code && r.code !== 'success') {
            record(r.code, {start, end});
        } else if (action === 'sync') {
            status.textContent = '未收到完整文件，导出结果未知，请先核对官方导出记录。';
            record('export_unknown', {start, end});
        }
    });
})();
