(() => {
    const api = window.WMS && window.WMS.api;
    const root = document.getElementById('brandBarcodeApp');
    if (!root || !api) return;
    const canManage = root.dataset.canManage === '1';
    const el = id => document.getElementById(id);
    const toast = (msg, type) => window.showToast ? window.showToast(msg, type || 'info') : null;

    let allBrands = [];
    let catPage = 1;
    let bindPage = 1;
    let histPage = 1;

    const strategyLabels = {
        order_code: '原厂订货号优先',
        order_code_or_model: '订货号 / 完整型号',
        model_with_params: '低压关键参数校验',
        model: '完整型号精确匹配',
    };
    const stateLabels = {
        unique: '<span class="badge text-bg-success">唯一匹配</span>',
        duplicate: '<span class="badge text-bg-danger">重复档案</span>',
        review: '<span class="badge text-bg-warning">待确认</span>',
        unknown: '<span class="badge text-bg-secondary">无法识别</span>',
    };

    function esc(v) {
        return String(v == null ? '' : v)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;')
            .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }

    function fillBrandSelects() {
        for (const id of ['catImportBrand', 'catFilterBrand', 'bindFilterBrand', 'histBrandFilter']) {
            const sel = el(id);
            if (!sel) continue;
            const current = sel.value;
            while (sel.options.length > 1) sel.remove(1);
            for (const b of allBrands) {
                sel.add(new Option(b.name, b.code));
            }
            sel.value = current;
        }
    }

    function renderBrands() {
        const kw = (el('brandSearch').value || '').trim().toLowerCase();
        const grp = el('brandGroupFilter').value;
        const rows = allBrands.filter(b => {
            if (grp && b.category_group !== grp) return false;
            if (!kw) return true;
            return [b.name, b.english_name, b.code, (b.aliases || []).join(',')].some(s => String(s || '').toLowerCase().includes(kw));
        });
        el('brandsTbody').innerHTML = rows.map(b => `
            <tr>
              <td class="fw-semibold">${esc(b.name)}<div class="small text-muted">${esc(b.code)}</div></td>
              <td>${esc(b.english_name)}</td>
              <td><span class="badge text-bg-light border">${esc(b.category_group)}</span></td>
              <td class="small">${esc((b.aliases || []).join('、'))}</td>
              <td class="small text-warning">${esc((b.ambiguous_aliases || []).join('、') || '-')}</td>
              <td>${esc(strategyLabels[b.match_strategy] || b.match_strategy)}</td>
              <td>${b.catalog_count || 0}</td>
              <td>${b.binding_count || 0}</td>
              <td>${b.is_active ? '<span class="badge text-bg-success">启用</span>' : '<span class="badge text-bg-secondary">停用</span>'}</td>
              <td>${canManage ? `<button type="button" class="btn btn-outline-primary btn-sm" data-edit-brand="${b.id}">编辑</button>` : '-'}</td>
            </tr>`).join('') || '<tr><td colspan="10" class="text-center text-muted py-3">无匹配品牌</td></tr>';
    }

    async function loadBrands() {
        const data = await api.get('/api/brand_barcodes/brands');
        allBrands = data.rows || [];
        fillBrandSelects();
        renderBrands();
    }

    function openBrandModal(brand) {
        el('bmId').value = brand ? brand.id : '';
        el('bmCode').value = brand ? brand.code : '';
        el('bmCode').readOnly = Boolean(brand);
        el('bmName').value = brand ? brand.name : '';
        el('bmEn').value = brand ? brand.english_name : '';
        el('bmGroup').value = brand ? brand.category_group : '扩展品牌';
        el('bmStrategy').value = brand ? brand.match_strategy : 'order_code_or_model';
        el('bmPriority').value = brand ? brand.priority : 100;
        el('bmAliases').value = brand ? (brand.aliases || []).join(', ') : '';
        el('bmAmbiguous').value = brand ? (brand.ambiguous_aliases || []).join(', ') : '';
        el('bmParams').value = brand ? (brand.required_params || []).join(', ') : '';
        el('bmRegex').value = brand ? brand.extract_regex : '';
        el('bmRemark').value = brand ? brand.remark : '';
        bootstrap.Modal.getOrCreateInstance(el('brandModal')).show();
    }

    async function saveBrand() {
        const splitList = s => String(s || '').split(/[,，\n]/).map(x => x.trim()).filter(Boolean);
        const payload = {
            id: el('bmId').value ? Number(el('bmId').value) : null,
            code: el('bmCode').value.trim(),
            name: el('bmName').value.trim(),
            english_name: el('bmEn').value.trim(),
            category_group: el('bmGroup').value.trim() || '扩展品牌',
            match_strategy: el('bmStrategy').value,
            priority: Number(el('bmPriority').value || 100),
            aliases: splitList(el('bmAliases').value),
            ambiguous_aliases: splitList(el('bmAmbiguous').value),
            required_params: splitList(el('bmParams').value),
            extract_regex: el('bmRegex').value.trim(),
            remark: el('bmRemark').value.trim(),
            is_active: true,
        };
        try {
            await api.post('/api/brand_barcodes/brands', payload);
            bootstrap.Modal.getOrCreateInstance(el('brandModal')).hide();
            toast('品牌与识别规则已保存', 'success');
            await loadBrands();
        } catch (err) {
            toast(err.message || '保存失败', 'danger');
        }
    }

    function renderPager(containerId, page, totalPages, onGo) {
        const box = el(containerId);
        if (!box) return;
        box.innerHTML = `
            <button type="button" class="btn btn-outline-secondary btn-sm" ${page <= 1 ? 'disabled' : ''} data-p="${page - 1}">上一页</button>
            <span class="align-self-center small">第 ${page} / ${totalPages} 页</span>
            <button type="button" class="btn btn-outline-secondary btn-sm" ${page >= totalPages ? 'disabled' : ''} data-p="${page + 1}">下一页</button>`;
        box.querySelectorAll('button[data-p]').forEach(btn => {
            btn.onclick = () => onGo(Number(btn.dataset.p));
        });
    }

    async function loadCatalog(page) {
        catPage = page || 1;
        const qs = new URLSearchParams({
            page: String(catPage), page_size: '30',
            brand: el('catFilterBrand').value, kw: el('catFilterKw').value.trim(),
        });
        const data = await api.get('/api/brand_barcodes/catalog?' + qs.toString());
        el('catPageInfo').textContent = `共 ${data.total} 条本地目录（另含施耐德内置只读目录）`;
        el('catalogTbody').innerHTML = (data.rows || []).map(r => {
            const idParts = [
                r.order_code ? `订货:${esc(r.order_code)}` : '',
                r.material_number ? `料号:${esc(r.material_number)}` : '',
                r.gc_code ? `G/C:${esc(r.gc_code)}` : '',
            ].filter(Boolean).join('<br>') || '-';
            const bcParts = [
                r.barcode ? `<code>${esc(r.barcode)}</code>` : '',
                r.outer_barcode ? `<div class="small text-muted">外箱: <code>${esc(r.outer_barcode)}</code></div>` : '',
            ].filter(Boolean).join('') || '-';
            const mGrade = r.model_trust_grade ? `型号:${esc(r.model_trust_grade)}级` : '型号:-';
            const bGrade = r.barcode_trust_grade ? `条码:${esc(r.barcode_trust_grade)}级` : (r.barcode ? '条码:待分级' : '无条码');
            const stBadge = r.status === 'active' ? 'success' : r.status === 'conflict' ? 'danger' : 'warning';
            const stLabel = r.status === 'pending_confirmation' ? '待确认' : r.status === 'active' ? '已启用' : r.status;
            return `
            <tr>
              <td>${esc(r.brand_name)}</td><td class="small">${idParts}</td><td>${esc(r.model || '-')}</td>
              <td>${esc(r.product_name || '-')}</td><td>${bcParts}</td>
              <td class="small">${mGrade}<br>${bGrade}</td>
              <td class="small">${esc(r.data_source)} ${esc(r.source_version)}</td>
              <td><span class="badge text-bg-${stBadge}">${esc(stLabel)}</span></td>
            </tr>`;
        }).join('') || '<tr><td colspan="8" class="text-center text-muted py-3">暂无目录数据，请导入官方目录</td></tr>';
        renderPager('catPager', data.page, data.total_pages, loadCatalog);
    }

    async function doCatalogImport(previewOnly) {
        const file = el('catFile').files && el('catFile').files[0];
        if (!file) { toast('请先选择目录文件', 'warning'); return; }
        const form = new FormData();
        form.append('file', file);
        form.append('brand_code', el('catImportBrand').value);
        form.append('data_source', el('catImportSource').value.trim() || '官方产品目录');
        form.append('source_version', el('catImportVersion').value.trim());
        form.append('preview', previewOnly ? '1' : '0');
        try {
            const data = await api.post('/api/brand_barcodes/catalog/import', form);
            const s = data.stats;
            const box = el('catImportReport');
            box.classList.remove('d-none');
            box.innerHTML = `<div class="alert alert-${s.conflict || s.error ? 'warning' : 'success'} py-2 mb-0">
                <strong>${previewOnly ? '导入预览结果' : '正式导入完成'}：</strong>
                总行数 ${s.total} · 新增 ${s.inserted} · 更新 ${s.updated} · 重复跳过 ${s.duplicate} · 冲突 ${s.conflict} · 错误 ${s.error}
                ${(data.anomalies || []).length ? '<div class="small mt-1">异常示例：' + data.anomalies.slice(0, 5).map(a => `第${a.row}行 ${esc(a.reason)}`).join('；') + '</div>' : ''}
            </div>`;
            if (!previewOnly) {
                toast('产品目录导入完成（未自动新增正式物料）', 'success');
                await loadCatalog(1);
                await loadBrands();
            }
        } catch (err) {
            toast(err.message || '导入失败', 'danger');
        }
    }

    async function loadBindings(page) {
        bindPage = page || 1;
        const qs = new URLSearchParams({
            page: String(bindPage), page_size: '30',
            brand: el('bindFilterBrand').value, kw: el('bindFilterKw').value.trim(),
        });
        const data = await api.get('/api/brand_barcodes/bindings?' + qs.toString());
        el('bindPageInfo').textContent = `共 ${data.total} 条已绑定原厂条码`;
        el('bindingsTbody').innerHTML = (data.rows || []).map(r => `
            <tr>
              <td><code>${esc(r.barcode)}</code></td><td>${esc(r.barcode_type)}</td><td>${esc(r.brand_name)}</td>
              <td>${esc(r.material_code)} · ${esc(r.material_name)}</td>
              <td>${esc(r.order_code || r.full_model)}</td>
              <td>${esc(r.package_type)}${r.package_qty ? ' ×' + r.package_qty : ''}</td>
              <td class="small">${esc(r.catalog_source)}</td><td class="small">${esc(r.created_at)}</td>
              <td>${canManage ? `<button type="button" class="btn btn-outline-danger btn-sm" data-unbind="${esc(r.barcode)}" data-mid="${r.material_id || ''}">解绑</button>` : '-'}</td>
            </tr>`).join('') || '<tr><td colspan="9" class="text-center text-muted py-3">暂无已绑定条码</td></tr>';
        renderPager('bindPager', data.page, data.total_pages, loadBindings);
    }

    async function loadHistory(page) {
        histPage = page || 1;
        const qs = new URLSearchParams({
            page: String(histPage), page_size: '40',
            brand: el('histBrandFilter').value, state: el('histStateFilter').value,
        });
        const data = await api.get('/api/brand_barcodes/history_analysis?' + qs.toString());
        const t = data.totals || {};
        el('historyKpi').innerHTML = [
            ['物料总数', t.total], ['唯一匹配', t.unique], ['重复档案', t.duplicate],
            ['可补充条码', t.can_bind_barcode], ['待确认', t.review], ['无法识别', t.unknown],
        ].map(([l, n]) => `<div class="bb-kpi-item"><div class="num">${n || 0}</div><div class="lbl">${l}</div></div>`).join('');

        el('historySummaryTbody').innerHTML = (data.summary || []).slice(0, 30).map(s => `
            <tr>
              <td class="fw-semibold">${esc(s.brand_name)}</td><td>${s.total}</td><td class="text-success">${s.unique}</td>
              <td class="text-danger fw-semibold">${s.duplicate}</td><td class="text-primary">${s.can_bind_barcode}</td>
              <td class="text-warning">${s.review}</td><td class="text-muted">${s.unknown}</td>
            </tr>`).join('');

        el('historyDetailTbody').innerHTML = (data.rows || []).map(r => {
            const checkable = canManage && r.state === 'unique' && r.brand_code !== 'other' && r.reference;
            const val = checkable ? esc(JSON.stringify({
                material_id: r.id, brand_code: r.brand_code, reference: r.reference, barcodes: r.pending_codes || [],
            })) : '';
            return `<tr>
              <td>${checkable ? `<input type="checkbox" class="hist-cb" value="${val}">` : ''}</td>
              <td>${esc(r.code)}</td><td>${esc(r.name)}</td>
              <td>${esc(r.raw_brand || '空')} → <strong>${esc(r.brand_name)}</strong></td>
              <td class="small">${esc(r.spec || '-')}</td>
              <td><code>${esc(r.reference || '-')}</code></td>
              <td>${stateLabels[r.state] || esc(r.state)}<div class="small text-muted">${esc(r.reason || '')}</div></td>
              <td class="small">${esc((r.pending_codes || []).join(', ') || '-')}</td>
            </tr>`;
        }).join('') || '<tr><td colspan="8" class="text-center text-muted py-3">无匹配明细</td></tr>';
        renderPager('histPager', data.page, data.total_pages, loadHistory);
    }

    async function loadConflicts() {
        const qs = new URLSearchParams({
            status: el('confStatusFilter').value, type: el('confTypeFilter').value, page_size: '50',
        });
        const data = await api.get('/api/brand_barcodes/conflicts?' + qs.toString());
        el('confPageInfo').textContent = `共 ${data.total} 条记录`;
        el('conflictsTbody').innerHTML = (data.rows || []).map(r => `
            <tr>
              <td>#${r.id}</td><td>${esc(r.conflict_type)}</td><td>${esc(r.brand_name || '-')}</td>
              <td><code>${esc(r.barcode || '-')}</code></td><td>${esc(r.order_code || r.full_model || '-')}</td>
              <td class="small">${esc(r.resolution_note || JSON.stringify(r.payload || {}))}</td>
              <td><span class="badge text-bg-${r.status === 'open' ? 'warning' : 'success'}">${esc(r.status)}</span></td>
              <td class="small">${esc(r.created_at)}</td>
              <td>${canManage && r.status === 'open' ? `<button type="button" class="btn btn-outline-success btn-sm" data-resolve="${r.id}">标记已处理</button>` : '-'}</td>
            </tr>`).join('') || '<tr><td colspan="9" class="text-center text-muted py-3">暂无待处理冲突或待确认记录</td></tr>';
    }

    async function loadLogs() {
        const qs = new URLSearchParams({ action: el('logActionFilter').value, page_size: '50' });
        const data = await api.get('/api/brand_barcodes/logs?' + qs.toString());
        el('logPageInfo').textContent = `共 ${data.total} 条操作日志`;
        el('logsTbody').innerHTML = (data.rows || []).map(r => `
            <tr>
              <td class="small">${esc(r.created_at)}</td><td><span class="badge text-bg-light border">${esc(r.action)}</span></td>
              <td>${esc(r.brand_name || '-')}</td><td>${esc(r.source_name)}</td><td>${esc(r.source_version || '-')}</td>
              <td class="small">${r.total_rows}/${r.inserted_rows}/${r.updated_rows}/${r.duplicate_rows}/${r.conflict_rows}/${r.error_rows}</td>
            </tr>`).join('') || '<tr><td colspan="6" class="text-center text-muted py-3">暂无日志</td></tr>';
    }

    // Tab 切换
    const safeRun = p => Promise.resolve(p).catch(err => toast((err && err.message) || '加载数据失败', 'danger'));
    el('bbTabNav').querySelectorAll('button[data-tab]').forEach(btn => {
        btn.onclick = () => {
            el('bbTabNav').querySelectorAll('button').forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            document.querySelectorAll('.bb-pane').forEach(p => p.classList.add('d-none'));
            const tab = btn.dataset.tab;
            el('pane-' + tab).classList.remove('d-none');
            if (tab === 'catalog') safeRun(loadCatalog(1));
            if (tab === 'bindings') safeRun(loadBindings(1));
            if (tab === 'history') safeRun(loadHistory(1));
            if (tab === 'conflicts') safeRun(loadConflicts());
            if (tab === 'logs') safeRun(loadLogs());
        };
    });

    el('brandSearch').oninput = renderBrands;
    el('brandGroupFilter').onchange = renderBrands;
    if (el('btnNewBrand')) el('btnNewBrand').onclick = () => openBrandModal(null);
    el('btnBrandSave').onclick = saveBrand;
    el('brandsTbody').onclick = e => {
        const btn = e.target.closest('button[data-edit-brand]');
        if (!btn) return;
        const found = allBrands.find(b => String(b.id) === btn.dataset.editBrand);
        if (found) openBrandModal(found);
    };
    if (el('btnCatPreview')) el('btnCatPreview').onclick = () => doCatalogImport(true);
    if (el('btnCatImport')) el('btnCatImport').onclick = () => doCatalogImport(false);
    el('btnCatSearch').onclick = () => loadCatalog(1);
    el('btnBindSearch').onclick = () => loadBindings(1);
    el('bindingsTbody').onclick = async e => {
        const btn = e.target.closest('button[data-unbind]');
        if (!btn || !await WMS.confirm(`确认解除条码 ${btn.dataset.unbind} 的绑定关系？`)) return;
        try {
            await api.post('/api/brand_barcodes/bindings/unbind', {
                barcode: btn.dataset.unbind,
                material_id: btn.dataset.mid ? Number(btn.dataset.mid) : null,
            });
            toast('已解除条码绑定', 'success');
            await loadBindings(bindPage);
        } catch (err) {
            toast(err.message || '解绑失败', 'danger');
        }
    };
    el('btnHistoryReload').onclick = () => loadHistory(1);
    el('btnHistDetailSearch').onclick = () => loadHistory(1);
    if (el('btnHistApply')) {
        el('btnHistApply').onclick = async () => {
            const sels = Array.from(document.querySelectorAll('.hist-cb:checked')).map(c => JSON.parse(c.value));
            if (!sels.length) { toast('请先勾选唯一匹配的历史物料', 'warning'); return; }
            if (!await WMS.confirm(`确认批量补充 ${sels.length} 条历史物料的品牌身份与条码？原物料编码、名称、规格与库存保持不变。`)) return;
            try {
                const res = await api.post('/api/brand_barcodes/history_analysis/apply', { selections: sels });
                toast(res.message || '批量补充完成', 'success');
                await loadHistory(histPage);
            } catch (err) {
                toast(err.message || '批量补充失败', 'danger');
            }
        };
    }
    el('btnConfSearch').onclick = loadConflicts;
    el('conflictsTbody').onclick = async e => {
        const btn = e.target.closest('button[data-resolve]');
        if (!btn || !await WMS.confirm('确认将此条记录标记为已处理？')) return;
        try {
            await api.post('/api/brand_barcodes/conflicts/resolve', {
                id: Number(btn.dataset.resolve), status: 'resolved', resolution_note: '电脑端人工核对已处理',
            });
            toast('已标记处理', 'success');
            await loadConflicts();
        } catch (err) {
            toast(err.message || '处理失败', 'danger');
        }
    };
    el('btnLogSearch').onclick = loadLogs;

    loadBrands().catch(err => toast(err.message || '加载品牌失败', 'danger'));
})();
