(() => {
    'use strict';
    const byId = id => document.getElementById(id);
    const form = byId('shipmentForm');
    const rows = byId('noteRows');
    const field = (line, key) => line.querySelector('[name="' + key + '"]');

    function appendNote(note) {
        const line = byId('manualLine').content.firstElementChild.cloneNode(true);
        if (note) {
            line.dataset.source = note.source_id;
            for (const key of ['number', 'customer', 'contract_no', 'project_name', 'destination']) {
                field(line, key).value = note[key];
                field(line, key).readOnly = key !== 'destination';
            }
            if (note.contact_hint) {
                line.querySelector('[data-contact-hint]').textContent = '客户档案参考 · ' + note.contact_hint;
            }
            if (!form.elements.origin.value) form.elements.origin.value = note.origin;
        }
        if ((form.dataset.kyeId || form.dataset.hllId) && !rows.rows.length) {
            if (form.dataset.destination) field(line, 'destination').value = form.dataset.destination;
            field(line, 'phone').value = form.dataset.phone;
        }
        rows.append(line);
        if (window.initFlatpickrDates) window.initFlatpickrDates(line);
        return line;
    }

    function removeNote(line) {
        const picker = field(line, 'returned_on')._flatpickr;
        if (picker) picker.destroy();
        line.remove();
    }

    byId('manualNote').onclick = () => appendNote();
    rows.addEventListener('click', event => {
        if (!event.target.matches('[data-remove]')) return;
        removeNote(event.target.closest('tr'));
    });
    rows.addEventListener('change', event => {
        if (event.target.name !== 'returned') return;
        const date = field(event.target.closest('tr'), 'returned_on');
        date.disabled = !event.target.checked;
        const value = date.disabled ? '' : form.dataset.today;
        const picker = date._flatpickr;
        if (picker) {
            const display = picker.mobileInput || picker.altInput;
            if (display) display.disabled = date.disabled;
            picker.setDate(value);
        } else date.value = value;
    });


    window.initShipmentSources(() => Array.from(rows.rows, r => Number(r.dataset.source)), notes => {
        for (const line of Array.from(rows.rows)) {
            if (!line.dataset.source && !['number', 'customer', 'contract_no', 'project_name', 'destination', 'phone', 'returned_on'].some(
                key => field(line, key).value)) removeNote(line);
        }
        notes.forEach(appendNote);
    });

    // WebView2 sends only the chosen order back to the frame that opened it.
    const platforms = byId('shipmentPlatforms');
    const preview = byId('platformPreview');
    const target = byId('destinationRow');
    const names = {hll: '货拉拉', kye: '跨越速运'};
    let pending;
    function platformTip(message) {
        const tip = byId('platformTip');
        tip.textContent = message;
        tip.hidden = !message;
    }
    platforms.onclick = async event => {
        const carrier = event.target.dataset.platform;
        if (!names[carrier]) return;
        cancelLookup();
        if (!window.wmsShipmentBrowser || !window.chrome?.webview) {
            platformTip('请用 Windows「WMS 发货工作台」打开本系统，在发货信息里登录平台选单。普通浏览器可继续手工登记。');
            return;
        }
        platformTip('');
        let scope, browserProfile = platforms.dataset.profile;
        if (carrier === 'hll') {
            pending = null;
            const seq = lookupVersion;
            try {
                const session = await WMS.api.get(platforms.dataset.hllSession, {cache:'no-store',handlesErrors:true});
                if (seq !== lookupVersion || !form.isConnected || preview.open) return;
                if (session?.profile !== platforms.dataset.profile || session.paused) {
                    platformTip(session?.paused ? '外部同步已暂停。' : '登录账号已变化，请重新打开发货信息。');
                    return;
                }
                if (session.price !== Boolean(form.elements.freight)) {
                    platformTip('运费显示已变化，请重新打开发货信息后选单。');
                    return;
                }
                scope = session.scope;
                if (window.wmsHllBrowse === true && session.browserProfile) browserProfile = session.browserProfile;
            } catch (err) {
                if (seq === lookupVersion) platformTip(err.message || '无法核实登录账号，请稍后重试。');
                return;
            }
        }
        const request = Array.from(crypto.getRandomValues(new Uint8Array(16)),
            b => b.toString(16).padStart(2, '0')).join('');
        const check = carrier === 'hll' && window.wmsHllCheck === true;
        pending = {request, carrier, scope, check};
        // 旧工作台无法在回传前复核价格开关，单笔仍可选取单号和收货资料。
        const includeFee = form.elements.freight && (carrier !== 'hll' || check);
        const message = ['shipment', carrier, browserProfile, request, includeFee ? 1 : 0];
        if (carrier === 'hll' && !check && form.elements.freight) {
            platformTip('当前工作台仅选取非价格资料，请核实后手填运费或更新工作台。');
        }
        if (check) message.push('check');
        window.chrome.webview.postMessage(message.join(':'));
    };
    if (window.wmsShipmentBrowser && window.chrome?.webview) {
        window.chrome.webview.addEventListener('message', async event => {
            const response = event.data;
            if (!pending || response?.request !== pending.request || response.carrier !== pending.carrier) return;
            const original = pending;
            const stillAllowed = async () => {
                const s = await WMS.api.get(platforms.dataset.hllSession, {cache:'no-store',handlesErrors:true});
                return !s.paused && s.profile === platforms.dataset.profile && s.scope === original.scope &&
                    s.price === Boolean(form.elements.freight) && form.isConnected && !preview.open;
            };
            if (response.check && original.check) {
                let allowed = false;
                try {
                    allowed = await stillAllowed();
                } catch {
                    platformTip('无法核对登录账号和运费权限，请重新选单。');
                }
                if (pending === original) {
                    original.approved = allowed;
                    window.chrome.webview.postMessage(['hll-check', original.request, Number(allowed)].join(':'));
                }
                return;
            }
            pending = null;
            if (response.message) platformTip(response.message);
            if (!response.order?.waybill) return;
            if (response.carrier !== 'hll') return showOrder(names[response.carrier], response.order);
            const seq = ++lookupVersion;
            try {
                if (original.check ? !original.approved : !(await stillAllowed())) {
                    if (seq === lookupVersion) platformTip('账号、企业或运费显示已变化，请重新核对货拉拉订单。');
                    return;
                }
                const selected = await WMS.api.get(platforms.dataset.hllSelection, {
                    query:{waybill:response.order.waybill}, cache:'no-store', handlesErrors:true
                });
                if (seq !== lookupVersion || !form.isConnected || preview.open) return;
                if (selected?.profile !== platforms.dataset.profile || !selected.version ||
                    selected.waybill !== response.order.waybill.trim().toUpperCase()) {
                    platformTip('登录账号或单号已变化，请重新核对货拉拉订单。');
                    return;
                }
                showOrder(names.hll, response.order, false, selected);
            } catch (err) {
                if (seq === lookupVersion) platformTip(err.message || '本地货拉拉订单核对失败，请稍后重试。');
            }
        });
    }

    const lookup = byId('kyeLookup');
    const details = window.initKyeDetails(lookup);
    const bill = () => form.elements.waybill.value.trim().toUpperCase();
    let hllSelection = null;
    const hllNames = JSON.parse(form.dataset.hllNames || '[]');
    const carrierKey = value => {
        const key = value.trim();
        if (hllNames.includes(key)) return names.hll;
        return ['跨越', '跨越速运', '跨越物流'].includes(key) ? names.kye : key;
    };
    const originalCarrier = carrierKey(form.elements.carrier.defaultValue);
    const originalBill = form.elements.waybill.defaultValue.trim().toUpperCase();
    const changeMode = byId('waybillMode');
    function checkIdentity(reset = false) {
        if (!form.dataset.id) return false;
        const sameCarrier = carrierKey(form.elements.carrier.value) === originalCarrier;
        const changed = !sameCarrier || bill() !== originalBill;
        byId('waybillChange').hidden = !changed;
        if (reset || !changed) changeMode.value = '';
        changeMode.querySelector('[value="correct"]').disabled = !sameCarrier || !bill();
        return changed;
    }
    let importedBill = '';
    let lookupVersion = 0;
    function cancelLookup() {
        lookupVersion++;
        lookup.disabled = false;
    }
    for (const input of [form.elements.waybill, form.elements.carrier]) {
        input.addEventListener('input', () => {
            cancelLookup();
            checkIdentity(true);
            platformTip('');
        });
    }
    form.elements.waybill.addEventListener('input', () => {
        if (importedBill && importedBill !== bill()) {
            form.elements.freight.value = '';
            importedBill = '';
            platformTip('单号已更改，已清除刚才带入的运费，请重新核对。');
        }
    });
    if (form.elements.freight) form.elements.freight.addEventListener('input', () => { importedBill = ''; });
    lookup.onclick = async () => {
        const waybill = bill();
        if (!waybill) {
            platformTip('请先输入跨越运单号。');
            form.elements.waybill.focus();
            return;
        }
        const carrier = form.elements.carrier.value.trim();
        if (carrier && !['跨越', '跨越速运', '跨越物流'].includes(carrier)) {
            platformTip('当前承运方不是跨越，请先核对物流公司和单号。');
            return;
        }
        pending = null;
        const version = ++lookupVersion;
        lookup.disabled = true;
        platformTip('正在查询跨越运单…');
        try {
            const order = await WMS.api.post(lookup.dataset.url, {waybill, shipment_id:Number(form.dataset.id) || null}, {handlesErrors: true});
            if (version !== lookupVersion || bill() !== waybill || preview.open) return;
            platformTip('');
            showOrder(names.kye, order, true);
        } catch (err) {
            if (version === lookupVersion) platformTip(err.message || '跨越查单失败，请稍后重试或手工登记。');
        } finally {
            if (version === lookupVersion) lookup.disabled = false;
        }
    };
    form.elements.waybill.addEventListener('keydown', event => {
        if (event.key !== 'Enter' || event.isComposing) return;
        event.preventDefault();
        if (/^KY\d+$/.test(bill()) || form.elements.carrier.value.includes('跨越')) lookup.click();
    });
    preview.addEventListener('close', details.clear);

    function showOrder(carrier, order, fromApi = false, selected = null) {
        const previous = form.elements.waybill.value.trim().toUpperCase();
        if (previous && previous !== order.waybill.toUpperCase()) {
            platformTip('所选订单与当前物流单号不同。请核对原单，确认需要更换时先清空物流单号和原运费。');
            return;
        }
        byId('kyeDetails').hidden = !fromApi;
        if (fromApi) details.show(order);
        byId('applyPlatform').hidden = fromApi && order.sandbox;
        const fields = byId('platformFields');
        fields.replaceChildren();
        byId('platformTitle').textContent = carrier + ' · 核对订单信息';
        const items = [];
        const display = (key, value) => key === 'signed' ? (value === '1' ? '已签收' : '未签收') : value || '—';
        const targetFields = [];
        function add(key, label, value, input) {
            if (!value || typeof value !== 'string') return;
            const tr = fields.insertRow();
            const check = document.createElement('input');
            check.className = 'form-check-input';
            check.type = 'checkbox';
            check.setAttribute('aria-label', '填入' + label);
            tr.insertCell().append(check);
            tr.insertCell().textContent = label;
            const before = tr.insertCell();
            const after = tr.insertCell();
            before.className = after.className = 'text-wrap text-break';
            after.textContent = display(key, value);
            const item = {check, value};
            items.push(item);
            const bind = element => {
                item.input = element;
                before.textContent = element ? display(key, element.value) : '未选择送货单';
                const identity = key === 'carrier' || key === 'waybill';
                check.disabled = identity || !element;
                check.checked = !!element && (identity || !element.value || element.value === value || key === 'signed');
            };
            bind(input);
            if (key === 'destination' || key === 'phone') targetFields.push({key, bind});
        }
        target.onchange = () => {
            for (const {key, bind} of targetFields) bind(target.value ? field(rows.rows[Number(target.value)], key) : null);
        };
        target.replaceChildren(new Option('保持原终点', ''));
        Array.from(rows.rows).forEach((line, index) => {
            const label = [field(line, 'number').value, field(line, 'customer').value,
                field(line, 'project_name').value].filter(Boolean).join(' · ');
            target.add(new Option((index + 1) + '. ' + (label || '手工行'), String(index)));
        });
        byId('destinationChoice').hidden = (!order.destination && !order.phone) || rows.rows.length < 2;
        add('carrier', '物流公司', carrier, form.elements.carrier);
        add('waybill', '物流单号', order.waybill, form.elements.waybill);
        add('origin', '起点', order.origin, form.elements.origin);
        add('destination', '终点', order.destination, rows.rows.length === 1 ? field(rows.rows[0], 'destination') : null);
        add('phone', '收货人电话', order.phone, rows.rows.length === 1 ? field(rows.rows[0], 'phone') : null);
        if (form.elements.freight) {
            const confirm = byId('confirmFreight');
            const amount = typeof order.freight === 'string' ? order.freight : '';
            byId('feeConfirmation').hidden = !amount || (fromApi && order.sandbox);
            confirm.checked = false;
            confirm.onchange = null;
            if (amount) {
                add('freight', fromApi ? '当前账单金额（元）' : '实际运费', amount, form.elements.freight);
                const money = items[items.length - 1].check;
                money.checked = false;
                money.disabled = true;
                confirm.onchange = () => { money.checked = confirm.checked; };
            }
        }
        if (order.signed === '1') add('signed', '物流签收', order.signed, form.elements.signed);
        if (order.signed_at) add('signed_at', '签收时间', order.signed_at.replace(' ', 'T'), form.elements.signed_at);
        byId('applyPlatform').onclick = () => {
            if (fromApi && (order.sandbox || (bill() && bill() !== order.waybill))) return;
            hllSelection = selected;
            for (const item of items) {
                if (!item.check.checked || !item.input) continue;
                item.input.value = item.value;
                if (item.input === form.elements.freight) importedBill = order.waybill.toUpperCase();
            }
            if (form.elements.signed.value !== '1') form.elements.signed_at.value = '';
            checkIdentity(true);
            preview.close();
            platformTip('请核对物流单号、地址及运费，确认后点击「保存发货信息」。');
        };
        byId('cancelPlatform').onclick = () => preview.close();
        preview.showModal();
    }

    form.elements.signed.onchange = () => {
        if (form.elements.signed.value !== '1') form.elements.signed_at.value = '';
    };
    byId('kyeBills')?.addEventListener('kye-bill-selected', event => {
        const {waybill, origin, destination, phone, sandbox} = event.detail;
        showOrder(names.kye, {waybill, origin, destination, phone, sandbox, tracking: [],
            warnings: ['账单选单仅带入运单号和寄收信息。请另行核对发货日期、签收和实际运费。']}, true);
    });
    const historyPicker = byId('historyPicker');
    let historyPage = 1;
    let historyVersion = 0;
    const historyStart = byId('historyStart');
    const historyEnd = byId('historyEnd');
    function resetHistory() {
        historyVersion++;
        historyPage = 1;
        byId('historyRows').replaceChildren();
        byId('historyPrev').disabled = byId('historyNext').disabled = true;
        byId('historyStatus').textContent = '每次最多查询七天，请点击查询。';
    }
    for (const date of [historyStart, historyEnd]) {
        date.addEventListener('input', resetHistory);
        date.addEventListener('change', resetHistory);
    }
    async function searchHistory(page) {
        const seq = ++historyVersion;
        const start = historyStart.value, end = historyEnd.value;
        const current = () => seq === historyVersion && historyPicker.open &&
            start === historyStart.value && end === historyEnd.value;
        const status = byId('historyStatus');
        const list = byId('historyRows');
        const prev = byId('historyPrev');
        const next = byId('historyNext');
        prev.disabled = next.disabled = true;
        list.replaceChildren();
        if (!start || !end) {
            status.textContent = '请选择完整的寄件日期范围';
            return;
        }
        if (start > end || Date.parse(end) - Date.parse(start) > 6 * 86400000) {
            status.textContent = start > end ? '寄件开始日期不能晚于结束日期' : '寄件日期含首尾最多七天';
            return;
        }
        status.textContent = '查询中…';
        try {
            const result = await WMS.api.post(byId('kyeHistory').dataset.url, {start, end, page}, {handlesErrors:true});
            if (!current()) return;
            historyPage = result.page;
            status.textContent = result.total ? '共 ' + result.total + ' 张 · 第 ' + page + ' / ' + result.total_pages + ' 页' : '暂无记录';
            prev.disabled = page <= 1;
            next.disabled = page >= result.total_pages;
            for (const item of result.rows) {
                const pick = document.createElement('button');
                pick.className = 'list-group-item list-group-item-action';
                pick.type = 'button';
                pick.textContent = [item.pickup,item.waybill,item.destination].filter(Boolean).join(' · ');
                pick.onclick = () => {
                    if (!current()) return;
                    historyPicker.close();
                    showOrder(names.kye, {...item,tracking:[],warnings:[],sandbox:result.sandbox},true);
                };
                list.append(pick);
            }
        } catch (error) {
            if (current()) status.textContent = error.message || '查询失败，可继续手工输入单号';
        }
    }
    byId('kyeHistory').onclick = () => historyPicker.showModal();
    byId('closeHistory').onclick = () => historyPicker.close();
    historyPicker.onclose = resetHistory;
    byId('historySearch').onclick = () => searchHistory(1);
    byId('historyPrev').onclick = () => searchHistory(historyPage-1);
    byId('historyNext').onclick = () => searchHistory(historyPage+1);

    const manualNoteNames = ['number','customer','contract_no','project_name','destination','phone'];
    const readDraftNotes = () => [...rows.rows].map(line => {
        const source = line.dataset.source || '';
        const keys = source ? ['number','destination','phone'] : manualNoteNames;
        return {source, returned:field(line,'returned').checked, day:field(line,'returned_on').value,
            ...Object.fromEntries(keys.map(key => [key,field(line,key).value]))};
    });
    function applyDraftNote(line, record) {
        for (const key of record.source ? ['destination','phone'] : manualNoteNames) {
            const input = field(line,key);
            if (key === 'phone' && !Object.hasOwn(record,key)) continue;
            if (!input.readOnly && !input.disabled) input.value = record[key] || '';
        }
        const returned = field(line,'returned');
        if (!returned.disabled) {
            returned.checked = record.returned === true;
            returned.dispatchEvent(new Event('change',{bubbles:true}));
        }
        const date = field(line,'returned_on');
        if (!date.disabled && (!record.day || /^\d{4}-\d{2}-\d{2}$/.test(record.day))) {
            if (date._flatpickr) date._flatpickr.setDate(record.day || '');
            else date.value = record.day || '';
        }
    }
    let sourceRestore = 0;
    let sourceRestorePending = false;
    async function recoverLinkedNotes(missing) {
        const sequenceId = ++sourceRestore;
        sourceRestorePending = true;
        const baseline = JSON.stringify(readDraftNotes());
        const banner = byId('shipmentError');
        const stillCurrent = () => form.isConnected && sequenceId === sourceRestore && JSON.stringify(readDraftNotes()) === baseline;
        try {
            banner.textContent = '正在核对草稿中的来源单据…';
            const matched = [];
            for (const record of missing.slice(0,10)) {
                if (!record.number || !/^\d+$/.test(String(record.source))) continue;
                try {
                    const params = new URLSearchParams({q:record.number,page:1,unlinked:0});
                    const result = await WMS.api.getRaw(form.dataset.sources + '?' + params);
                    if (!stillCurrent()) break;
                    const item = result?.status === 'success' && Array.isArray(result.data) &&
                        result.data.find(note => String(note.source_id) === record.source && note.number === record.number);
                    if (item) matched.push([item,record]);
                } catch (_) { if (!stillCurrent()) break; }
            }
            if (!stillCurrent()) {
                if (form.isConnected && sequenceId === sourceRestore) banner.textContent = '明细已继续编辑，未自动加入剩余来源，请核对后重新选择。';
                return;
            }
            const existing = new Set(readDraftNotes().map(row => row.source));
            const origin = form.elements.origin.value;
            for (const [item,record] of matched) {
                if (existing.has(record.source)) continue;
                applyDraftNote(appendNote(item),record);
                existing.add(record.source);
            }
            form.elements.origin.value = origin;
            banner.textContent = missing.some(record => !existing.has(record.source)) ?
                '部分来源未能核对，未恢复这些来源。请重新选择并核对后再保存。' : '';
            if (matched.length) WMS.activeDocumentDraft?.scheduleSave?.();
        } finally {
            if (sequenceId === sourceRestore) sourceRestorePending = false;
        }
    }
    WMS.DocumentDraft?.attach({
        form, bodyId:'noteRows', scope:'sales-shipment:' + (form.dataset.id || (form.dataset.hllId ? 'hll-' + form.dataset.hllId : form.dataset.kyeId ? 'kye-' + form.dataset.kyeId : 'new')),
        revision: form.dataset.hllVersion,
        dateFields:['shipped_on'],
        headerFilter: input => ['shipped_on','carrier','origin','waybill','payment','signed','signed_at','remark'].includes(input.name),
        // 单笔选单发生在表单打开后。恢复草稿须沿用当时的版本，不能把旧地址当作新手工录入。
        captureHeaderExtras: () => ({
            hllSelectedBill: hllSelection?.waybill || '',
            hllSelectedVersion: hllSelection?.version || ''
        }),
        restoreHeaderExtras: header => {
            hllSelection = header.hllSelectedBill && header.hllSelectedVersion
                ? {waybill:header.hllSelectedBill, version:header.hllSelectedVersion} : null;
        },
        captureRows: readDraftNotes,
        restoreRows: saved => {
            const original = [...rows.rows];
            const available = new Map(original.filter(row => row.dataset.source).map(row => [row.dataset.source,row]));
            const kept = [];
            const missingSource = [];
            for (const record of saved) {
                const line = record.source ? available.get(record.source) : appendNote();
                if (!line || kept.includes(line)) { missingSource.push(record); continue; }
                applyDraftNote(line,record);
                kept.push(line);
            }
            if (kept.length || !missingSource.length) {
                for (const line of original) {
                    if (!kept.includes(line)) removeNote(line);
                }
                for (const line of kept) rows.append(line);
                if (!kept.length) appendNote();
            }
            if (missingSource.length) recoverLinkedNotes(missingSource);
        }
    });

    const review = byId('hllReview');
    if (review) review.onclick = async () => {
        const error = byId('shipmentError');
        review.disabled = true;
        try {
            // 重新走选单入口，沿用权限、状态、价格开关、预填规则，不动已选送货单。
            const response = await WMS.api.getResponse(review.dataset.url, {cache:'no-store',handlesErrors:true});
            const page = new DOMParser().parseFromString(await response.text(), 'text/html');
            const latest = page.getElementById('shipmentForm');
            if (!form.isConnected || !latest?.dataset.hllVersion || latest.dataset.hllId !== form.dataset.hllId ||
                latest.elements.waybill.value !== form.elements.waybill.value ||
                page.getElementById('shipmentPlatforms')?.dataset.profile !== platforms.dataset.profile ||
                !!form.elements.freight !== !!latest.elements.freight) {
                error.textContent = '登录账号、价格设置或运单已变化，请重新打开企业运单核对。';
                return;
            }
            const summary = page.getElementById('enterpriseSummary').textContent;
            const fee = latest.elements.freight ? '　参考运费：' + (latest.elements.freight.value || '待核对') : '';
            if (!window.confirm(summary + '\n起点：' + latest.elements.origin.value + '　电话：' +
                (latest.dataset.phone || '待核对') + fee + '\n更新仍与原预填相同的资料，保留手工改动和送货单。请逐项核对后再保存。')) return;
            for (const name of ['origin', 'freight', 'shipped_on']) {
                const input = form.elements[name];
                if (!input) continue;
                const value = latest.elements[name].value;
                if (input.value === input.defaultValue) {
                    if (input._flatpickr) input._flatpickr.setDate(value);
                    else input.value = value;
                }
                input.defaultValue = value;
            }
            for (const key of ['destination','phone']) {
                const input = rows.rows.length && field(rows.rows[0], key);
                if (input && input.value === form.dataset[key]) input.value = latest.dataset[key];
                form.dataset[key] = latest.dataset[key];
            }
            byId('enterpriseSummary').textContent = summary;
            form.dataset.hllVersion = latest.dataset.hllVersion;
            review.hidden = true;
            error.textContent = '已更新平台参考资料，请核对实际运费、日期和每张送货单的地址、电话后保存。';
        } catch (err) {
            error.textContent = '未能更新，请回企业运单核对订单状态及已有发货记录。';
        } finally {
            review.disabled = false;
        }
    };

    form.onsubmit = async event => {
        event.preventDefault();
        const save = Array.from(form.elements).find(field => field.type === 'submit');
        if (!save || save.disabled || save.hidden) return;
        const error = byId('shipmentError');
        if (sourceRestorePending) {
            error.textContent = '正在核对草稿中的来源单据，请稍候再保存。';
            return;
        }
        error.textContent = '';
        if (!rows.rows.length) {
            error.textContent = '请选择送货单或添加手工行';
            return;
        }
        cancelLookup();
        pending = null;
        const data = {key: form.dataset.key, id: Number(form.dataset.id) || null,
            version: Number(form.dataset.version) || null, signed: form.elements.signed.value === '1'};
        for (const key of ['shipped_on', 'carrier', 'origin', 'waybill', 'payment', 'remark']) {
            data[key] = form.elements[key].value;
        }
        if (form.dataset.hllId) {
            data.hll_id = Number(form.dataset.hllId);
            data.hll_version = form.dataset.hllVersion;
        } else if (hllSelection && carrierKey(data.carrier) === names.hll && hllSelection.waybill === bill()) {
            data.hll_version = hllSelection.version;
        }
        if (form.dataset.kyeId) data.kye_id = Number(form.dataset.kyeId);
        data.signed_at = form.elements.signed_at?.value || null;
        if (checkIdentity()) {
            if (!changeMode.value) {
                error.textContent = '请选择更正原单号或更换运单。';
                changeMode.focus();
                return;
            }
            data.correct_waybill = changeMode.value === 'correct';
            const warning = data.correct_waybill ? '确认是同一票货物，仅补录或更正单号并保留签收及费用？' :
                '更换后会清除这条记录的原物流签收和实际运费。新票请保存后再核对，需保留原账请另行新增。确认更换？';
            const attachments = Number(form.dataset.attachments) ?
                '原有 ' + form.dataset.attachments + ' 份附件将转入历史回单。' : '';
            const proof = form.dataset.pendingOrder ?
                '请确认已从跨越核实客户订单号 ' + form.dataset.pendingOrder + ' 已生效，且单号与本票完全一致。未确定时请取消。\n' : '';
            data.confirm_change = window.confirm(proof + attachments + warning);
            if (!data.confirm_change) return;
        }
        if (form.elements.freight) data.freight = form.elements.freight.value || null;
        data.notes = Array.from(rows.rows, line => ({
            source_id: Number(line.dataset.source) || null, number: field(line, 'number').value,
            phone: field(line, 'phone').value, customer: field(line, 'customer').value, destination: field(line, 'destination').value,
            contract_no: line.dataset.source ? undefined : field(line, 'contract_no').value,
            project_name: line.dataset.source ? undefined : field(line, 'project_name').value,
            returned_on: field(line, 'returned_on').value || null
        }));
        save.disabled = true;
        try {
            const result = await WMS.api.post(form.dataset.save, data);
            if (window.WmsDocumentBrowse?.saved) return window.WmsDocumentBrowse.saved(result.url);
            window.location.assign(result.url + (window.self === window.top ? '' : '?embedded=1'));
        } catch (err) {
            error.textContent = err.message || '保存失败，请核对后重试';
            if (form.dataset.hllId && err.status === 409) review.hidden = false;
            save.disabled = false;
        }
    };
})();
