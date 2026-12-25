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
    function choose(row) {
        const [person, phone, address] = inputs(side);
        const company = fields.customer;
        if (side === 'receive' && company.readOnly && row.company && row.company !== company.value) {
            status.textContent = '该地址的公司与已选送货单不一致，请核对后重新选择。';
            return;
        }
        if ([person, phone, address].some(el => el.value) && !window.confirm('用所选地址替换当前联系人、电话和地址？')) return;
        person.value = row.person;
        phone.value = row.phone;
        address.value = row.address;
        if (side === 'receive' && !company.readOnly) company.value = row.company;
        if (side === 'send') {
            fields.contact_name.value = fields.contact_phone.value = '';
            fields.contact_name.dispatchEvent(new Event('input',{bubbles:true}));
        }
        address.dispatchEvent(new Event('input',{bubbles:true}));
        book.close();
    }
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
