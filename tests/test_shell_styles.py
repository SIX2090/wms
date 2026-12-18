"""Public shell styling stays identical while moving to a cacheable asset."""
import hashlib
import re
from pathlib import Path

import app as app_module

ROOT = Path(__file__).resolve().parents[1]


def test_shell_loads_versioned_styles_in_original_cascade_position():
    source = (ROOT / 'app/templates/base.html').read_text(encoding='utf-8')
    assert source.count("filename='css/shell.css'") == 1
    assert "filename='css/shell.css') }}?v={{ static_asset_version('css/shell.css') if static_asset_version is defined else config.get('STATIC_VERSION', '1.0.0') }}" in source
    assert source.index('css/custom.css') < source.index('css/shell.css') < source.index('{% block extra_css %}')
    assert not re.search(r'^\s*<style>', source, re.M)


def test_shell_styles_preserve_every_rule_and_order():
    css = (ROOT / 'app/static/css/shell.css').read_text(encoding='utf-8')
    normalized = re.sub(r'\s+', '', re.sub(r'/\*.*?\*/', '', css, flags=re.S))
    # Multiline document confirmations must keep the actions reachable on long orders.
    selector = '.cb-confirm-body{'
    confirmation_rules = 'white-space:pre-line;max-height:55vh;overflow-y:auto;'
    assert normalized.count(selector + confirmation_rules) == 1
    # Allow browser zoom and document-link selection in their original cascade positions.
    body_start = 'body{background-color:#f8f9fa;'
    body_rules = body_start + '-webkit-text-size-adjust:100%;'
    document_link = 'tbodytda[href]{-webkit-user-select:text;user-select:text;-webkit-user-drag:none;}'
    tab_focus = '.tab-title:focus-visible{outline:2pxsolid#4f46e5;outline-offset:2px;}'
    assert normalized.count(body_rules) == 1
    assert normalized.count(document_link) == 1
    assert normalized.count(tab_focus) == 1
    # Reconstruct the pre-change shell to verify every other rule and its order.
    original = normalized.replace(selector + confirmation_rules, selector, 1)
    original = original.replace(body_rules, body_start + 'touch-action:manipulation;-webkit-text-size-adjust:100%;', 1)
    original = original.replace(document_link, (
        '*{-webkit-touch-callout:none;-webkit-user-select:none;-moz-user-select:none;-ms-user-select:none;user-select:none;}'
        'input,textarea{-webkit-user-select:auto;-moz-user-select:auto;-ms-user-select:auto;user-select:auto;}'
    ), 1)
    original = original.replace(tab_focus, '', 1)
    # Isolate the assistant's wrapping/scrolling changes, retaining the original digest.
    reply_rules = (
        '.ai-message.assistant{max-width:100%;padding-right:36px;}'
        '.ai-message-content,.ai-card,.ai-action{overflow-wrap:anywhere;}'
        '.ai-action{max-width:100%;white-space:normal;}'
        '.ai-message-contenttable{display:block;max-width:100%;overflow-x:auto;}'
        '.ai-message-contentth,.ai-message-contenttd{min-width:6em;white-space:normal;overflow:visible;text-overflow:clip;}'
    )
    assert original.count(reply_rules) == 1
    original = original.replace(reply_rules, '', 1)
    # Reverse only the viewport adjustments for the inventory flyout.
    flyout_changes = (
        ('.sidebar.module-flyout{position:absolute;top:var(--module-flyout-top,0px);',
         '.sidebar.module-flyout{position:absolute;top:0;'),
        ('width:245px;max-width:calc(100vw-var(--sidebar-width)-16px);', 'width:245px;'),
        ("content:'';position:absolute;top:calc(14px-var(--module-flyout-top,0px));",
         "content:'';position:absolute;top:14px;"),
        ('.sidebar.module-flyout{position:static;width:auto;max-width:none;',
         '.sidebar.module-flyout{position:static;width:auto;'),
    )
    for updated, previous in flyout_changes:
        assert original.count(updated) == 1
        original = original.replace(updated, previous, 1)
    # Undo only the verified desktop scroll boundary and non-blocking toast placement.
    desktop = (
        '@media(min-width:769px){html:has(>body:not(.embedded-page):not(.mobile-app-page)#tabWorkspace),'
        'body:not(.embedded-page):not(.mobile-app-page):has(#tabWorkspace),'
        'body:not(.embedded-page):not(.mobile-app-page).app-wrapper:has(#tabWorkspace),'
        'body:not(.embedded-page):not(.mobile-app-page).main-content:has(#tabWorkspace)'
        '{min-width:0;min-height:0;overflow:clip;}}'
    )
    for updated, previous in (
        (desktop, ''),
        ('.cb-toast-stack{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);'
         'max-width:calc(100vw-24px);display:flex;flex-direction:column;gap:8px;',
         '.cb-toast-stack{position:fixed;top:20px;right:20px;display:flex;flex-direction:column;gap:12px;'),
        ('align-items:flex-start;pointer-events:none;transform:translateY(-8px);',
         'align-items:flex-start;pointer-events:auto;transform:translateY(-8px);'),
        ('.cb-toast-close{pointer-events:auto;', '.cb-toast-close{'),
    ):
        assert original.count(updated) == 1
        original = original.replace(updated, previous, 1)
    assert hashlib.sha256(original.encode()).hexdigest() == '04b9a0c0f13a44ec6336fa374a107c1f56a03596c709a60aad0291d9fe4bad23'
    assert '{{' not in css and '{%' not in css
    assert 'url(' not in css  # No relative resource paths to change meaning after extraction.


def test_shell_asset_is_served_with_cache_and_conditional_response():
    client = app_module.app.test_client()
    response = client.get('/static/css/shell.css?v=fixture')
    assert response.status_code == 200
    assert response.mimetype == 'text/css'
    assert response.data == (ROOT / 'app/static/css/shell.css').read_bytes()
    assert response.cache_control.public and response.cache_control.max_age == 31536000
    assert response.headers.get('ETag')
    cached = client.get('/static/css/shell.css?v=fixture', headers={'If-None-Match': response.headers['ETag']})
    assert cached.status_code == 304
