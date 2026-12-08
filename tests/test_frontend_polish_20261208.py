"""2026-12-08 前端深度精修专项回归测试：单文件独立短哈希 + 1440px 宽屏零溢出样式 + app.js 安全瘦身 ≤4200 行。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def test_static_asset_version(tmp_path, monkeypatch):
    """单文件 static_asset_version 返回 10 位独立短哈希，且修改单文件仅改变该文件自身哈希，不连累其余静态资源。"""
    import app as app_mod

    with app_mod.app.test_request_context('/'):
        helpers = app_mod.inject_query_helpers()
        ver_fn = helpers['static_asset_version']

        # 1. 验证生产真实静态文件均返回 10 位独立 hex 哈希
        for rel in ('css/custom.css', 'js/app.js', 'js/api.js', 'css/document-form.css'):
            val = ver_fn(rel)
            assert re.fullmatch(r'[0-9a-f]{10}', val), f'应返回 10 位 hex 哈希，实际: {val!r}'

        # 2. 在可写 tmp_path 临时静态目录验证单文件 mtime 变更隔离（兼容 CI 只读源码容器）
        (tmp_path / 'css').mkdir(parents=True, exist_ok=True)
        (tmp_path / 'js').mkdir(parents=True, exist_ok=True)
        tmp_css = tmp_path / 'css' / 'custom.css'
        tmp_app = tmp_path / 'js' / 'app.js'
        tmp_api = tmp_path / 'js' / 'api.js'
        tmp_css.write_text('body { color: #111; }', encoding='utf-8')
        tmp_app.write_text('console.log("app");', encoding='utf-8')
        tmp_api.write_text('console.log("api");', encoding='utf-8')

        monkeypatch.setattr(app_mod.app, 'static_folder', str(tmp_path))
        monkeypatch.setattr(app_mod, '_ASSET_VERSION_CACHE', {})

        v_css_before = ver_fn('css/custom.css')
        v_app_before = ver_fn('js/app.js')
        v_api_before = ver_fn('js/api.js')

        orig_st = tmp_css.stat()
        os.utime(tmp_css, (orig_st.st_atime, orig_st.st_mtime + 123))

        v_css_after = ver_fn('css/custom.css')
        v_app_after = ver_fn('js/app.js')
        v_api_after = ver_fn('js/api.js')

        assert v_css_after != v_css_before, '单文件修改后其自身独立哈希必须刷新'
        assert v_app_after == v_app_before, '改 custom.css 不得触发 app.js 缓存失效'
        assert v_api_after == v_api_before, '改 custom.css 不得触发 api.js 缓存失效'


def test_base_html_uses_per_file_short_hash_for_core_assets():
    """base.html 核心 CSS/JS 均已切换单文件独立短哈希，不再共用会雪崩的全局版本号。"""
    base_html = (APP_DIR / 'templates' / 'base.html').read_text(encoding='utf-8')
    for asset in (
        'css/custom.css',
        'js/api.js',
        'js/app.js',
        'js/table-enhancements.js',
        'js/detail-row-actions.js',
        'js/document-share-and-visits.js',
        'js/mobile-table-cards.js',
        'js/print-and-import-guards.js',
        'js/document-material-picker.js',
    ):
        assert f"static_asset_version('{asset}')" in base_html, f'base.html 中 {asset} 未接入单文件短哈希'


def test_app_js_slimmed_under_4200_lines_and_split_modules_valid():
    """app.js 压降至 ≤4200 行，新拆出的独立模块存在、语法合法且在 base.html 中位于 app.js 之后。"""
    app_js_path = APP_DIR / 'static' / 'js' / 'app.js'
    app_lines = app_js_path.read_text(encoding='utf-8').splitlines()
    assert len(app_lines) <= 4200, f'app.js 瘦身未达标（要求 ≤4200 行），当前 {len(app_lines)} 行'

    base_html = (APP_DIR / 'templates' / 'base.html').read_text(encoding='utf-8')
    app_pos = base_html.index("filename='js/app.js'")
    node = shutil.which('node')

    for rel in (
        'js/table-enhancements.js',
        'js/detail-row-actions.js',
        'js/document-share-and-visits.js',
        'js/mobile-table-cards.js',
        'js/print-and-import-guards.js',
        'js/document-material-picker.js',
    ):
        fp = APP_DIR / 'static' / rel
        assert fp.is_file() and fp.stat().st_size > 1500, f'缺少拆分模块 {rel}'
        assert f"filename='{rel}'" in base_html, f'base.html 未挂载 {rel}'
        assert base_html.index(f"filename='{rel}'") > app_pos, f'{rel} 必须在 app.js 之后挂载'
        if node:
            res = subprocess.run([node, '--check', str(fp)], capture_output=True, text=True)
            assert res.returncode == 0, f'{rel} JS 语法校验失败: {res.stderr}'


def test_wide_screen_toolbar_and_purchase_request_layout_guards():
    """1440px 宽屏单据工具栏紧凑适配生效、采购申请明细表防溢出且全站 !important 保持 ≤360。"""
    ext_css = (APP_DIR / 'static' / 'css' / 'document-form-ext.css').read_text(encoding='utf-8')
    custom_css = (APP_DIR / 'static' / 'css' / 'custom.css').read_text(encoding='utf-8')
    pr_html = (APP_DIR / 'templates' / 'purchase_request_add.html').read_text(encoding='utf-8')

    assert 'body .cb-actionbar' in ext_css and 'max-width: 1560px' in ext_css
    assert 'body .cb-actionbar' in custom_css and 'max-width: 1560px' in custom_css
    assert 'z-index: 1;' in pr_html and 'z-index:5;' in pr_html

    css_imp = sum(
        p.read_text(encoding='utf-8', errors='ignore').count('!important')
        for p in (APP_DIR / 'static' / 'css').rglob('*.css')
    )
    tpl_imp = sum(
        p.read_text(encoding='utf-8', errors='ignore').count('!important')
        for p in (APP_DIR / 'templates').rglob('*.html')
    )
    assert css_imp + tpl_imp <= 360, f'全站 !important 超过上限 360，当前 {css_imp + tpl_imp}'
