// Only a trusted click on this page starts a sync. The local browser may service another user's job.
(() => {
    'use strict';
    const el = id => document.getElementById(id);
    const button = el('hllRelay'), panel = el('hllPanel');
    if (!button || panel?.dataset.browserSync !== '1' || el('hllPortal').hidden) return;
    const {profile, scope} = panel.dataset;
    const hint = el('hllQueryHint'), status = el('syncStatus');
    const start = el('syncStart'), end = el('syncEnd');
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
    const unknown = '请核对官网导出记录和同步记录，勿重复提交。';
    const messages = {
        queued:'等待同步电脑接单', reading:'正在核对官网订单，如需登录请在同步电脑验证',
        export:'已允许本次导出，正在核对任务归属', download:'正在接收文件',
        empty:'所选日期没有已完成订单，未导出。',
        history:'存在待核对的导出记录，未重复创建任务。',
        conflict:'已保存订单的状态、日期或运费有差异，未导出或覆盖。',
        login:'请在同步电脑登录货拉拉后再同步。', query:'官网列表核对失败，未导出。',
        unknown, owner:unknown, failed:unknown
    };
    async function post(action, fields = {}) {
        const data = new FormData();
        for (const [k, v] of Object.entries({action, scope, profile, ...fields})) data.set(k, v);
        return WMS.api.post(button.dataset.url, data, {handlesErrors:true});
    }
    button.hidden = false;
    hint.textContent = '同步电脑核对该企业的同城发货单，必要时创建官网导出，仅保存已完成且实付一致的订单。请保持页面打开。';
    let running = false;
    button.onclick = async event => {
        if (!event.isTrusted || running || el('hllFile').disabled) return;
        const dates = {start:start.value, end:end.value};
        if (!dates.start || !dates.end || dates.start > dates.end || dates.end > end.max) {
            status.textContent = '请核对用车日期。';
            return;
        }
        const current = () => panel.isConnected && (!window.frameElement || window.frameElement.classList.contains('active')) &&
            dates.start === start.value && dates.end === end.value && !el('hllFile').disabled &&
            panel.dataset.profile === profile && panel.dataset.scope === scope;
        if (!current()) return;
        running = button.disabled = true;
        let job;
        try {
            status.textContent = '正在连接同步电脑…';
            ({job} = await post('start', dates));
            for (;;) {
                if (!current()) {
                    await post('cancel', {job});
                    status.textContent = '页面已变化，已停止。' + unknown;
                    break;
                }
                const data = await post('status', {job});
                if (data.state === 'current') {
                    status.textContent = '官网已完成 ' + data.skipped + ' 单，实付 ' +
                        (data.paid_cents / 100).toFixed(2) + ' 元，单号和实付已核对，无需再次导出。';
                    break;
                }
                if (data.state === 'ready') {
                    if (!current()) {
                        await post('cancel', {job});
                        status.textContent = '页面已变化，未保存。' + unknown;
                        break;
                    }
                    const result = await post('finish', {job});
                    const note = result.outcome + ' · 批次 #' + result.batch + '，新增 ' + result.added +
                        ' 单，跳过 ' + result.skipped + ' 单，已完成实付 ' + (result.paid_cents / 100).toFixed(2) + ' 元。';
                    status.textContent = note;
                    sessionStorage.setItem('hll-result-' + profile, note);
                    window.location.reload();
                    break;
                }
                status.textContent = messages[data.state] || unknown;
                if (!['queued','reading','export','download'].includes(data.state)) break;
                await wait(3000);
            }
        } catch (e) {
            status.textContent = (e.message || '同步中断。') + ' ' + unknown;
        } finally {
            running = button.disabled = false;
        }
    };

    // Extension content scripts use the application's CSRF-aware transport in this document.
    if (button.dataset.agent !== '1') return;
    panel.addEventListener('hll-agent-call', async event => {
        const {seq, action, payload} = event.detail || {};
        if (!['poll','claim','authorize','download','file','stop','empty'].includes(action)) return;
        let data;
        try {
            data = await post(action, payload);
        } catch {
            data = null;
        }
        panel.dispatchEvent(new CustomEvent('hll-agent-result', {detail:{seq, data}}));
    });
})();
