(() => {
    'use strict';
    const form = document.getElementById('kyeBooking');
    const f = form.elements;
    const review = document.getElementById('reviewBooking');
    const notice = review.querySelector('[role=alert]');
    const send = review.querySelector('[data-send]');
    const back = review.querySelector('[data-back]');
    const confirm = document.getElementById('confirmBooking');
    const existing = form.dataset.existing === '1';
    let sources = [], pending, busy = false, dirty = false;
    form.oninput = form.onchange = () => {
        dirty = true;
        if (!busy && review.open) {
            pending = null;
            confirm.checked = false;
            send.disabled = true;
            notice.textContent = '寄件资料已改变，请返回重新核对。';
        }
    };
    window.WmsLookupGuard = {dirty:()=>dirty, busy:()=>busy};
    (window.WmsSheet?.events(window) || window).addEventListener('beforeunload', event => {
        if (dirty) { event.preventDefault(); event.returnValue = ''; }
    });
    if (!existing) {
        const info = document.getElementById('sourceInfo');
        const resetText = info.textContent;
        const clear = document.getElementById('clearSource');
        const split = document.getElementById('splitPanel');
        const hint = document.getElementById('contactHint');
        let manual, linked;
        const fields = ['customer','sender','sender_phone','origin','contact_name','contact_phone',
            'recipient','phone','destination','receipt_count'];
        const capture = () => Object.fromEntries(fields.map(k => [k,f[k].value]));
        const restore = values => {
            for (const k of fields) f[k].value = values[k];
            f.contact_name.required = f.contact_phone.required = !!(values.contact_name || values.contact_phone);
        };
        const allowReset = () => !linked || fields.every(k => f[k].value === linked[k]) ||
            window.confirm('将丢弃关联后修改的寄收资料及回单张数，恢复关联前的整组信息。继续吗？');
        window.initShipmentSources(() => [], notes => {
            const first = notes[0];
            if (!first.customer || notes.some(n => n.customer !== first.customer)) {
                document.getElementById('noteCount').textContent = '请选择同一客户的送货单';
                return false;
            }
            if (!allowReset()) return false;
            if (!sources.length) manual = capture();
            else restore(manual);
            if (manual.customer && manual.customer !== first.customer) {
                f.recipient.value = f.phone.value = f.destination.value = '';
            }
            sources = notes.map(({source_id, number}) => ({source_id, number}));
            f.customer.value = first.customer;
            f.customer.readOnly = true;
            f.origin.value = manual.origin || (notes.every(n => n.origin === first.origin) ? first.origin : '');
            if (f.destination.value && first.destination && f.destination.value !== first.destination) {
                hint.textContent = '保留已填收货地址，请与客户档案核对。';
            } else hint.textContent = '';
            f.destination.value = f.destination.value || first.destination || '';
            f.receipt_count.value = notes.length;
            linked = capture();
            if (first.contact_hint || first.destination) {
                hint.textContent += '客户档案参考 · ' + [first.contact_hint, first.destination].filter(Boolean).join(' · ');
            }
            info.textContent = notes.map(n => n.number).join('、');
            clear.hidden = false;
            split.hidden = !notes.some(n => n.linked);
            f.split.required = !split.hidden;
            f.split.checked = false;
            dirty = true;
        });
        clear.onclick = () => {
            if (!allowReset()) return;
            restore(manual);
            linked = null;
            f.customer.readOnly = false;
            sources = [];
            dirty = true;
            f.split.checked = f.split.required = false;
            clear.hidden = split.hidden = true;
            hint.textContent = '';
            info.textContent = resetText;
        };
    }
    f.receipt.onchange = () => {
        f.receipt_count.disabled = form.querySelector('[data-requirements]').disabled = f.receipt.value === '20';
        f.provider.disabled = f.receipt.value !== '10';
    };
    f.receipt.onchange();
    const amount = f.insurance_value;
    f.insured.onchange = () => {
        amount.required = f.insured.checked;
        amount.disabled = !f.insured.checked;
        amount.setCustomValidity('');
        if (amount.disabled) amount.value = '';
        else amount.focus();
    };
    amount.oninput = () => amount.setCustomValidity('');
    const yuan = new Intl.NumberFormat('en-US', {
        useGrouping:false, minimumFractionDigits:2, maximumFractionDigits:2
    });
    for (const [name, phone] of [[f.order_name, f.order_mobile], [f.contact_name, f.contact_phone]]) {
        const check = () => { name.required = phone.required = !!(name.value.trim() || phone.value.trim()); };
        name.oninput = phone.oninput = check;
    }
    const choice = field => field.selectedOptions[0].textContent;
    const beijingTime = minutes => new Date(Date.now() + (480 + minutes) * 60000).toISOString().slice(0, 16);
    f.pickup.min = beijingTime(1);
    f.pickup.oninput = () => f.pickup.setCustomValidity('');
    for (const button of form.querySelectorAll('[data-after]')) {
        button.onclick = () => {
            f.pickup.value = beijingTime(Number(button.dataset.after));
            f.pickup.dispatchEvent(new Event('input', {bubbles:true}));
        };
    }
    const remark = f.driver_remark, hint = document.getElementById('remarkHint');
    remark.oninput = () => { hint.textContent = ''; };
    for (const button of form.querySelectorAll('[data-remark]')) {
        button.onclick = () => {
            const text = button.textContent.trim();
            if (remark.value.includes(text)) return;
            const value = [remark.value.trim(), text].filter(Boolean).join('，');
            if (value.length > remark.maxLength) {
                hint.textContent = '留言过长，请先精简。';
                return;
            }
            remark.value = value;
            remark.dispatchEvent(new Event('input', {bubbles:true}));
        };
    }
    const measure = document.getElementById('parcelMeasure');
    const rows = measure.querySelector('[data-parcels]');
    const total = measure.querySelector('[role=status]');
    function calculate() {
        total.textContent = '请填写每行的尺寸和件数。';
        if (!rows.children.length || rows.querySelector(':invalid')) return;
        const result = window.kyeInput.measure([...rows.children].map(row =>
            [...row.querySelectorAll('input')].map(input => input.valueAsNumber)));
        if (result.count > 3000 || result.volume > 99999999.99 || !result.volume) {
            total.textContent = '请核对总件数（最多 3000 件）和总体积（取两位后至少 0.01 m³）。';
            return;
        }
        total.textContent = '共 ' + result.count + ' 件，合计 ' + result.raw + ' m³，按两位小数填入 ' +
            result.volume.toFixed(2) + ' m³。';
        return result;
    }
    function addRow() {
        const row = measure.querySelector('template').content.firstElementChild.cloneNode(true);
        rows.append(row);
        row.querySelector('[data-remove]').onclick = () => {
            row.remove();
            if (!rows.children.length) addRow();
            calculate();
        };
        row.querySelector('input').focus();
        calculate();
    }
    document.getElementById('measureGoods').onclick = () => {
        measure.showModal();
        if (!rows.children.length) addRow();
    };
    measure.oninput = calculate;
    measure.querySelector('[data-add]').onclick = addRow;
    measure.querySelector('[data-close]').onclick = () => measure.close();
    measure.querySelector('form').onsubmit = event => {
        event.preventDefault();
        const result = calculate();
        if (!result) return;
        f.packages.value = result.count;
        f.volume.value = result.volume.toFixed(2);
        dirty = true;
        measure.close();
    };
    form.onsubmit = event => {
        event.preventDefault();
        if (busy || review.open) return;
        if (f.pickup.value <= beijingTime(0)) {
            f.pickup.setCustomValidity('请选择未来的货好时间');
            f.pickup.reportValidity();
            return;
        }
        const input = new FormData(form);
        const text = name => input.get(name).trim();
        pending = {
            version:Number(form.dataset.version), environment:form.dataset.env, account:form.dataset.account, confirm:true,
            sender:text('sender'), sender_phone:text('sender_phone'), recipient:text('recipient'),
            order_name:text('order_name'), order_mobile:text('order_mobile'),
            contact_name:text('contact_name'), contact_phone:text('contact_phone'),
            driver_remark:text('driver_remark'), provider:f.provider.value,
            pickup:text('pickup'), goods:text('goods'), packages:Number(input.get('packages')),
            service:Number(input.get('service')), weight:input.get('weight') || null,
            volume:input.get('volume') || null, receipt:Number(input.get('receipt')),
            receipt_count:Number(input.get('receipt_count') || 1), requirements:input.getAll('requirements')
        };
        let insurance = '未主动申报（可能收取基础保价费）';
        if (f.insured.checked) {
            const raw = text('insurance_value');
            const value = /^[0-9]+(?:\.[0-9]+)?$/.test(raw) ? yuan.format(raw) : '';
            if (!/^[0-9]{1,10}\.[0-9]{2}$/.test(value) || value === '0.00') {
                amount.setCustomValidity('请输入 0.01 至 9999999999.99 元的保价金额');
                amount.reportValidity();
                return;
            }
            Object.assign(pending, {insured:true, insurance_value:value});
            const rounding = /\.\d{3}/.test(raw) ? '原输入 ' + raw + ' 元，四舍五入后' : '';
            insurance = rounding + '申报金额 ' + value + ' 元（可能另收保价费）';
        }
        if (!existing) Object.assign(pending, {
            key:form.dataset.key, origin:text('origin'), destination:text('destination'), phone:text('phone'),
            customer:text('customer'), payment:text('payment'), sources, split:f.split.checked
        });
        review.querySelector('[data-summary]').textContent = [
            pending.order_name ? '下单人　' + pending.order_name + '　' + pending.order_mobile : '未另填下单人信息',
            '寄件　' + pending.sender + '　' + pending.sender_phone + '　' + text('origin'),
            '司机联系　' + (pending.contact_name ? pending.contact_name + '　' + pending.contact_phone : '寄件人'),
            pending.driver_remark && '司机留言　' + pending.driver_remark,
            '收件　' + pending.recipient + '　' + text('phone') + '　' + text('destination'),
            '客户　' + (text('customer') || '未填'),
            '货物　' + pending.goods + ' × ' + pending.packages + ' 件' +
                (pending.weight ? '　' + pending.weight + ' kg' : '') + (pending.volume ? '　' + pending.volume + ' m³' : ''),
            '取件　' + pending.pickup.replace('T',' ') + '　' + choice(f.service) + '　' + choice(f.payment),
            '物品保价　' + insurance,
            '回单　' + choice(f.receipt) + (pending.receipt === 20 ? '' : ' × ' + pending.receipt_count + ' 张　' +
                [...form.querySelectorAll('[name=requirements]:checked')].map(el => el.parentElement.textContent.trim()).join('、')),
            existing ? '关联原发货记录' : sources.length ? '送货单　' + sources.map(n => n.number).join('、') :
                '本次不关联送货单，只在查件中保存。',
            pending.receipt === 10 ? '回单提供方　' + choice(f.provider) : ''
        ].filter(Boolean).join('\n');
        confirm.checked = false;
        send.disabled = true;
        notice.textContent = '';
        review.showModal();
    };
    review.oncancel = e => { if (busy) e.preventDefault(); };
    back.onclick = () => review.close();
    confirm.onchange = () => { send.disabled = busy || !confirm.checked; };
    send.onclick = async () => {
        if (!confirm.checked || !pending || busy) return;
        busy = send.disabled = back.disabled = confirm.disabled = true;
        notice.textContent = '正在提交，请勿重复预约…';
        try {
            const result = await WMS.api.post(form.dataset.url, pending, {handlesErrors:true});
            if (!result?.url || !result.state) {
                notice.textContent = '预约结果不完整，请先到查件核对，不要重复提交。';
                busy = back.disabled = false;
                return;
            }
            dirty = false;
            busy = false;
            if (window.WmsWorkspace?.open(result.url,'replace')) return;
            window.location.assign(result.url);
        } catch (err) {
            notice.textContent = err.message || '请先到查件核对，勿重复预约。';
            busy = back.disabled = confirm.disabled = confirm.checked = false;
        }
    };
})();
