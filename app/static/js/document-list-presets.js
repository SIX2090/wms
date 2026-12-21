(function(root) {
    'use strict';
    // Save the filters already applied to an authorised list, not draft values.
    const omitted = new Set(['page','embedded','mobile','csrf_token','token','password','next','mode','detail_id']);
    const structural = ['type','scope','embedded','mobile'];
    const keyPrefix = 'wms:document-query:v1:';
    function scopeKey(actor,role,path,params) {
        if (!actor || !role || !/^\/[a-z0-9_/-]+$/i.test(path)) return '';
        return keyPrefix + JSON.stringify([actor,role,path,params.get('type') || '',params.get('scope') || '']);
    }
    function clean(entries, names) {
        return Array.from(entries).filter(pair => Array.isArray(pair) && pair.length === 2 &&
            names.has(pair[0]) && !omitted.has(pair[0]) && /^[a-z0-9_]{1,45}$/i.test(pair[0]) &&
            typeof pair[1] === 'string' && pair[1].length <= 300 && pair[1].trim() !== '').slice(0,60);
    }
    function queryUrl(current,pairs,names) {
        const url = new URL(current);
        const context = structural.map(name => [name,url.searchParams.get(name)]);
        url.search = '';
        clean(pairs,names).forEach(([name,value]) => {
            if (!structural.includes(name)) url.searchParams.append(name,value);
        });
        context.forEach(([name,value]) => { if (value !== null) url.searchParams.set(name,value); });
        return url.pathname + url.search;
    }
    function mount(form) {
        const doc = form.ownerDocument;
        const actor = doc.querySelector('meta[name=wms-preference-actor]');
        const current = new URL(root.location.href);
        const action = new URL(form.getAttribute('action') || current.pathname,current);
        const id = scopeKey(actor?.content,actor?.dataset.role,action.pathname,current.searchParams);
        if (!id || action.origin !== current.origin || form.method.toLowerCase() !== 'get') return;
        const names = new Set(Array.from(form.elements).filter(el => !el.disabled && el.name).map(el => el.name));
        names.add('sort');
        names.add('order');
        const block = doc.createElement('details');
        block.className = 'wms-query-presets col-12';
        const title = doc.createElement('summary');
        title.textContent = '常用查询';
        const content = doc.createElement('div');
        content.className = 'd-flex flex-wrap align-items-center gap-2 py-2';
        const select = doc.createElement('select');
        select.className = 'form-select form-select-sm w-auto';
        select.setAttribute('aria-label','常用查询方案');
        const hint = doc.createElement('span');
        hint.setAttribute('role','status');
        hint.className = 'small text-muted';
        const button = (label,action) => {
            const btn = doc.createElement('button');
            btn.type = 'button';
            btn.className = 'btn btn-sm btn-outline-secondary';
            btn.textContent = label;
            btn.addEventListener('click',action);
            return btn;
        };
        function stored() {
            try {
                const result = JSON.parse(root.localStorage.getItem(id) || '[]');
                return Array.isArray(result) ? result.filter(item => typeof item?.name === 'string' &&
                    item.name.length <= 36 && Array.isArray(item.pairs)).slice(0,8) : [];
            } catch (_) { return []; }
        }
        function write(items) {
            try {
                root.localStorage.setItem(id,JSON.stringify(items));
                return true;
            } catch (_) { hint.textContent = '浏览器不能保存查询方案。'; return false; }
        }
        const apply = button('应用',() => {
            const item = stored()[Number(select.value)];
            if (!item || select.value === '') return;
            root.location.assign(queryUrl(current,item.pairs,names));
        });
        const save = button('保存当前查询',() => {
            const previous = stored();
            const name = root.prompt('为已经应用的查询条件命名（最多 36 字）：')?.trim();
            if (!name || name.length > 36) return;
            const existing = previous.findIndex(item => item.name === name);
            if (existing < 0 && previous.length >= 8) { hint.textContent = '最多 8 个方案，请先删除一个。'; return; }
            if (existing >= 0 && !root.confirm('用当前条件替换同名查询方案？')) return;
            const replacement = {name, pairs:clean(current.searchParams,names)};
            if (existing >= 0) previous[existing] = replacement;
            else previous.push(replacement);
            if (write(previous)) { render(); select.value = String(existing >= 0 ? existing : previous.length-1); hint.textContent = '已保存。'; }
        });
        const remove = button('删除方案',() => {
            const previous = stored();
            const index = Number(select.value);
            if (select.value === '' || !previous[index] || !root.confirm('删除此本地查询方案？')) return;
            previous.splice(index,1);
            if (write(previous)) { render(); hint.textContent = '已删除。'; }
        });
        const clear = button('清空条件',() => root.location.assign(queryUrl(current,[],names)));
        function render() {
            const empty = doc.createElement('option');
            empty.value = '';
            empty.textContent = '选择个人查询方案';
            select.replaceChildren(empty,...stored().map((item,index) => {
                const opt = doc.createElement('option');
                opt.value = String(index); opt.textContent = item.name;
                return opt;
            }));
        }
        render();
        content.append(select,apply,save,remove,clear,hint);
        block.append(title,content);
        form.append(block);
    }
    if (typeof module !== 'undefined') module.exports = {scopeKey,clean,queryUrl};
    if (root.document) root.document.addEventListener('DOMContentLoaded',() =>
        root.document.querySelectorAll('form[data-wms-query-presets]').forEach(mount),{once:true});
})(typeof window !== 'undefined' ? window : globalThis);
