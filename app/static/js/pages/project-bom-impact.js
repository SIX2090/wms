(() => {
    'use strict';
    const statuses = {draft: '草稿', pending: '待办', approved: '已审批', confirmed: '已确认',
        completed: '已完成', partial: '部分到货', closed: '已结案', ordered: '已下单',
        rejected: '已驳回', cancelled: '已取消'};
    const qty = value => value ?? '待核';
    const label = ready => ready ? '已领齐' : '未领齐或待核';
    const add = (parent, tag, text, cls = '') => {
        const node = document.createElement(tag);
        if (text != null) node.textContent = text;
        if (cls) node.className = cls;
        parent.append(node);
        return node;
    };
    function link(parent, number, url) {
        if (!url) return add(parent, 'span', number);
        const a = add(parent, 'a', number);
        a.href = url;
        a.target = '_blank';
        a.rel = 'noopener';
    }
    function reference(parent, doc) {
        const p = add(parent, 'div', doc.kind + ' ');
        link(p, doc.number, doc.url);
        p.append(' · 明细 ' + doc.line_id + ' · ' + (statuses[doc.status] || doc.status) +
            ' · 数量 ' + doc.quantity + ' · ' + (doc.warehouse || '仓库待核') + ' · ' + (doc.date || '日期待核'));
        if (doc.version) p.append(' · V' + doc.version);
        if (doc.due) p.append(' · 到货日 ' + doc.due);
        if (doc.outstanding != null) p.append(' · 未收 ' + doc.outstanding + ' · 确认 ' + doc.promised +
            ' · 原交期 ' + (doc.expected || '未定'));
    }
    function source(line) {
        if (!line) return '无';
        return [line.cab, line.pos, line.code, line.qty + line.unit, line.mode, line.arg, line.note].filter(Boolean).join(' ');
    }
    function material(parent, row) {
        const details = add(parent, 'details', null, 'border-top py-2');
        details.dataset.material = row.material_id;
        const change = row.unit_pending ? '单位待核' : !row.before ? '新增' : !row.after ? '删除' :
            row.change > 0 ? '+' + row.change : row.change < 0 ? String(row.change) : '用量不变';
        const summary = add(details, 'summary', row.code + ' ' + row.name + '　' +
            row.before + (row.old_unit || row.unit) + ' → ' + row.after + row.unit + '（' + change + '）');
        summary.append('　净领 ' + row.net + '　仍需领 ' + qty(row.still_needed) + '　按期缺 ' + qty(row.shortage));
        if (row.surplus) add(summary, 'strong', '　超计划 ' + row.surplus, 'text-danger');
        if (row.draft_excess) add(summary, 'strong', '　草稿超出 ' + row.draft_excess, 'text-danger');
        if (row.outstanding) summary.append('　采购未收 ' + row.outstanding);
        const body = add(details, 'div', null, 'ps-3 py-2');
        if (row.old_line_id) add(body, 'div', '生效版明细 ' + row.old_line_id, 'small');
        add(body, 'div', '实领 ' + row.issued + '　实退 ' + row.returned + '　待领草稿 ' + row.pending_issue +
            '　可再开领料 ' + qty(row.available_to_issue));
        add(body, 'div', '本单专属 · 请购未下单 ' + row.unordered + '　采购未收 ' + row.outstanding +
            '　按期确认 ' + row.inbound + '　预计迟到 ' + row.late + '　已收 ' + row.received +
            '　已退 ' + row.purchase_returned + '　终止 ' + row.terminated);
        add(body, 'div', '跨工单试算 · 分到现货 ' + qty(row.stock_used) + '　今天实物缺 ' +
            qty(row.physical_shortage) + '　分到按期供应 ' + qty(row.arrival_quantity) +
            '　建议新增请购 ' + qty(row.requestable));
        for (const message of row.advice) add(body, 'div', message, 'fw-semibold');
        row.documents.forEach(doc => reference(body, doc));
    }
    WMS.renderProjectBomImpact = (container, impact) => {
        container.replaceChildren();
        const title = add(container, 'h3', '变更影响 · ' + impact.contract_no + '　', 'h6 fw-bold');
        if (impact.work_order_no) link(title, impact.work_order_no, impact.work_url);
        title.append('　' + (impact.version ? 'V' + impact.version + ' → 候选版' : '首版试算'));
        add(container, 'div', (impact.warehouse || '发料仓待核') + ' · 需料日 ' + (impact.required_date || '未定') +
            ' · 展开物料核对原单。试算不锁库，不会修改领退料、采购和完工记录。', 'small');
        const f = impact.finish;
        if (f.planned != null) {
            const text = '计划 ' + f.planned + '　已完工 ' + f.completed + '　剩余计划 ' + f.remaining_plan +
                '　待入库草稿 ' + f.pending +
                '　剩余可办 ' + f.remaining + '　末批条件 ' + label(f.ready_before) + ' → ' + label(f.ready_after);
            if (f.documents.length) {
                const details = add(container, 'details');
                add(details, 'summary', text);
                f.documents.forEach(doc => reference(details, doc));
            } else add(container, 'div', text);
        }
        if (f.message) add(container, 'div', f.message, 'fw-semibold');
        for (const sale of impact.sales) {
            add(container, 'div', '销售来源行 ' + sale.line_id + '　' + (sale.before ?? '无') +
                ' → ' + (sale.after ?? '失效，请核对原单'));
            if (sale.document) reference(container, sale.document);
        }
        if (impact.sources.length || impact.old_scope !== impact.scope) {
            const details = add(container, 'details');
            add(details, 'summary', '来源变化 ' + impact.sources.length + ' 行 · 预留范围 ' +
                (impact.old_scope || '无') + ' → ' + (impact.scope || '无'));
            for (const line of impact.sources) add(details, 'div', line.kind + ' ' + line.id + '　' +
                source(line.before) + ' → ' + source(line.after));
        }
        const changes = impact.rows.filter(row => row.change !== 0);
        for (const row of changes) material(container, row);
        const rest = impact.rows.filter(row => row.change === 0);
        if (rest.length) {
            const details = add(container, 'details');
            add(details, 'summary', '用量未变 ' + rest.length + ' 种，展开核对执行情况');
            rest.forEach(row => material(details, row));
        }
    };
})();
