(() => {
    'use strict';
    const node = (tag, parent, text, cls) => {
        const el = document.createElement(tag);
        if (text != null) el.textContent = text;
        if (cls) el.className = cls;
        parent.appendChild(el);
        return el;
    };
    for (const root of document.querySelectorAll('[data-material-control]')) {
        if (root.dataset.bound) continue;
        root.dataset.bound = '1';
        const scope = root.dataset.materialControl;
        const vendor = scope === 'vendor';
        const message = root.querySelector('[role=status]');
        const body = root.querySelector('[data-body]');
        const endpoint = () => '/api/material-control/' + scope + '/' +
            (scope === 'pack' ? document.getElementById('edit_id').value : root.dataset.key);
        const group = () => node('div', body, null, 'd-flex flex-wrap gap-2 align-items-end py-2 border-bottom');
        function field(parent, key, title, value = '', type = 'text') {
            const label = node('label', parent, title, 'd-block');
            const input = node(type === 'select' ? 'select' : 'input', label, null, 'form-control form-control-sm');
            if (type !== 'select') input.type = type;
            input.dataset.field = key;
            input.style.width = type === 'number' ? '7rem' : '11rem';
            if (type === 'number') { input.min = 0; input.step = '0.01'; }
            input.value = value ?? '';
            return input;
        }
        function button(parent, title, fn) {
            const btn = node('button', parent, title, 'btn btn-sm btn-outline-primary');
            btn.type = 'button';
            btn.addEventListener('click', fn);
            return btn;
        }
        let active = 0;
        async function refresh() {
            const url = endpoint(), index = ++active;
            message.textContent = '正在核对…';
            body.replaceChildren();
            try {
                const data = await WMS.api.getRaw(url);
                if (index !== active || url !== endpoint()) return;
                message.textContent = '';
                render(data, url);
            } catch (e) { message.textContent = e.message; }
        }
        function render(data, url) {
            function save(parent, title, action, fixed = {}) {
                if (!data.editable) return;
                const btn = button(parent, title, async () => {
                    if (btn.disabled || endpoint() !== url) return;
                    const payload = {token: data.token, action, ...fixed};
                    parent.querySelectorAll('[data-field]').forEach(input => {
                        if (input.value !== '') payload[input.dataset.field] = input.value;
                    });
                    btn.disabled = true;
                    try {
                        const result = await WMS.api.postRaw(url, payload, {headers: {'X-Idempotency-Key': crypto.randomUUID?.() || Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-')}});
                        await refresh();
                        message.textContent = '已保存。';
                        if (action === 'issue') {
                            const link = node('a', message, '查看领料草稿');
                            link.href = '/requisition/' + result.id;
                        }
                    } catch (e) { message.textContent = e.message; btn.disabled = false; }
                });
            }
            button(body, '刷新', refresh);
            if (scope === 'pack') {
                node('p', body, '固定包装按物料单独保存。变长卷按实测基本量录入。修改仅影响后续新单。');
                for (const r of [...data.rows, {}]) {
                    const line = group();
                    node('strong', line, r.label || '添加包装');
                    const unit = field(line, 'unit', '副单位', '', 'select');
                    for (const opt of root.querySelector('template').content.querySelectorAll('option')) {
                        if (+opt.value !== data.base && (!r.id || +opt.value === r.unit_id)) unit.appendChild(opt.cloneNode(true));
                    }
                    field(line, 'ratio', '每包装的基本量', r.ratio).inputMode = 'decimal';
                    const purpose = field(line, 'purpose', '适用业务', '', 'select');
                    for (const [key, label] of [['both','采购与手工入库'], ['purchase','采购订单'], ['receipt','手工入库']]) {
                        purpose.add(new Option(label, key));
                    }
                    purpose.value = r.purpose || 'both';
                    field(line, 'barcode', '包装条码（选填）', r.barcode);
                    save(line, r.id ? '保存修改' : '添加', 'pack', {rule:r.id});
                    if (r.id) save(line, '停用', 'disable', {rule:r.id});
                }
                return;
            }
            if (!vendor && data.editable) {
                node('p', body, '本工单单向替代。维护后随下达或下次工程总表发布生效，已冻结的版本保持原规则。');
                for (const r of data.rules) {
                    const line = group();
                    node('span', line, '待发布 · ' + r.ratio + ' × ' + r.code + ' 抵 1 × ' + r.original_code);
                    save(line, '停用后续版本', 'disable', {rule:r.id});
                }
                const edit = group();
                field(edit, 'original_code', '原料编码');
                field(edit, 'code', '替代料编码');
                field(edit, 'ratio', '每 1 原料需替代量');
                field(edit, 'begin', '生效日（选填）', '', 'date');
                field(edit, 'end', '截止日（选填）', '', 'date');
                save(edit, '保存替代关系', 'rule');
                for (const r of data.options) {
                    const line = group();
                    node('strong', line, r.original_code + ' 可领 ' + r.remaining + ' · ' + r.code + ' 本仓 ' + r.stock);
                    const qty = field(line, 'quantity', '实领 ' + r.code, '', 'number');
                    const out = node('span', line, '每 ' + r.ratio + ' 抵 1');
                    qty.oninput = () => { out.textContent = '折合 ' + r.original_code + ' ' + (+qty.value / +r.ratio).toFixed(2); };
                    field(line, 'reason', '替代原因');
                    field(line, 'location', '库位（启用时填写）');
                    save(line, '生成领料草稿', 'issue', {rule:r.id});
                }
            }
            node('p', body, vendor ? '按当前委外单共用原料核对。理论耗用不代表实耗。退回在途须有凭证。' :
                 '累计实耗与报废按实物记录。可用与待回收为本次盘点余额。核对不扣库存。', 'mt-3');
            if (!data.rows.length) node('p', body, '尚无可核对的发料记录。');
            for (const r of data.rows) {
                const label = [r.code, r.source, '行 #' + r.line, r.warehouse, '实发 ' + r.issued,
                    '已退 ' + (r.returned ?? '待核'), vendor ? '理论耗用 ' + (r.theoretical ?? '未知') : '原计划 ' + (r.planned ?? '未知'),
                    (vendor ? '理论余料 ' : '净领 ') + (r.net ?? '待核') + ' ' + (r.unit || ''),
                    r.equivalent != null ? '原料等效 ' + r.equivalent : '',
                    r.warning, '差额 ' + (r.gap ?? '待核'), r.stale ? '请重新核对' : r.checked ? '已核清' : '待核'];
                node('strong', body, label.filter(Boolean).join(' · '), 'd-block mt-2');
                if (vendor) for (const link of r.links) node('div', body, link.join(' · '));
                const line = group();
                const fields = vendor ? {balance:'供应商实存', transit:'已发回未收'} :
                    {consumed:'累计产品实耗', balance:'车间可用', recover:'待回收', scrap:'累计报废'};
                for (const [key, title] of Object.entries(fields)) field(line, key, title, r[key], 'number').readOnly = !data.editable;
                if (vendor) {
                    for (const [key, title] of Object.entries({vendor_used:'实耗（选填）',vendor_loss:'损耗',vendor_wip:'在制'})) {
                        field(line, key, title, r[key], 'number').readOnly = !data.editable;
                    }
                    if (r.actual_gap != null) node('span', line, '实耗口径差额 ' + r.actual_gap);
                }
                field(line, 'reason', '原因', '').readOnly = !data.editable;
                field(line, 'proof', '凭证', r.proof).readOnly = !data.editable;
                const args = vendor ? {material:r.material} : {line:r.line};
                save(line, '保存核对', vendor ? 'count' : 'usage', args);
                save(line, '暂存', vendor ? 'count' : 'usage', {...args, draft:true});
                if (data.history.some(h => h.facts.line === r.line)) save(line, '撤回核对', 'withdraw', args);
            }
            if (data.history.length) {
                const log = node('details', body);
                node('summary', log, '历次核对记录（' + data.history.length + '）');
                for (const h of data.history) {
                    const v = h.values;
                    node('div', log, [h.time, '经办人 #' + h.operator, h.facts.source, '行 #' + h.facts.line,
                        h.action === 'withdraw' ? '已撤回' : h.checked ? '核清' : '待核', '余额 ' + (v.balance ?? '未报'),
                        vendor ? '在途 ' + v.transit : '实耗 ' + v.consumed + ' 待回收 ' + v.recover + ' 报废 ' + v.scrap,
                        '差额 ' + (h.gap ?? '未知'), v.reason, v.proof].join(' · '));
                }
            }
        }
        root.addEventListener('toggle', () => { if (root.open) refresh(); });
        root.closest('.modal')?.addEventListener('hidden.bs.modal', () => { root.open = false; body.replaceChildren(); });
    }
})();
