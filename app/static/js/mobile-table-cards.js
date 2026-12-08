/* WMS 移动端表格与单据卡片自动适配模块（从 app.js 拆分） */
function initMobileTableMode() {
    if (!isMobileViewport()) return;
    document.body.classList.add('wms-mobile');

    document.querySelectorAll('table').forEach(function(table) {
        var businessTableIds = ['docTable', 'adjustmentTable', 'materialTable', 'itemTable', 'bomItemsTable'];
        if (!table.classList.contains('table') && businessTableIds.indexOf(table.id) === -1) return;
        if (table.closest('.wms-mobile-card-list')) return;
        var wrapper = table.closest('.table-responsive, .table-responsive-wrapper, .wms-entry-grid-wrapper, .doc-grid-wrapper, .adjust-grid-wrapper, .tplus-table-wrapper');
        if (!wrapper) {
            wrapper = document.createElement('div');
            wrapper.className = 'table-responsive';
            table.parentNode.insertBefore(wrapper, table);
            wrapper.appendChild(table);
        }
        wrapper.classList.add('wms-mobile-table-scroll');
        table.classList.add('wms-mobile-table');
    });
}

function inputLabelFromCell(cell, index) {
    var table = cell.closest('table');
    var labels = table ? headerLabelsForTable(table) : [];
    return labels[index] || '';
}

function cloneCellControlsForMobile(row, card) {
    var cells = Array.from(row.children).filter(function(cell) { return cell.tagName === 'TD' || cell.tagName === 'TH'; });
    var title = document.createElement('div');
    title.className = 'wms-mobile-line-title';
    var rowNo = textFromCell(cells[0]) || String(Array.from(row.parentNode.children).indexOf(row) + 1);
    // XSS 防护：rowNo 来自表格单元格文本，转义后再插入 innerHTML
    title.innerHTML = '<span>明细 ' + escapeHtml(rowNo) + '</span><button type="button" class="wms-mobile-line-toggle" aria-expanded="true">收起</button>';
    card.appendChild(title);

    var fields = document.createElement('div');
    fields.className = 'wms-mobile-line-fields';
    cells.forEach(function(cell, index) {
        var label = inputLabelFromCell(cell, index);
        if (shouldSkipMobileField(label, textFromCell(cell))) return;
        var controls = Array.from(cell.querySelectorAll('input, select, textarea, button'));
        if (!controls.length && /^(操作|动作)$/.test(label)) controls = Array.from(cell.querySelectorAll('a, button'));
        if (!controls.length && !textFromCell(cell)) return;

        var field = document.createElement('div');
        field.className = /^(操作|动作)$/.test(label) ? 'wms-mobile-line-actions' : 'wms-mobile-line-field';
        var fieldLabel = document.createElement('label');
        fieldLabel.className = 'wms-mobile-line-label';
        fieldLabel.textContent = label || '字段';
        field.appendChild(fieldLabel);

        var controlWrap = document.createElement('div');
        controlWrap.className = 'wms-mobile-line-control';
        if (controls.length) {
            controls.forEach(function(control) {
                if (control.type === 'hidden') return;
                controlWrap.appendChild(control);
            });
        } else {
            controlWrap.textContent = textFromCell(cell) || '-';
        }
        field.appendChild(controlWrap);
        fields.appendChild(field);
    });
    card.appendChild(fields);

    title.querySelector('.wms-mobile-line-toggle').addEventListener('click', function() {
        var collapsed = card.classList.toggle('collapsed');
        this.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
        this.textContent = collapsed ? '展开' : '收起';
    });
}

function initMobileDocumentCards() {
    if (!isMobileViewport()) return;
    document.querySelectorAll('table.wms-entry-grid').forEach(function(table) {
        if (table.dataset.mobileLineCardsReady === 'true') return;
        var tbody = table.querySelector('tbody');
        if (!tbody) return;
        var wrapper = table.closest('.wms-entry-grid-wrapper, .tplus-table-wrapper, .table-responsive');
        if (!wrapper) return;

        var labels = headerLabelsForTable(table);
        Array.from(tbody.querySelectorAll('tr')).forEach(function(row) {
            if (row.querySelector('td[colspan]')) return;
            Array.from(row.children).forEach(function(cell, index) {
                if (cell.tagName !== 'TD' && cell.tagName !== 'TH') return;
                var label = labels[index] || '';
                cell.dataset.mobileLabel = label;
            });
        });

        table.classList.add('wms-mobile-card-table');
        wrapper.classList.add('wms-mobile-document-card-wrapper');
        table.dataset.mobileLineCardsReady = 'true';
    });
}

function initTrueMobileMode() {
    if (!isMobileViewport()) return;
    initMobileListCards();
    initMobileDocumentCards();
}

// BUG-2026-09-23-005：按钮被运行时过滤后，清理产生的连续分隔线 / 首尾分隔线。
// 注意：抽成函数是为了给列表页过滤复用，不替换 insertGlobalActionBar 里
// BUG-2026-08-27-001 那段内联匿名 filter——既有回归测试逐字断言它。
// BUG-2026-09-23-006：检测「页面自身」是否已存在指定文本的可见按钮。
//
// 背景：列表页在嵌入模式下会同时出现两套工具栏——页面自带的（服务端渲染）
// 与注入的 #cbGlobalActionBar。实测比对发现**页面自带那份更可靠**：
//   - 导出：页面栏 URL 由服务端拼装，筛选参数完整；全局栏靠 JS 从 location.search
//     反推，表单未同步到 URL 时参数会丢（BUG-2026-09-23-005 已暴露同类问题）。
//   - 模板：subcontract 页面栏打 /subcontract/download_template，全局栏打
//     /export/template/subcontract——是两个不同端点，并非等价。
//   - 导入：页面栏触发页面专属的隐藏 file input，上下文更准。
// 故重复时应保留页面栏、隐藏全局栏对应按钮。
//
// 但仅当页面**确实已有**等价入口时才隐藏：material 页面栏无「导出」、
// /sales/outbound 页面栏无「导入/导出/模板」，隐藏等于让功能凭空消失
// （违反 AGENTS.md §七 R8「修复必须有净正向价值」）。
//
// 四个坑：
//   1. 页面栏容器有三种写法（.page-header / .d-flex.mb-3 / <h1> 内联），
//      不能靠容器定位，只能全页面扫描；
//   2. 必须排除全局栏自身，否则「全局栏有导出」会自证「页面有导出」；
//   3. 必须用**严格相等**，否则「批量导出」会被「导出」误判、「批量导入」会被
//      「导入」误判——那会连页面栏的批量功能一起误伤；
//   4. 必须排除**表格内**的行级按钮。实测 warehouse.html 的「设为默认」「删除」
//      是 <tbody> 里的行内按钮，只有表格有数据行时才可见。若不排除，同一页面
//      会因数据量多寡而呈现不同的全局栏——有数据时隐藏全局栏「删除」、空表时
//      又冒出来，行为随数据漂移，不可接受。全局栏按钮是「列表级」操作，
//      对照物只能是页面工具栏区域的按钮，不能是行级按钮。
