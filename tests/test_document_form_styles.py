"""Keep document styling identical while making extracted assets cacheable."""
import ast
import hashlib
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def normalized(css):
    return re.sub(r'\s+', '', re.sub(r'/\*.*?\*/', '', css, flags=re.S))


@pytest.mark.parametrize('page', ['in_order_add', 'sales_order_add'])
def test_document_styles_load_shared_sheet_before_page_overrides(page):
    source = (ROOT / f'app/templates/{page}.html').read_text(encoding='utf-8')
    assert source.count("filename='css/document-form.css'") == 1
    assert "?v={{ config.get('STATIC_VERSION', '1.0.0') }}" in source
    inline = '\n'.join(re.findall(r'<style>(.*?)</style>', source, re.S))
    assert '.page-header {' not in inline
    assert '#materialTable thead th {' not in inline
    if page == 'in_order_add':
        assert source.index('document-form.css') < source.index('<style>')
        assert '-webkit-appearance: none;' in inline
        assert 'appearance: textfield;' in inline
    else:
        assert not inline.strip()


def test_shared_css_preserves_pre_refactor_rules_exactly():
    # Snapshot of the original sales page's full CSS, excluding comments/spacing.
    # The original inbound page differs only in its retained quantity spinner override.
    css = (ROOT / 'app/static/css/document-form.css').read_text(encoding='utf-8')
    # Keep the historical digest intact and verify the appended rules exactly.
    price_rule = ','.join(
        f'#materialTable[data-prices="0"] [data-column-key="{key}"]'
        for key in ('price', 'tax_rate', 'untaxed', 'tax', 'included')
    ) + '{display:none!important;}'
    assert normalized(css).endswith(normalized(price_rule))
    assert 'spin-button' not in css
    css = normalized(css).removesuffix(normalized(price_rule))
    # Verify the complete extra rule separately, then check every historical byte as before.
    hover_rule = (
        '#addForm:has(input[name="business_type"][value="采购入库"], input[name="business_type"][value="领料单"])'
        ':has(#materialTableBody > tr:nth-child(100)) { --wms-row-hover-duration: 0s; }'
    )
    assert css.endswith(normalized(hover_rule))
    css = css.removesuffix(normalized(hover_rule))
    transition = normalized('transition: background-color var(--wms-row-hover-duration, 0.1s) !important;')
    assert css.count(transition) == 1
    css = css.replace(transition, normalized('transition: background-color 0.1s !important;'))
    # Check both scoped overrides and the original defaults before comparing the full snapshot.
    sizing = normalized("""
        width: var(--wms-material-table-width, 100%) !important;
        table-layout: var(--wms-material-table-layout, auto) !important;
    """)
    assert css.count(sizing) == 1
    sheet = normalized((ROOT / 'app/static/css/document-sheet.css').read_text(encoding='utf-8'))
    selector = normalized('#wmsDocumentBody table[data-sheet-lines][data-sheet-columns="in_order:其他入库"]')
    assert sheet.count(selector + '{') == 1
    rule = sheet.split(selector + '{', 1)[1].split('}', 1)[0]
    for prop, value in [('width', '1px'), ('layout', 'fixed')]:
        name = '--wms-material-table-' + prop
        assert sheet.count(name + ':') == 1
        assert name + ':' + value + ';' in rule
    assert 'table-layout:var(--wms-material-table-layout);' in rule
    assert 'width:var(--wms-material-table-width);' in rule
    css = css.replace(sizing, normalized('width: 100% !important; table-layout: auto !important;'))
    assert hashlib.sha256(normalized(css).encode()).hexdigest() == 'd7b2b0d78d0be4d49fdb3cffbcfc2836c317314612eae6b251781feb96f160f2'
    assert 'spin-button' not in css


def test_shell_allows_selecting_document_text_and_only_suppresses_selection_during_resize():
    css = normalized((ROOT / 'app/static/css/shell.css').read_text(encoding='utf-8'))
    assert not re.search(r'(?:^|})\*\{[^}]*(?<![-\w])user-select:none', css)
    record_links = re.search(r'tbodytda\[href\]\{([^}]+)\}', css)
    assert record_links and {'user-select:text', '-webkit-user-drag:none'} <= set(record_links[1].split(';'))
    assert '.cb-col-resize-active*{user-select:none!important;}' in css


def version_function(tmp_path):
    tree = ast.parse((ROOT / 'app/static_assets.py').read_text(encoding='utf-8'))
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_compute_static_version')
    ns = {'os': os, '__file__': str(tmp_path / 'app.py'), '_STATIC_VERSION_EXCLUDE': ('xlsx.full.min.js',)}
    exec(compile(ast.Module(body=[function], type_ignores=[]), 'static_version', 'exec'), ns)
    return ns['_compute_static_version']


@pytest.mark.parametrize('asset', ['css/document-form.css', 'js/pages/department.js', 'css/pages/material.css', 'css/shell.css', 'js/pages/shell-navigation.js', 'js/pages/ai-assistant.js', 'js/select-refresh.js', 'js/material-cache.js', 'js/list-cache.js'])
def test_extracted_assets_change_version_on_add_update_remove(tmp_path, asset):
    compute = version_function(tmp_path)
    before = compute()
    path = tmp_path / 'static' / asset
    path.parent.mkdir(parents=True)
    path.write_text('fixture', encoding='utf-8')
    added = compute()
    assert added != before
    os.utime(path, (9999999999, 9999999999))
    updated = compute()
    assert updated != added
    assert '9999999999' in updated
    path.unlink()
    assert compute() == before


def test_vendor_xlsx_stays_out_of_cache_version(tmp_path):
    compute = version_function(tmp_path)
    before = compute()
    path = tmp_path / 'static/js/xlsx.full.min.js'
    path.parent.mkdir(parents=True)
    path.write_text('fixture', encoding='utf-8')
    assert compute() == before
