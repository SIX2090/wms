"""2026-12-09 全景前端体检批 4 回归测试（细节精修与收口）。"""

from __future__ import annotations

import glob
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / 'app' / 'templates'
STATIC = ROOT / 'app' / 'static'


def _read(path: Path) -> str:
    return path.read_text(encoding='utf-8')


def test_no_bak_templates_remaining():
    baks = glob.glob(str(TEMPLATES / '*.bak*'))
    assert not baks, f'app/templates/ 仍残留历史 .bak* 备份文件: {baks}'


def test_my_profile_role_chinese_mapping():
    html = _read(TEMPLATES / 'my_profile.html')
    assert '管理员' in html and '仓管' in html and '只读' in html
    assert 'role_labels' in html or 'role_map' in html or 'current_user.role ==' in html


def test_mobile_download_fallback_folds_admin_ops_for_non_admin():
    html = _read(TEMPLATES / 'mobile_app_download_fallback.html')
    assert '<details class="admin"' in html
    assert "current_user.role == 'admin'" in html
    assert 'WMS_ANDROID_APK_URL' in html


def test_bom_created_at_no_microseconds_and_total_cost_right_aligned():
    html = _read(TEMPLATES / 'bom.html')
    assert 'strftime' in html
    assert 'text-end' in html


def test_sales_order_detail_tax_rate_strips_trailing_zero():
    html = _read(TEMPLATES / 'sales_order_detail.html')
    assert 'tax_rate' in html
    assert '|int' in html or 'rstrip' in html or "format_qty" in html


def test_operation_audit_target_type_and_source_chinese_labels():
    html = _read(TEMPLATES / 'operation_audit.html')
    assert 'audit_target_labels' in html
    assert 'audit_source_labels' in html
    assert 'title="{{ row.target_type }}"' in html
    assert 'title="{{ row.source }}"' in html
    assert '历史审计' in html and '实时审计' in html


def test_system_settings_reset_requires_confirmation():
    html = _read(TEMPLATES / 'system_settings.html')
    assert 'onclick="location.reload()"' not in html
    assert 'confirmResetSettings()' in html
    assert 'showConfirm(' in html


def test_ctrl_n_shortcut_case_insensitive_and_app_js_within_budget():
    js = _read(STATIC / 'js' / 'app.js')
    assert "event.key && event.key.toLowerCase() === 'n'" in js
    line_count = len(js.splitlines())
    assert line_count <= 4200, f'app.js 行数 {line_count} 超过预算 4200'


def test_backup_create_button_has_loading_text():
    js = _read(STATIC / 'js' / 'backup.js')
    assert '备份中…' in js
    assert 'originalHtml' in js


def test_sortable_headers_no_double_arrows():
    macros = _read(TEMPLATES / '_list_macros.html')
    assert 'data-sort-active="1"' in macros
    pr = _read(TEMPLATES / 'purchase_request.html')
    assert 'data-sort-active="1"' in pr
    assert ":not(:has(.bi-caret-up-fill, .bi-caret-down-fill))" in pr
    css = _read(STATIC / 'css' / 'custom.css')
    assert ":not(:has(.bi-caret-up-fill, .bi-caret-down-fill))" in css


def test_print_batch_labels_buttons_have_explicit_type():
    html = _read(TEMPLATES / 'print_batch_labels.html')
    assert '<button class="btn' not in html


def test_custom_static_assets_have_cache_busting_version():
    assets = (
        'css/order-detail.css',
        'css/excel-table.css',
        'css/copyright.css',
        'js/pages/document-list-scroll.js',
        'js/pages/document-form-accessibility.js',
    )
    missing = []
    for p in sorted(TEMPLATES.rglob('*.html')):
        for idx, line in enumerate(_read(p).splitlines(), 1):
            if any(a in line for a in assets) and ('href=' in line or 'src=' in line):
                if '?v=' not in line:
                    missing.append(f'{p.name}:{idx}')
    assert not missing, f'以下模板仍缺少自研静态资源 ?v= 缓存参数: {missing}'


def test_css_important_budget_within_limit():
    total = 0
    for p in (STATIC / 'css').glob('*.css'):
        total += len(re.findall(r'!important\b', _read(p), flags=re.IGNORECASE))
    assert total <= 360, f'全站 CSS !important 数量 {total} 超过上限 360'


def test_mobile_select_picker_icon_and_desktop_mobile_embedded_visibility():
    custom_css = _read(STATIC / 'css' / 'custom.css')
    assert 'select.form-select::picker-icon' in custom_css
    assert 'height: 40px;' in custom_css
    mobile_css = _read(STATIC / 'css' / 'mobile-app.css')
    assert 'body.mobile-app-page .embedded-content { display:block !important;' in mobile_css
    assert 'height:44px; line-height:1.4; overflow:hidden;' in mobile_css
