(() => {
    'use strict';
    const form = document.getElementById('enterpriseSync');
    if (!form) return;
    const button = form.querySelector('button');
    const status = document.getElementById('syncStatus');
    form.onsubmit = async event => {
        event.preventDefault();
        if (button.disabled) return;
        const start = form.elements.start.value;
        const end = form.elements.end.value;
        if (start > end || Date.parse(end) - Date.parse(start) > 6 * 86400000) {
            status.textContent = '请按先后顺序选择寄件日期，每次最多七天';
            return;
        }
        button.disabled = true;
        button.textContent = '同步中…';
        status.textContent = '';
        try {
            const result = await WMS.api.post(form.dataset.url, {start, end}, {handlesErrors:true});
            const url = new URL(window.location.href);
            for (const key of ['q', 'pending', 'page']) url.searchParams.delete(key);
            sessionStorage.setItem('kyeSyncNotice', '同步 ' + result.total + ' 票，新增 ' + result.added + ' 票');
            window.location.replace(url.href);
        } catch (err) {
            status.textContent = err.message || '请刷新核对同步状态';
            button.disabled = false;
            button.textContent = '立即同步';
        }
    };
    const notice = sessionStorage.getItem('kyeSyncNotice');
    if (notice) {
        sessionStorage.removeItem('kyeSyncNotice');
        window.showToast(notice, 'success');
    }
})();
