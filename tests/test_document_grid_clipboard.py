"""统一 Excel 级单据表格编辑与双向复制粘贴引擎（批一 + 批二 + 批三）契约与运行时测试。"""
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_document_grid_clipboard_node_runtime():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js required')
    result = subprocess.run(
        [node, str(ROOT / 'tests/frontend_document_grid_clipboard.cjs')],
        capture_output=True, text=True, encoding='utf-8', timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('template,script_target', [
    ('in_order_add.html', 'app/static/js/pages/in-order-add.js'),
    ('out_order_add.html', 'app/static/js/pages/out-order-add.js'),
    ('document_table_form.html', 'app/templates/document_table_form.html'),
    ('adjustment_add.html', 'app/templates/adjustment_add.html'),
])
def test_batch1_templates_attach_unified_grid_without_breaking_legacy(template, script_target):
    from tests.frontend_page_source import page_source
    tpl_src = page_source(ROOT / 'app/templates' / template)
    assert "filename='css/document-grid-clipboard.css'" in tpl_src
    assert "filename='js/document-grid-clipboard.js'" in tpl_src
    # 保留既有兜底粘贴导入弹窗
    assert 'showPasteModal()' in tpl_src
    js_src = (ROOT / script_target).read_text(encoding='utf-8')
    assert 'WMS.DocumentGrid.attach(' in js_src


def test_legacy_paste_scripts_yield_when_unified_grid_active():
    for rel in (
        'app/static/js/material-code-paste.js',
        'app/static/js/quantity-column-paste.js',
        'app/static/js/product-receipt-grid.js',
    ):
        src = (ROOT / rel).read_text(encoding='utf-8')
        assert 'documentGridActive' in src, f'{rel} 缺少统一引擎防双触发守卫'


@pytest.mark.parametrize('template,script_target,legacy_markers', [
    ('sales_order_add.html', 'app/templates/sales_order_add.html', ('id="pasteBtn"', 'openSalesBatchDialog', 'rowActions:')),
    ('sales_order_edit.html', 'app/templates/sales_order_edit.html', ('id="pasteBtn"', 'openSalesBatchDialog', 'rowActions:')),
    ('purchase_request_add.html', 'app/templates/purchase_request_add.html', ('registerDetailRowActions(', 'insertRowBefore', 'copyRowAfter', 'rowActions:')),
    ('purchase_order_add.html', 'app/templates/purchase_order_add.html', ('registerDetailRowActions(', 'insertRowBefore', 'copyRowAfter', 'rowActions:')),
    ('after_sale_out_add.html', 'app/static/js/pages/after-sale-out-add.js', ('registerDetailRowActions(', 'insertRowBefore', 'copyRowAfter', 'rowActions:')),
    ('opening_stock.html', 'app/static/js/pages/opening-stock.js', ('canDeleteRow:', 'scheduleDraftSave()', 'rowActions:')),
    ('subcontract_issue.html', 'app/templates/subcontract_issue.html', ('registerDetailRowActions(', 'insertItemRowBefore', 'copyItemRow', 'rowActions:')),
    ('subcontract_receive.html', 'app/templates/subcontract_receive.html', ('registerDetailRowActions(', 'insertItemRowBefore', 'copyItemRow', 'rowActions:')),
])
def test_batch2_templates_attach_unified_grid_without_breaking_legacy(template, script_target, legacy_markers):
    from tests.frontend_page_source import page_source
    tpl_src = page_source(ROOT / 'app/templates' / template)
    assert "filename='css/document-grid-clipboard.css'" in tpl_src
    assert "filename='js/document-grid-clipboard.js'" in tpl_src
    js_src = (ROOT / script_target).read_text(encoding='utf-8')
    assert 'WMS.DocumentGrid.attach(' in js_src
    for marker in legacy_markers:
        assert marker in js_src or marker in tpl_src, f'{template} 缺少既有能力标记 {marker}'


def test_opening_stock_preserves_paste_modal_and_saved_line_protection():
    tpl_src = (ROOT / 'app/templates/opening_stock.html').read_text(encoding='utf-8')
    js_src = (ROOT / 'app/static/js/pages/opening-stock.js').read_text(encoding='utf-8')
    assert 'id="pasteImportModal"' in tpl_src
    assert 'data-column-key="material_code"' in tpl_src
    assert 'canDeleteRow:' in js_src
    assert 'rows[idx].line_id' in js_src


@pytest.mark.parametrize('template,table_id', [
    ('in_order_detail.html', 'materialTable'),
    ('out_order_detail.html', 'materialTable'),
    ('purchase_request_detail.html', 'materialTable'),
    ('purchase_order_detail.html', 'materialTable'),
    ('sales_order_detail.html', 'materialTable'),
    ('after_sale_out_detail.html', 'materialTable'),
    ('subcontract_detail.html', 'productTable'),
    ('opening_stock_read.html', 'openingStockReadTable'),
])
def test_batch3_detail_templates_attach_readonly_grid(template, table_id):
    from tests.frontend_page_source import page_source
    tpl_src = page_source(ROOT / 'app/templates' / template)
    assert "filename='css/document-grid-clipboard.css'" in tpl_src
    assert "filename='js/document-grid-clipboard.js'" in tpl_src
    assert f"attachReadonly('{table_id}')" in tpl_src


def test_excel_table_yields_multi_cell_copy_to_unified_grid():
    src = (ROOT / 'app/static/js/excel-table.js').read_text(encoding='utf-8')
    assert '_wmsDocumentGridInstance' in src
    assert 'getSelectionRect' in src


def test_unified_grid_yields_to_legacy_keydown_and_filldown():
    grid_src = (ROOT / 'app/static/js/document-grid-clipboard.js').read_text(encoding='utf-8')
    app_src = (ROOT / 'app/static/js/app.js').read_text(encoding='utf-8')
    assert 'if (event.defaultPrevented) return;' in grid_src
    assert '.wms-contract-dropdown' in grid_src
    assert '.material-quick-dropdown' in grid_src
    assert '.sc-material-dropdown' in grid_src
    # WmsFillDown 尊重 defaultPrevented，避免与选区 Ctrl+D 双触发越界覆盖
    fill_idx = app_src.index('Ctrl+D / Cmd+D')
    assert 'if (e.defaultPrevented) return;' in app_src[fill_idx:fill_idx + 400]


def test_audit_fixes_page_hooks_and_guards():
    # A-01: 7 套编辑页 + 2 套委外弹窗全部配置隐藏元数据快照恢复
    for rel, markers in (
        ('app/templates/sales_order_edit.html', ('captureRowMeta:', 'restoreRowMeta:', 'salesLineId', '_salesSnapshot')),
        ('app/templates/purchase_order_add.html', ('captureRowMeta:', 'restoreRowMeta:', '_purchaseSnapshot')),
        ('app/templates/purchase_request_add.html', ('captureRowMeta:', 'restoreRowMeta:', '_requestOriginal', 'supplierId')),
        ('app/static/js/pages/after-sale-out-add.js', ('captureRowMeta:', 'restoreRowMeta:', '_afterSaleOriginal')),
        ('app/static/js/pages/out-order-add.js', ('captureRowMeta:', 'restoreRowMeta:', 'salesSourceId', 'sourceInItemId')),
        ('app/static/js/pages/in-order-add.js', ('captureRowMeta:', 'restoreRowMeta:', 'sourcePurchaseOrderItemId', 'allowSeries: true')),
        ('app/templates/document_table_form.html', ('captureRowMeta:', 'restoreRowMeta:', 'checkLineId', '_bomOriginal')),
        ('app/templates/subcontract_issue.html', ('captureRowMeta:', 'restoreRowMeta:', 'hide.bs.modal', 'clearSelection')),
        ('app/templates/subcontract_receive.html', ('captureRowMeta:', 'restoreRowMeta:', 'hide.bs.modal', 'clearSelection')),
    ):
        src = (ROOT / rel).read_text(encoding='utf-8')
        for marker in markers:
            assert marker in src, f'{rel} 缺少审计修复守卫标记 {marker}'

    # A-02 & A-08: 期初库存已建账行锁定、仓库前置校验与排序暂停守卫
    opening_src = (ROOT / 'app/static/js/pages/opening-stock.js').read_text(encoding='utf-8')
    assert 'isCellLocked:' in opening_src
    assert '未匹配到仓库' in opening_src
    assert 'clearSelection' in opening_src
    table_src = (ROOT / 'app/static/js/table-enhancements.js').read_text(encoding='utf-8')
    assert "table.dataset.detailSortSuspend === '1'" in table_src


def test_material_api_by_codes_case_insensitive_lookup(bom_case):
    """A-05：/material/api/by_codes 支持大小写不敏感查码（与单行手输同口径）。"""
    client, _ids = bom_case
    resp = client.get('/material/api/by_codes?code=b-m')
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload['status'] == 'success'
    assert len(payload['data']) == 1
    assert payload['data'][0]['code'] == 'B-M'

    # 混合大小写重复码去重
    resp_dup = client.get('/material/api/by_codes?code=b-m&code=B-M')
    assert resp_dup.status_code == 200
    assert len(resp_dup.get_json()['data']) == 1

    # 超 100 字符编码仍按规范返回 400
    resp_long = client.get('/material/api/by_codes?code=' + ('X' * 101))
    assert resp_long.status_code == 400


def test_wps_context_menu_and_redundant_action_column_removed():
    """全站单据右键菜单升级为 WPS 风格（支持一次上方/下方插入 N 行）并移除明细表冗余操作列。"""
    grid_src = (ROOT / 'app/static/js/document-grid-clipboard.js').read_text(encoding='utf-8')
    app_src = (ROOT / 'app/static/js/app.js').read_text(encoding='utf-8')
    for marker in ('在上方插入行', '在下方插入行', 'doc-grid-context-count-input', 'internalClipboardText', 'insertRowsRelative'):
        assert marker in grid_src, f'document-grid-clipboard.js 缺少 {marker}'
    for marker in ('在上方插入行', '在下方插入行', 'wms-row-context-count-input', '保存当前新增行'):
        assert marker in app_src, f'app.js 缺少 {marker}'

    # 12 类可编辑单据模板 + 2 个独立 JS 均已移除明细表操作列
    for rel in (
        'app/templates/in_order_add.html',
        'app/static/js/pages/in-order-add.js',
        'app/static/js/pages/out-order-add.js',
        'app/templates/document_table_form.html',
        'app/templates/adjustment_add.html',
        'app/static/js/pages/after-sale-out-add.js',
        'app/templates/opening_stock.html',
        'app/static/js/pages/opening-stock.js',
        'app/templates/purchase_request_add.html',
        'app/templates/purchase_order_add.html',
        'app/templates/sales_order_add.html',
        'app/templates/sales_order_edit.html',
        'app/templates/subcontract_issue.html',
        'app/templates/subcontract_receive.html',
    ):
        src = (ROOT / rel).read_text(encoding='utf-8')
        if rel in ('app/templates/subcontract_issue.html', 'app/templates/subcontract_receive.html'):
            # 发料、收货的主列表与可编辑明细共用模板。仅主列表允许保留操作列。
            listing = re.search(r'<table\b[^>]*\bid="dataTable"[^>]*>.*?</table>', src, re.S)
            assert listing and 'data-wms-column-context="list"' in listing[0], rel
            assert '<th data-column-key="actions">操作</th>' in listing[0], rel
            assert '<td data-column-key="actions">' in listing[0], rel
            src = src[:listing.start()] + src[listing.end():]
            assert 'id="itemTable" data-sheet-lines' in src and 'id="itemTableBody"' in src, rel
            assert 'data-column-key="action"' not in src, rel
        assert 'data-column-key="actions"' not in src, f'{rel} 仍残留明细表操作列 data-column-key="actions"'

    # 3 类草稿可编辑详情页已移除冗余操作列并接入 insertAbove/insertBelow/saveInline
    for rel in (
        'app/templates/in_order_detail.html',
        'app/templates/out_order_detail.html',
        'app/templates/subcontract_detail.html',
    ):
        src = (ROOT / rel).read_text(encoding='utf-8')
        assert 'insertAbove:' in src and 'insertBelow:' in src and 'saveInline:' in src, f'{rel} 未接入 WPS 批量插行/保存动作'
        assert 'data-column-key="action"' not in src and 'data-column-key="actions"' not in src, f'{rel} 仍残留操作列'

    # 页签嵌入模式下每张单据已有页签 × 关闭，隐藏卡片标题右侧孤立的取消/返回按钮（保留 DOM 供删除后跳转与独立页访问）
    css_src = (ROOT / 'app/static/css/custom.css').read_text(encoding='utf-8')
    assert 'body.embedded-page.cb-form-actionbar .wms-entry-secondary-actions > [data-wms-back]' in css_src
