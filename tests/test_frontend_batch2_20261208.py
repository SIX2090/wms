"""2026-12-08 前端专项整改批 2 回归测试：消灭原生阻塞弹窗 + 统一弹窗API + 防连点Loading守卫。"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'


def test_app_js_exposes_unified_dialogs_and_button_loading_guard():
    """app.js 与拆出的 print-and-import-guards.js 必须统一暴露 WMS.confirm/prompt/alert/withButtonLoading 及声明式 data-wms-confirm 守卫。"""
    combined = (
        (APP_DIR / 'static' / 'js' / 'app.js').read_text(encoding='utf-8')
        + '\n'
        + (APP_DIR / 'static' / 'js' / 'print-and-import-guards.js').read_text(encoding='utf-8')
    )
    for token in (
        'window.WMS.confirm = confirmDialog;',
        'window.WMS.prompt = promptDialog;',
        'window.WMS.alert = alertDialog;',
        'window.WMS.withButtonLoading = withButtonLoading;',
        'function showConfirm(',
        'function showPrompt(',
        'function showAlert(',
        'initDeclarativeConfirmAndSubmitGuard',
        'data-wms-confirm',
        'spinner-border',
    ):
        assert token in combined, f'统一交互层缺少能力: {token}'


def test_no_native_blocking_dialogs_in_business_pages():
    """业务模板与 JS 不得裸调原生 alert/confirm/prompt（在浏览器中必须统一优先走 WMS.confirm/prompt/alert）。"""
    # 允许名单：
    # 1. 独立非 base.html 打印/模板编辑器页面（无 #cbConfirmOverlay）
    # 2. 底层框架在容器/showToast 未加载时的终极降级文件
    allowed_files = {
        'templates/in_order_print_template.html',
        'templates/out_order_print_template.html',
        'static/js/pages/print-template-editor.js',
        'static/js/app.js',
        'static/js/api.js',
        'static/js/excel-import-export.js',
        'static/js/print-and-import-guards.js',
    }
    rx = re.compile(r'(?<![\w.])(alert|confirm|prompt)\s*\(')
    offenders = []
    for folder in ('templates', 'static/js'):
        for path in sorted((APP_DIR / folder).rglob('*')):
            if path.suffix not in ('.html', '.js'):
                continue
            rel = path.relative_to(APP_DIR).as_posix()
            if rel in allowed_files:
                continue
            lines = path.read_text(encoding='utf-8', errors='ignore').splitlines()
            for idx, line in enumerate(lines):
                s = line.strip()
                if s.startswith('//') or s.startswith('*') or s.startswith('<!--'):
                    continue
                m = rx.search(line)
                if not m:
                    continue
                kind = m.group(1)
                # 允许离线单函数 Node 沙箱渐进增强降级分支，但要求前 10 行内必有对应的 WMS.<kind> 优先守卫
                window_ctx = '\n'.join(lines[max(0, idx - 10):idx + 1])
                guarded = (
                    f'WMS.{kind}' in window_ctx
                    and ('typeof WMS' in window_ctx or 'window.WMS' in window_ctx)
                )
                if not guarded:
                    offenders.append(f'{rel}:{idx + 1}: {s[:100]}')
    assert not offenders, '发现未优先走统一 WMS 对话框的原生阻塞弹窗:\n' + '\n'.join(offenders)


def test_declarative_confirm_forms_replaced_native_inline_confirm():
    """表单确认已升级为声明式 data-wms-confirm，由统一弹窗接管。"""
    for rel in (
        'templates/subcontract_detail.html',
        'templates/admin_mobile_tokens.html',
        'templates/ai_material_alias.html',
    ):
        txt = (APP_DIR / rel).read_text(encoding='utf-8')
        assert 'data-wms-confirm=' in txt, f'{rel} 未接入声明式 data-wms-confirm'
        assert 'return confirm(' not in txt, f'{rel} 仍残留原生 return confirm('
