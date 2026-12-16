# -*- coding: utf-8 -*-
"""全系统工具栏与页面布局统一改造（第 1 批）回归测试（BUG-2026-12-16-014）。

覆盖：
1. 统一布局样式底座 css/page-chrome.css 已在 _button_theme.html 全局加载；
2. 统一复用宏 _page_chrome.html 语法有效且支持 wms_more_dropdown / wms_row_more_dropdown；
3. excel-import-export.js 在 wms-unified-detail-chrome 模式下不重复硬插 .btn-order 按钮栏，
   但仍保留 window.wmsExcelImportExport 供顶栏「更多 ▾」调用；
4. 首批 8 个高频单据页（销售详/增/改、工单详情、售后出库详情、委外单详情、采购申请详情、采购单详情）
   全部启用 wms-no-global-actionbar 消除叠层工具栏、采用统一 .wms-action-bar，且 Jinja2 编译无语法错误。
"""
from __future__ import annotations

from pathlib import Path
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parent.parent
TPL_DIR = ROOT / 'app' / 'templates'

BATCH1_UNIFIED_TEMPLATES = (
    'sales_order_detail.html',
    'sales_order_add.html',
    'sales_order_edit.html',
    'work_order_detail.html',
    'after_sale_out_detail.html',
    'subcontract_detail.html',
    'purchase_request_detail.html',
    'purchase_order_detail.html',
)

BATCH1_DETAIL_WITH_MORE = (
    'sales_order_detail.html',
    'work_order_detail.html',
    'after_sale_out_detail.html',
    'subcontract_detail.html',
    'purchase_request_detail.html',
    'purchase_order_detail.html',
)


def test_unified_page_chrome_assets_and_macros():
    css_file = ROOT / 'app' / 'static' / 'css' / 'page-chrome.css'
    assert css_file.is_file()
    css_text = css_file.read_text(encoding='utf-8')
    for token in ('.wms-action-bar', '.wms-more-dropdown', '.wms-row-actions', '.wms-unified-detail-chrome'):
        assert token in css_text

    theme_tpl = (TPL_DIR / '_button_theme.html').read_text(encoding='utf-8')
    assert 'css/page-chrome.css' in theme_tpl

    env = Environment(loader=FileSystemLoader(str(TPL_DIR)), autoescape=True)
    rendered = env.from_string(
        "{% from '_page_chrome.html' import wms_more_dropdown, wms_row_more_dropdown %}"
        "{% call wms_more_dropdown() %}<li><a class='dropdown-item' href='#'>导出</a></li>{% endcall %}"
        "{% call wms_row_more_dropdown() %}<li><a class='dropdown-item' href='#'>删除</a></li>{% endcall %}"
    ).render()
    assert 'wms-more-dropdown' in rendered and '导出' in rendered and '删除' in rendered


def test_excel_import_export_respects_unified_detail_chrome():
    js_text = (ROOT / 'app' / 'static' / 'js' / 'excel-import-export.js').read_text(encoding='utf-8')
    assert 'wms-unified-detail-chrome' in js_text
    assert 'window.wmsExcelImportExport = this' in js_text


def test_batch1_templates_opt_out_global_actionbar_and_compile_cleanly():
    env = Environment(loader=FileSystemLoader(str(TPL_DIR)), autoescape=True)
    for tpl_name in BATCH1_UNIFIED_TEMPLATES:
        src = (TPL_DIR / tpl_name).read_text(encoding='utf-8')
        # 确认 Jinja2 模板解析编译零语法错误
        env.parse(src)
        assert 'wms-no-global-actionbar' in src, f'{tpl_name} 缺少 wms-no-global-actionbar 导致叠层工具栏'
        assert 'wms-unified-page' in src, f'{tpl_name} 缺少统一布局类 wms-unified-page'
        assert 'wms-action-bar' in src, f'{tpl_name} 缺少统一操作区类 wms-action-bar'
        if tpl_name in BATCH1_DETAIL_WITH_MORE:
            assert 'wms_more_dropdown' in src, f'{tpl_name} 未收纳次要操作至统一「更多」菜单'
