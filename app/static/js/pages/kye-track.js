(() => {
    'use strict';
    const byId = id => document.getElementById(id);
    const form = byId('trackWaybill');
    const number = byId('trackNumber');
    const status = byId('trackStatus');
    const details = window.initKyeDetails(form);
    const panels = [...document.querySelectorAll('#trackSources [data-panel]')];
    function select(active) {
        for (const tab of panels) {
            tab.classList.toggle('active', tab === active);
            byId(tab.dataset.panel).hidden = tab !== active;
        }
    }
    panels.forEach(tab => { tab.onclick = () => select(tab); });
    select(panels.find(tab => tab.classList.contains('active')) || panels[0]);
    // 仅更新本地企业运单，不关闭历史查询、送货选单或覆盖正在输入的筛选条件。
    const saved = byId('savedOrders');
    let refreshing = false;
    async function refreshSaved() {
        if (refreshing || !saved.isConnected) return;
        refreshing = true;
        const url = new URL(location.href);
        url.searchParams.set('part', 'saved');
        try {
            const data = await WMS.api.get(url.pathname + url.search, {handlesErrors:true});
            if (!saved.isConnected) return;
            const next = new DOMParser().parseFromString(data.html, 'text/html').getElementById('savedResults');
            if (!next) throw new Error('缺少已保存运单');
            const table = saved.querySelector('.table-responsive');
            const offset = table.scrollLeft;
            saved.querySelector('#savedResults').replaceWith(next);
            saved.querySelector('.table-responsive').scrollLeft = offset;
            byId('savedWarning').textContent = '';
        } catch {
            if (saved.isConnected) byId('savedWarning').textContent = '已保存运单刷新失败，仍显示上次结果。';
        } finally {
            refreshing = false;
        }
    }
    const updates = window.WmsSheet?.channel('wms_kye_saved');
    if (updates) updates.onmessage = refreshSaved;
    window.WmsSheet?.interval(() => {
        if (!document.hidden && saved.getClientRects().length) refreshSaved();
    }, 300000);
    const local = byId('localOrders');
    const dates = local.querySelector('[data-dates]');
    const period = byId('localPeriod');
    const dateError = local.querySelector('[role=alert]');
    period.onchange = () => {
        dates.hidden = dates.disabled = period.value !== 'custom';
        dateError.textContent = '';
    };
    local.querySelector('form').onsubmit = event => {
        if (period.value !== 'custom') return;
        const from = dates.querySelector('[data-start]'), to = dates.querySelector('[data-end]');
        if (!from.value || !to.value || from.value > to.value || to.value > to.max) {
            event.preventDefault();
            dateError.textContent = '请核对起止日期，结束日期不能晚于今天。';
        }
    };

    const records = byId('trackRecords');
    const paper = byId('paperStatus');
    const bill = byId('trackBillResult');
    const requests = new Map();
    let active = '';
    function clear() {
        active = '';
        requests.clear();
        details.clear();
        byId('paperEvents').replaceChildren();
        byId('kyeDetails').hidden = records.hidden = true;
        records.replaceChildren();
        paper.textContent = status.textContent = '';
        if (bill) bill.textContent = '';
    }
    number.oninput = clear;

    function showRecords(data) {
        records.replaceChildren();
        const line = (...values) => {
            const div = document.createElement('div');
            div.textContent = values.filter(Boolean).join('　');
            records.append(div);
            return div;
        };
        const link = (row, url, text) => {
            const a = document.createElement('a');
            a.className = 'ms-2';
            a.href = url;
            a.textContent = text;
            row.append(a);
            return a;
        };
        if (data.restricted) line('原预约单号或企业归属待核，已禁止跨账号查询。');
        for (const item of data.shipments) {
            const signed = item.notes.filter(n => n.returned).length;
            const head = line('发货登记', item.date, item.signed ? '已签收' : '未登记签收', item.signed_at,
                '送货单已签回 ' + signed + '/' + item.notes.length, item.freight && '登记运费 ' + item.freight + ' 元');
            head.className = 'fw-semibold';
            link(head, item.url, '核对 / 签回');
            item.files.forEach((file, i) => {
                const photo = link(head, file.url, '归档原图 ' + (i + 1));
                photo.target = '_blank';
                photo.rel = 'noopener';
                link(head, file.url + '?download=1', '下载');
            });
            for (const note of item.notes) {
                line(note.number, note.customer, note.returned ? '已签回 ' + note.returned : '未签回',
                    item.origin, '→', note.destination, note.phone);
            }
        }
        for (const item of data.orders) {
            line(item.sandbox ? '本系统寄件（沙盒）' : '本系统寄件', item.created, item.state,
                item.customer && '原客户 ' + item.customer, item.goods, item.count && item.count + ' 件', item.order_no,
                item.insurance_value && '保价申报 ' + item.insurance_value + ' 元');
            line(item.sender, item.origin, '→', item.recipient, item.destination, item.phone);
        }
        const e = data.enterprise;
        if (e) line(e.sandbox ? '企业同步记录（沙盒）' : '企业同步记录', e.pickup, e.transport,
            e.sender, e.origin, '→', e.recipient, e.destination, e.phone);
        if (!records.childElementCount) line('本地暂无该票记录。手机下单可在跨越历史运单或已出账记录中查找。');
    }

    async function query(waybill, action) {
        // 两个入口都会显示本票费用。新查询使另一入口的旧金额和迟到响应同时失效。
        if (action === 'lookup' || action === 'bill') {
            requests.delete(action === 'lookup' ? 'bill' : 'lookup');
            status.textContent = '';
            if (bill) bill.textContent = '';
            byId('kyeNotice').textContent = '';
            byId('kyeNotice').hidden = true;
        }
        const ticket = {};
        requests.set(action, ticket);
        const target = {records, paper, bill, lookup:status}[action];
        target.hidden = false;
        target.textContent = '正在查询 ' + waybill + '…';
        if (action === 'paper') byId('paperEvents').replaceChildren();
        if (action === 'lookup') byId('kyeTimeline').hidden = true;
        try {
            const result = await WMS.api.post(form.dataset.url,
                {waybill, action:action === 'bill' ? 'checked_bill' : action}, {handlesErrors:true});
            if (requests.get(action) !== ticket) return;
            if (result.waybill !== waybill) throw new Error('返回单号不一致，请核对');
            if (action === 'records') {
                showRecords(result);
            } else if (action === 'bill') {
                bill.textContent = [result.sandbox ? '沙盒账单' : '跨越账单', result.waybill, result.pickup,
                    result.sender, result.mobile, result.origin, '→', result.recipient, result.phone, result.destination,
                    result.pay, result.delivered_at && '签收 ' + result.delivered_at,
                    result.fee_notice, result.preview_only ? '缺少总页数，仅供参考，不能自动填入' : '',
                    result.amount ? '账单金额 ' + result.amount + ' 元，收回单时请复核。' : '金额待核实'].filter(Boolean).join('　');
            } else if (action === 'paper') {
                paper.textContent = [result.sandbox ? '沙盒预览' : '', '回寄状态', '原运单 ' + waybill,
                    result.number && '回寄单号 ' + result.number, result.status, result.signed_at,
                    '仅供核对，不自动登记送货单签回。'].filter(Boolean).join('　');
                for (const text of result.events) {
                    const li = document.createElement('li');
                    li.textContent = text;
                    byId('paperEvents').append(li);
                }
            } else {
                status.textContent = ['跨越运输', waybill, result.signed ? '已签收' : '签收待核实', result.signed_at,
                    !result.tracking.length && '未取得轨迹', result.origin, result.destination,
                    result.reference_freight && '参考运费 ' + result.reference_freight + ' 元',
                    result.waybill_total && '运单总额 ' + result.waybill_total + ' 元',
                    (result.reference_freight || result.waybill_total) && '实际费用以最新账单为准',
                    result.freight && '账单运费 ' + result.freight + ' 元'].filter(Boolean).join('　');
                byId('kyeDetails').hidden = false;
                details.show(result);
                byId('kyeTimeline').open = true;
            }
        } catch (err) {
            if (requests.get(action) === ticket) target.textContent =
                ({paper:'未取得回单路由。', lookup:'未取得物流轨迹。', records:'读取本地记录失败。', bill:'未取得本票账单。'})[action] +
                (err.message || '请重试');
        }
    }
    function lookup(action) {
        const waybill = number.value.trim().toUpperCase();
        if (waybill !== active) clear();
        if (!/^(KY)?[0-9]{6,30}$/.test(waybill)) {
            status.textContent = '请输入完整的跨越运单号';
            return;
        }
        active = number.value = waybill;
        if (action === 'records' || action === 'lookup' || records.hidden) query(waybill, 'records');
        if (action === 'receipt') details.receipt(waybill);
        else if (action !== 'records') query(waybill, action);
    }
    clear();
    form.onsubmit = event => { event.preventDefault(); lookup('lookup'); };
    byId('trackAll').onclick = () => {
        lookup('lookup');
        if (active) {
            query(active, 'paper');
            details.receipt(active);
        }
    };
    byId('trackReceipt').onclick = () => lookup('receipt');
    byId('trackPaper').onclick = () => lookup('paper');
    byId('trackLocal').onclick = () => lookup('records');
    if (bill) byId('trackBill').onclick = () => lookup('bill');
    byId('trackSources').addEventListener('click', event => {
        const link = event.target.closest('[data-track],[data-receipt],[data-paper]');
        if (!link) return;
        number.value = link.dataset.track || link.dataset.receipt || link.dataset.paper;
        form.scrollIntoView({block:'nearest'});
        lookup(link.dataset.paper ? 'paper' : link.dataset.receipt ? 'receipt' : 'lookup');
    });

    const verify = byId('verifyBooking');
    const check = verify.querySelector('form'), v = check.elements;
    const save = check.querySelector('[type=submit]');
    const resultError = check.querySelector('[role=alert]');
    const proofStatus = verify.querySelector('[data-proof-status]');
    const retryProof = verify.querySelector('[data-proof-retry]');
    const retryLabel = retryProof.textContent;
    const online = check.querySelector('[value="online"]');
    const needsRefresh = new Set();
    let saving = false;
    let selected, proofRequest, verifiedBill;

    function setBill(value) {
        v.waybill.required = v.outcome.value === 'effective';
        v.waybill.disabled = !v.waybill.required;
        v.waybill.readOnly = !!value;
        v.waybill.value = v.waybill.required ? value : '';
        v.confirm.checked = false;
    }
    function clearProof() {
        proofRequest = null;
        verifiedBill = '';
        retryProof.disabled = false;
        online.hidden = online.disabled = true;
        v.outcome.disabled = false;
        proofStatus.textContent = '';
    }
    function requireRefresh() {
        clearProof();
        check.reset();
        setBill(selected.bill);
        save.disabled = v.evidence.disabled = v.outcome.disabled = v.confirm.disabled = true;
        proofStatus.textContent = '核实结果可能已保存。请刷新查件核对预约状态，勿重复登记。';
        retryProof.hidden = false;
        retryProof.textContent = '刷新查件';
    }
    retryProof.onclick = async () => {
        if (!verify.open || saving) return;
        if (needsRefresh.has(selected.order)) return window.location.reload();
        if (save.disabled || proofRequest || !selected.proof) return;
        clearProof();
        check.reset();
        setBill(selected.bill);
        resultError.textContent = '';
        const ticket = {};
        proofRequest = ticket;
        retryProof.disabled = true;
        proofStatus.textContent = '正在查询跨越运输凭证，也可凭平台原单或客服答复人工核实。';
        try {
            const data = await WMS.api.post(selected.proof, {order_no:selected.order, state:selected.state},
                {handlesErrors:true, signal:globalThis.AbortSignal?.timeout?.(35000)});
            if (proofRequest !== ticket || !verify.open) return;
            if (data?.order_no !== selected.order || typeof data.waybill !== 'string' ||
                !/^(KY)?[0-9]{6,30}$/.test(data.waybill) || (selected.bill && data.waybill !== selected.bill) ||
                typeof data.step !== 'string' || !data.step.trim() ||
                typeof data.occurred_at !== 'string' || !data.occurred_at.trim()) {
                proofStatus.textContent = '运输凭证不完整或与原单不符，请重新查询或人工核实。';
                return;
            }
            verifiedBill = data.waybill;
            online.hidden = online.disabled = false;
            v.evidence.value = 'online';
            v.outcome.value = 'effective';
            v.outcome.disabled = true;
            setBill(verifiedBill);
            proofStatus.textContent = ['跨越运输凭证', verifiedBill, data.occurred_at, data.step,
                '核对后勾选确认，保存时将再次向跨越查证。'].join('　');
        } catch (err) {
            if (proofRequest !== ticket || !verify.open) return;
            const reason = err.name === 'TimeoutError' ? '查询超时' : err.status && err.message;
            proofStatus.textContent = (reason || '暂未取得运输凭证') + '。请重新查询或人工核实。';
        } finally {
            if (proofRequest === ticket) {
                proofRequest = null;
                retryProof.disabled = false;
            }
        }
    };
    for (const button of document.querySelectorAll('[data-verify]')) {
        button.onclick = () => {
            if (verify.open || saving) return;
            selected = button.dataset;
            clearProof();
            check.reset();
            save.disabled = v.evidence.disabled = v.confirm.disabled = false;
            resultError.textContent = '';
            verify.querySelector('p').textContent = [selected.info, selected.state,
                '客户订单号 ' + selected.order, '候选运单 ' + (selected.bill || '未返回')].join('\n');
            setBill(selected.bill);
            retryProof.hidden = !selected.proof;
            retryProof.textContent = retryLabel;
            verify.showModal();
            if (needsRefresh.has(selected.order)) requireRefresh();
            else if (selected.proof) retryProof.onclick();
            else proofStatus.textContent = '价格维度已关闭且没有候选运单号，未联网查询。请凭平台原订单或客服答复核实。';
        };
    }
    function manual() {
        if (proofRequest || verifiedBill) {
            clearProof();
            proofStatus.textContent = '已改为人工核实。如需在线凭证，请重新查询。';
        }
        v.confirm.checked = false;
    }
    v.outcome.onchange = () => {
        manual();
        setBill(selected.bill);
    };
    v.evidence.onchange = () => {
        if (verifiedBill) {
            v.outcome.value = '';
            setBill(selected.bill);
        }
        manual();
    };
    v.waybill.oninput = manual;
    verify.querySelector('[data-back]').onclick = () => {
        if (saving) return;
        clearProof();
        verify.close();
    };
    verify.oncancel = event => {
        if (saving) event.preventDefault();
        else clearProof();
    };
    check.onsubmit = async event => {
        event.preventDefault();
        if (!verify.open || saving || save.disabled || needsRefresh.has(selected.order) ||
            proofRequest || !v.confirm.checked) return;
        if (v.evidence.value === 'online' && (!verifiedBill || v.outcome.value !== 'effective' ||
                v.waybill.value !== verifiedBill)) return;
        saving = save.disabled = retryProof.disabled = true;
        resultError.textContent = '';
        try {
            await WMS.api.post(selected.verify, {order_no:selected.order, state:selected.state,
                outcome:v.outcome.value, evidence:v.evidence.value, waybill:v.waybill.value,
                confirm:v.confirm.checked}, {handlesErrors:true, signal:globalThis.AbortSignal?.timeout?.(35000)});
            needsRefresh.add(selected.order);
            window.location.reload();
        } catch (err) {
            // 跨越查证拒绝由本站明确返回；网关 502 或网络中断时，保存可能已提交。
            const refused = [400, 401, 403, 404, 409, 419].includes(err?.status) ||
                (err?.status === 502 && err.data?.status === 'error');
            if (!refused) {
                needsRefresh.add(selected.order);
                requireRefresh();
                return;
            }
            if (verifiedBill) {
                clearProof();
                check.reset();
                setBill(selected.bill);
            }
            v.confirm.checked = false;
            resultError.textContent = err.message || '请刷新核实状态';
            save.disabled = retryProof.disabled = false;
        } finally {
            saving = false;
        }
    };

    const review = byId('bindReview');
    const submit = review.querySelector('[data-commit]');
    const back = review.querySelector('[data-back]');
    const error = review.querySelector('[role=alert]');
    let source, pending, bindButton;
    for (const button of document.querySelectorAll('[data-bind]')) {
        button.onclick = () => {
            bindButton = button;
            source = button.dataset;
            byId('pickNote').click();
        };
    }
    window.initShipmentSources(() => [], notes => {
        const customer = notes[0].customer;
        if (!customer || notes.some(n => n.customer !== customer)) {
            byId('noteCount').textContent = '请选择同一客户的送货单';
            return false;
        }
        pending = {customer, order_no:source.order, split:notes.some(n => n.linked),
            sources:notes.map(({number,source_id}) => ({number, source_id}))};
        const reviewed = review.querySelector('[data-reviewed]');
        reviewed.checked = false;
        reviewed.disabled = submit.disabled = true;
        reviewed.onchange = () => { submit.disabled = !reviewed.checked || !pending.review; };
        error.textContent = '';
        const text = review.querySelector('p');
        text.textContent = '正在核对送货单…';
        review.showModal();
        const request = pending;
        WMS.api.post(source.bind, {...request, preview:true}, {handlesErrors:true}).then(result => {
            if (request !== pending || !review.open) return;
            pending.review = result.review;
            text.textContent = [source.bill, '原寄件客户　' + (source.customer || '未填写'),
                '实际收件　' + source.recipient, '送货单客户　' + customer,
                source.customer !== customer && '⚠ 客户不同或原客户未填，请核实是否代发。',
                ...result.targets.map(n => [n.number, n.contact_hint, n.destination].filter(Boolean).join(' · ')),
                pending.split && '已有登记，请确认本次为分批发货。'].filter(Boolean).join('\n');
            reviewed.disabled = false;
        }).catch(err => {
            if (request === pending) text.textContent = err.message || '请重新选择送货单';
        });
    });
    review.oncancel = event => { if (back.disabled) event.preventDefault(); };
    back.onclick = () => review.close();
    submit.onclick = async () => {
        if (submit.disabled) return;
        submit.disabled = back.disabled = true;
        try {
            const result = await WMS.api.post(source.bind, {...pending, confirmed:review.querySelector('[data-reviewed]').checked}, {handlesErrors:true});
            review.close();
            bindButton.disabled = true;
            bindButton.textContent = '已绑定';
            if (!window.WmsWorkspace?.open(result.url)) window.location.assign(result.url);
        } catch (err) {
            error.textContent = err.message || '请刷新后核对绑定状态';
            back.disabled = false;
            review.querySelector('[data-reviewed]').disabled = true;
            submit.disabled = true;
        }
    };
})();
