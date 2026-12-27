/* WMS 单据导出/分享文本构造与最近访问记录模块（从 app.js 拆分） */
function printStockDocumentList(module) {
    var listPrint = new URL(module.printListUrl, window.location.origin);
    listPrint.searchParams.set('document_type', module.key);
    var filterId = module.key === 'in_order' ? 'inOrderFilterWarehouseId' : 'outOrderFilterWarehouseId';
    var warehouse = document.getElementById(filterId);
    if (warehouse) {
        var applied = new URLSearchParams(window.location.search).get('warehouse_id');
        if (!warehouse.value || (applied && warehouse.value !== applied) ||
            (!applied && !warehouse.selectedOptions[0].defaultSelected)) {
            showToast('请先选择仓库并查询，再打印清单。', 'warning');
            warehouse.focus();
            return;
        }
        listPrint.searchParams.set('warehouse_id', warehouse.value);
    }
    window.open(buildReportPrintUrl(listPrint.pathname + listPrint.search), '_blank');
}

function exportCurrent(module) {
    if (module.key === 'bom' && document.getElementById('docTable')) {
        exportBomRows(module, document.getElementById('docTable'));
        return;
    }
    var id = getCurrentRecordId();
    if (id && module.detailExportUrl) {
        window.open(buildModuleUrl(module.detailExportUrl, id), '_blank');
        return;
    }
    if (!isWmsListPage(module) && !module.detailExportUrl) {
        exportVisibleTable(module);
        return;
    }
    var destination = buildCurrentFilteredUrl(module.exportUrl);
    if (destination && ['in_order', 'out_order', 'check', 'adjustment'].includes(module.key)) {
        // The initial page can select a default without putting it in location.search.
        var warehouse = document.querySelector('form[data-wms-query-presets] select[name="warehouse_id"]');
        var url = new URL(destination, window.location.origin);
        var applied = url.searchParams.get('warehouse_id');
        if (!warehouse || !warehouse.value || (applied ? applied !== warehouse.value :
                !warehouse.selectedOptions[0].defaultSelected)) {
            showToast('请先选择仓库并查询，再导出清单。', 'warning');
            if (warehouse) warehouse.focus();
            return;
        }
        url.searchParams.set('warehouse_id', warehouse.value);
        destination = url.pathname + url.search;
    }
    if (!openUrl(destination, '_blank')) exportVisibleTable(module);
}

function exportBomRows(module, table) {
    const priced = table.dataset.showPrices === '1';
    const headers = ['BOM编号', '产品编码', '版本', '物料编码', '物料名称', '规格', '单位', '用量', '损耗率'];
    if (priced) headers.push('单价', '成本');
    headers.push('用途', '备注');
    const lines = [headers.join(',')];
    const info = ['order_no', 'product_code', 'version'].map(name =>
        document.querySelector('[name="' + name + '"]')?.value || '');
    table.querySelectorAll('tbody tr').forEach(row => {
        const field = selector => (row.querySelector(selector)?.value || '').trim();
        const code = field('.material-code');
        if (!code) return;
        const unit = row.querySelector('.unit-id');
        const label = unit?.value ? unit.selectedOptions[0]?.textContent.trim() : field('.material-unit');
        const cells = info.concat(code, field('.material-name'), field('.material-spec'), label,
            field('.line-qty'), field('.line-scrap-rate'));
        if (priced) cells.push(field('.line-price'), field('.line-amount'));
        cells.push(field('.line-usage'), field('.line-remark'));
        lines.push(cells.map(csvEscape).join(','));
    });
    if (lines.length === 1) return showToast('当前没有可导出的子件', 'warning');
    downloadBlob('\ufeff' + lines.join('\r\n'), getModuleFilename(module, '导出.csv'), 'text/csv;charset=utf-8');
}

function openTemplate(module) {
    if (!openUrl(module.templateUrl, '_blank')) downloadFallbackTemplate(module);
}

function normalizeShareText(value) {
    return String(value == null ? '' : value).replace(/\s+/g, ' ').trim();
}

function getShareCellText(cell) {
    if (!cell) return '';
    var clone = cell.cloneNode(true);
    clone.querySelectorAll('button, input, select, textarea, .resize-handle, .col-resize, script, style, i, svg').forEach(function(node) {
        node.remove();
    });
    return normalizeShareText(clone.innerText || clone.textContent || '');
}

function isShareColumn(label) {
    label = normalizeShareText(label);
    if (!label) return false;
    return !/^(操作|标签|选择)$/.test(label);
}

function isVisibleTableCell(cell) {
    if (!cell) return false;
    return window.getComputedStyle(cell).display !== 'none';
}

function buildDocumentShareText(module) {
    var parts = [];
    var title = normalizeShareText(
        (document.querySelector('.order-title') || document.querySelector('h1, h2, .page-title'))?.textContent
    ) || document.title || '单据';
    parts.push(title);

    var infoItems = Array.from(document.querySelectorAll('.order-info-card .info-item')).map(function(item) {
        var label = normalizeShareText(item.querySelector('.info-label')?.textContent);
        var value = normalizeShareText(item.querySelector('.info-value')?.textContent);
        return label && value ? label + '：' + value : '';
    }).filter(Boolean);

    if (infoItems.length) {
        parts.push('', '单据信息');
        infoItems.forEach(function(line) { parts.push(line); });
    }

    var table = document.querySelector('#itemTable') || document.querySelector('.order-table-container table');
    if (table) {
        var sectionTitle = normalizeShareText(document.querySelector('.order-table-container .table-header-custom')?.textContent) || '单据明细';
        var headerCells = Array.from(table.querySelectorAll('thead th'));
        var includedIndexes = [];
        var headers = [];

        headerCells.forEach(function(th, index) {
            var label = getShareCellText(th);
            if (isVisibleTableCell(th) && isShareColumn(label)) {
                includedIndexes.push(index);
                headers.push(label);
            }
        });

        var detailLines = [];
        Array.from(table.querySelectorAll('tbody tr')).forEach(function(row) {
            if (row.querySelector('.empty-state')) return;
            var values = includedIndexes.map(function(index) {
                return getShareCellText(row.cells[index]) || '-';
            });
            if (values.some(function(value) { return value && value !== '-'; })) {
                detailLines.push(values.join(' | '));
            }
        });

        if (headers.length && detailLines.length) {
            parts.push('', sectionTitle);
            parts.push(headers.join(' | '));
            detailLines.forEach(function(line) { parts.push(line); });
        }

        var totalLines = Array.from(table.querySelectorAll('tfoot tr')).map(function(row) {
            return Array.from(row.cells).map(getShareCellText).filter(Boolean).join(' | ');
        }).filter(Boolean);
        if (totalLines.length) {
            parts.push('', '合计');
            totalLines.forEach(function(line) { parts.push(line); });
        }
    }

    var text = parts.join('\n').replace(/\n{3,}/g, '\n\n').trim();
    var hasDocumentContent = infoItems.length || table;
    return hasDocumentContent ? text : '';
}

function shareImageFile(blob, filename, title) {
    var file = new File([blob], filename, { type: 'image/png' });
    if (navigator.clipboard && window.ClipboardItem) {
        return navigator.clipboard.write([
            new ClipboardItem({ 'image/png': blob })
        ]).then(function() {
            showToast('单据图片已复制，打开微信聊天框粘贴即可发送', 'success', 4200);
        }).catch(function() {
            downloadBlob(blob, filename, 'image/png');
            showToast('图片复制失败，已下载单据图片', 'warning', 3200);
        });
    }
    downloadBlob(blob, filename, 'image/png');
    showToast('单据图片已生成并下载', 'success', 2600);
    return Promise.resolve();
}

// 最近访问管理
function initRecentVisits() {
    const STORAGE_KEY = 'wms:recent-visits';
    const MAX_VISITS = 10;
    const currentPath = window.location.pathname;

    // 排除不需要记录的页面
    if (currentPath === '/' || currentPath.includes('/login') || currentPath.includes('/logout')) {
        return;
    }

    // 获取当前页面信息
    const pageInfo = {
        path: currentPath,
        title: document.title || currentPath,
        timestamp: Date.now()
    };

    // 读取现有记录
    let recentVisits = [];
    try {
        const stored = localStorage.getItem(STORAGE_KEY);
        if (stored) {
            recentVisits = JSON.parse(stored);
        }
    } catch (e) {
        console.warn('读取最近访问记录失败:', e);
    }

    // 移除重复项
    recentVisits = recentVisits.filter(item => item.path !== currentPath);

    // 添加到开头
    recentVisits.unshift(pageInfo);

    // 限制数量
    if (recentVisits.length > MAX_VISITS) {
        recentVisits = recentVisits.slice(0, MAX_VISITS);
    }

    // 保存
    try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(recentVisits));
    } catch (e) {
        console.warn('保存最近访问记录失败:', e);
    }
}

// 获取最近访问列表
function getRecentVisits() {
    try {
        const stored = localStorage.getItem('wms:recent-visits');
        return stored ? JSON.parse(stored) : [];
    } catch (e) {
        console.warn('读取最近访问记录失败:', e);
        return [];
    }
}


(function () {
    // 桌面工作台 iframe 嵌入模式下，左键点击站内非导出/打印的 target="_blank" 单据链接时自动以父壳层新页签打开。
    if (typeof document === 'undefined' || typeof window === 'undefined') return;
    document.addEventListener('DOMContentLoaded', function () {
        if (typeof isWmsEmbeddedPage !== 'function' || !isWmsEmbeddedPage()) return;
        let parentTabs = null;
        try {
            if (window.parent && window.parent !== window && window.parent.WmsTabs && typeof window.parent.WmsTabs.open === 'function') {
                parentTabs = window.parent.WmsTabs;
            }
        } catch (err) {
            return;
        }
        if (!parentTabs) return;
        document.addEventListener('click', function (event) {
            if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            const link = event.target && event.target.closest ? event.target.closest('a[href][target="_blank"]') : null;
            if (!link || link.hasAttribute('download')) return;
            const rawHref = (link.getAttribute('href') || '').trim();
            if (!rawHref || rawHref === '#' || rawHref.startsWith('javascript:')) return;
            let parsed;
            try {
                parsed = new URL(rawHref, window.location.origin);
            } catch (err) {
                return;
            }
            if (parsed.origin !== window.location.origin) return;
            const pathLower = parsed.pathname.toLowerCase();
            if (pathLower.includes('/export') || pathLower.includes('/print') || pathLower.includes('/download')
                    || parsed.searchParams.get('export') === 'excel' || parsed.searchParams.has('download')) {
                return;
            }
            event.preventDefault();
            const title = (link.dataset && link.dataset.tabTitle) || link.getAttribute('title') || (link.textContent || '').trim() || parsed.pathname;
            if (parentTabs.openFrom) parentTabs.openFrom(parsed.pathname + parsed.search + parsed.hash, title, window);
            else parentTabs.open(parsed.pathname + parsed.search + parsed.hash, title);
        });
    });
})();
