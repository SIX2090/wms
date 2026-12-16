# -*- coding: utf-8 -*-
"""全系统工具栏与页面布局统一改造（第 2 批）回归测试（BUG-2026-12-16-015）。

覆盖：
1. 入库详情、出库详情启用 wms-no-global-actionbar wms-unified-page wms-unified-detail-chrome，
   收口叠层按钮栏并保留导出/导入明细/下载模板/栏目设置于顶栏「更多 ▾」；
2. 销售订单、采购订单、采购申请、BOM 列表页收口顶栏主次分级并将超宽行操作列瘦身为 .wms-row-actions + wms_row_more_dropdown；
3. 仓库、部门、计量单位、员工、客户、供应商、用户管理 7 个基础资料/账号页统一 .wms-action-bar 与「更多 ▾」
   （合并导入/批量导入向导/下载模板/批量删除），用户管理行操作收口为编辑 + 更多 ▾；
4. 全部 13 个模板 Jinja2 解析零语法错误。
"""
from __future__ import annotations

from pathlib import Path
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parent.parent
TPL_DIR = ROOT / 'app' / 'templates'

BATCH2_DETAIL_TEMPLATES = (
    'in_order_detail.html',
    'out_order_detail.html',
)

BATCH2_LIST_WITH_ROW_MORE = (
    'sales_order.html',
    'purchase_order.html',
    'purchase_request.html',
    'bom.html',
    'user.html',
)

BATCH2_MASTER_TEMPLATES = (
    'warehouse.html',
    'department.html',
    'unit.html',
    'employee.html',
    'customer.html',
    'supplier.html',
)

ALL_BATCH2_TEMPLATES = (
    BATCH2_DETAIL_TEMPLATES + BATCH2_LIST_WITH_ROW_MORE + BATCH2_MASTER_TEMPLATES
)


def test_batch2_templates_unified_chrome_and_compile_cleanly():
    env = Environment(loader=FileSystemLoader(str(TPL_DIR)), autoescape=True)
    for tpl_name in ALL_BATCH2_TEMPLATES:
        src = (TPL_DIR / tpl_name).read_text(encoding='utf-8')
        env.parse(src)
        assert 'wms-no-global-actionbar' in src, f'{tpl_name} 缺少 wms-no-global-actionbar'
        assert 'wms-unified-page' in src, f'{tpl_name} 缺少 wms-unified-page'
        assert 'wms-action-bar' in src, f'{tpl_name} 缺少 .wms-action-bar'
        assert 'wms_more_dropdown' in src, f'{tpl_name} 缺少顶栏 wms_more_dropdown'

    for tpl_name in BATCH2_DETAIL_TEMPLATES:
        src = (TPL_DIR / tpl_name).read_text(encoding='utf-8')
        assert 'wms-unified-detail-chrome' in src, f'{tpl_name} 缺少 wms-unified-detail-chrome'

    for tpl_name in BATCH2_LIST_WITH_ROW_MORE:
        src = (TPL_DIR / tpl_name).read_text(encoding='utf-8')
        assert 'wms-row-actions' in src, f'{tpl_name} 缺少 .wms-row-actions'
        assert 'wms_row_more_dropdown' in src, f'{tpl_name} 缺少行级 wms_row_more_dropdown'

    for tpl_name in BATCH2_MASTER_TEMPLATES:
        src = (TPL_DIR / tpl_name).read_text(encoding='utf-8')
        assert 'wms-row-actions' in src, f'{tpl_name} 缺少行操作容器 .wms-row-actions'


def test_bom_action_column_not_wide_min_width():
    bom_src = (TPL_DIR / 'bom.html').read_text(encoding='utf-8')
    assert 'min-width: 248px' not in bom_src
    assert 'min-width:248px' not in bom_src
