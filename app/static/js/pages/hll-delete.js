// 只处理 WMS 已保存运单。官网用车日期和导入预览不参与导出或删除。
(() => {
    'use strict';
    const el = id => document.getElementById(id);
    const tools = el('hllDeleteTools');
    const form = el('hllSavedFilters'), exportSelected = el('hllExportSelected');
    const page = el('hllSelectPage'), selected = el('hllDeleteSelected'), filtered = el('hllDeleteFiltered');
    const dialog = el('hllDeleteDialog'), cancel = el('hllDeleteCancel'), confirm = el('hllDeleteConfirm');
    const hint = el('hllDeleteHint');
    const boxes = () => [...document.querySelectorAll('#hllTable [data-hll-select]:enabled')];
    const checked = () => boxes().filter(box => box.checked);
    const deletable = () => checked().filter(box => !box.hasAttribute('data-hll-protected')).map(box => box.value);
    const values = () => new URLSearchParams(new FormData(form)).toString();
    const initial = values(), hasFilter = filtered && !filtered.disabled;
    let pending = null, busy = false;

    function update() {
        const count = checked().length, total = boxes().length;
        page.checked = count > 0 && count === total;
        page.indeterminate = count > 0 && count < total;
        page.disabled = busy || total === 0;
        exportSelected.disabled = busy || count === 0;
        exportSelected.textContent = '导出勾选（' + count + '）';
        if (!tools) return;
        const eligible = deletable().length;
        selected.disabled = busy || eligible === 0;
        selected.textContent = '删除勾选（' + eligible + '）';
        filtered.disabled = busy || !hasFilter || count > 0;
        tools.querySelector('span.text-muted').textContent = count > eligible
            ? '勾选中有 ' + (count - eligible) + ' 单已登记发货，可导出，删除时自动跳过。'
            : '已登记发货的运单可导出，不能删除。';
    }

    page.onchange = () => {
        for (const box of boxes()) box.checked = page.checked;
        update();
    };
    el('hllTable').addEventListener('change', update);
    el('hllExportFiltered').addEventListener('click', event => {
        if (values() !== initial) {
            event.preventDefault();
            hint.textContent = '筛选条件已修改，请先点击「查询已保存运单」。';
        } else {
            hint.textContent = '';
        }
    });
    update();
    if (!tools) return;
    const {scope, profile} = el('hllPanel').dataset;
    const endpoint = tools.dataset.url;

    function describe() {
        const fields = {q:'关键词', start:'用车起', end:'用车止', done_start:'完成起',
            done_end:'完成止', status:'订单状态', linked:'关联'};
        const query = new URL(endpoint, document.baseURI).searchParams;
        return [...query].map(([key, value]) => {
            const field = form.elements.namedItem(key);
            return fields[key] + ' ' + (field?.selectedOptions?.[0]?.textContent || value);
        }).join('，');
    }

    function unchanged() {
        if (values() !== initial) {
            hint.textContent = '筛选条件已修改，请先点击「查询已保存运单」。';
            return false;
        }
        if (el('hllFile')?.disabled || el('hllRelay')?.dataset.syncing === '1') {
            hint.textContent = '请等当前同步或导入结束后再删除。';
            return false;
        }
        return true;
    }

    async function preview(mode, numbers, selectionSize = 0) {
        if (busy || dialog.open || !unchanged()) return;
        busy = true;
        update();
        hint.textContent = '正在核对运单…';
        const body = {scope, profile, mode, numbers};
        try {
            const result = await WMS.api.post(endpoint, body, {handlesErrors:true});
            if (!unchanged()) return;
            if ((mode === 'filtered' && checked().length) || (selectionSize &&
                (selectionSize !== checked().length || numbers.join() !== deletable().join()))) {
                hint.textContent = '勾选状态已改变，请重新选择删除范围。';
                return;
            }
            if (!result.count || !result.token) {
                hint.textContent = '没有可删除的运单，已保护 ' + result.protected + ' 单。';
                return;
            }
            hint.textContent = '';
            const range = mode === 'filtered' ? '筛选结果（全部页） · ' + describe() :
                selectionSize ? '本页勾选' : '单条运单';
            const protectedCount = result.protected + (selectionSize ? selectionSize - numbers.length : 0);
            el('hllDeleteRange').textContent = '企业 ' + scope + ' · ' + range;
            el('hllDeleteSummary').textContent = '将删除 ' + result.count + ' 单，跳过受保护的 ' + protectedCount + ' 单。';
            el('hllDeleteNumbers').textContent = (result.count > result.sample.length ? '前 5 个订单号 ' : '订单号 ') +
                result.sample.join('、');
            confirm.textContent = '确认删除 ' + result.count + ' 单';
            pending = {...body, token:result.token};
            dialog.showModal();
        } catch (err) {
            pending = null;
            hint.textContent = err.message || '无法核对运单，请重新查询。';
        } finally {
            busy = false;
            update();
        }
    }

    el('hllTable').addEventListener('click', event => {
        const button = event.target.closest('[data-delete-one]');
        if (button) preview('selected', [button.dataset.deleteOne]);
    });
    selected.onclick = () => preview('selected', deletable(), checked().length);
    filtered.onclick = () => preview('filtered', []);
    cancel.onclick = () => dialog.close();
    dialog.oncancel = event => { if (busy) event.preventDefault(); };
    dialog.onclose = () => { pending = null; };
    confirm.onclick = async () => {
        if (busy || !pending) return;
        if (!unchanged()) return dialog.close();
        busy = cancel.disabled = confirm.disabled = true;
        try {
            const result = await WMS.api.post(endpoint, pending, {handlesErrors:true});
            const note = '已删除 ' + result.deleted + ' 条 WMS 运单，已保留同步记录。';
            try { sessionStorage.setItem('hll-result-' + profile, note); } catch { hint.textContent = note; }
            const url = new URL(window.location.href);
            // 同一地址带定位标记时 replace 只会定位，列表仍是删除前的内容。
            if (url.searchParams.has('page')) {
                url.searchParams.delete('page');
                window.location.replace(url.href);
            } else {
                window.location.reload();
            }
        } catch (err) {
            hint.textContent = (err.message || '未收到删除结果。') + ' 请刷新核对后再操作。';
            dialog.close();
            busy = cancel.disabled = confirm.disabled = false;
            update();
        }
    };
})();
