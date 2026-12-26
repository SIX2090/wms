"""2026-12-08 前端专项整改批 1 回归测试：草稿防丢闭环 + 静态资源短哈希 + 裸 fetch 全量收口。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def test_static_version_is_compact_short_hash():
    """STATIC_VERSION 必须是紧凑的 <max_mtime>-<12位哈希>（≤24字符），不再拼接数百字符的 mtime 串。"""
    import app as app_mod

    ver = app_mod._compute_static_version()
    assert isinstance(ver, str)
    assert len(ver) <= 24, f'预期紧凑版本串(≤24字符)，实际长度 {len(ver)}: {ver!r}'
    assert re.fullmatch(r'\d+-[0-9a-f]{12}', ver), f'格式应为 <max_mtime>-<12位hex>，实际: {ver!r}'
    assert app_mod.app.config['STATIC_VERSION'] == ver


def test_static_asset_url():
    """单文件 static_asset_url 生成独立 10 位短哈希，改单文件不影响其他静态文件哈希。"""
    import app as app_mod

    with app_mod.app.test_request_context('/'):
        helpers = app_mod.inject_query_helpers()
        fn = helpers['static_asset_url']
        url_api = fn('js/api.js')
        url_css = fn('css/custom.css')

    assert url_api.startswith('/static/js/api.js?v=')
    assert url_css.startswith('/static/css/custom.css?v=')
    h_api = url_api.split('?v=', 1)[1]
    h_css = url_css.split('?v=', 1)[1]
    assert re.fullmatch(r'[0-9a-f]{10}', h_api)
    assert re.fullmatch(r'[0-9a-f]{10}', h_css)
    assert h_api != h_css


def test_in_order_and_opening_stock_draft_integration():
    """高频主单据 in_order_add 与 opening_stock 均已接入统一草稿协议与防丢闭环。"""
    from tests.frontend_page_source import page_source
    in_add_html = page_source(APP_DIR / 'templates' / 'in_order_add.html')
    opening_js = (APP_DIR / 'static' / 'js' / 'pages' / 'opening-stock.js').read_text(encoding='utf-8')

    # in_order_add 保留既有 WmsDraft/clearDraft 兼容，同时加载并接入全站 DocumentDraft 恢复横幅
    assert "filename='js/document-draft-autosave.js'" in in_add_html
    assert 'window.WMS.DocumentDraft.attach' in in_add_html
    assert 'window.WMS.activeDocumentDraft.clear()' in in_add_html
    assert 'window.clearDraft = clearDraft;' in in_add_html
    assert 'beforeunload' in in_add_html

    # opening-stock 桥接 activeDocumentDraft 协议，且引用的函数均真实定义
    assert 'window.WMS.activeDocumentDraft =' in opening_js
    assert 'scheduleSave: scheduleDraftSave' in opening_js
    assert 'persistNow: persistDraftNow' in opening_js
    assert 'function persistDraftNow(' in opening_js
    assert 'clear() { clearDraft(true); hideDraftBanner(); }' in opening_js


def test_no_raw_business_fetch_outside_infrastructure():
    """除 api.js、base.html 底层设施及带 WMS.api 优先路径的离线测试兼容降级外，业务代码不得残留裸 fetch。"""
    allowed = {
        'static/js/api.js',
        'templates/base.html',
    }
    guarded_compat = {
        'templates/report_view.html': 'WMS.api.getResponse(_reportApiUrl, { allowHttpError: true })',
        'templates/out_order_detail.html': "WMS.api.getRaw('/api/ai/out_order/' + outDetailConfig.orderId + '/anomaly_analysis')",
    }
    offenders = []
    for folder in ('templates', 'static/js'):
        for path in sorted((APP_DIR / folder).rglob('*')):
            if path.suffix not in ('.html', '.js'):
                continue
            rel = path.relative_to(APP_DIR).as_posix()
            if rel in allowed:
                continue
            text = path.read_text(encoding='utf-8', errors='ignore')
            if rel in guarded_compat:
                assert guarded_compat[rel] in text, f'{rel} 缺少优先走 WMS.api 的受控路径'
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith('//') or stripped.startswith('*'):
                    continue
                if re.search(r'(?<![\w.])fetch\s*\(', line):
                    offenders.append(f'{rel}:{lineno}: {stripped[:100]}')
    assert not offenders, f'发现未收口到 WMS.api 的业务裸 fetch:\n' + '\n'.join(offenders)


def test_api_js_exposes_get_response_and_cache_option():
    """api.js 提供 getResponse 并支持 cache 选项透传。"""
    api_js = (APP_DIR / 'static' / 'js' / 'api.js').read_text(encoding='utf-8')
    assert 'getResponse: function(url, options)' in api_js
    assert 'if (options.cache)' in api_js
