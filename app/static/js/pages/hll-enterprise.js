(() => {
    'use strict';
    const el = id => document.getElementById(id);
    const panel = el('hllPanel');
    if (!panel) return;
    const cfg = panel.dataset, modal = el('hllPreview'), status = el('syncStatus');
    const buttons = [...panel.querySelectorAll('[data-hll]')];
    const supported = window.wmsHllSync && window.chrome?.webview;
    let busy = false, pending, upload, timer;
    function lock(value) {
        busy = value;
        for (const b of buttons) b.disabled = value || !supported || cfg.paused === '1';
        el('hllFile').disabled = value;
    }
    function counts(data) {
        return '读取 ' + data.total + ' 单，新增 ' + data.added + '，更新 ' + data.updated +
            '，跳过 ' + data.skipped + '，待核对 ' + data.review + '，异常 ' + data.errors;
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
        el('hllApply').disabled = el('hllCancel').disabled = true;
        status.textContent = '正在保存';
        try {
            const {file, extra, token} = upload;
            const result = await send(file, {...extra, token,
                confirm_changes:el('hllConfirmChanges').checked ? '1' : '0'});
            const note = '已保存。' + counts(result) + '。' + (result.review ? '未处理的订单请核对后重新导入。' : '');
            status.textContent = note;
            sessionStorage.setItem('hll-result-' + cfg.profile, note);
            window.location.reload();
        } catch (e) {
            status.textContent = e.message || '未确认保存结果，请查同步记录。';
        } finally {
            modal.close();
            upload = null;
            lock(false);
            el('hllApply').disabled = el('hllCancel').disabled = false;
        }
    }
    async function preview(file, extra = {}) {
        if (!file || busy) return;
        lock(true);
        status.textContent = '正在解析并校验文件…';
        try {
            if (file.size > 8388608 || !/\.xlsx$/i.test(file.name)) throw Error('请选择 8 MiB 以内的官方 XLSX 文件');
            const data = await send(file, extra);
            upload = {file, extra, token:data.token};
            el('hllConfirmChanges').checked = false;
            if (extra.expected && !data.review) return await save();
            el('hllSummary').textContent = data.company + '（' + data.scope + '） ' + data.start + ' 至 ' + data.end + ' · ' + counts(data);
            const list = el('hllChanges');
            list.replaceChildren();
            for (const d of data.differences) {
                const line = document.createElement('p');
                line.textContent = d.bill + ' · ' + d.reason + (d.old ? ' · ' + d.old + ' → ' + d.new : '') +
                    (d.before !== undefined ? ' · 实付 ' + d.before + ' → ' + (d.after ?? '—') : '');
                list.append(line);
            }
            el('hllApproval').hidden = cfg.price !== '1' || !data.differences.some(d => d.old);
            status.textContent = '等待核对。未确认的变更不写入。';
            modal.showModal();
        } catch (e) {
            status.textContent = e.message || '文件预览失败';
            lock(false);
        }
    }
    el('hllApply').onclick = save;
    el('hllCancel').onclick = () => modal.close();
    modal.oncancel = e => { if (el('hllApply').disabled) e.preventDefault(); };
    modal.onclose = () => {
        if (upload) status.textContent = '已取消，未保存。';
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
    if (!supported || cfg.paused === '1') {
        if (cfg.paused === '1') el('loginState').textContent = '外部操作已暂停';
        return;
    }
    const state = el('loginState');
    state.textContent = '尚未检查登录';
    for (const b of buttons) b.onclick = async () => {
        if (busy) return;
        const start = el('syncStart').value, end = el('syncEnd').value;
        if (b.dataset.hll === 'sync' && (!start || !end || start > end || end > el('syncEnd').max)) {
            status.textContent = '请核对同步起止日期';
            return;
        }
        lock(true);
        try {
            const session = await WMS.api.get(cfg.session, {handlesErrors:true});
            if (session.paused || session.profile !== cfg.profile || session.scope !== cfg.scope) {
                throw Error('账号、企业或同步权限已变化，请重新打开页面。');
            }
        } catch (e) {
            state.textContent = '无法确认登录状态';
            status.textContent = e.message || '请重新登录制造业务系统';
            lock(false);
            return;
        }
        const request = crypto.randomUUID().replaceAll('-', '');
        pending = {request, start, end};
        state.textContent = b.dataset.hll === 'login' ? '正在登录' : '正在检查登录';
        timer = setTimeout(() => {
            pending = null;
            state.textContent = '无法确认登录状态';
            status.textContent = '工作台响应超时，请检查导出记录，勿重复导出。';
            lock(false);
        }, 660000);
        window.chrome.webview.postMessage(['hll', b.dataset.hll, cfg.profile, request, cfg.scope, start, end].join(':'));
    };
    window.chrome.webview.addEventListener('message', e => {
        const r = e.data;
        if (!pending || pending.request !== r?.request) return;
        if (r.state) state.textContent = r.state;
        status.textContent = r.message || '';
        if (!r.done) return;
        clearTimeout(timer);
        const {start, end} = pending;
        pending = null;
        lock(false);
        if (state.textContent === '登录已失效') buttons[0].textContent = '重新登录';
        if (r.file && r.expected) {
            const bytes = Uint8Array.from(atob(r.file), c => c.charCodeAt(0));
            preview(new File([bytes], 'orders.xlsx'), {start, end, expected:r.expected});
        }
    });
})();
