(() => {
    'use strict';
    const book = document.getElementById('addressBook');
    if (!book) return;
    const form = document.getElementById('kyeBooking');
    const fields = form.elements;
    const request = body => WMS.api.post(form.dataset.addresses, body, {handlesErrors:true});
    const find = selector => book.querySelector(selector);
    const status = find('[role=status]');
    const list = find('[data-rows]');
    const nav = find('nav');
    const source = find('select');
    const search = find('input');
    let side, version = 0;
    function inputs(name) {
        return name === 'send' ? [fields.sender, fields.sender_phone, fields.origin] :
            [fields.recipient, fields.phone, fields.destination];
    }
    function choose(row, dialog = book) {
        const [person, phone, address] = inputs(side);
        const company = fields.customer;
        if (side === 'receive' && company.readOnly && row.company && row.company !== company.value) {
            (dialog === paste ? message : status).textContent = '该地址的公司与已选送货单不一致，请核对后重新选择。';
            return;
        }
        const replace = [person, phone, address].some(el => el.value) ||
            (side === 'send' && (fields.contact_name.value || fields.contact_phone.value)) ||
            (side === 'receive' && !company.readOnly && company.value);
        if (replace && !window.confirm(side === 'send' ?
            '替换寄件信息并清空原取货联系人及电话？' : '替换收件信息？请核对收货公司及送货单。')) return;
        person.value = row.person;
        phone.value = row.phone;
        address.value = row.address;
        if (side === 'receive' && !company.readOnly) company.value = row.company;
        if (side === 'send') {
            fields.contact_name.value = fields.contact_phone.value = '';
            fields.contact_name.dispatchEvent(new Event('input',{bubbles:true}));
        }
        address.dispatchEvent(new Event('input',{bubbles:true}));
        dialog.close();
    }
    const paste = document.getElementById('pasteAddress');
    const preview = paste.querySelector('form');
    const p = preview.elements;
    const message = paste.querySelector('[role=status]');
    for (const button of form.querySelectorAll('[data-paste]')) {
        button.onclick = () => {
            side = button.dataset.paste;
            preview.reset();
            paste.querySelector('h3').textContent = side === 'send' ? '粘贴寄件信息' : '粘贴收件信息';
            message.textContent = '只在本页拆分文字，请核对后再填入。';
            paste.showModal();
        };
    }
    paste.querySelector('[data-close]').onclick = () => paste.close();
    paste.onclose = () => preview.reset();
    p.raw.oninput = () => {
        const row = window.kyeInput.parse(p.raw.value);
        p.company.value = row?.company || '';
        p.person.value = row?.person || '';
        p.tel.value = row?.phone || '';
        p.address.value = row?.address || '';
        message.textContent = row?.person ? '请核对姓名、电话、公司和详细地址，补全缺项。' :
            '姓名或电话可能有歧义，请核对原文并手动补齐。';
    };
    preview.onsubmit = event => {
        event.preventDefault();
        const person = p.person.value.trim(), phone = p.tel.value.replace(/\s/g, ''), address = p.address.value.trim();
        if (!person || !address || address.length > 200 || !/^(1[3-9]\d{9}|0\d{2,3}-?\d{7,8}(-\d{1,6})?)$/.test(phone)) {
            message.textContent = '请核对姓名、手机或带区号的座机、详细地址（最多 200 字）。';
            return;
        }
        const company = p.company.value.trim();
        const full = company && !address.includes(company) ? address + ' ' + company : address;
        if (full.length > 200) {
            message.textContent = '地址和公司合计不能超过 200 字';
            return;
        }
        choose({person, phone, address:full, company}, paste);
    };
    function button(label, action, style) {
        const el = document.createElement('button');
        el.type = 'button';
        el.className = 'btn btn-sm text-nowrap ' + style;
        el.textContent = label;
        el.onclick = action;
        return el;
    }
    async function load(page = 1) {
        const current = ++version;
        list.replaceChildren();
        nav.hidden = true;
        status.textContent = '正在查询…';
        try {
            const data = await request({action:source.value, side, page, q:search.value.trim()});
            if (current !== version) return;
            if (!Array.isArray(data?.rows)) throw new Error('地址查询结果不完整，请重新查询。');
            status.textContent = data.total ? '共 ' + data.total + ' 条　' + data.page + ' / ' + data.total_pages :
                source.value === 'list' ? '暂无匹配地址，可切换到历史寄件，或填好后点「存为常用」。' : '暂无匹配的历史地址';
            for (const row of data.rows) {
                const line = document.createElement('div');
                line.className = 'd-flex align-items-center gap-2 py-2 border-bottom';
                const text = document.createElement('div');
                text.className = 'me-auto text-break';
                text.textContent = [row.person, row.phone, row.company, row.address].filter(Boolean).join('　');
                line.append(text, button('选用', () => choose(row), 'btn-outline-primary'));
                if (row.id) line.append(button('移除', async () => {
                    if (!window.confirm('从常用地址移除这条记录？历史运单保留。')) return;
                    try {
                        await request({action:'remove',side,id:row.id});
                        if (current === version) load(data.rows.length === 1 && page > 1 ? page - 1 : page);
                    } catch (err) {
                        if (current === version) status.textContent = err.message || '移除失败，请刷新核对';
                    }
                }, 'btn-outline-danger'));
                list.append(line);
            }
            nav.hidden = data.total_pages < 2;
            find('[data-prev]').disabled = page <= 1;
            find('[data-next]').disabled = page >= data.total_pages;
            find('[data-prev]').onclick = () => load(page - 1);
            find('[data-next]').onclick = () => load(page + 1);
        } catch (err) {
            if (current === version) status.textContent = err.message || '地址查询失败';
        }
    }
    find('form').onsubmit = e => { e.preventDefault(); load(); };
    source.onchange = () => load();
    search.oninput = () => { version++; list.replaceChildren(); nav.hidden = true; status.textContent = '请点击查询'; };
    find('.btn-close').onclick = () => book.close();
    book.onclose = () => { version++; list.replaceChildren(); };
    for (const open of form.querySelectorAll('[data-book]')) {
        open.onclick = () => {
            side = open.dataset.book;
            find('h3').textContent = side === 'send' ? '寄方地址簿' : '收方地址簿';
            source.value = 'list';
            search.value = '';
            book.showModal();
            load();
        };
    }
    for (const save of form.querySelectorAll('[data-save-address]')) {
        save.onclick = async () => {
            const name = save.dataset.saveAddress;
            const note = form.querySelector('[data-saved="' + name + '"]');
            const [person, phone, address] = inputs(name);
            if (![person, phone, address].every(el => el.reportValidity())) return;
            save.disabled = true;
            try {
                const result = await request({action:'save', side:name, person:person.value, phone:phone.value,
                    address:address.value, company:name === 'receive' ? fields.customer.value : ''});
                if (!result?.saved) throw new Error('保存结果待核对，请打开地址簿查看。');
                note.textContent = '已保存到我的常用地址';
            } catch (err) {
                note.textContent = err.message || '地址保存失败';
            } finally {
                save.disabled = false;
            }
        };
    }
})();
