"""统一 Excel 级单据表格编辑与双向复制粘贴引擎（批一）契约与运行时测试。"""
from pathlib import Path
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
    ('out_order_add.html', 'app/templates/out_order_add.html'),
    ('document_table_form.html', 'app/templates/document_table_form.html'),
    ('adjustment_add.html', 'app/templates/adjustment_add.html'),
])
def test_batch1_templates_attach_unified_grid_without_breaking_legacy(template, script_target):
    tpl_src = (ROOT / 'app/templates' / template).read_text(encoding='utf-8')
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
