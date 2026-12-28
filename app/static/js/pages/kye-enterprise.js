(() => {
    'use strict';
    const form = document.getElementById('enterpriseSync');
    if (!form) return;
    const button = form.querySelector('[type=submit]');
    const stop = document.getElementById('syncStop');
    const status = document.getElementById('syncStatus');
    const first = form.elements.start, last = form.elements.end;
    const key = 'kyeSyncRange:' + form.dataset.account;
    const day = 86400000;
    const iso = time => new Date(time).toISOString().slice(0, 10);
    let progress, stopping;
    function remember() {
        try { sessionStorage.setItem(key, JSON.stringify(progress)); }
        catch { /* 禁用存储时仍可在本页继续同步。 */ }
    }
    function restore() {
        let saved;
        try { saved = JSON.parse(sessionStorage.getItem(key)); } catch { return; }
        if (!saved) return;
        first.value = saved.start;
        last.value = saved.end;
        if (saved.next && saved.next >= first.value && saved.next <= last.value) {
            progress = saved;
            button.textContent = '继续同步';
            status.textContent = '已保存成功的日期段，下次从 ' + saved.next + ' 往前继续。';
        } else if (saved.summary) {
            status.textContent = saved.summary;
        }
    }
    restore();
    form.oninput = () => {
        progress = null;
        button.textContent = '立即同步';
        status.textContent = '';
    };
    stop.onclick = () => {
        stopping = true;
        stop.disabled = true;
        status.textContent = '当前日期段完成后暂停…';
    };
    form.onsubmit = async event => {
        event.preventDefault();
        if (button.disabled) return;
        const start = first.value, end = last.value;
        if (!start || !end || start > end || end > last.max) {
            status.textContent = '请核对寄件日期，截止日期不能晚于今天。';
            return;
        }
        if (!progress || progress.start !== start || progress.end !== end || !progress.next) {
            progress = {start, end, next:end, added:0, total:0};
        }
        stopping = false;
        button.disabled = first.disabled = last.disabled = true;
        for (const input of [first,last]) {
            if (input._flatpickr?.altInput) input._flatpickr.altInput.disabled = true;
        }
        stop.hidden = stop.disabled = false;
        button.textContent = '同步中…';
        const begin = Date.parse(start), finish = Date.parse(end);
        const count = Math.ceil(((finish - begin) / day + 1) / 7);
        remember();
        try {
            while (progress.next && !stopping) {
                const until = Date.parse(progress.next);
                const from = Math.max(begin, until - 6 * day);
                const part = 1 + (finish - until) / (7 * day);
                status.textContent = '第 ' + part + ' / ' + count + ' 段，' + iso(from) + ' 至 ' + progress.next +
                    '，已新增 ' + progress.added + ' 票。';
                const result = await WMS.api.post(form.dataset.url, {start:iso(from), end:progress.next}, {handlesErrors:true});
                progress.added += result.added;
                progress.total += result.total;
                progress.next = from === begin ? '' : iso(from - day);
                remember();
            }
            if (progress.next) {
                status.textContent = '已暂停，已新增 ' + progress.added + ' 票。点「继续同步」从 ' + progress.next + ' 往前查。';
                return;
            }
            progress.summary = start + ' 至 ' + end + ' 同步完成，查询到 ' + progress.total + ' 票，新增 ' + progress.added + ' 票。';
            remember();
            status.textContent = progress.summary;
            const url = new URL(window.location.href);
            for (const name of ['q', 'pending', 'page']) url.searchParams.delete(name);
            window.location.replace(url.href);
        } catch (err) {
            status.textContent = (err.message || '同步未完成') + '。已保留成功的日期段，请从 ' + progress.next + ' 往前继续。';
        } finally {
            if (window.BroadcastChannel) {
                const channel = new window.BroadcastChannel('wms_kye_saved');
                channel.postMessage('refresh');
                channel.close();
            }
            for (const input of [first,last]) {
                if (input._flatpickr?.altInput) input._flatpickr.altInput.disabled = false;
            }
            button.disabled = first.disabled = last.disabled = false;
            button.textContent = progress.next ? '继续同步' : '立即同步';
            stop.hidden = true;
        }
    };
})();
