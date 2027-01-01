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
        company:'官网企业与配置不一致，请联系管理员。', login:'请联系管理员登录服务器上的货拉拉官网。', query:'官网列表核对失败，未导出。',
        verify_orders:'两次官网订单核对未通过，请检查分页、状态和实付，未导出。',
        history_open:'无法打开官网导出记录，未导出。',
        history_read:'无法读取官网导出记录，请检查记录列表，未导出。',
        history_close:'无法关闭官网导出记录窗口，未导出。',
        history_changed:'官网导出记录或订单列表已变化，未导出。',
        current:'订单与实付已核对，无需导出。', cancelled:'已停止', timeout:'连接超时，任务已停止。',
        ready:'正在核对文件', unknown, owner:'无法核实文件归属。' + unknown, failed:unknown
    };
    async function post(action, fields = {}) {
        const data = new FormData();
        for (const [k, v] of Object.entries({action, scope, profile, ...fields})) data.set(k, v);
        return WMS.api.post(button.dataset.url, data, {handlesErrors:true});
    }
    button.hidden = false;
    hint.textContent = '同步电脑核对该企业的同城发货单，必要时创建官网导出，仅保存已完成且实付一致的订单。请保持页面打开。';
    const connection = el('hllConnection'), detail = el('hllConnectionDetail');
    const labels = {online:'同步服务器已连接', offline:'同步服务器离线，请联系管理员检查接单页',
        busy:'正在同步，请稍候', reconnecting:'接单心跳中断，等待重新连接'};
    const portalLabels = {logged_in:'已登录', expired:'登录已失效', unverified:'待核验'};
    const companyLabels = {verified:'核验一致', mismatch:'企业不符', unverified:'待核验'};
    const autoLabels = {idle:'已启用', running:'正在自动同步', done:'今日已完成', empty:'昨日无已完成订单',
        current:'昨日无需更新', waiting_login:'等待重新登录恢复', retry_wait:'失败待重试',
        needs_review:'存在待核对批次已暂停', disabled:'未启用'};
    const stageLabels = {done:'已同步', empty:'无已完成订单', current:'已核对无需更新'};
    let running = false, revision = 0, timer;
    button.disabled = true;
    connection.hidden = detail.hidden = false;
    connection.textContent = '正在检查同步服务器…';
    async function inspect() {
        if (!panel.isConnected || running) return;
        clearTimeout(timer);
        const turn = ++revision;
        try {
            const data = await post('inspect');
            if (turn !== revision) return;
            const busy = data.state === 'busy';
            const loginExpired = data.portal_login === 'expired';
            const companyBad = data.company_state === 'mismatch';
            button.disabled = data.state !== 'online';
            button.dataset.syncing = busy ? '1' : '0';
            if (loginExpired && !busy) {
                connection.textContent = '货拉拉官网登录已失效，请在服务器完成登录。恢复登录后将继续未完成的同步任务。';
                connection.className = 'small mt-2 fw-semibold text-danger';
            } else if (companyBad && !busy) {
                connection.textContent = '货拉拉官网企业身份核验不一致，请在服务器核对登录账号。';
                connection.className = 'small mt-2 fw-semibold text-danger';
            } else {
                connection.textContent = (labels[data.state] || '接单状态未知') +
                    (busy ? ' · ' + data.start + ' 至 ' + data.end + ' · ' + (messages[data.phase] || '处理中') : '');
                connection.className = 'small mt-2 fw-semibold ' +
                    (busy ? 'text-warning' : button.disabled ? 'text-danger' : 'text-success');
            }
            const retryPart = data.retry_count > 0 ? ' · 重试 ' + data.retry_count + '/' + (data.max_retries || 6) : '';
            const dailyPart = data.daily_state ? '昨日核查（' + (data.daily_day || '前一天') + '）：' + (stageLabels[data.daily_state] || data.daily_state) : '';
            const backfillPart = data.backfill_state ? '7天回查：' + (stageLabels[data.backfill_state] || data.backfill_state) : '';
            const parts = [
                '同步服务器：' + (data.state === 'online' || busy ? '在线' : data.state === 'reconnecting' ? '重连中' : '离线'),
                '浏览器扩展：' + (data.extension_state === 'normal' || data.state === 'online' || busy ? '运行正常' : '未连接'),
                '货拉拉官网：' + (portalLabels[data.portal_login] || '待核验') + (data.portal_checked_at ? '（上次核验 ' + data.portal_checked_at + '）' : ''),
                '企业身份：' + (companyLabels[data.company_state] || '待核验'),
                '自动同步：' + (autoLabels[data.auto_sync_state] || (data.auto_sync ? '已启用' : '未启用')) +
                    retryPart + (data.next_run ? '（下次 ' + data.next_run + '）' : ''),
                ...(dailyPart ? [dailyPart] : []),
                ...(backfillPart ? [backfillPart] : []),
                '最近连接 ' + (data.last_seen || '—'),
                '最近成功 ' + (data.last_success || '—'),
                '最近结果 ' + (messages[data.last_result] || data.last_result || '—'),
            ];
            if (data.overdue_unfinished_count > 0) parts.push('超 7 天未完成订单 ' + data.overdue_unfinished_count + ' 单待核对');
            detail.textContent = parts.join(' · ');
        } catch (err) {
            if (turn !== revision) return;
            button.disabled = true;
            connection.className = 'small mt-2 fw-semibold text-danger';
            connection.textContent = [401,403,419].includes(err.status) ? '请检查 WMS 登录及企业权限。' :
                '无法获取接单状态，正在重新连接。';
        } finally {
            if (turn === revision) timer = setTimeout(inspect, document.hidden ? 60000 : 15000);
        }
    }
    inspect();
    document.addEventListener('visibilitychange', () => { if (!document.hidden) inspect(); });
    window.addEventListener('online', inspect);
    panel.addEventListener('hll-agent-change', inspect);
    button.onclick = async event => {
        if (!event.isTrusted || running || button.disabled || el('hllFile').disabled) return;
        const dates = {start:start.value, end:end.value};
        if (!dates.start || !dates.end || dates.start > dates.end || dates.end > end.max) {
            status.textContent = '请核对用车日期。';
            return;
        }
        const current = () => panel.isConnected && (!window.frameElement || window.frameElement.classList.contains('active')) &&
            dates.start === start.value && dates.end === end.value && !el('hllFile').disabled &&
            panel.dataset.profile === profile && panel.dataset.scope === scope;
        if (!current()) return;
        ++revision;
        clearTimeout(timer);
        running = button.disabled = true;
        button.dataset.syncing = '1';
        connection.textContent = '正在同步 · ' + dates.start + ' 至 ' + dates.end;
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
            status.textContent = (e.message || '同步中断。') + (job ? ' ' + unknown : '');
        } finally {
            running = false;
            button.dataset.syncing = '0';
            await inspect();
        }
    };

    // Extension content scripts use the application's CSRF-aware transport in this document.
    if (button.dataset.agent !== '1') return;
    panel.addEventListener('hll-agent-call', async event => {
        const {seq, action, payload} = event.detail || {};
        if (!['release','poll','claim','compare','authorize','download','file','stop','empty'].includes(action)) return;
        let data;
        try {
            data = await post(action, payload);
        } catch (err) {
            data = {error:err.status || 0};
        }
        panel.dispatchEvent(new CustomEvent('hll-agent-result', {detail:{seq, data}}));
    });
})();
