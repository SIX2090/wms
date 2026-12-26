;(globalThis.WmsSheet?.events(document) || document).addEventListener('DOMContentLoaded', function () {
    WMS.ProductReceiptGrid.init({
        addRow: addNewRow,
        calculate: calcAmount,
        fillCode: function (row, code) {
            const material = findMaterialByCode(code);
            if (material) fillMaterialFields(row, material);
        }
    });
    const hint = document.createElement('div');
    hint.className = 'small text-muted mb-2';
    hint.textContent = '支持 Excel/WPS 单列、单行和区域粘贴。五列顺序：箱体编号、物料名称、规格、单位、数量；点击箱体编号单元格后粘贴。点击列名/序号选择整列/整行，Shift+点击选择区域，Ctrl+C复制。新物料编码留空，保存时自动编号。';
    document.getElementById('materialTable').parentNode.before(hint);
});
