/* Continuous document browsing. Existing forms retain their own save/post routines. */
(function mountDocument() {
    'use strict';
    window.WmsMountDocument = mountDocument;
    const path = location.pathname.replace(/\/$/, '');
    const params = new URLSearchParams(location.search);
    // Historical sales-return review is a list on the same URL as the entry form.
    if (path === '/sales/returns/new' && params.get('review') === '1') return;
    const routes = {
        other_in_order: 'in_order', other_out_order: 'out_order',
        inventory_check: 'check', production_requisition: 'requisition',
        'sales/quotes': 'sales_quote', 'sales/shipments': 'sales_shipment',
        'sales/returns': 'in_order', 'subcontract/issue': 'subcontract_issue',
        'subcontract/receive': 'subcontract_receive'
    };
    const extra = {
        sales_quote: '/sales/quotes', sales_shipment: '/sales/shipments',
        work_order: '/work_order', mrp: '/mrp'
    };
    const subcontractEntry = /^\/(subcontract(?:[_/](?:issue|receive))?)$/.exec(path);
    // These two base paths open forms. The canonical /check and /requisition paths are lists.
    const legacyForm = /^\/(inventory_check|production_requisition)$/.exec(path);
    const match = (legacyForm ? [path,legacyForm[1],'add'] : null) ||
        (subcontractEntry && params.get('mode') === 'new' && document.querySelector('#wmsDocumentPage') ?
        [path,subcontractEntry[1],'new'] : null) || path.match(/^\/(.+?)\/(add|new|\d+)(?:\/edit)?$/);
    if (!match) {
        // Legacy pages without the workspace retain their standalone navigation.
        const list = path === '/opening_stock/list' ? 'opening_stock' : path.slice(1);
        const family = routes[list] || list;
        if (!window.WmsWorkspace && (extra[family] === path || WMS_ACTION_MODULES[family]?.navigator)) {
            document.addEventListener?.('click', event => {
                if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
                    event.shiftKey || event.altKey) return;
                const link = event.target.closest?.('a[href]');
                if (!link || link.hasAttribute('download') || link.closest('.sidebar')) return;
                const url = new URL(link.href, location.origin);
                const sheet = url.pathname.match(/^\/(.+?)\/(?:add|new|\d+(?:\/edit)?)$/);
                if (url.origin !== location.origin || !sheet || (routes[sheet[1]] || sheet[1]) !== family ||
                    url.searchParams.has('download') || url.searchParams.has('export') || url.searchParams.has('review')) return;
                if (link.hasAttribute('data-sheet-edit')) url.searchParams.set('mode', 'edit');
                event.preventDefault();
                location.assign(navigationUrl(url.pathname + url.search + url.hash));
            },true);
        }
        if (subcontractEntry) {
            const entry = document.querySelector('button[data-bs-target="#addModal"]');
            if (entry) {
                const url = path.replace('/subcontract/', '/subcontract_') + '?mode=new';
                entry.removeAttribute('data-bs-toggle');
                entry.removeAttribute('data-bs-target');
                entry.addEventListener('click', () => {
                    if (!window.WmsWorkspace?.open(url)) location.assign(navigationUrl(url));
                });
            }
        }
        return;
    }
    // A matching URL can instead serve a permission notice or a list.
    if (!document.querySelector('#wmsDocumentPage')) return;
    const key = routes[match[1]] || match[1];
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
        'date_start','date_end','sort','order','search','material_id','q','contract_no','project_name','picker','picker_exact',
        'confirm_status','supplier_id','supplier_name','customer_id','customer','department_id','employee_id',
        'salesperson_id','shipment_status','adjustment_type','deadline_start','deadline_end','receipt',
        'source_id','from_warehouse_id','to_warehouse_id','material_id','category_id','overdue','order_id',
        'view','zero_issue','pending_fee','start_date','end_date','product_id','source_type','purchase_order_id','subcontract_order_id']);
    if (key === 'sales_shipment') {
        filters.add('start');
        filters.add('end');
    }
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
            if (dest.pathname === '/in_order' && dest.searchParams.get('type') === 'product') {
                dest.searchParams.set('type','product_in');
            }
            return dest;
        } catch (_) { return null; }
    }
    function sourceList() {
        if (!current || params.get('nav_new')) return null;
        const trail = history.state?.wmsReturn?.trail || [];
        const caller = window.frameElement?.wmsReturnSource;
        const live = caller && window.WmsWorkspace?.documentId?.(caller.detail) === key + ':' + current;
        return (live && listAddress(caller.url)) || listAddress(params.get('from_list')) || listAddress(window.WmsWorkspace?.source?.()) ||
            listAddress(trail[trail.length - 1]) ||
            listAddress(document.referrer);
    }
    // When another filtered list activates an open document, update the turn
    // range without remounting the form or disturbing its edit baseline.
    function setListSource(origin) {
        const list = listAddress(origin);
        if (!current || !list || isBusy()) return;
        const source = list.pathname + list.search;
        if (params.get('from_list') === source && !params.has('nav_q')) return;
        const url = new URL(location.href);
        for (const name of ['nav_q','nav_wh','nav_type','nav_new']) {
            params.delete(name);
            url.searchParams.delete(name);
        }
        params.set('from_list',source);
        url.searchParams.set('from_list',source);
        history.replaceState(history.state,'',url.href);
        document.querySelector('[data-clear-document-search]')?.remove();
        window.WmsDocumentReturn?.changed?.();
        window.frameElement?.dispatchEvent(new Event('wms:sheet-changed'));
        refresh();
    }
    function business() {
        if (match[1] === 'sales/returns' || document.querySelector('#addForm[data-return-add]')) return '销售退货入库';
        if (match[1] === 'other_in_order') return '其他入库';
        if (match[1] === 'other_out_order') return '其他出库';
        return getDocumentBusinessType(mod);
    }
    function lookup() {
        const source = sourceList();
        if (source) return source.pathname + source.search;
        if (!movement) return root;
        const type = {'采购入库':'purchase_in','产品入库':'product_in','销售退货入库':'sales_return',
            '其他入库':'other_in','领料单':'requisition','其他出库':'other_out','销售出库':'sale','采购退货出库':'purchase_return'};
        return root + '?type=' + (type[business()] || (key === 'in_order' ? 'purchase_in' : 'requisition'));
    }
    function scopeWarehouseValue() {
        const source = sourceList();
        return source?.searchParams.get(whParam) || scopeWarehouse();
    }
    function searchScopeInfo(broadened) {
        const source = sourceList();
        const typeName = movement ? (business() || (key === 'in_order' ? '入库单' : '出库单')) : '';
        const wh = scopeWarehouseValue();
        const whText = wh ? '当前所选仓库' : (current ? '当前单据所属仓库' : '当前授权仓库');
        const broadParts = [typeName, whText, '全部日期（不突破仓库与权限）'].filter(Boolean);
        const broadLabel = '当前查找范围：' + broadParts.join(' · ');
        if (!source) {
            return { hasListFilters: false, hasDateFilter: false, broadened: false, label: broadLabel, broadLabel };
        }
        const sp = source.searchParams;
        const dateStart = sp.get('date_start') || sp.get('start_date') || sp.get('start') || sp.get('deadline_start') || '';
        const dateEnd = sp.get('date_end') || sp.get('end_date') || sp.get('end') || sp.get('deadline_end') || '';
        const hasDateFilter = !!(dateStart || dateEnd);
        const parts = [];
        if (dateStart && dateEnd) parts.push('日期：' + (dateStart === dateEnd ? dateStart : dateStart + ' 至 ' + dateEnd));
        else if (dateStart) parts.push('日期：' + dateStart + ' 起');
        else if (dateEnd) parts.push('日期：截至 ' + dateEnd);
        if (sp.get('status')) parts.push('状态：' + sp.get('status'));
        if (sp.get('search') || sp.get('q')) parts.push('关键词：' + (sp.get('search') || sp.get('q')));
        if (sp.get('contract_no')) parts.push('合同：' + sp.get('contract_no'));
        if (sp.get('project_name')) parts.push('工程：' + sp.get('project_name'));
        if (sp.get('picker')) parts.push('领料人：' + sp.get('picker'));
        if (sp.get('supplier_name')) parts.push('供应商：' + sp.get('supplier_name'));
        if (sp.get('customer')) parts.push('客户：' + sp.get('customer'));
        if (sp.get('confirm_status')) parts.push('确认状态：' + sp.get('confirm_status'));
        const otherRestricted = [...sp.keys()].some(k => !['type','business_type','page','per_page','sort','order',whParam,'warehouse_id','warehouse','warehouse_code'].includes(k));
        const hasListFilters = hasDateFilter || parts.length > 0 || otherRestricted;
        if (!hasListFilters) {
            return { hasListFilters: false, hasDateFilter: false, broadened: false, label: broadLabel, broadLabel };
        }
        if (broadened) {
            return { hasListFilters: true, hasDateFilter, broadened: true, label: broadLabel, broadLabel };
        }
        const detailText = parts.length ? parts.join('，') : '原列表筛选条件';
        return {
            hasListFilters: true,
            hasDateFilter,
            broadened: false,
            label: '当前查找范围：沿用原列表筛选（' + detailText + '）',
            broadLabel
        };
    }
    function query(search, page, options) {
        const broaden = !!options?.broaden;
        const source = broaden ? null : sourceList();
        const args = source ? new URLSearchParams(source.search) : new URLSearchParams();
        args.delete('page');
        args.delete('per_page');
        if (source) {
            args.set('nav_list','1');
            if (source.pathname === '/other_' + key) args.set('type', key === 'in_order' ? 'other_in' : 'other_out');
        } else {
            args.set('nav_scope','1');
            if (movement && business()) args.set('business_type',business());
            const wh = broaden ? scopeWarehouseValue() : scopeWarehouse();
            if (wh) args.set(whParam,wh);
        }
        if (current) args.set('current_id',current);
        if (search === undefined) args.set('nav_only','1');
        if (search || (search === undefined && params.get('nav_q'))) args.set('nav_q',search || params.get('nav_q'));
        if (page > 1) args.set('nav_page',page);
        return '/api/document_navigation/' + key + '?' + args;
    }

    let pending = false, turning = false, leaving = false, generation = 0;
    const controls = {};
    const baseline = new WeakMap();
    const touched = new Set();
    let gridAtOpen = null;
    const editableSelector = 'input,select,textarea,[contenteditable=true]';
    function fieldValue(field) {
        if (field.matches('[type=checkbox],[type=radio]')) return field.checked;
        if (field.matches('select[multiple]')) return Array.from(field.selectedOptions, opt => opt.value).join('\u001f');
        if (field.matches('[contenteditable=true]')) return field.textContent;
        return field.value;
    }
    function editableField(field) {
        return field?.matches?.(editableSelector) &&
            field.closest('#wmsDocumentBody') &&
            document.getElementById('wmsDocumentPage')?.dataset.mode !== '查看' &&
            !field.closest('#cbDocumentSearchModal,.wms-turn-dialog,.cb-doc-nav,form[method=get],.wms-doc-draft-banner') &&
            !field.matches('[type=hidden],[type=button],[type=submit],[type=reset],[readonly]:not([data-doc-source]),[disabled]');
    }
    function gridState() {
        if ((window.WMS?.activeDocumentDraft?.tracksRows) ||
            document.getElementById('wmsDocumentPage')?.dataset.mode === '查看') return null;
        const grid = document.querySelector('#wmsDocumentBody [data-sheet-lines]');
        if (!grid) return null;
        const rows = Array.from(grid.tBodies || []).flatMap(body => Array.from(body.rows));
        return rows.map(row => Array.from(row.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]),select,textarea'))
            .filter(field => !field.disabled && !field.readOnly && field.value.trim() !== '')
            .map(field => [field.name || field.closest('td')?.dataset.columnKey || field.className, field.value])
            .map(part => JSON.stringify(part)).sort().join('|')).filter(Boolean).sort().join('\u001e');
    }
    function takeBaseline() {
        collectEarlyEdits();
        gridAtOpen = gridState();
        document.querySelectorAll('#wmsDocumentBody :is(' + editableSelector + ')').forEach(field => {
            if (editableField(field) && !touched.has(field)) baseline.set(field, fieldValue(field));
        });
    }
    function movedFromBaseline() {
        return Array.from(touched).some(field => !field.isConnected ||
            (editableField(field) && baseline.get(field) !== fieldValue(field)));
    }
    function collectEarlyEdits() {
        const edits = window.WmsSheet?.earlyEdits;
        if (!edits?.size) return;
        for (const field of edits) {
            if (field.isConnected && editableField(field)) rememberEdit(field);
        }
        edits.clear();
    }
    function rememberEdit(field) {
        if (!field.form && field.matches('[type=checkbox],[type=radio]')) return;
        if (!baseline.has(field)) baseline.set(field,
            field.matches('[type=checkbox],[type=radio]') ? field.defaultChecked : field.defaultValue);
        touched.add(field);
    }
    function changed(event) {
        const field = event.target;
        if (!editableField(field)) return;
        if (event.isTrusted || field._flatpickr || field.hasAttribute?.('data-doc-source')) rememberEdit(field);
        if (!current && field === whField()) refresh();
    }
    function outstandingImport() {
        const paste = document.querySelector('#pasteModal #pasteArea, #pasteImportModal.show #pasteImportText');
        if (paste?.value.trim() && paste.getClientRects().length) return true;
        return Array.from(document.querySelectorAll('#wmsDocumentBody input[type=file],#excelImportModal.show input[type=file]'))
            .some(field => field.files?.length && field.getClientRects().length);
    }
    function dirty() {
        collectEarlyEdits();
        return outstandingImport() || movedFromBaseline() || (gridAtOpen !== null && gridState() !== gridAtOpen) ||
            !!window.WMS?.activeDocumentDraft?.isDirty?.();
    }
    function discard() {
        window.WmsSheet?.earlyEdits?.clear();
        window.WMS?.activeDocumentDraft?.clear?.();
        if (window.frameElement) window.parent.WmsTabs?.clearDirty?.(window);
        touched.clear();
        gridAtOpen = gridState();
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
            if (choice === 'discard') { continueTo(true); }
            if (choice === 'save') {
                pending = true;
                try {
                    await window.submitForm(false, true, undefined, () => {
                        discard();
                        continueTo();
                    });
                } finally { pending = false; }
            }
        });
        document.body.appendChild(dialog);
        dialog.showModal();
    }
    function navigationUrl(url) {
        const target = preserveEmbeddedUrl(url);
        return window.WmsMobileUrl?.(target) || target;
    }
    async function switchSheet(url, abandon = false, savedRecord = false, how = 'replace') {
        if (turning) return;
        const target = navigationUrl(url);
        const body = document.getElementById?.('wmsDocumentBody');
        if (!body || !window.WmsSheet) {
            if (abandon) discard();
            window.WmsDocumentReturn?.switching(target);
            location.replace(target);
            return;
        }
        const page = document.getElementById('wmsDocumentPage');
        turning = true;
        body.inert = page.inert = true;
        page.setAttribute('aria-busy','true');
        ++generation;
        let committed = false;
        try {
            const workspace = window.WmsWorkspace;
            const next = workspace?.match(target);
            const commit = () => {
                if (abandon) discard();
                committed = true;
            };
            if (next) await workspace.turn(target,next,commit,how);
            else await WmsSheet.turn(target,key,commit);
        } catch (error) {
            if (committed || savedRecord) {
                // Never leave a half-mounted form or an already saved draft available for resubmission.
                window.WmsDocumentReturn?.switching(target);
                leaving = true;
                location.replace(target);
                return;
            }
            showToast(error.message || '单据加载失败，请刷新重试','danger');
        } finally {
            if (!window.WmsSheet?.replacing) {
                body.inert = page.inert = false;
                page.removeAttribute('aria-busy');
            }
            turning = false;
        }
    }
    function move(url,how) {
        if (window.WmsSheet?.writing) return showToast('请等待当前操作完成','warning');
        if (turning) return;
        const workspace = window.WmsWorkspace;
        if (how === 'follow' && workspace?.isEntry?.(url) && workspace.openLinked(url,'新增')) return;
        // A hit in another tab never abandons this form or clears its draft.
        if (window.frameElement && (workspace?.documentId?.(url) || workspace?.isEntry?.(url)) &&
            window.parent.WmsTabs?.activateOther?.(url,window.frameElement)) return;
        confirmLeave(abandon => switchSheet(url,abandon,false,how));
    }
    function creationPath() {
        if (legacyForm || ['inventory_check','production_requisition'].includes(match[1])) return mod.addUrl;
        return subcontractEntry ? root : path;
    }
    function blankAddress() {
        const candidate = params.get('nav_new');
        if (!candidate) return '';
        const paths = [mod.addUrl, '/work_order/add', '/sales/quotes/new', '/sales/shipments/new']
            .filter(value => value?.startsWith(root + '/'));
        if (['subcontract','subcontract_issue','subcontract_receive'].includes(key)) paths.push(root);
        if (movement) paths.push('/other_' + key + '/add');
        if (key === 'in_order') paths.push('/sales/returns/new');
        if (!paths.includes(candidate)) return '';
        const url = new URL(candidate, location.origin);
        if (candidate === root) url.searchParams.set('mode','new');
        const kind = params.get('nav_type');
        if (movement && ['purchase_in','product','product_in','other_in','sales_return','requisition',
            'sale','sales','other_out','purchase_return','return_out'].includes(kind)) url.searchParams.set('type',kind);
        if (params.get('nav_wh')) url.searchParams.set(whParam,params.get('nav_wh'));
        return url.pathname + url.search;
    }
    function open(id, row, search, options) {
        const target = new URL(getDocumentDetailUrl(mod,id,row),location.origin);
        if (target.origin !== location.origin || target.pathname !== root + '/' + Number(id)) return;
        if (key === 'subcontract_issue' || key === 'subcontract_receive') target.searchParams.set('full','1');
        const fromSearch = Boolean(options?.fromSearch || (row && typeof row === 'object'));
        const broaden = !!options?.broaden;
        const source = broaden ? null : sourceList();
        if (source) target.searchParams.set('from_list',source.pathname + source.search);
        const wh = broaden ? scopeWarehouseValue() : scopeWarehouse();
        if (wh) target.searchParams.set('nav_wh',wh);
        if (!fromSearch) {
            const blank = !current && !source ? creationPath() : blankAddress().split('?')[0];
            if (blank) {
                target.searchParams.set('nav_new',blank);
                const type = !current ? params.get('type') : params.get('nav_type');
                if (type) target.searchParams.set('nav_type',type);
            }
        }
        const keyword = search === undefined ? params.get('nav_q') : search;
        if (keyword && !broaden) target.searchParams.set('nav_q',keyword);
        const dest = target.pathname + target.search;
        // 桌面多标签工作区下，通过「查找单据」选中的目标单在独立标签打开（已打开则激活），绝不覆盖原单。
        if (fromSearch && window.frameElement && window.parent.WmsTabs?.open && !window.parent.isMobileViewport?.()) {
            const title = (row && row.no) ? row.no : '单据';
            if (window.WmsWorkspace?.openLinked?.(dest, title)) return;
            window.parent.WmsTabs.open(dest, title);
            return;
        }
        move(dest, !row && search === undefined ? 'browse' : 'replace');
    }
    function browseOrigin() {
        const workspace = window.WmsWorkspace;
        const page = document.getElementById('wmsDocumentPage');
        if (!page || !workspace || params.has('nav_q') || params.has('from_list')) return null;
        const kind = movement ? business() : '';
        const warehouse = scopeWarehouse() || '';
        if (!current) {
            if (workspace.source() || [...params.keys()].some(name =>
                !['mobile','embedded','type','mode','full',whParam].includes(name)) ||
                (params.has('mode') && params.get('mode') !== 'new')) return null;
            return {key, kind, warehouse, path:creationPath(), type:params.get('type') || ''};
        }
        const origin = workspace.blankOrigin();
        const create = page.querySelector('[data-doc-create]');
        return origin && create && !create.hidden && origin.key === key && origin.kind === kind &&
            origin.warehouse === warehouse && origin.path === params.get('nav_new') &&
            origin.type === (params.get('nav_type') || '') ? origin : null;
    }
    function returnBlank(data) {
        if (!current || !data.total || data.position !== data.total || data.next_id ||
            String(data.last_id) !== current || String(data.current_id) !== current) return '';
        return browseOrigin() ? blankAddress() : '';
    }
    function destination(data, which) {
        if (current && !data.current_id) return null;
        if (!current && !data.total) return null;
        const id = data[which + '_id'];
        if (!current && which === 'prev') return data.last_id;
        if (!current && which === 'next') return null;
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
            const blank = returnBlank(data);
            for (const [name,btn] of Object.entries(controls)) {
                btn.disabled = !destination(data,name) && !(name === 'next' && blank);
            }
            label.textContent = current ? (data.position ? '第 ' + data.position + ' / ' + data.total + ' 张' :
                '已不在当前范围，请重新查找') : (data.total ? '共 ' + data.total + ' 张' : '暂无单据');
            if (params.get('nav_q')) label.textContent += ' · ' + params.get('nav_q');
            if (!which) return;
            const id = destination(data, which);
            if (id) open(id);
            else if (which === 'next' && blank) move(blank);
            else showToast(label.textContent, 'info');
        } catch (error) {
            if (ticket !== generation) return;
            label.textContent = '翻单不可用';
            if (which) showToast(error.message || '查询失败', 'warning');
        }
    }

    // The same workspace is mounted on old URLs and the canonical document URL.
    function setupDocument(page) {
        const body = document.getElementById('wmsDocumentBody');
        const {layout, role, number, status} = page.dataset;
        const kind = page.dataset.kind || (movement ? business() : '');
        const names = {in_order:'入库单', out_order:'出库单', after_sale_out:'售后出库单',
            adjustment:'库存调整单', check:'盘点单', transfer:'调拨单', opening_stock:'期初库存',
            purchase_order:'采购订单', purchase_request:'采购申请单', sales:'销售订单',
            sales_quote:'销售报价单', sales_shipment:'发货信息', work_order:'生产工单',
            requisition:'工单领料单', bom:'BOM', mrp:'MRP 算料', subcontract:'委外订单',
            subcontract_issue:'委外发料单', subcontract_receive:'委外收货单'};
        const name = (kind && !['Android扫码出库','生产出库','requisition'].includes(kind)) ?
            kind : (kind ? '领料单' : names[key]);
        const title = [name,number].filter(Boolean).join(' · ');
        const states = {pending:'草稿',draft:'草稿',completed:'已完成',closed:'已关闭',
            cancelled:'已取消',confirmed:'已确认',partial:'部分完成',released:'已下达',in_progress:'生产中'};
        page.querySelector('#wmsDocumentName').textContent = title;
        page.querySelector('#wmsDocumentState').textContent = states[status] || '';
        const edit = page.querySelector('[data-doc-edit]');
        const view = page.querySelector('[data-doc-view]');
        const create = page.querySelector('[data-doc-create]');
        const editor = {opening_stock:'[onclick="saveDocument()"]',sales_quote:'#sales-quote-form',
            sales_shipment:'#shipmentForm', work_order:'#workOrderForm:not([data-locked])',
            adjustment:'[data-wms-save-complete]', check:'[data-wms-save]',
            requisition:'[data-wms-save],[data-wms-save-complete]', transfer:'[data-wms-save],[data-wms-save-complete]',
            bom:'[data-wms-save]'};
        const explicitEdit = current && layout === 'view' && Array.from(body.querySelectorAll('a[href]')).find(a => {
            const url = new URL(a.href,location.origin);
            return url.origin === location.origin && (a.hasAttribute('data-sheet-edit') ||
                url.pathname === root + '/' + current + '/edit' ||
                (movement && url.pathname === root + '/add' && url.searchParams.get('order_id') === current));
        });
        const localEdit = current && layout === 'shared' && editor[key] && body.querySelector(editor[key]);
        const editing = current && (layout === 'form' || body.querySelector('#saveSubcontractHeader') || (localEdit && params.get('mode') === 'edit'));
        const mode = !current ? '新增' : editing ? '编辑' : '查看';
        if (layout === 'subcontract-new') {
            const form = body.querySelector('#addModal');
            if (form) {
                // 进度表选中来源时，只能使用本页可选的委外单及其仓库。
                const source = form.querySelector('select[name="subcontract_order_id"]');
                const sourceId = params.get('subcontract_order_id');
                if (source && sourceId && !source.value) {
                    const option = Array.from(source.options).find(item => item.value === sourceId);
                    if (option) {
                        source.value = option.value;
                        const warehouse = form.querySelector('select[name="warehouse_id"]');
                        if (warehouse && option.dataset.warehouseId) warehouse.value = option.dataset.warehouseId;
                    }
                }
                body.dataset.entry = 'subcontract';
                body.prepend(form);
                form.classList.remove('fade','modal');
                form.removeAttribute('aria-hidden');
                form.removeAttribute('role');
                form.querySelectorAll('[data-bs-dismiss="modal"]').forEach(button => {
                    if (button.classList.contains('btn-close')) { button.remove(); return; }
                    const back = document.createElement('a');
                    back.href = mod.listUrl;
                    back.className = button.className;
                    back.textContent = '返回';
                    back.dataset.wmsBack = '';
                    button.replaceWith(back);
                });
            }
        }
        const globalBar = document.getElementById('cbGlobalActionBar');
        if (globalBar) {
            globalBar.querySelector('.cb-actionbar-spacer')?.remove();
            page.appendChild(globalBar);
            if (current) globalBar.querySelector('[data-wms-action="add"]')?.remove();
        }
        if (current && layout === 'view' && movement) {
            body.classList.add('wms-movement-read');
            if (explicitEdit) {
                const table = body.querySelector('[data-sheet-lines], #materialTable, #itemTable');
                table?.querySelectorAll('td.editable-cell').forEach(cell => cell.classList.remove('editable-cell'));
                table?.querySelectorAll('input[type=checkbox]').forEach(node => { node.disabled = true; });
                body.querySelectorAll('.order-toolbar .toolbar-btn,[onclick*="deleteItem("],[onclick*="deleteLine("]').forEach(node => {
                    node.hidden = true;
                    node.disabled = true;
                });
                // Prevent direct grid mutations in view mode, including paste and F2.
                for (const event of ['paste','dblclick','beforeinput','keydown']) {
                    if (table) WmsSheet.listen(table, event, e => {
                        if (e.type === 'keydown' && !['Delete','F2','Enter'].includes(e.key)) return;
                        if (e.target.closest('a,button,th')) return;
                        e.preventDefault();
                        e.stopImmediatePropagation();
                    }, true);
                }
            }
        }
        page.querySelector('#wmsDocumentMode').textContent = mode;
        page.dataset.mode = mode;
        const pageTitle = mode + ' · ' + title;
        if (window.WmsSheet?.setTitle) window.WmsSheet.setTitle(pageTitle);
        else document.title = pageTitle;
        const crumb = document.querySelector('#wmsBreadcrumbList [aria-current="page"]');
        if (crumb) crumb.textContent = title;
        function changeMode(toEdit) {
            const target = new URL(root + '/' + current,location.origin);
            for (const k of ['nav_wh','nav_q','nav_type','nav_new','full']) {
                if (params.has(k)) target.searchParams.set(k,params.get(k));
            }
            const list = sourceList();
            if (list) target.searchParams.set('from_list',list.pathname + list.search);
            if (toEdit) target.searchParams.set('mode','edit');
            move(target.pathname + target.search);
        }
        if (editing) {
            view.hidden = false;
            view.onclick = () => changeMode(false);
        } else if (explicitEdit || localEdit) {
            edit.hidden = false;
            edit.onclick = () => changeMode(true);
            if (explicitEdit) {
                explicitEdit.hidden = true;
                if (explicitEdit.closest('.dropdown-menu')) explicitEdit.closest('li')?.setAttribute('hidden','');
            }
        }
        // Lock only the data-entry area. Existing print, view and workflow actions remain available.
        if (localEdit && !editing) {
            const section = {work_order:'#workOrderForm:not([data-locked])',sales_quote:'#sales-quote-form',
                sales_shipment:'#shipmentForm',opening_stock:'.opening-doc',adjustment:'.adjust-page'}[key] || '.doc-page';
            const scope = body.querySelector(section);
            if (scope) {
                scope.classList.add('wms-doc-preview');
                const allowed = 'a,[data-wms-back],.wms-turn-bar *,[data-quote-action],#kyeReceipts,' +
                    '[onclick*="print" i],[onclick*="preview" i],[onclick*="export" i],[data-bs-toggle="dropdown"],' +
                    '[onclick*="revert" i],[onclick*="complete" i],[data-copy-document],[data-delete-document],.modal *';
                const freeze = () => {
                    for (const node of scope.querySelectorAll('input:not([type=hidden]),select,textarea,button,[contenteditable=true]')) {
                        if (node.matches(allowed)) continue;
                        if (node.tagName === 'BUTTON') node.hidden = true;
                        else if (node.matches('input:not([type=checkbox]):not([type=radio]),textarea')) node.readOnly = true;
                        else if (node.matches('select,input')) node.disabled = true;
                        else node.contentEditable = 'false';
                    }
                };
                freeze();
                const observer = new MutationObserver(freeze);
                observer.observe(scope,{childList:true,subtree:true});
                WmsSheet.signal.addEventListener('abort', () => observer.disconnect(), {once:true});
                WmsSheet.listen(scope,'submit', event => {
                    event.preventDefault();
                    event.stopImmediatePropagation();
                },true);
                const actionBar = document.getElementById('cbGlobalActionBar');
                if (actionBar) actionBar.hidden = true;
            }
        }
        const addRoles = {in_order:['warehouse'],out_order:['warehouse'],after_sale_out:['warehouse'],
            subcontract:['production'],subcontract_issue:['warehouse','production'],
            subcontract_receive:['warehouse','production'],purchase_order:['purchase'], purchase_request:['purchase'],sales:['sales','warehouse'],
            sales_quote:['sales','warehouse'],sales_shipment:['sales','warehouse'],work_order:['production','warehouse'],
            requisition:['warehouse','production'],check:['warehouse'],transfer:['warehouse'],
            adjustment:['warehouse'],bom:['production'],opening_stock:['warehouse']};
        const productionIssue = role === 'production' && key === 'out_order' &&
            ['领料单','Android扫码出库','生产出库','requisition'].includes(kind);
        if (addRoles[key] && (role === 'admin' || productionIssue || addRoles[key].includes(role))) {
            const type = {'采购入库':'purchase_in','产品入库':'product_in','其他入库':'other_in','销售退货入库':'sales_return',
                '其他出库':'other_out','采购退货出库':'purchase_return','销售出库':'sale','领料单':'requisition'}[kind];
            const createBase = kind === '其他入库' ? '/other_in_order/add' :
                kind === '其他出库' ? '/other_out_order/add' :
                kind === '销售退货入库' ? '/sales/returns/new' :
                (key === 'sales_quote' || key === 'sales_shipment' ? root + '/new' : root + '/add');
            const url = new URL(createBase,location.origin);
            if (key.startsWith('subcontract')) {
                url.pathname = root;
                url.searchParams.set('mode','new');
            }
            if (type && !productionIssue && !['/other_in_order/add','/other_out_order/add','/sales/returns/new'].includes(url.pathname) &&
                !(url.pathname === '/out_order/add' && type === 'requisition') &&
                !(url.pathname === '/in_order/add' && type === 'purchase_in')) {
                url.searchParams.set('type', type === 'product_in' ? 'product' : type);
            }
            const warehouse = params.get('nav_wh') || sourceList()?.searchParams.get(whParam);
            if (warehouse) url.searchParams.set(whParam,warehouse);
            create.hidden = false;
            create.onclick = () => {
                const dest = url.pathname + url.search;
                if (window.WmsWorkspace?.openLinked?.(dest, '新增 · ' + name)) return;
                move(dest,'follow');
            };
        }
        if (globalBar && current && !editing && localEdit) globalBar.hidden = true;
        page.querySelector('#wmsDocumentName').title = title;
        page.hidden = false;
    }

    const navigationKeys = {Home:'first',PageUp:'prev',PageDown:'next',End:'last',F:'search'};
    function navigationShortcut(event) {
        if (!event.altKey || !event.shiftKey || event.ctrlKey || event.metaKey ||
            event.defaultPrevented || event.repeat || event.isComposing || event.keyCode === 229) return;
        const target = event.target;
        if (target?.closest?.('input,textarea,select,[contenteditable],td,[role=grid],.wms-command-popup[open]') ||
            document.querySelector('.modal.show, dialog[open], .dropdown-menu.show, .cb-column-panel.show, .wms-command-popup[open]')) return;
        const command = navigationKeys[event.code === 'KeyF' ? 'F' : event.key];
        const button = command && document.querySelector('#wmsDocumentPage [data-turn="' + command + '"]');
        if (!button || button.disabled || (!button.getClientRects().length && !button.closest('[data-doc-turns]'))) return;
        event.preventDefault();
        button.click();
    }
    function mount() {
        window.WmsSheet?.bind(key);
        const area = document.querySelector('.embedded-content') || document.querySelector('.main-content');
        if (!area || document.querySelector('#wmsTurnPosition:not([data-rebind])')) return;
        const other = document.querySelector('.other-order-navigation');
        const opening = document.querySelector('button[onclick*="navigateOpeningDoc"]')?.parentElement;
        let bar = document.querySelector('#cbGlobalActionBar .cb-doc-nav');
        const page = document.getElementById('wmsDocumentPage');
        if (page) {
            if (bar) bar.remove();
            if (other) other.remove();
            if (opening) opening.replaceChildren();
            bar = page.querySelector('.wms-turn-bar');
            setupDocument(page);
        }
        if (!bar) {
            bar = document.createElement('div');
            bar.className = 'cb-doc-nav wms-turn-bar no-print';
            if (other) other.replaceWith(bar);
            else if (opening) opening.replaceChildren(bar);
            else area.prepend(bar);
        }
        const label = document.getElementById('wmsTurnPosition') || document.createElement('span');
        delete label.dataset.rebind;
        label.id = 'wmsTurnPosition';
        label.setAttribute('aria-live','polite');
        label.className = 'small text-muted';
        // Navigation is retained across in-place sheet turns. Unfold its original
        // controls before installing handlers for the new record.
        bar.querySelectorAll('[data-doc-turns] [data-turn]').forEach(button => bar.append(button));
        bar.querySelector('[data-doc-turns]')?.remove();
        bar.querySelectorAll('button:not([data-turn])').forEach(button => button.remove());
        if (!bar.contains(label)) bar.replaceChildren(label);
        bar.setAttribute('aria-label','单据导航');
        for (const [name,text,icon] of [['search','查找单据','search'],['first','首张','chevron-bar-left'],
            ['prev','上一张','chevron-left'],['next','下一张','chevron-right'],['last','末张','chevron-bar-right']]) {
            const btn = bar.querySelector('[data-turn="' + name + '"]') || document.createElement('button');
            btn.type = 'button';
            btn.className = 'btn btn-sm btn-outline-secondary cb-doc-nav-btn';
            btn.dataset.turn = name;
            const shortcut = Object.keys(navigationKeys).find(k => navigationKeys[k] === name);
            const hint = shortcut ? 'Alt+Shift+' + shortcut : '';
            btn.title = hint ? text + '（' + hint + '）' : text;
            if (hint) btn.setAttribute('aria-keyshortcuts',hint);
            btn.innerHTML = '<i class="bi bi-' + icon + '"></i> ' + text;
            if (name === 'search') btn.onclick = () => showDocumentSearchModal(mod);
            else {
                controls[name] = btn;
                btn.disabled = true;
                btn.onclick = () => refresh(name);
            }
            if (!bar.contains(btn)) bar.appendChild(btn);
        }
        if (params.get('nav_q')) {
            const reset = document.createElement('button');
            reset.type = 'button';
            reset.className = 'btn btn-sm btn-link';
            reset.textContent = '清除查找';
            reset.setAttribute('data-clear-document-search','');
            reset.addEventListener('click', () => {
                const target = new URL(location.href);
                target.searchParams.delete('nav_q');
                move(target.pathname + target.search);
            });
            bar.appendChild(reset);
        }
        if (page) {
            const fallback = sourceList() || mod.listUrl;
            WmsDocumentToolbar.mount(page,document.getElementById('wmsDocumentBody'),
                document.getElementById('cbGlobalActionBar'),key,fallback);
        }
        const warehouse = whField();
        const preferred = params.get(whParam);
        if (!current && warehouse && preferred && warehouse.value !== preferred &&
            !warehouse.disabled && !dirty() && !params.has('source_purchase_order_id') &&
            !params.has('source_sales_order_id') && !params.has('order_id') &&
            Array.from(warehouse.options).some(item => item.value === preferred && !item.disabled)) {
            warehouse.value = preferred;
            // Keep warehouse-dependent controls in sync without recording a user edit.
            warehouse.dispatchEvent(new CustomEvent('change', {
                bubbles:true, detail:{wmsWarehousePreset:true}
            }));
        }
        const listen = window.WmsSheet?.listen || ((el,...args) => el.addEventListener(...args));
        takeBaseline();
        if (page && page.dataset.mode !== '查看' && !window.WMS?.activeDocumentDraft) {
            const sheetBody = document.getElementById('wmsDocumentBody');
            const form = sheetBody?.querySelector('[data-sheet-form]') || sheetBody;
            const specialisedHeaders = {
                workOrderForm: ['planned_quantity','bom_id','issue_warehouse_id','receipt_warehouse_id','department_id',
                    'planned_start_date','planned_end_date','remark'],
                shipmentForm: ['shipped_on','carrier','waybill','origin','payment','signed','remark']
            }[form?.id];
            // Outsourcing and outbound share the 'addForm' ID; bind approval-
            // sensitive fields only to the outsourcing controller's own form.
            const headerFields = specialisedHeaders || (key === 'subcontract' ?
                ['editDate','date','deadline','warehouse_id','supplier_id','contact','phone','remark'] : null);
            window.WMS?.DocumentDraft?.attach({
                scope:key + ':header:' + (current || 'new'),
                form,
                dateFields: headerFields?.filter(name => /date|deadline|shipped_on/i.test(name)) || [],
                headersOnly:true,
                // Do not try to restore source selectors, prices, row IDs
                // or detached table controls in a specialised editor.
                headerFilter:field => !field.closest('table,.modal') &&
                    (headerFields ? headerFields.includes(field.name || field.id) :
                        editableField(field) && /(?:remark|notes?|description|reason)$/i.test(field.name || field.id))
            });
        }
        listen(document,'input',changed,true);
        listen(document,'change',changed,true);
        if (page) listen(window,'keydown',navigationShortcut);
        // Native reload/back/close are not links. Bind to every workspace and
        // let the sheet lifecycle release the listener when a new record mounts.
        if (page) listen(window,'beforeunload', event => {
            if (leaving || !hasUnsavedChanges()) return;
            event.preventDefault();
            event.returnValue = true;
        });
        listen(document,'click', event => {
            if (!event.defaultPrevented && !event.button && !event.ctrlKey && !event.metaKey &&
                !event.shiftKey && !event.altKey && event.target.closest?.('[data-doc-native-create]')) {
                // 桌面多标签工作区下，无论当前是空白单还是已保存单，点工具栏「新增」都独立新开一张空白单，不清空原单。
                const kind = document.getElementById('wmsDocumentPage')?.dataset.kind || (movement ? business() : '');
                const entry = kind === '其他入库' ? '/other_in_order/add' :
                    kind === '其他出库' ? '/other_out_order/add' :
                    kind === '销售退货入库' ? '/sales/returns/new' :
                    (movement ? '/other_' + key + '/add' : mod.addUrl);
                if (entry && window.WmsWorkspace?.openLinked?.(entry,'新增')) {
                    event.preventDefault();
                    event.stopImmediatePropagation();
                    return;
                }
            }
            const link = event.target.closest?.('a[data-wms-back], a[data-wms-leave]');
            if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey ||
                event.altKey || !link) return;
            if (turning || pending || window.WmsSheet?.writing) {
                event.preventDefault();
                event.stopImmediatePropagation();
                showToast('请等待当前操作完成','warning');
                return;
            }
            if (link.hasAttribute?.('data-wms-back') && window.frameElement?.wmsReturnSource &&
                window.WmsDocumentReturn?.hasSource?.() && !window.WmsWorkspace?.source?.()) return;
            if (!dirty()) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            confirmLeave(abandon => { if (abandon) discard(); link.click(); });
        },true);
        refresh();
    }

    function isBusy() {
        return !!(turning || pending || window.WmsSheet?.writing);
    }
    function hasUnsavedChanges() {
        return dirty() || isBusy();
    }
    function saved(url) {
        const target = new URL(url || location.pathname,location.origin);
        if (target.origin !== location.origin) return;
        discard();
        if (target.pathname !== root && !target.pathname.startsWith(root + '/') &&
            !['/other_in_order/add','/other_out_order/add','/sales/returns/new'].includes(target.pathname)) {
            if (window.WmsWorkspace?.match(target.href)) return switchSheet(target.pathname + target.search,false,true,'follow');
            leaving = true;
            location.assign(navigationUrl(target.pathname + target.search));
            return;
        }
        const savedRecord = /^\d+$/.test(target.pathname.split('/').pop());
        if (savedRecord) {
            const source = sourceList();
            if (source) target.searchParams.set('from_list',source.pathname + source.search);
            for (const name of ['nav_q','nav_wh','nav_type','nav_new','full']) {
                if (params.has(name)) target.searchParams.set(name,params.get(name));
            }
            if (!current && !source && !params.has('order_id')) {
                target.searchParams.set('nav_new',creationPath());
                if (params.has('type')) target.searchParams.set('nav_type',params.get('type'));
                if (scopeWarehouse()) target.searchParams.set('nav_wh',scopeWarehouse());
            }
        }
        return switchSheet(target.pathname + target.search,false,true);
    }
    function pager(meta, data, navigate) {
        const pages = Math.ceil(data.total / 80);
        meta.textContent = '共 ' + data.total + ' 张 · 第 ' + data.page + ' / ' + pages + ' 页 ';
        for (const step of [-1, 1]) {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'btn btn-sm btn-outline-secondary ms-2';
            button.textContent = step < 0 ? '上一页' : '下一页';
            button.disabled = data.page + step < 1 || data.page + step > pages;
            button.addEventListener('click', () => navigate(data.page + step));
            meta.appendChild(button);
        }
    }
    function newOther() {
        if (movement) move('/other_' + key + '/add');
    }
    window.WmsDocumentBrowse = {key, query, searchScopeInfo, open, saved, pager, newOther, hasUnsavedChanges, isBusy, discard, navigate:move, lookup, browseOrigin, setListSource};
    window.WmsSheet?.bind(key);
    if (document.readyState === 'complete') mount();
    else window.addEventListener('load', mount, {once:true});
})();
