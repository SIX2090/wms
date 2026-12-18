/* Continuous document browsing. Existing forms retain their own save/post routines. */
(function () {
    'use strict';
    const path = location.pathname.replace(/\/$/, '');
    const params = new URLSearchParams(location.search);
    const routes = {
        other_in_order: 'in_order', other_out_order: 'out_order',
        inventory_check: 'check', production_requisition: 'requisition',
        'sales/quotes': 'sales_quote', 'sales/shipments': 'sales_shipment',
        'sales/returns': 'in_order', 'subcontract/issue': 'subcontract_issue',
        'subcontract/receive': 'subcontract_receive'
    };
    const match = path.match(/^\/(.+?)\/(add|new|\d+)(?:\/(?:edit|amend))?$/);
    if (!match) return;
    const key = routes[match[1]] || match[1];
    const extra = {
        sales_quote: '/sales/quotes', sales_shipment: '/sales/shipments',
        work_order: '/work_order', mrp: '/mrp'
    };
    const root = extra[key] || '/' + key;
    const config = WMS_ACTION_MODULES[key];
    if (!extra[key] && !config?.navigator) return;
    const mod = Object.assign({key, navigator:true, listUrl:root, detailUrl:root + '/{id}'}, config);
    const current = /^\d+$/.test(match[2]) ? match[2] :
        ((/^(other_)?(in|out)_order$/.test(match[1]) || match[1] === 'sales/returns') && /^\d+$/.test(params.get('order_id')) ? params.get('order_id') : null);
    const movement = key === 'in_order' || key === 'out_order';
    const warehouseField = key === 'transfer' ? 'from_warehouse' :
        key === 'work_order' ? 'issue_warehouse_id' : 'warehouse_id';
    const whParam = key === 'transfer' ? 'from_warehouse' : 'warehouse_id';
    const whField = () => document.querySelector(key === 'opening_stock' ?
        '#headerWarehouse' : 'select[name="' + warehouseField + '"]');
    const scopeWarehouse = () => (!current && whField()?.value) || params.get('nav_wh') || params.get(whParam);
    const filters = new Set(['status','warehouse_id','warehouse','warehouse_code','type','business_type',
        'date_start','date_end','sort','order','search','q','contract_no','project_name','picker',
        'confirm_status','supplier_id','supplier_name','customer_id','customer','department_id','employee_id',
        'salesperson_id','shipment_status','adjustment_type','deadline_start','deadline_end','receipt',
        'source_id','from_warehouse_id','to_warehouse_id','material_id','category_id','overdue','order_id',
        'view','zero_issue','pending_fee','start_date','end_date','product_id','source_type','purchase_order_id','subcontract_order_id']);
    const lists = new Set([root, mod.listUrl, ...(mod.listAliases || [])]);
    if (movement) lists.add('/other_' + key);
    if (key === 'opening_stock') lists.add('/opening_stock/list');
    function listAddress(raw) {
        if (!raw) return null;
        try {
            const url = new URL(raw, location.origin);
            if (url.origin !== location.origin || !lists.has(url.pathname)) return null;
            const dest = new URL(url.pathname, location.origin);
            for (const [name,value] of url.searchParams) {
                if (filters.has(name) || name === 'page' || name === 'per_page') dest.searchParams.set(name,value);
            }
            return dest;
        } catch (_) { return null; }
    }
    function sourceList() {
        if (!current || params.get('nav_new')) return null;
        const trail = history.state?.wmsReturn?.trail || [];
        return listAddress(params.get('from_list')) || listAddress(trail[trail.length - 1]) ||
            listAddress(document.referrer);
    }
    function business() {
        if (match[1] === 'sales/returns') return '销售退货入库';
        if (match[1] === 'other_in_order') return '其他入库';
        if (match[1] === 'other_out_order') return '其他出库';
        return getDocumentBusinessType(mod);
    }
    function query(search, page) {
        const source = sourceList();
        const args = source ? new URLSearchParams(source.search) : new URLSearchParams();
        args.delete('page');
        args.delete('per_page');
        if (source) {
            args.set('nav_list','1');
            if (source.pathname === '/other_' + key) args.set('type', key === 'in_order' ? 'other_in' : 'other_out');
        } else {
            args.set('nav_scope','1');
            if (movement && business()) args.set('business_type',business());
            const wh = scopeWarehouse();
            if (wh) args.set(whParam,wh);
        }
        if (current) args.set('current_id',current);
        if (search === undefined) args.set('nav_only','1');
        if (search || (search === undefined && params.get('nav_q'))) args.set('nav_q',search || params.get('nav_q'));
        if (page > 1) args.set('nav_page',page);
        return '/api/document_navigation/' + key + '?' + args;
    }

    let edited = false, pending = false, turning = false, generation = 0;
    const controls = {};
    function changed(event) {
        const field = event.target;
        if (!field.matches?.('input,select,textarea,[contenteditable=true]') ||
            field.closest('#cbDocumentSearchModal,.wms-turn-dialog,.cb-doc-nav,form[method=get]') ||
            field.matches('[type=hidden],[readonly],[disabled]')) return;
        if ((event.isTrusted || field._flatpickr) && (field.form ||
            !field.matches('[type=checkbox],[type=radio]'))) edited = true;
        if (!current && field === whField()) refresh();
    }
    function dirty() {
        return edited || window.WMS?.activeDocumentDraft?.isDirty?.();
    }
    function discard() {
        window.WMS?.activeDocumentDraft?.clear?.();
        edited = false;
    }
    function confirmLeave(continueTo) {
        if (!dirty()) { continueTo(); return; }
        if (document.querySelector('.wms-turn-dialog') || pending) return;
        const dialog = document.createElement('dialog');
        dialog.className = 'wms-turn-dialog';
        dialog.innerHTML = '<h5>当前单据有未保存的修改</h5><p>放弃修改后，本次输入将丢失。</p>' +
            '<div><button class="btn btn-light" value="stay">继续编辑</button>' +
            '<button class="btn btn-outline-danger" value="discard">放弃修改</button></div>';
        const save = document.querySelector('[data-wms-save-complete]:not([disabled])');
        if (movement && save && typeof window.submitForm === 'function') {
            dialog.querySelector('p').textContent += '保存后将完成单据并更新库存。';
            dialog.querySelector('div').insertAdjacentHTML('beforeend',
                '<button class="btn btn-primary" value="save">保存后继续</button>');
        }
        dialog.addEventListener('close', () => dialog.remove());
        dialog.addEventListener('click', async event => {
            const choice = event.target.closest('button')?.value;
            if (!choice) return;
            dialog.close();
            if (choice === 'discard') { discard(); continueTo(); }
            if (choice === 'save') {
                pending = true;
                try {
                    await window.submitForm(false, true, undefined, () => {
                        edited = false;
                        continueTo();
                    });
                } finally { pending = false; }
            }
        });
        document.body.appendChild(dialog);
        dialog.showModal();
    }
    function move(url) {
        if (turning) return;
        confirmLeave(() => {
            turning = true;
            const target = preserveEmbeddedUrl(url);
            window.WmsDocumentReturn?.switching(target);
            location.replace(target);
        });
    }
    function blankAddress() {
        const candidate = params.get('nav_new');
        if (!candidate) return '';
        const paths = [mod.addUrl, '/work_order/add', '/sales/quotes/new', '/sales/shipments/new']
            .filter(value => value?.startsWith(root + '/'));
        if (movement) paths.push('/other_' + key + '/add');
        if (key === 'in_order') paths.push('/sales/returns/new');
        if (!paths.includes(candidate)) return '';
        const url = new URL(candidate, location.origin);
        const kind = params.get('nav_type');
        if (movement && ['purchase_in','product','product_in','other_in','sales_return','requisition',
            'sale','sales','other_out','purchase_return','return_out'].includes(kind)) url.searchParams.set('type',kind);
        if (params.get('nav_wh')) url.searchParams.set(whParam,params.get('nav_wh'));
        return url.pathname + url.search;
    }
    function open(id, row, search) {
        const target = new URL(getDocumentDetailUrl(mod,id,row),location.origin);
        if (target.origin !== location.origin || target.pathname !== root + '/' + Number(id)) return;
        if (key === 'subcontract_issue' || key === 'subcontract_receive') target.searchParams.set('full','1');
        const source = sourceList();
        if (source) target.searchParams.set('from_list',source.pathname + source.search);
        const wh = scopeWarehouse();
        if (wh) target.searchParams.set('nav_wh',wh);
        const blank = !current && !source ? path : blankAddress().split('?')[0];
        if (blank) {
            target.searchParams.set('nav_new',blank);
            const type = !current ? params.get('type') : params.get('nav_type');
            if (type) target.searchParams.set('nav_type',type);
        }
        const keyword = search === undefined ? params.get('nav_q') : search;
        if (keyword) target.searchParams.set('nav_q',keyword);
        move(target.pathname + target.search);
    }
    function destination(data, which) {
        if (current && !data.current_id) return null;
        if (!current && !data.total) return null;
        const id = data[which + '_id'];
        if (!current && which === 'prev') return data.last_id;
        if (!current && which === 'next') return null;
        if (current && which === 'next' && !id && blankAddress()) return 'new';
        return id && String(id) !== current ? id : null;
    }
    async function refresh(which) {
        const ticket = ++generation;
        const requestUrl = query();
        const label = document.getElementById('wmsTurnPosition');
        if (!label || turning || pending) return;
        try {
            const data = await WMS.api.getRaw(requestUrl, {headers:{Accept:'application/json'}});
            if (ticket !== generation || query() !== requestUrl) return;
            if (data.status !== 'success') throw new Error(data.msg || '查询失败');
            for (const [name,btn] of Object.entries(controls)) btn.disabled = !destination(data,name);
            label.textContent = current ? (data.position ? '第 ' + data.position + ' / ' + data.total + ' 张' :
                '已不在当前范围，请返回列表') : (data.total ? '共 ' + data.total + ' 张' : '暂无单据');
            if (params.get('nav_q')) label.textContent += ' · ' + params.get('nav_q');
            if (!which) return;
            const id = destination(data, which);
            if (id === 'new') move(blankAddress());
            else if (id) open(id);
            else showToast(label.textContent, 'info');
        } catch (error) {
            if (ticket !== generation) return;
            label.textContent = '翻单不可用';
            if (which) showToast(error.message || '查询失败', 'warning');
        }
    }

    function mount() {
        const area = document.querySelector('.embedded-content') || document.querySelector('.main-content');
        if (!area || document.getElementById('wmsTurnPosition')) return;
        const other = document.querySelector('.other-order-navigation');
        const opening = document.querySelector('button[onclick*="navigateOpeningDoc"]')?.parentElement;
        let bar = document.querySelector('#cbGlobalActionBar .cb-doc-nav');
        if (!bar) {
            bar = document.createElement('div');
            bar.className = 'cb-doc-nav wms-turn-bar no-print';
            if (other) other.replaceWith(bar);
            else if (opening) opening.replaceChildren(bar);
            else area.prepend(bar);
        }
        const label = document.createElement('span');
        label.id = 'wmsTurnPosition';
        label.setAttribute('aria-live','polite');
        label.className = 'small text-muted';
        bar.replaceChildren(label);
        bar.setAttribute('aria-label','单据导航');
        for (const [name,text,icon] of [['search','查找单据','search'],['first','首张','chevron-bar-left'],
            ['prev','上一张','chevron-left'],['next','下一张','chevron-right'],['last','末张','chevron-bar-right']]) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'btn btn-sm btn-outline-secondary cb-doc-nav-btn';
            btn.dataset.turn = name;
            btn.title = text;
            btn.innerHTML = '<i class="bi bi-' + icon + '"></i> ' + text;
            if (name === 'search') btn.addEventListener('click', () => showDocumentSearchModal(mod));
            else {
                controls[name] = btn;
                btn.addEventListener('click', () => refresh(name));
            }
            bar.appendChild(btn);
        }
        if (params.get('nav_q')) {
            const reset = document.createElement('button');
            reset.type = 'button';
            reset.className = 'btn btn-sm btn-link';
            reset.textContent = '清除查找';
            reset.addEventListener('click', () => {
                const target = new URL(location.href);
                target.searchParams.delete('nav_q');
                move(target.pathname + target.search);
            });
            bar.appendChild(reset);
        }
        const warehouse = whField();
        const preferred = params.get(whParam);
        if (!current && warehouse && preferred && warehouse.value !== preferred &&
            !warehouse.disabled && !dirty() && !params.has('source_purchase_order_id') &&
            !params.has('source_sales_order_id') && !params.has('order_id') &&
            Array.from(warehouse.options).some(item => item.value === preferred && !item.disabled)) {
            warehouse.value = preferred;
            warehouse.dispatchEvent(new Event('change', {bubbles:true}));
        }
        document.addEventListener('input',changed,true);
        document.addEventListener('change',changed,true);
        document.addEventListener('click', event => {
            if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey ||
                !event.target.closest('a[data-wms-back]') || !dirty()) return;
            const link = event.target.closest('a[data-wms-back]');
            event.preventDefault();
            event.stopImmediatePropagation();
            confirmLeave(() => link.click());
        },true);
        refresh();
    }

    window.WmsDocumentBrowse = {key, query, open};
    if (document.readyState === 'complete') mount();
    else window.addEventListener('load', mount, {once:true});
})();
