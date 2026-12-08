"""2026-12-08 前端专项整改批 3 回归测试：单据样式收敛 + !important 压降 ≥60% + app.js 拆分 + DOM-XSS 防护。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'


def test_five_document_entry_pages_share_document_form_css():
    """5 个原复制粘贴大单据录入页全部接入 document-form.css，不再内联巨量重复样式。"""
    for fn in (
        'sales_order_edit.html',
        'purchase_order_add.html',
        'out_order_add.html',
        'purchase_request_add.html',
        'after_sale_out_add.html',
    ):
        txt = (APP_DIR / 'templates' / fn).read_text(encoding='utf-8')
        assert "filename='css/document-form.css'" in txt, f'{fn} 未接入 document-form.css'
        assert txt.index('document-form.css') < txt.index('<style>'), f'{fn} 的 document-form.css 须在页面增量 <style> 之前'


def test_global_important_count_reduced_by_over_60_percent():
    """全站 CSS + 模板 !important 总量相比基线 1024 必须压降 60% 以上（≤ 400）。"""
    css_imp = sum(
        p.read_text(encoding='utf-8', errors='ignore').count('!important')
        for p in (APP_DIR / 'static' / 'css').rglob('*.css')
    )
    tpl_imp = sum(
        p.read_text(encoding='utf-8', errors='ignore').count('!important')
        for p in (APP_DIR / 'templates').rglob('*.html')
    )
    total = css_imp + tpl_imp
    assert total <= 400, f'全站 !important 总量未达标（要求 ≤400），当前 {total} (CSS={css_imp}, 模板={tpl_imp})'


def test_app_js_split_modules_exist_and_mounted_in_base():
    """app.js 拆出的独立子模块与公共物料选择器文件存在、语法正确且已在 base.html 按序挂载。"""
    base_html = (APP_DIR / 'templates' / 'base.html').read_text(encoding='utf-8')
    app_js = (APP_DIR / 'static' / 'js' / 'app.js').read_text(encoding='utf-8')

    for rel in (
        'js/mobile-table-cards.js',
        'js/print-and-import-guards.js',
        'js/document-material-picker.js',
    ):
        fp = APP_DIR / 'static' / rel
        assert fp.is_file() and fp.stat().st_size > 1000, f'缺少拆分模块 {rel}'
        assert f"filename='{rel}'" in base_html, f'base.html 未挂载 {rel}'
        assert base_html.index("filename='js/app.js'") < base_html.index(f"filename='{rel}'")

    # 确认 app.js 自身已移出两大独立模块（文档行卡片与 D-07 未知物料导入预览弹窗）
    assert 'function initMobileDocumentCards()' not in app_js
    assert 'handleImportUnknownMaterialsConfirm' not in app_js


def test_material_picker_and_formatters_escape_xss_payloads_in_node():
    """Node 运行时验证 WMS.formatNumber/formatMoney 与 WMS.MaterialPicker 对恶意 HTML 载荷 100% 转义。"""
    node = shutil.which('node')
    if not node:
        pytest.skip('需要 Node.js 执行前端模块运行时验收')

    picker_path = (APP_DIR / 'static' / 'js' / 'document-material-picker.js').as_posix()
    script = rf'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync({picker_path!r}, 'utf8');
const listeners = {{ input: [], dropdown: [] }};
const input = {{
    value: '',
    addEventListener(type, fn) {{ listeners.input.push([type, fn]); }},
    removeEventListener() {{}}
}};
const dropdown = {{
    innerHTML: '',
    style: {{ display: 'none' }},
    classList: {{
        _set: new Set(),
        add(c) {{ this._set.add(c); }},
        remove(c) {{ this._set.delete(c); }},
        contains(c) {{ return this._set.has(c); }}
    }},
    querySelectorAll() {{ return []; }},
    addEventListener(type, fn) {{ listeners.dropdown.push([type, fn]); }},
    removeEventListener() {{}}
}};
const sandbox = {{
    window: null,
    URLSearchParams,
    setTimeout: (fn) => {{ fn(); return 1; }},
    clearTimeout: () => {{}},
    Promise,
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

assert.equal(sandbox.WMS.formatNumber(12.3400, 4), '12.34');
assert.equal(sandbox.WMS.formatQuantity(0), '0');
assert.equal(sandbox.WMS.formatMoney(19.5), '19.50');

(async () => {{
    let selected = null;
    sandbox.WMS.MaterialPicker.create({{
        input,
        dropdown,
        debounceMs: 0,
        fetchMaterials: async () => [{{
            code: 'M"<script>alert(1)</script>',
            name: '轴承<img src=x onerror=alert(1)>',
            spec: "10'x20\"",
            unit_name: '<b>个</b>'
        }}],
        onSelect: (m) => {{ selected = m; }}
    }});
    input.value = 'M';
    listeners.input.find(([t]) => t === 'input')[1]();
    await new Promise(r => setImmediate(r));
    assert.ok(dropdown.innerHTML.includes('&lt;script&gt;'), '编码未转义');
    assert.ok(dropdown.innerHTML.includes('&lt;img src=x onerror=alert(1)&gt;'), '物料名未转义');
    assert.ok(!dropdown.innerHTML.includes('<script>'), '存在原始 script 标签 XSS 风险');
    assert.ok(!dropdown.innerHTML.includes('<img '), '存在原始 img 标签 XSS 风险');
    assert.ok(dropdown.innerHTML.includes('&#39;'), '单引号未转义');
}})().catch(err => {{ console.error(err); process.exit(1); }});
'''
    res = subprocess.run([node, '-e', script], capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert res.returncode == 0, res.stdout + res.stderr


def test_mobile_scan_and_report_view_escape_dynamic_labels():
    """验证本次 XSS 审计修补的两处模板动态插值均已转义。"""
    mobile_html = (APP_DIR / 'templates' / 'mobile_scan.html').read_text(encoding='utf-8')
    report_html = (APP_DIR / 'templates' / 'report_view.html').read_text(encoding='utf-8')
    assert "escapeHtml(label)" in mobile_html and "safeLabel + '并打印'" in mobile_html
    assert 'escapeHtml(STATUS_BADGES[value])' in report_html
    assert 'escapeHtml(STATUS_LABELS[value])' in report_html
