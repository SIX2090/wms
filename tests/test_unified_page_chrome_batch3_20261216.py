# -*- coding: utf-8 -*-
"""全系统工具栏与页面布局统一改造（第 3 批）回归测试（BUG-2026-12-16-016）。

覆盖：
1. 生产/委外列表（work_order_list、requisition、subcontract、subcontract_issue、subcontract_receive）、
   库存作业列表（adjustment、transfer、check、after_sale_out、sales_outbound_list、opening_stock_list）、
   销售报价列表（sales_quote_list）、打印模板中心（print_template_center）及物料分类/合同档案（category、contract）
   全部启用 wms-no-global-actionbar wms-unified-page，并完成顶栏主次分级与行操作列瘦身；
2. 全部 15 个模板 Jinja2 解析零语法错误。
"""
from __future__ import annotations

from pathlib import Path
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parent.parent
TPL_DIR = ROOT / 'app' / 'templates'

BATCH3_ALL_TEMPLATES = (
    'work_order_list.html',
    'requisition.html',
    'subcontract.html',
    'subcontract_issue.html',
    'subcontract_receive.html',
    'adjustment.html',
    'transfer.html',
    'check.html',
    'after_sale_out.html',
    'sales_outbound_list.html',
    'opening_stock_list.html',
    'sales_quote_list.html',
    'print_template_center.html',
    'category.html',
    'contract.html',
)

BATCH3_WITH_TOP_ACTION_BAR = (
    'work_order_list.html',
    'requisition.html',
    'subcontract.html',
    'subcontract_issue.html',
    'subcontract_receive.html',
    'adjustment.html',
    'transfer.html',
    'check.html',
    'after_sale_out.html',
    'sales_outbound_list.html',
    'opening_stock_list.html',
    'sales_quote_list.html',
    'category.html',
    'contract.html',
)

BATCH3_WITH_ROW_MORE = (
    'requisition.html',
    'subcontract.html',
    'subcontract_issue.html',
    'subcontract_receive.html',
    'transfer.html',
    'check.html',
    'after_sale_out.html',
    'sales_outbound_list.html',
    'print_template_center.html',
)


def test_batch3_templates_unified_chrome_and_compile_cleanly():
    env = Environment(loader=FileSystemLoader(str(TPL_DIR)), autoescape=True)
    for tpl_name in BATCH3_ALL_TEMPLATES:
        src = (TPL_DIR / tpl_name).read_text(encoding='utf-8')
        env.parse(src)
        assert 'wms-no-global-actionbar' in src, f'{tpl_name} 缺少 wms-no-global-actionbar'
        assert 'wms-unified-page' in src, f'{tpl_name} 缺少 wms-unified-page'

    for tpl_name in BATCH3_WITH_TOP_ACTION_BAR:
        src = (TPL_DIR / tpl_name).read_text(encoding='utf-8')
        assert 'wms-action-bar' in src, f'{tpl_name} 缺少 .wms-action-bar'

    for tpl_name in BATCH3_WITH_ROW_MORE:
        src = (TPL_DIR / tpl_name).read_text(encoding='utf-8')
        assert 'wms-row-actions' in src, f'{tpl_name} 缺少 .wms-row-actions'
        assert 'wms_row_more_dropdown' in src, f'{tpl_name} 缺少行级 wms_row_more_dropdown'
