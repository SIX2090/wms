# -*- coding: utf-8 -*-
"""全模块 Excel 打印模板适配层（PRINT-TEMPLATE-F03）。

目标（2026-08-25 需求）：所有单据、列表、报表的打印模块都支持
「在线 Excel 格式编辑」（参考简道云 Excel 打印模板）：
- 每种单据/列表/报表都有内置默认 Excel 模板（带 {order.*}/{item.*} 占位符），
  启动时幂等同步进 excel_print_template 表，模板中心可在线编辑；
- 打印时按所选（或默认）模板填充数据生成 .xlsx 下载；
- 无模板时回退各模块原有 HTML/硬编码 Excel 版式，行为不回退。

架构：
- DOC_EXCEL_PRINT_TYPES：单据注册表（表头字段 + 明细列 + 加载器）
- TABLE_EXCEL_PRINT_TYPES：列表/报表注册表（平铺行，{item.*} 逐行填充）
- LABEL_EXCEL_PRINT_TYPES：标签注册表（PRINT-TEMPLATE-F04，每物料一行 +
  {img_barcode:item.*} 条码图片列，打印出口 /label/batch_print_excel）
- generate_builtin_template()：按注册表生成规范的内置 .xlsx 模板
  （标题合并居中 + 表头字段区 + 明细占位符行 + 签名行；明细行下方不做
  合并单元格，避免 openpyxl insert_rows 不移动合并区导致版式错位）
- ensure_builtin_excel_doc_templates()：启动幂等同步（缺行补行、缺文件补文件）
- render_doc_excel_print() / render_table_excel_print()：路由侧统一入口

占位符沿用 print_fill 引擎规则：{order.<attr路径>} / {item.<attr路径>} /
{total_quantity} / {total_amount}（仅模型有 total_amount 的单据）/ {print_date}。
"""
from __future__ import annotations

import io
import os
from types import SimpleNamespace

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.utils import get_column_letter

# ==================== 单据注册表 ====================
# header: [(标签, order 属性路径)]；columns: [(列名, item 属性路径, 列宽)]
# totals: 'quantity' 输出 {total_quantity}；'amount' 输出 {total_amount}（模型须有 total_amount）

DOC_EXCEL_PRINT_TYPES = {
    'bom': {
        'label': 'BOM清单',
        'header': [('BOM编号', 'bom_no'), ('产品编码', 'product_code'),
                   ('产品名称', 'product_name'), ('版本', 'version'),
                   ('总成本', 'total_cost'), ('备注', 'remark')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'unit.name', 6),
                    ('用量', 'quantity', 8), ('单位成本', 'unit_cost', 10),
                    ('成本金额', 'total_cost', 10), ('用途', 'usage', 14),
                    ('备注', 'remark', 14)],
        'totals': ('quantity',),
    },
    'opening_stock': {
        'label': '期初库存单',
        'header': [('单据编号', 'doc_no'), ('建账日期', 'date'),
                   ('仓库', 'warehouse.name'), ('备注', 'remark'),
                   ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'material.unit.name', 6),
                    ('仓库', 'warehouse.name', 12), ('库位', 'location', 12),
                    ('数量', 'quantity', 8), ('单价', 'price', 10),
                    ('金额', 'amount', 10), ('备注', 'remark', 14)],
        'totals': ('quantity', 'amount'),
    },
    'purchase_request': {
        'label': '采购申请单',
        'header': [('申请编号', 'request_no'), ('日期', 'date'),
                   ('申请人', 'applicant'), ('申请部门', 'department')],
        'columns': [('序号', 'sequence', 5), ('合同编号', 'contract_no', 13.5),
                    ('名称', 'material_name', 21), ('规格', 'spec', 16.5),
                    ('单位', 'unit_name', 12), ('数量', 'quantity', 8.5),
                    ('备注', 'remark', 23)],
        'totals': (),
    },
    'check': {
        'label': '盘点单',
        'header': [('单据编号', 'check_no'), ('日期', 'date'), ('仓库', 'warehouse'),
                   ('状态', 'status'), ('备注', 'remark'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'material.unit.name', 6), ('账面库存', 'system_stock', 10),
                    ('本行实盘', 'actual_stock', 10), ('物料实盘合计', 'count_total', 12), ('物料净差异', 'difference', 10),
                    ('差异原因', 'reason', 16), ('库位/区域', 'area', 12)],
        'totals': (),
    },
    'transfer': {
        'label': '调拨单',
        'header': [('调拨单号', 'transfer_no'), ('日期', 'date'), ('调出仓库', 'from_warehouse'),
                   ('调入仓库', 'to_warehouse'), ('状态', 'status'), ('备注', 'remark'),
                   ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'unit.name', 6), ('数量', 'quantity', 8),
                    ('单价', 'price', 10), ('金额', 'amount', 10), ('备注', 'remark', 14)],
        'totals': ('quantity',),
    },
    'requisition': {
        'label': '工单领料单',
        'header': [('领料单号', 'req_no'), ('日期', 'date'), ('生产工单', 'production_order'),
                   ('用途', 'purpose'), ('领料人', 'picker'), ('仓库', 'warehouse'), ('库位', 'location'),
                   ('状态', 'status'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'unit.name', 6), ('申请数量', 'quantity', 10),
                    ('已领数量', 'issued_quantity', 10), ('备注', 'remark', 14)],
        'totals': ('quantity',),
    },
    'purchase_order': {
        'label': '采购订单',
        'header': [('订单号', 'order_no'), ('日期', 'date'), ('供应商', 'supplier.name'),
                   ('联系人', 'supplier.contact'), ('电话', 'supplier.phone'),
                   ('预计到货', 'expected_date'), ('合同编号', 'contract_no'),
                   ('工程名称', 'project_name'), ('备注', 'remark'),
                   ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'material.unit.name', 6), ('数量', 'quantity', 8),
                    ('已入库', 'received_quantity', 8), ('单价', 'price', 10),
                    ('金额', 'amount', 10), ('合同编号', 'contract_no', 12),
                    ('备注', 'remark', 12)],
        'totals': ('quantity', 'amount'),
    },
    'sales_order': {
        'label': '销售订单',
        'header': [('订单号', 'order_no'), ('日期', 'date'), ('客户', 'customer.name'),
                   ('仓库', 'warehouse'), ('交货日期', 'delivery_date'),
                   ('合同编号', 'contract_no'), ('工程名称', 'project_name'),
                   ('备注', 'remark'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'material.unit.name', 6), ('数量', 'quantity', 8),
                    ('已发货', 'shipped_quantity', 8), ('单价', 'price', 10),
                    ('金额', 'amount', 10), ('税率%', 'tax_rate', 8),
                    ('合同编号', 'contract_no', 12), ('备注', 'remark', 12)],
        'totals': ('quantity', 'amount'),
    },
    'adjustment': {
        'label': '库存调整单',
        'header': [('调整单号', 'adjustment_no'), ('日期', 'date'), ('调整类型', 'adjustment_type'),
                   ('仓库', 'warehouse'), ('状态', 'status'), ('备注', 'remark'),
                   ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'unit.name', 6), ('库位', 'location', 10),
                    ('调整数量', 'quantity', 10), ('调整原因', 'reason', 18)],
        'totals': ('quantity',),
    },
    'subcontract': {
        'label': '委外加工单',
        'header': [('单号', 'order_no'), ('日期', 'date'), ('加工商', 'supplier.name'),
                   ('联系人', 'contact'), ('电话', 'phone'), ('交期', 'deadline'),
                   ('仓库', 'warehouse'), ('状态', 'status'), ('备注', 'remark')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'unit.name', 6),
                    ('数量', 'quantity', 8), ('已回厂', 'returned_quantity', 8),
                    ('损耗', 'loss', 8)],
        'totals': ('quantity',),
    },
    'subcontract_issue': {
        'label': '委外发料单',
        'header': [('发料单号', 'issue_no'), ('日期', 'date'),
                   ('委外单号', 'subcontract_order.order_no'), ('加工商', 'supplier.name'),
                   ('仓库', 'warehouse'), ('库位', 'location'), ('状态', 'status'),
                   ('备注', 'remark'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'unit.name', 6),
                    ('数量', 'quantity', 8), ('备注', 'remark', 16)],
        'totals': ('quantity',),
    },
    'subcontract_receive': {
        'label': '委外收货单',
        'header': [('收货单号', 'receive_no'), ('日期', 'date'),
                   ('委外单号', 'subcontract_order.order_no'), ('加工商', 'supplier.name'),
                   ('仓库', 'warehouse'), ('库位', 'location'), ('状态', 'status'), ('备注', 'remark'),
                   ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'unit.name', 6),
                    ('数量', 'quantity', 8), ('报废', 'scrap_quantity', 8),
                    ('单位加工费', 'price', 14), ('加工费金额', 'amount', 14), ('备注', 'remark', 12)],
        'totals': ('quantity', 'amount'),
    },
    'after_sale_out': {
        'label': '售后出库单',
        'header': [('单号', 'order_no'), ('日期', 'date'), ('客户', 'customer'),
                   ('联系人', 'contact'), ('电话', 'phone'), ('仓库', 'warehouse'),
                   ('售后原因', 'reason'), ('状态', 'status'), ('备注', 'remark')],
        'columns': [('物料编码', 'material.code', 12), ('原退箱号', 'original_box_no', 14),
                    ('实际补发箱号', 'replacement_box_no', 14),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'material.unit.name', 6), ('数量', 'quantity', 8),
                    ('单价', 'price', 10), ('金额', 'amount', 10),
                    ('合同编号', 'contract_no', 12), ('备注', 'remark', 12)],
        'totals': ('quantity', 'amount'),
    },
    'sales_out': {
        'label': '销售送货单',
        'header': [('客户名称', 'customer'), ('NO', 'contract_no'), ('工程名称', 'project_name'),
                   ('单据编号', 'order_no'), ('日期', 'date_cn'), ('仓库', 'warehouse'),
                   ('操作人', 'operator.username')],
        'columns': [('序号', 'seq', 6), ('箱体编号', 'box_no', 16),
                    ('设备名称', 'material.name', 22), ('型号规格', 'material.spec', 18),
                    ('单位', 'material.unit.name', 6), ('数量', 'quantity', 8),
                    ('单价', 'price', 10), ('金额', 'amount', 12), ('备注', 'remark', 16)],
        'totals': ('quantity', 'amount'),
    },
    'work_order': {
        'label': '生产工单',
        'header': [('工单编号', 'work_order_no'), ('状态', 'status'),
                   ('产品编码', 'material.code'), ('产品名称', 'material.name'),
                   ('计划数量', 'planned_quantity'), ('已完工数量', 'completed_quantity'),
                   ('发料仓库', 'issue_warehouse.name'), ('入库仓库', 'receipt_warehouse.name'),
                   ('备注', 'remark'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'unit.name', 6),
                    ('单套用量', 'per_unit_qty', 10), ('计划用量', 'planned_qty', 10),
                    ('已领数量', 'issued_qty', 10), ('已退数量', 'returned_qty', 10),
                    ('备注', 'remark', 14)],
        'totals': (),
    },
}

# 标签注册表（PRINT-TEMPLATE-F04）：物料标签 Excel 模板，每物料一行，
# 条码列用 {img_barcode:item.<路径>} 图片占位符（填充时嵌入 600DPI 条码 PNG）。
# columns: [(列名, 行属性, 列宽)]；barcode_column: (列名, 行属性, 列宽)
LABEL_EXCEL_PRINT_TYPES = {
    'material_label': {
        'label': '物料标签',
        'columns': [('物料编码', 'code', 14), ('物料名称', 'name', 22),
                    ('品牌', 'brand', 14), ('规格型号', 'spec', 16),
                    ('库位', 'storage_location', 12), ('单位', 'unit_name', 8),
                    ('分类', 'category_name', 12), ('供应商', 'supplier_name', 18),
                    ('单价', 'price', 10), ('当前库存', 'stock', 10)],
        'barcode_column': ('条码', 'barcode', 20),
        'qrcode_column': ('二维码', 'code', 18),
    },
}

# 列表/报表注册表：行数据为平铺命名空间，{item.<列key>} 逐行填充。
# sheets: [{name, columns:[(列名, 行属性, 列宽)]}]（报表可多工作表）
TABLE_EXCEL_PRINT_TYPES = {
    'stock_query': {
        'target_type': 'list',
        'label': '库存查询列表',
        'sheets': [{
            'name': '库存查询',
            'columns': [('仓库', 'warehouse', 12), ('物料编码', 'code', 12),
                        ('品牌', 'brand', 10), ('物料名称', 'name', 20),
                        ('规格', 'spec', 14), ('单位', 'unit', 6),
                        ('当前库存', 'stock', 10), ('单价', 'price', 10),
                        ('库存金额', 'amount', 12)],
        }],
    },
    'report_stock': {
        'target_type': 'report',
        'label': '库存报表',
        'sheets': [{
            'name': '库存报表',
            'columns': [('仓库', 'warehouse', 12), ('物料编码', 'code', 12),
                        ('物料名称', 'name', 20), ('规格', 'spec', 14),
                        ('单位', 'unit', 6), ('库存数量', 'stock', 10),
                        ('单价', 'price', 10), ('库存金额', 'amount', 12)],
        }],
    },
    'report_inout': {
        'target_type': 'report',
        'label': '出入库统计报表',
        'sheets': [
            {'name': '入库统计',
             'columns': [('单据编号', 'order_no', 14), ('日期', 'date', 12),
                         ('供应商', 'supplier', 16), ('合同编号', 'contract_no', 12),
                         ('工程名称', 'project_name', 14), ('物料编码', 'material_code', 12),
                         ('物料名称', 'material_name', 18), ('数量', 'quantity', 8),
                         ('金额', 'amount', 10)]},
            {'name': '领料统计',
             'columns': [('单据编号', 'order_no', 14), ('日期', 'date', 12),
                         ('领料部门', 'supplier', 16), ('合同编号', 'contract_no', 12),
                         ('工程名称', 'project_name', 14), ('物料编码', 'material_code', 12),
                         ('物料名称', 'material_name', 18), ('数量', 'quantity', 8),
                         ('金额', 'amount', 10)]},
        ],
    },
}

# Sales report scopes are independent template targets; a customer layout must
# never be silently substituted for a material or detail layout.
SALES_REPORT_PRINT_SPECS = {
    'summary_customer': ('销售汇总表（按客户）', [
        ('客户', 'name', 20), ('订单数', 'orders', 10), ('数量', 'quantity', 12),
        ('未税金额', 'untaxed_amount', 14), ('税额', 'tax_amount', 12), ('含税金额', 'amount', 14)]),
    'summary_material': ('销售汇总表（按物料）', [
        ('物料编码', 'code', 14), ('物料名称', 'name', 22), ('数量', 'quantity', 12),
        ('未税金额', 'untaxed_amount', 14), ('税额', 'tax_amount', 12), ('含税金额', 'amount', 14)]),
    'summary_salesperson': ('销售汇总表（按业务员）', [
        ('业务员', 'name', 18), ('订单数', 'orders', 10), ('未税金额', 'untaxed_amount', 14),
        ('税额', 'tax_amount', 12), ('含税金额', 'amount', 14)]),
    'summary_detail': ('销售明细报表', [
        ('销售订单号', 'order_no', 18), ('日期', 'date', 12), ('客户', 'customer', 20),
        ('业务员', 'salesperson', 16), ('物料编码', 'material_code', 14),
        ('物料名称', 'material_name', 22), ('规格', 'spec', 18), ('单位', 'unit', 8),
        ('数量', 'quantity', 12), ('已发货数量', 'shipped_quantity', 12), ('含税单价', 'price', 12),
        ('税率', 'tax_rate', 10), ('未税金额', 'untaxed_amount', 14), ('税额', 'tax_amount', 12),
        ('含税金额', 'amount', 14), ('合同编号', 'contract_no', 16), ('工程名称', 'project_name', 20),
        ('订单状态', 'status', 12), ('发货状态', 'shipment_status', 12)]),
    'reconciliation': ('销售三单对账表', [
        ('销售订单号', 'order_no', 18), ('仓库', 'warehouse', 16), ('订单已发货', 'shipped_qty', 12),
        ('出库已完成', 'completed_qty', 12), ('库存流水', 'inventory_qty', 12),
        ('数量差异', 'quantity_diff', 12), ('流水差异', 'inventory_diff', 12),
        ('金额差异', 'amount_diff', 14), ('对账状态', 'result', 16)]),
    'outflow': ('销售出库明细表', [
        ('出库日期', 'out_date', 12), ('出库单号', 'out_order_no', 18), ('客户', 'customer', 20),
        ('合同编号', 'contract_no', 16), ('工程名称', 'project_name', 18),
        ('仓库', 'warehouse', 16), ('物料编码', 'material_code', 14), ('物料名称', 'material_name', 22),
        ('规格', 'spec', 18), ('单位', 'unit', 8), ('数量', 'quantity', 12), ('含税单价', 'price', 12),
        ('税率', 'tax_rate', 10), ('未税金额', 'untaxed_amount', 14), ('税额', 'tax_amount', 12),
        ('含税金额', 'amount', 14), ('状态', 'out_status', 12), ('备注', 'remark', 22)]),
    'trend': ('销售趋势分析表', [
        ('月份', 'month', 12), ('订单数', 'orders', 10), ('客户数', 'customers', 10),
        ('数量', 'quantity', 12), ('未税金额', 'untaxed_amount', 14), ('税额', 'tax_amount', 12),
        ('含税金额', 'amount', 14), ('退货金额', 'return_amount', 14), ('净销售额', 'net_amount', 14),
        ('已发货金额', 'shipped_amount', 14),
        ('发货率（%）', 'shipment_rate', 12), ('环比增长（%）', 'growth', 12)]),
    'execution': ('销售订单执行表', [
        ('销售订单号', 'order_no', 18), ('日期', 'date', 12), ('客户', 'customer', 20),
        ('状态', 'status', 12), ('订单数量', 'quantity', 12), ('已发货数量', 'shipped_quantity', 12),
        ('已退货数量', 'returned_quantity', 12), ('待发货数量', 'remaining_quantity', 12),
        ('订单金额', 'amount', 14), ('已发货金额', 'shipped_amount', 14),
        ('待发货金额', 'remaining_amount', 14),
        ('执行率（%）', 'execution_rate', 12), ('合同编号', 'contract_no', 16), ('工程名称', 'project_name', 20),
        ('币别', 'currency', 9), ('净实发量', 'net_shipped_quantity', 12), ('已退金额', 'returned_amount', 14),
        ('净实发金额', 'net_shipped_amount', 14), ('订单行', 'line_id', 12), ('物料', 'material_name', 25),
        ('单位', 'unit', 8), ('承诺交期', 'delivery_date', 14), ('草稿占用', 'held', 12),
        ('销售出库单', 'shipment_numbers', 20), ('销售退货单', 'return_numbers', 20), ('待核原因', 'review', 28)]),
    'price_analysis': ('销售价格分析表', [
        ('物料编码', 'code', 14), ('物料名称', 'name', 22), ('规格', 'spec', 18),
        ('单位', 'unit', 8), ('币别', 'currency', 8),
        ('销售数量', 'quantity', 12), ('客户数', 'customers', 10), ('平均成交价', 'avg_price', 14),
        ('最低价', 'min_price', 12), ('最高价', 'max_price', 12), ('含税金额', 'amount', 14)]),
}
TABLE_EXCEL_PRINT_TYPES.update({
    'report_sales_' + code: {'target_type': 'report', 'label': label,
        'sheets': [{'name': label[:31], 'columns': columns}]}
    for code, (label, columns) in SALES_REPORT_PRINT_SPECS.items()
})


# ==================== 内置模板生成 ====================

_THIN = Side(style='thin', color='000000')
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_TITLE_FONT = Font(name='微软雅黑', size=16, bold=True)
_HEADER_FONT = Font(name='微软雅黑', size=11, bold=True)
_BODY_FONT = Font(name='微软雅黑', size=11)
_CENTER = Alignment(horizontal='center', vertical='center', wrap_text=True)
_LEFT = Alignment(horizontal='left', vertical='center')


def _write_sheet_layout(ws, title, header, columns, totals):
    """在空白工作表上绘制内置模板版式（标题+表头字段区+明细占位符行+签名行）。

    明细占位符行下方不使用合并单元格（openpyxl insert_rows 不移动合并区）。
    """
    ncols = len(columns)
    for idx, (_, _, width) in enumerate(columns, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    # 标题（合并居中，位于明细行上方，安全）
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    title_cell = ws.cell(1, 1, title)
    if isinstance(title_cell.value, str):
        title_cell.data_type = 's'
    title_cell.font = _TITLE_FONT
    title_cell.alignment = _CENTER
    ws.row_dimensions[1].height = 30

    # 表头字段区：每行 2 对（标签+占位符），不合并，稳妥
    row = 2
    pairs = header or []
    for i in range(0, len(pairs), 2):
        label1, path1 = pairs[i]
        ws.cell(row, 1, f'{label1}：').font = _BODY_FONT
        ws.cell(row, 2, '{order.%s}' % path1).font = _BODY_FONT
        if i + 1 < len(pairs) and ncols >= 4:
            label2, path2 = pairs[i + 1]
            mid = min(4, ncols - 1)
            ws.cell(row, mid, f'{label2}：').font = _BODY_FONT
            ws.cell(row, mid + 1, '{order.%s}' % path2).font = _BODY_FONT
        row += 1

    # 明细表头
    for c, (name, _, _) in enumerate(columns, start=1):
        cell = ws.cell(row, c, name)
        if isinstance(cell.value, str):
            cell.data_type = 's'
        cell.font = _HEADER_FONT
        cell.alignment = _CENTER
        cell.border = _BORDER
    row += 1

    # 明细占位符行（引擎识别的模板行）
    for c, (_, path, _) in enumerate(columns, start=1):
        cell = ws.cell(row, c, '{item.%s}' % path)
        cell.font = _BODY_FONT
        cell.alignment = _CENTER
        cell.border = _BORDER
    row += 1

    # 合计行（含订单级占位符，同时充当明细块边界行）
    if totals:
        ws.cell(row, 1, '合计').font = _HEADER_FONT
        ws.cell(row, 1).border = _BORDER
        for c, (name, path, _) in enumerate(columns, start=1):
            cell = ws.cell(row, c)
            cell.border = _BORDER
            if 'quantity' in totals and path in ('quantity', 'system_stock'):
                cell.value = '{total_quantity}'
                cell.font = _HEADER_FONT
            elif 'amount' in totals and path == 'amount':
                cell.value = '{total_amount}'
                cell.font = _HEADER_FONT
        row += 1

    # 签名行（订单级占位符，无合并）
    ws.cell(row, 1, '制单：{order.operator.username}').font = _BODY_FONT
    if ncols >= 4:
        ws.cell(row, min(4, ncols), '打印日期：{print_date}').font = _BODY_FONT
    return ws


def _write_label_sheet_layout(ws, spec):
    """绘制内置标签模板版式。

    带 qrcode_column 的物料标签采用 90×50mm 二维码卡片版式：
    左上留空，左侧放物料名称与规格，右上放编码，右下合并放手机扫码二维码，
    可在 Excel 打印模板中心直接在线网格编辑或下载 .xlsx 调整。
    """
    qrcode_col = spec.get('qrcode_column')
    if qrcode_col:
        ws.column_dimensions['A'].width = 27
        ws.column_dimensions['B'].width = 18
        ws.row_dimensions[1].height = 28
        ws.row_dimensions[2].height = 54
        ws.row_dimensions[3].height = 54

        ws.merge_cells('B2:B3')

        name_cell = ws.cell(2, 1, '{item.name}')
        name_cell.font = Font(name='黑体', size=16, bold=True)
        name_cell.alignment = Alignment(horizontal='left', vertical='center', wrap_text=True)

        spec_cell = ws.cell(3, 1, '{item.spec}')
        spec_cell.font = Font(name='黑体', size=14, bold=True)
        spec_cell.alignment = Alignment(horizontal='left', vertical='center', wrap_text=True)

        code_cell = ws.cell(1, 2, '{item.code}')
        code_cell.font = Font(name='黑体', size=16, bold=True)
        code_cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

        qr_cell = ws.cell(2, 2, '{img_qrcode:item.%s}' % qrcode_col[1])
        qr_cell.font = _BODY_FONT
        qr_cell.alignment = _CENTER

        ws.print_area = 'A1:B3'
        ws.page_setup.orientation = 'portrait'
        ws.page_setup.paperWidth = '90mm'
        ws.page_setup.paperHeight = '50mm'
        ws.page_margins.left = ws.page_margins.right = 0
        ws.page_margins.top = ws.page_margins.bottom = 0
        ws.page_margins.header = ws.page_margins.footer = 0
        return ws

    barcode_col = spec.get('barcode_column')
    columns = list(spec['columns']) + ([barcode_col] if barcode_col else [])
    ncols = len(columns)
    for idx, (_, _, width) in enumerate(columns, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    ws.cell(1, 1, spec['label']).font = _TITLE_FONT
    ws.cell(1, 1).alignment = _CENTER
    ws.row_dimensions[1].height = 30

    for c, (name, _, _) in enumerate(columns, start=1):
        cell = ws.cell(2, c, name)
        cell.font = _HEADER_FONT
        cell.alignment = _CENTER
        cell.border = _BORDER

    for c, (_, path, _) in enumerate(columns, start=1):
        if barcode_col and path == barcode_col[1]:
            value = '{img_barcode:item.%s}' % path
        else:
            value = '{item.%s}' % path
        cell = ws.cell(3, c, value)
        cell.font = _BODY_FONT
        cell.alignment = _CENTER
        cell.border = _BORDER
    ws.row_dimensions[3].height = 48  # 为条码图片预留行高
    return ws


def generate_purchase_request_template():
    """The confirmed material-request form, editable through the shared grid editor."""
    wb = Workbook()
    ws = wb.active
    ws.title = '材料申请单'
    ws.merge_cells('A1:G1')
    ws.merge_cells('A2:G2')
    for row, value, size in [(1, '广东惠电科技发展有限公司', 17), (2, '材料申请单', 15)]:
        ws.cell(row, 1, value).font = Font(name='楷体', size=size, bold=True)
        ws.cell(row, 1).alignment = _CENTER
    ws.row_dimensions[1].height = 27
    ws.row_dimensions[2].height = 22
    ws.row_dimensions[3].height = 12
    ws.row_dimensions[4].height = 6
    for col, (label, field, width) in enumerate(DOC_EXCEL_PRINT_TYPES['purchase_request']['columns'], 1):
        ws.column_dimensions[get_column_letter(col)].width = width
        ws.cell(5, col, label).font = Font(name='宋体', size=10, bold=True)
        ws.cell(5, col).alignment = _CENTER
        ws.cell(5, col).border = _BORDER
        for row in range(6, 21):
            cell = ws.cell(row, col, '{item.%s}' % field if row == 6 else None)
            cell.font = Font(name='宋体', size=10)
            cell.alignment = Alignment(horizontal='right' if field == 'quantity' else
                                       ('center' if field in ('sequence', 'unit_name') else 'left'),
                                       vertical='center', wrap_text=True)
            cell.border = _BORDER
            ws.row_dimensions[row].height = 20
    ws.row_dimensions[5].height = 22
    ws.cell(21, 1, '制表：余国珍').font = Font(name='宋体', size=10, bold=True)
    ws.cell(21, 6, '日期：{order.date}').font = Font(name='宋体', size=10, bold=True)
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = 'portrait'
    ws.page_setup.fitToWidth = ws.page_setup.fitToHeight = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins.left = ws.page_margins.right = .47
    ws.page_margins.top = ws.page_margins.bottom = .47
    ws.print_area = 'A1:G21'
    return wb


def generate_builtin_template(target_code):
    """按注册表生成内置默认 .xlsx 模板字节流；未注册的 target_code 返回 None。"""
    if target_code == 'sales_out':
        from services.delivery_note_print import generate_delivery_note_template
        return generate_delivery_note_template(rows_per_page=6)
    if target_code == 'sales_out_25':
        from services.delivery_note_print import generate_delivery_note_template
        return generate_delivery_note_template(rows_per_page=25)
    if target_code == 'purchase_request':
        wb = generate_purchase_request_template()
    elif target_code in DOC_EXCEL_PRINT_TYPES:
        spec = DOC_EXCEL_PRINT_TYPES[target_code]
        wb = Workbook()
        ws = wb.active
        ws.title = spec['label']
        _write_sheet_layout(ws, spec['label'], spec['header'], spec['columns'],
                            spec.get('totals') or ())
    elif target_code in LABEL_EXCEL_PRINT_TYPES:
        spec = LABEL_EXCEL_PRINT_TYPES[target_code]
        wb = Workbook()
        ws = wb.active
        ws.title = spec['label']
        _write_label_sheet_layout(ws, spec)
    elif target_code in TABLE_EXCEL_PRINT_TYPES:
        spec = TABLE_EXCEL_PRINT_TYPES[target_code]
        wb = Workbook()
        first = True
        for sheet in spec['sheets']:
            ws = wb.active if first else wb.create_sheet()
            first = False
            ws.title = sheet['name']
            _write_sheet_layout(ws, spec['label'], [], sheet['columns'], ())
    else:
        return None
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output


_BUILTIN_LAYOUT_VERSIONS = {
    'after_sale_out': 'exchange_v2',
    'subcontract_receive': 'fee_location_v3',
    'report_warehouse_monthly': 'fee_v2',
    'requisition': 'location_v2',
    'material_label': 'qr90x50_v4',
}


_OLD_MATERIAL_LABEL_PATHS = {
    '/static/uploads/print_templates/builtin_material_label_qr90x50_v2.xlsx',
    '/static/uploads/print_templates/builtin_material_label_qr90x50_v3.xlsx',
}


def _builtin_filename(target_code):
    suffix = _BUILTIN_LAYOUT_VERSIONS.get(target_code, 'default')
    return f'builtin_{target_code}_{suffix}.xlsx'


def _legacy_builtin_template(target_code, template):
    if target_code not in _BUILTIN_LAYOUT_VERSIONS or template is None:
        return False
    prefix = f'/static/uploads/print_templates/builtin_{target_code}_'
    return (template.excel_template_path == prefix + 'default.xlsx' or
            (target_code == 'material_label' and template.excel_template_path in _OLD_MATERIAL_LABEL_PATHS) or
            (target_code == 'subcontract_receive' and template.excel_template_path == prefix + 'fee_v2.xlsx'))


def _builtin_template_abspath(static_folder, target_code):
    """返回内置模板文件绝对路径；不存在则按注册表生成（幂等）。"""
    rel_dir = os.path.join('uploads', 'print_templates')
    abs_dir = os.path.join(static_folder, rel_dir)
    os.makedirs(abs_dir, exist_ok=True)
    path = os.path.join(abs_dir, _builtin_filename(target_code))
    if not os.path.exists(path):
        content = generate_builtin_template(target_code)
        if content is None:
            return None
        with open(path, 'wb') as f:
            f.write(content.read())
    return path


# ==================== 启动幂等同步 ====================

def _default_static_folder():
    """app 包内的 static 目录（不依赖 Flask current_app，模块导入期可用）。"""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')


def _default_db_path():
    """只返回应用已解析的 SQLite 文件；未知配置或非文件库不启动维护。"""
    try:
        from app import _resolve_sqlite_db_path
        return _resolve_sqlite_db_path()
    except Exception:  # noqa: BLE001 - 应用未就绪时保留现场，不猜数据库路径
        return None


def is_builtin_template_record(template) -> bool:
    """判断模板记录是否为系统内置出厂基准模板（内置模板不可物理删除，仅可停用/另存为）。"""
    path = (getattr(template, 'excel_template_path', None) or '').replace('\\', '/')
    return os.path.basename(path).startswith('builtin_')


def ensure_sales_out_builtin_templates_sql(cur, static_folder):
    """幂等确保两套送货单内置模板（6行短版 + A4整页25行）存在。"""
    from services.delivery_note_print import DELIVERY_NOTE_BUILTIN_SPECS, generate_delivery_note_template
    from print_fill import atomic_write_bytes
    abs_dir = os.path.join(static_folder, 'uploads', 'print_templates')
    os.makedirs(abs_dir, exist_ok=True)
    changed = False
    existing_rows = cur.execute(
        "SELECT id, name, excel_template_path, is_default FROM excel_print_template"
        " WHERE target_type='document' AND target_code='sales_out' ORDER BY id"
    ).fetchall()
    existing_paths = {(r['excel_template_path'] or '').strip() for r in existing_rows}
    has_default = any(r['is_default'] for r in existing_rows)
    for spec in DELIVERY_NOTE_BUILTIN_SPECS:
        fname = spec['filename']
        url_path = f'/static/uploads/print_templates/{fname}'
        fpath = os.path.join(abs_dir, fname)
        if not os.path.exists(fpath):
            atomic_write_bytes(fpath, generate_delivery_note_template(rows_per_page=spec['rows_per_page']).read())
        if url_path not in existing_paths:
            is_def = 1 if (spec['is_default'] and not has_default) else 0
            cur.execute(
                "INSERT INTO excel_print_template"
                " (name, target_type, target_code, template_type,"
                "  excel_template_path, is_default, created_at, updated_at)"
                " VALUES (?, 'document', 'sales_out', 'excel', ?, ?,"
                "         datetime('now'), datetime('now'))",
                (spec['name'], url_path, is_def),
            )
            if is_def:
                has_default = True
            changed = True
    return changed


def ensure_builtin_excel_doc_templates(db_path=None, static_folder=None):
    """为所有已注册的单据/列表/报表补齐内置默认 Excel 模板（幂等）。

    仿照 app._ensure_default_print_templates_unconditional：独立 raw sqlite
    连接、独立于迁移开关无条件执行——start_wms_offline.bat 默认
    WMS_NO_DB_TOUCH=1 会跳过 initialize_database 里的 ORM 版同步，若在
    模块导入期用 ORM/current_app 会直接失败，导致线上永远没有内置模板。

    同步规则：
    - 该 target_code 没有任何模板记录 → 生成内置文件 + 建行（is_default=1）
    - 有记录但 excel_template_path 为空，或指向 builtin_ 副本但文件丢失
      → 补文件并回指内置副本
    - 组内无 is_default=1 → 把第一条记录置为默认
    用户自建模板（非 builtin_ 前缀且文件存在）一律不动。
    任何失败仅记日志，不阻断启动（打印路由仍有各模块原有回退版式）。
    """
    import logging
    import sqlite3

    conn = None
    try:
        if static_folder is None:
            static_folder = _default_static_folder()
        if db_path is None:
            db_path = _default_db_path()
        if not db_path or not os.path.exists(db_path):
            return

        registry = [(code, 'document', spec['label'])
                    for code, spec in DOC_EXCEL_PRINT_TYPES.items()]
        registry += [(code, spec['target_type'], spec['label'])
                     for code, spec in TABLE_EXCEL_PRINT_TYPES.items()]
        registry += [(code, 'label', spec['label'])
                     for code, spec in LABEL_EXCEL_PRINT_TYPES.items()]

        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('PRAGMA busy_timeout=60000')
        tbl = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='excel_print_template'"
        ).fetchone()
        if tbl is None:
            return

        from print_fill import template_file_abspath

        changed = ensure_sales_out_builtin_templates_sql(cur, static_folder)
        for code, target_type, label in registry:
            if code == 'sales_out':
                continue
            path = _builtin_template_abspath(static_folder, code)
            if not path:
                continue
            url_path = '/static/uploads/print_templates/' + os.path.basename(path)
            rows = cur.execute(
                "SELECT id, excel_template_path, is_default FROM excel_print_template"
                " WHERE target_type=? AND target_code=? ORDER BY id",
                (target_type, code),
            ).fetchall()
            if not rows:
                cur.execute(
                    "INSERT INTO excel_print_template"
                    " (name, target_type, target_code, template_type,"
                    "  excel_template_path, is_default, created_at, updated_at)"
                    " VALUES (?, ?, ?, 'excel', ?, 1,"
                    "         datetime('now'), datetime('now'))",
                    (f'系统默认{label}模板', target_type, code, url_path),
                )
                changed = True
                continue
            has_default = any(r['is_default'] for r in rows)
            for row in rows:
                cur_path = (row['excel_template_path'] or '').strip()
                need_repoint = False
                if not cur_path:
                    need_repoint = True
                elif cur_path.startswith('/static/uploads/print_templates/builtin_'):
                    # 内置副本丢失或版本已升级时回指最新内置模板（用户自建模板不动）
                    existing = template_file_abspath(cur_path, static_folder)
                    is_legacy_builtin = (
                        code in _BUILTIN_LAYOUT_VERSIONS
                        and (cur_path == f'/static/uploads/print_templates/builtin_{code}_default.xlsx'
                             or (code == 'material_label' and cur_path in _OLD_MATERIAL_LABEL_PATHS))
                    )
                    if is_legacy_builtin or not existing or not os.path.exists(existing):
                        need_repoint = True
                if need_repoint:
                    cur.execute(
                        "UPDATE excel_print_template SET excel_template_path=?,"
                        " updated_at=datetime('now') WHERE id=?",
                        (url_path, row['id']),
                    )
                    changed = True
                if not has_default:
                    cur.execute(
                        "UPDATE excel_print_template SET is_default=1,"
                        " updated_at=datetime('now') WHERE id=?",
                        (row['id'],),
                    )
                    has_default = True
                    changed = True
        if changed:
            conn.commit()
            logging.getLogger(__name__).info(
                '[DB] 全模块内置 Excel 打印模板已同步（%d 个目标）', len(registry))
    except Exception as e:  # noqa: BLE001 - 同步失败不阻断启动
        try:
            logging.getLogger(__name__).error(
                'ensure_builtin_excel_doc_templates 同步失败: %s', e, exc_info=True)
        except Exception:  # noqa: BLE001
            pass
        if conn is not None:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


# ==================== 零库变更启停配置（SystemSetting） ====================

DISABLED_PRINT_TEMPLATE_SETTING_KEY = 'disabled_print_template_ids'


def get_disabled_print_template_ids():
    """读取已停用的 ExcelPrintTemplate ID 集合（复用现有 SystemSetting，零 DDL）。"""
    import json
    try:
        from models.core import SystemSetting
        row = SystemSetting.query.filter_by(key=DISABLED_PRINT_TEMPLATE_SETTING_KEY).first()
        if not row or not (row.value or '').strip():
            return set()
        data = json.loads(row.value)
        if not isinstance(data, list):
            return set()
        result = set()
        for item in data:
            try:
                tid = int(item)
            except (TypeError, ValueError):
                continue
            if tid > 0:
                result.add(tid)
        return result
    except Exception:  # noqa: BLE001 - 无应用上下文或表缺失时视作全部启用
        return set()


def is_print_template_active(template_or_id, disabled_ids=None):
    """判断打印模板是否处于启用状态。"""
    tid = getattr(template_or_id, 'id', template_or_id)
    if tid is None:
        return True
    try:
        tid_int = int(tid)
    except (TypeError, ValueError):
        return True
    disabled = get_disabled_print_template_ids() if disabled_ids is None else disabled_ids
    return tid_int not in disabled


def set_print_template_active(template_id, active):
    """更新模板启停状态到 SystemSetting（不自动 commit，由调用方统一提交事务）。"""
    import json
    from db import db
    from models.core import SystemSetting

    tid = int(template_id)
    disabled = get_disabled_print_template_ids()
    if active:
        disabled.discard(tid)
    else:
        disabled.add(tid)
    payload = json.dumps(sorted(disabled), ensure_ascii=False)
    row = SystemSetting.query.filter_by(key=DISABLED_PRINT_TEMPLATE_SETTING_KEY).first()
    if row is None:
        row = SystemSetting(
            key=DISABLED_PRINT_TEMPLATE_SETTING_KEY,
            value=payload,
        )
        db.session.add(row)
    else:
        row.value = payload
    return bool(active)


# ==================== 打印渲染 ====================

def resolve_excel_template(target_type, target_code, template_id=None):
    """返回指定（或默认）Excel 模板记录；无记录返回 None。

    ORM 查询失败（无应用上下文、表缺失等）时返回 None，调用方回退内置模板，
    保证打印路由在任何环境下不 500。
    """
    try:
        from app import ExcelPrintTemplate
        query = ExcelPrintTemplate.query.filter_by(
            target_type=target_type, target_code=target_code
        )
        disabled_ids = get_disabled_print_template_ids()
        if disabled_ids and hasattr(query, 'filter') and hasattr(ExcelPrintTemplate, 'id'):
            query = query.filter(~ExcelPrintTemplate.id.in_(disabled_ids))
        if template_id:
            template = query.filter_by(id=template_id).first()
            if template:
                return template
        return query.filter_by(is_default=True).first() or \
            query.order_by(ExcelPrintTemplate.updated_at.desc()).first()
    except Exception:  # noqa: BLE001 - 查询失败回退内置模板
        return None


def _template_path_or_builtin(template, static_folder, target_code):
    """模板记录的文件路径；记录缺失/文件丢失时回退内置模板文件。"""
    from print_fill import template_file_abspath
    if template and template.excel_template_path and not _legacy_builtin_template(target_code, template):
        path = template_file_abspath(template.excel_template_path, static_folder)
        if path and os.path.exists(path):
            return path
    return _builtin_template_abspath(static_folder, target_code)


def resolve_template_file_for_read(template, static_folder):
    """在线编辑/下载读取模板文件时的权威路径解析。

    对存量库里尚未刷新、仍指向旧版 builtin_<code_>_default.xlsx 的记录，
    在 WMS_NO_DB_TOUCH=1 下也能直接读到最新内置版式（如 90×50mm 物料二维码标签），
    避免编辑看到旧版且保存被忽略。
    """
    from print_fill import template_file_abspath
    if template is None:
        return None
    target_code = getattr(template, 'target_code', '') or ''
    if target_code and _legacy_builtin_template(target_code, template):
        return _builtin_template_abspath(static_folder, target_code)
    if not getattr(template, 'excel_template_path', None):
        return None
    return template_file_abspath(template.excel_template_path, static_folder)


def purchase_request_print_rows(items):
    """Adapt both master materials and manually entered request lines without writes."""
    from app import purchase_request_item_has_material
    rows = []
    for item in items or []:
        if not purchase_request_item_has_material(item):
            continue
        material = getattr(item, 'material', None)
        unit = getattr(item, 'unit', None) or getattr(material, 'unit', None)
        rows.append(SimpleNamespace(
            sequence=len(rows) + 1,
            contract_no=getattr(item, 'contract_no', '') or '',
            project_name=getattr(item, 'project_name', '') or '',
            material_name=getattr(item, 'material_name', '') or getattr(material, 'name', '') or '',
            spec=getattr(item, 'spec', '') or getattr(material, 'spec', '') or '',
            unit_name=getattr(unit, 'name', '') or '',
            quantity=getattr(item, 'quantity', 0) or 0,
            remark=getattr(item, 'remark', '') or '',
        ))
    return rows


def render_purchase_request_excel(path, order, items, date_str=None):
    """Fill each 15-line page using the existing Excel placeholder/style engine."""
    from openpyxl import load_workbook
    from openpyxl.drawing.image import Image
    from copy import deepcopy
    from print_fill import _Filler
    wb = load_workbook(path)
    rows = purchase_request_print_rows(items)
    pages = [rows[start:start + 15] for start in range(0, len(rows), 15)] or [[]]
    for original in list(wb.worksheets):
        title = original.title
        sheets = [original] + [wb.copy_worksheet(original) for _ in pages[1:]]
        # openpyxl's worksheet copier excludes drawings and header/footer settings.
        for image in original._images:
            raw = image._data()
            image.ref = io.BytesIO(raw)
            for sheet in sheets[1:]:
                logo = Image(io.BytesIO(raw))
                logo.anchor = deepcopy(image.anchor)
                sheet.add_image(logo)
        for sheet in sheets[1:]:
            sheet.HeaderFooter = deepcopy(original.HeaderFooter)
            sheet.print_title_rows = original.print_title_rows
            sheet.print_title_cols = original.print_title_cols
            for chart in original._charts:
                sheet.add_chart(deepcopy(chart))
        for page, (sheet, data) in enumerate(zip(sheets, pages)):
            if original.print_area:
                sheet.print_area = original.print_area
            if len(pages) > 1:
                sheet.title = title[:24] + f' 第{page + 1}页'
            padded = list(data)
            while len(padded) < 15:
                padded.append(SimpleNamespace(sequence=page * 15 + len(padded) + 1,
                    contract_no='', project_name='', material_name='', spec='', unit_name='', quantity='', remark=''))
            # Business text such as a contract starting with '=' remains literal;
            # formulas explicitly authored in the template retain their meaning.
            item_row = next((r for r in range(1, sheet.max_row + 1) if any(
                '{item.' in str(cell.value or '') for cell in sheet[r])), None)
            literal_cols = [cell.column for cell in sheet[item_row] if
                '{item.' in str(cell.value or '') and not str(cell.value).startswith('=')] if item_row else []
            from print_display import _field_paths
            _Filler(order, padded, date_str,
                    order_fields=_field_paths('order', document='purchase_request'),
                    item_fields=_field_paths('item', document='purchase_request')).fill(sheet)
            if item_row:
                for row in sheet.iter_rows(min_row=item_row, max_row=item_row + 14):
                    for cell in row:
                        if cell.column in literal_cols and isinstance(cell.value, str):
                            cell.data_type = 's'
            from services.excel_print_layout import fit_print_rows
            fit_print_rows(sheet)
    output = io.BytesIO()
    wb.save(output)
    wb.close()
    output.seek(0)
    return output


def render_doc_excel_print(target_code, order, items=None, template_id=None,
                           static_folder=None, date_str=None, preserve_layout=False,
                           sort_by=None):
    """按注册表填充单据 Excel 模板，返回 (BytesIO, 文件名)；未注册返回 None。"""
    spec = DOC_EXCEL_PRINT_TYPES.get(target_code)
    if spec is None or order is None:
        return None
    from datetime import datetime
    from print_fill import build_filled_print_excel
    from print_display import _field_paths, _project
    path = _template_path_or_builtin(
        resolve_excel_template('document', target_code, template_id),
        static_folder, target_code)
    if not path:
        return None
    item_attr = 'lines' if target_code == 'opening_stock' else ('materials' if target_code == 'work_order' else 'items')
    print_items = items if items is not None else getattr(order, item_attr, None)
    order_fields = _field_paths('order', document=target_code)
    item_fields = _field_paths('item', document=target_code)
    overrides = {}
    if target_code == 'work_order':
        from services.work_order_service import work_order_status_label
        overrides['status'] = work_order_status_label(getattr(order, 'status', None))
        if print_items is not None:
            wo_rows = []
            for item in print_items:
                unit_obj = getattr(item, 'unit', None) or getattr(getattr(item, 'material', None), 'unit', None)
                unit_name = getattr(unit_obj, 'name', '') or ''
                wo_rows.append(_project(item, item_fields, {'unit.name': unit_name}))
            print_items = wo_rows
    if target_code == 'opening_stock':
        overrides['total_amount'] = sum(line.amount or 0 for line in order.lines)
    if target_code == 'requisition':
        overrides['production_order'] = getattr(order, 'display_production_order', None) or getattr(order, 'production_order', '')
    if target_code == 'adjustment':
        kind = getattr(order, 'adjustment_type', None)
        overrides['adjustment_type'] = {'surplus': '盘盈', 'loss': '盘亏'}.get(kind, kind)
    if target_code in ('transfer', 'check', 'requisition', 'adjustment'):
        from app import _print_status_label
        status = getattr(order, 'status', None)
        overrides['status'] = '已撤回' if target_code == 'adjustment' and status == 'cancelled' else _print_status_label(status)
    if target_code in ('subcontract', 'subcontract_issue', 'subcontract_receive'):
        from app import _subcontract_status_label, _subcontract_issue_status_label, _subcontract_receive_status_label
        status_label = {
            'subcontract': _subcontract_status_label,
            'subcontract_issue': _subcontract_issue_status_label,
            'subcontract_receive': _subcontract_receive_status_label,
        }[target_code]
        overrides['status'] = status_label(getattr(order, 'status', None))
    if target_code == 'after_sale_out':
        from models.documents import AfterSaleOutOrder, DocumentPushLine
        from services.sales_returns import original_return_boxes
        boxes = {}
        if isinstance(order, AfterSaleOutOrder) and order.id is not None:
            boxes = original_return_boxes(DocumentPushLine.query.filter_by(
                target_document_type='after_sale_out', target_document_id=order.id, status='active').all())
        if boxes:
            spec = dict(spec, label='售后补发单')
        missing = '待核对' if boxes else ''
        print_items = [_project(item, item_fields, {'original_box_no': boxes.get(getattr(item, 'id', None)) or missing,
                                'replacement_box_no': getattr(item, 'replacement_box_no', None) or missing}) for item in (print_items or [])]
        status = getattr(order, 'status', None)
        overrides['status'] = {'pending': '待完成', 'completed': '已完成'}.get(status, status)
    from app import price_dimension_enabled
    show_price = price_dimension_enabled()
    _HIDE_ORDER_PRICE_FIELDS = (
        'total_amount', 'total_cost', 'untaxed_amount', 'tax_amount',
        'shipped_amount', 'remaining_amount', 'total_fee', 'amount_words',
    )
    _HIDE_ITEM_PRICE_FIELDS = (
        'price', 'amount', 'unit_cost', 'total_cost', 'estimated_price',
        'estimated_amount', 'unit_fee', 'fee_amount', 'untaxed_amount', 'tax_amount', 'tax_included_amount', 'tax_rate',
    )
    if not show_price:
        # Rebuild the built-in quantity layout in memory. Keep the stored template intact.
        if target_code != 'purchase_request' and os.path.basename(path) == _builtin_filename(target_code):
            columns = [col for col in spec['columns'] if col[1] not in _HIDE_ITEM_PRICE_FIELDS]
            header = [col for col in spec['header'] if col[1] not in _HIDE_ORDER_PRICE_FIELDS]
            totals = [key for key in spec.get('totals', ()) if key != 'amount']
            if len(columns) != len(spec['columns']) or len(header) != len(spec['header']) or 'amount' in spec.get('totals', ()):
                workbook = Workbook()
                workbook.active.title = spec['label']
                _write_sheet_layout(workbook.active, spec['label'], header, columns, totals)
                path = io.BytesIO()
                workbook.save(path)
                workbook.close()
                path.seek(0)
        for _pf in _HIDE_ORDER_PRICE_FIELDS:
            if _pf in order_fields:
                overrides[_pf] = ''
    print_order = _project(order, order_fields, overrides)
    if target_code == 'sales_order' and show_price and os.path.basename(path) == _builtin_filename(target_code):
        print_items = [_project(item, item_fields, {
            'tax_rate': f"{(item.tax_rate or 0) * 100:.4f}".rstrip('0').rstrip('.') + '%'
        }) for item in (print_items or [])]
    if target_code == 'purchase_order':
        from app import build_purchase_order_execution
        execution = build_purchase_order_execution(order)
        print_items = [_project(item, item_fields, {'received_quantity': execution.get(item.id, {}).get('completed_quantity', 0)})
                       for item in (print_items or [])]
    if target_code == 'requisition':
        print_items = [_project(item, item_fields, {
            'issued_quantity': item.quantity if order.status == 'completed' else 0
        }) for item in (print_items or [])]
    if target_code == 'check':
        from services.stocktake import (
            sort_stocktake_items_for_print,
            stocktake_display_values,
            stocktake_item_display_location,
        )
        effective_sort = 'original' if (sort_by or '').strip().lower() == 'original' else 'location'
        print_items = sort_stocktake_items_for_print(print_items, sort_by=effective_sort)
        values = stocktake_display_values(print_items)
        print_items = [
            _project(item, item_fields, {**values[item.id], 'area': stocktake_item_display_location(item)})
            for item in print_items
        ]
    if not show_price and print_items is not None:
        item_hide = {_pf: '' for _pf in _HIDE_ITEM_PRICE_FIELDS if _pf in item_fields}
        if item_hide:
            print_items = [_project(item, item_fields, item_hide) for item in print_items]
    if target_code == 'purchase_request':
        output = render_purchase_request_excel(path, print_order, print_items, date_str)
    else:
        output = build_filled_print_excel(
            path, print_order, items=print_items,
            date_str=date_str or datetime.now().strftime('%Y-%m-%d'),
            preserve_layout=preserve_layout, order_fields=order_fields, item_fields=item_fields)
    order_no = ''
    for attr in ('order_no', 'work_order_no', 'request_no', 'check_no', 'transfer_no', 'req_no', 'bom_no', 'doc_no',
                 'adjustment_no', 'issue_no', 'receive_no'):
        value = getattr(order, attr, None)
        if value:
            order_no = value
            break
    filename = f"{spec['label']}_{order_no or getattr(order, 'id', '')}.xlsx"
    return output, filename


def render_table_excel_print(target_code, sheet_rows, template_id=None,
                             static_folder=None, date_str=None, title_extra=None, include_prices=True):
    """按注册表填充列表/报表 Excel 模板。

    sheet_rows: {工作表名: [SimpleNamespace 行]}；单表模板也可直接传行列表。
    返回 (BytesIO, 文件名)；未注册返回 None。
    """
    spec = TABLE_EXCEL_PRINT_TYPES.get(target_code)
    if spec is None:
        return None
    from datetime import datetime
    from openpyxl import load_workbook
    from print_fill import _Filler  # 复用引擎内核（同包私有工具）
    path = _template_path_or_builtin(
        resolve_excel_template(spec['target_type'], target_code, template_id),
        static_folder, target_code)
    if not path:
        return None
    if isinstance(sheet_rows, (list, tuple)):
        sheet_rows = {spec['sheets'][0]['name']: sheet_rows}
    order = SimpleNamespace(
        title=(spec['label'] + (f'（{title_extra}）' if title_extra else '')),
        operator=SimpleNamespace(username=''),
    )
    wb = load_workbook(path)
    if target_code == 'stock_query' and not include_prices:
        from services.stock_print_preview import remove_builtin_stock_price_columns
        remove_builtin_stock_price_columns(wb, path)
    filler_rows = sheet_rows or {}
    for ws in wb.worksheets:
        _Filler(order, filler_rows.get(ws.title, []),
                date_str or datetime.now().strftime('%Y-%m-%d')).fill(ws)
        from services.excel_print_layout import fit_print_rows
        fit_print_rows(ws)
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    filename = f"{spec['label']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return output, filename


# ==================== 报表通用模板打印（PRINT-TEMPLATE-F04 A4） ====================
#
# 每种报表（REPORT_DEFINITIONS）都可在线设计 Excel 模板：
# - target_code = report_<报表类型>，target_type = 'report'；
# - 内置模板按报表 columns 动态生成（表头标题 + 列名行 + {item.<field>} 行），
#   首次打印时由路由侧自动登记到 excel_print_template 表，之后即可在模板
#   中心在线编辑/上传变体；
# - 无用户模板时回退动态内置模板，行为与通用导出一致（全量行）。

def report_target_code(report_type):
    """报表类型 → 模板 target_code。"""
    return f'report_{report_type}'


def generate_report_builtin_template(title, columns):
    """按报表列定义动态生成内置 .xlsx 模板字节流。

    columns: [{'field': ..., 'title': ...}]（REPORT 构建器返回结构）。
    """
    specs = []
    for col in columns or []:
        field = (col.get('field') or '').strip()
        if not field:
            continue
        col_title = (col.get('title') or field).strip()
        width = min(30, max(10, len(col_title) * 2 + 4))
        specs.append((col_title, field, width))
    if not specs:
        return None
    wb = Workbook()
    ws = wb.active
    ws.title = (title or '报表')[:31]
    _write_sheet_layout(ws, title or '报表', [], specs, ())
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output


def _report_print_quantity(rows):
    """明细模板的数量合计沿用报表行的单位，单单位仍是 Excel 数值。"""
    from decimal import Decimal
    totals = {}
    for row in rows:
        unit = row.get('unit') or '未设单位'
        totals[unit] = totals.get(unit, Decimal(0)) + Decimal(str(row.get('quantity') or 0))
    if len(totals) <= 1:
        return float(next(iter(totals.values()), 0))
    return ' / '.join(f'{format(totals[u].normalize(), "f")} {u}' for u in sorted(totals))


_STATEMENT_PRINT_REPORT_TYPES = (
    'supplier_reconciliation',
    'customer_reconciliation',
    'all_outbound_detail',
    'actual_purchase_in_by_supplier',
    'actual_purchase_in_by_material',
    'subcontract_fee_reconciliation',
    'requisition_variance',
    'inventory_aging',
    'return_quality_analysis',
)


def _dynamic_report_template(report_type, template):
    target = report_target_code(report_type)
    # 首次关价打印登记的数量版也是内置模板，开价后应按当前列重新选择。
    if report_type in ('inventory', 'summary') and template.excel_template_path == (
            f'/static/uploads/print_templates/builtin_{target}_quantity.xlsx'):
        return True
    if report_type == 'inventory':
        return template.excel_template_path == f'/static/uploads/print_templates/{_builtin_filename(target)}'
    if report_type == 'warehouse_monthly':
        return template.excel_template_path in {
            f'/static/uploads/print_templates/builtin_{target}_{suffix}.xlsx'
            for suffix in ('default', 'fee_v2', 'quantity')}
    if report_type in ('check', 'summary', 'requisition', 'subcontract'):
        return template.excel_template_path in {
            f'/static/uploads/print_templates/builtin_{target}_{suffix}.xlsx'
            for suffix in ('default', 'pallet_v2', 'units_v3', 'v4_price', 'v4_quantity')}
    if report_type == 'inventory_turnover':
        return template.excel_template_path in {
            f'/static/uploads/print_templates/builtin_{target}_{variant}.xlsx'
            for variant in ('price', 'quantity')}
    if report_type in ('in_detail', 'purchase_in_detail', 'out_detail', 'requisition_detail', 'other_out_detail'):
        prefix = f'/static/uploads/print_templates/builtin_{target}_'
        suffixes = ('default', 'detail_v2_price', 'detail_v2_quantity', 'detail_v3_price', 'detail_v3_quantity') if report_type == 'in_detail' else ('default', 'detail_v2_price', 'detail_v2_quantity')
        return template.excel_template_path in {prefix + suffix + '.xlsx' for suffix in suffixes}
    if report_type in ('purchase_order_execution', 'supplier_purchase_summary', 'material_purchase_summary',
                       'inventory', 'inventory_analysis', 'summary', 'requisition', *_STATEMENT_PRINT_REPORT_TYPES):
        prefix = f'/static/uploads/print_templates/builtin_{target}_'
        return template.excel_template_path in {prefix + suffix + '.xlsx' for suffix in
                                                ('default', 'price', 'quantity', 'units_v3')}
    return _legacy_builtin_template(target, template)


def resolve_report_print_layout(report_type, raw_id, static_folder):
    from pathlib import Path
    from app import ExcelPrintTemplate
    from print_fill import template_file_abspath
    query = ExcelPrintTemplate.query.filter_by(
        target_type='report', target_code=report_target_code(report_type),
        template_type='excel')
    raw_id = (raw_id or '').strip()
    template = None
    template_path = None
    if raw_id:
        if not raw_id.isdecimal() or len(raw_id) > 18 or int(raw_id) <= 0:
            raise ValueError('所选打印模板无效，请重新选择')
        template = query.filter_by(id=int(raw_id)).first()
        if template is None:
            raise ValueError('所选模板不存在或不属于当前报表，请重新选择')
    else:
        # Do not let a stale default prevent the in-memory built-in template.
        template = query.filter_by(is_default=True).first()
    if template is not None and not _dynamic_report_template(report_type, template):
        candidate = template_file_abspath(template.excel_template_path, static_folder)
        candidate = Path(candidate) if candidate else None
        if candidate and candidate.is_file():
            template_path = candidate
        elif raw_id:
            raise ValueError('所选打印模板文件不存在或不可用，请修复或重新选择模板')
        else:
            template = None
    return template, str(template_path) if template_path else None


def _report_builtin_abspath(static_folder, report_type, title, columns, include_prices=True):
    """报表动态内置模板文件绝对路径；不存在则按 columns 生成（幂等）。"""
    if not static_folder:
        return None
    abs_dir = os.path.join(static_folder, 'uploads', 'print_templates')
    os.makedirs(abs_dir, exist_ok=True)
    target = report_target_code(report_type)
    filename = _builtin_filename(target)
    if report_type == 'warehouse_monthly' and not any(col['field'] == 'inventory_amount' for col in columns):
        filename = f'builtin_{target}_quantity.xlsx'
    elif report_type == 'inventory_turnover':
        variant = 'price' if any(col['field'] == 'inventory_amount' for col in columns) else 'quantity'
        filename = f'builtin_{target}_{variant}.xlsx'
    elif report_type in ('in_detail', 'purchase_in_detail', 'out_detail', 'requisition_detail', 'other_out_detail'):
        variant = 'price' if any(col['field'] == 'price' for col in columns) else 'quantity'
        version = 'detail_v3' if report_type == 'in_detail' else 'detail_v2'
        filename = f'builtin_{target}_{version}_{variant}.xlsx'
    elif report_type in ('purchase_order_execution', 'supplier_purchase_summary', 'material_purchase_summary',
                         *_STATEMENT_PRINT_REPORT_TYPES):
        variant = 'price' if any(col.get('type') == 'money' for col in columns) else 'quantity'
        filename = f'builtin_{target}_{variant}.xlsx'
    elif report_type in ('inventory', 'inventory_analysis') and not include_prices:
        filename = f'builtin_{target}_quantity.xlsx'
    elif report_type in ('check', 'requisition', 'subcontract'):
        variant = 'v4_price' if any(col.get('type') == 'money' for col in columns) else 'v4_quantity'
        filename = f'builtin_{target}_{variant}.xlsx'
    elif report_type == 'summary' and not include_prices:
        filename = f'builtin_{target}_quantity.xlsx'
    elif report_type == 'summary':
        filename = f'builtin_{target}_units_v3.xlsx'
    path = os.path.join(abs_dir, filename)
    if not os.path.exists(path):
        content = generate_report_builtin_template(title, columns)
        if content is None:
            return None
        import tempfile
        with tempfile.NamedTemporaryFile(dir=abs_dir, suffix='.xlsx', delete=False) as pending:
            temp_path = pending.name
        try:
            with open(temp_path, 'wb') as output:
                output.write(content.getbuffer())
            # 同一版式的并发首次打印只发布完整工作簿。
            if not os.path.exists(path):
                os.replace(temp_path, path)
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
    return path


def report_print_item_fields(report_type, columns):
    from print_display import _field_paths
    if report_type == 'warehouse_monthly':
        from app import _warehouse_monthly_columns
        columns = _warehouse_monthly_columns()
    fields = [column['field'] for column in columns or []]
    if report_type in ('inventory', 'inventory_analysis'):
        # 允许旧模板保留这两个占位符，价格关闭时由渲染器清除。
        fields.extend(('price', 'stock_value'))
    return _field_paths('item', columns=fields)


def render_report_excel_print(report_type, title, columns, rows,
                              template_id=None, static_folder=None,
                              date_str=None, resolved_layout=None,
                              include_prices=True):
    """按模板填充报表 Excel（target_code=report_<报表类型>）。

    rows: dict 行列表（键与 columns 的 field 对齐；引擎支持 dict 取值）。
    返回 (BytesIO, 文件名, 模板文件绝对路径)；生成失败返回 None。
    第三个返回值供路由侧把动态内置模板登记进模板中心（幂等）。
    """
    from datetime import datetime
    from openpyxl import load_workbook
    from print_fill import _Filler, template_file_abspath  # 同包私有工具复用
    from services.report_print_preview import (strip_price_placeholders_from_sheet,
                                               visible_report_data)
    full_columns = list(columns or [])
    columns, rows = visible_report_data(full_columns, list(rows or []), include_prices)
    item_fields = report_print_item_fields(report_type, full_columns)
    target_code = report_target_code(report_type)
    if resolved_layout is not None:
        _, path = resolved_layout
    else:
        template = resolve_excel_template('report', target_code, template_id)
        path = None
        if template and template.excel_template_path and not _legacy_builtin_template(target_code, template):
            candidate = template_file_abspath(template.excel_template_path,
                                              static_folder)
            if candidate and os.path.exists(candidate):
                path = candidate
    using_builtin = path is None
    if using_builtin:
        from app import _get_report_definition
        base_title = (_get_report_definition(report_type) or {}).get('title') or title
        base_columns = columns
        if report_type in ('requisition', 'subcontract'):
            base_columns = [dict(col, title=col['title'].split('（')[0]) for col in columns]
        path = _report_builtin_abspath(static_folder, report_type, base_title, base_columns,
                                       include_prices=include_prices)
    if not path:
        return None
    amount_field = next(
        (f for f in ('amount', 'net_amount', 'stock_value', 'return_amount') if any(col['field'] == f for col in columns)),
        None,
    )
    from services.reconciliation_reports import report_print_amount

    order = SimpleNamespace(
        title=title or '报表', operator=SimpleNamespace(username=''),
        total_amount=report_print_amount(rows, amount_field if include_prices else None,
                                         by_currency=report_type == 'customer_reconciliation'))
    wb = load_workbook(path)
    if using_builtin and report_type in ('in_detail', 'purchase_in_detail', 'out_detail', 'requisition_detail', 'other_out_detail') and title:
        wb.active['A1'] = title
        if isinstance(wb.active['A1'].value, str):
            wb.active['A1'].data_type = 's'
        wb.active.title = title[:31]
    if using_builtin and report_type in ('requisition', 'subcontract'):
        for cell, column in zip(wb.active[2], columns):
            cell.value = column['title']
            if isinstance(cell.value, str):
                cell.data_type = 's'
    total_qty = _report_print_quantity(rows) if report_type in (
        'in_detail', 'purchase_in_detail', 'out_detail', 'requisition_detail', 'other_out_detail',
        'supplier_reconciliation', 'customer_reconciliation', 'all_outbound_detail',
        'subcontract_fee_reconciliation',
    ) else None
    for ws in wb.worksheets:
        if not include_prices:
            strip_price_placeholders_from_sheet(ws)
        _Filler(order, list(rows or []),
                date_str or datetime.now().strftime('%Y-%m-%d'), item_fields=item_fields,
                total_quantity=total_qty).fill(ws)
        from services.excel_print_layout import fit_print_rows
        fit_print_rows(ws)
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    filename = f"{title or report_type}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return output, filename, path


def _is_card_label_sheet(ws):
    """含多行明细占位符的工作表按单张标签卡片（每物料一页）填充。"""
    from print_fill import _has_item_placeholder
    rows = set()
    for row in ws.iter_rows():
        for cell in row:
            if _has_item_placeholder(cell.value):
                rows.add(cell.row)
                if len(rows) >= 2:
                    return True
    return False


def _fill_card_label_sheet(ws, order, item, date_str, qr_base_url=None, show_price=True):
    """按单条物料填充多行标签卡片工作表（支持合并单元格与二维码/条码图）。"""
    from print_fill import (
        _Filler, _embed_placeholder_image, _fmt, _match_image_cell,
        _resolve_path, _PLACEHOLDER_RE, _is_supported_placeholder, PrintFieldError,
    )
    if not show_price and item is not None:
        if isinstance(item, dict):
            item = {**item, 'price': '', 'amount': ''}
        else:
            attrs = dict(getattr(item, '__dict__', {}))
            attrs['price'] = ''
            attrs['amount'] = ''
            item = SimpleNamespace(**attrs)
    filler = _Filler(order, [item] if item is not None else [], date_str)
    projected_item = filler.items[0] if filler.items else None
    for row in ws.iter_rows():
        for cell in row:
            if isinstance(cell.value, str):
                for token in _PLACEHOLDER_RE.findall(cell.value):
                    if not _is_supported_placeholder(
                        token, order_fields=filler.order_fields, item_fields=filler.item_fields
                    ):
                        raise PrintFieldError('模板包含不支持的占位符 {%s}，请使用模板中心列出的展示字段' % token)
    for row in ws.iter_rows():
        for cell in row:
            orig = cell.value
            if not isinstance(orig, str):
                continue
            img = _match_image_cell(orig)
            if img:
                kind, scope, attr = img
                if projected_item is None and scope == 'item':
                    cell.value = ''
                    continue
                target = projected_item if scope == 'item' else filler.order
                data = _resolve_path(target, attr.split('.'))
                if kind == 'qrcode' and scope == 'item' and attr in ('code', 'barcode', 'qrcode') and data:
                    qr_url = None
                    if qr_base_url:
                        from services.material_label import material_label_qr
                        qr_url = material_label_qr(str(data), qr_base_url).get('qrcode')
                    elif projected_item is not None:
                        qr_url = _resolve_path(projected_item, ['qrcode'])
                    if qr_url:
                        data = qr_url
                _embed_placeholder_image(ws, cell.row, cell.column, kind, data, _fmt(data))
            elif _PLACEHOLDER_RE.search(orig):
                if projected_item is None:
                    filler._set_filled_cell(cell, orig, lambda t: '')
                else:
                    filler._set_filled_cell(cell, orig, lambda t: filler.item_value(t, projected_item))


def render_label_excel_print(target_code, rows, template_id=None,
                             static_folder=None, date_str=None, qr_base_url=None,
                             show_price=None):
    """按注册表填充标签 Excel 模板。

    - 多行卡片模板（如内置 90×50mm 物料二维码标签）：每物料一张独立工作表，
      保留合并单元格版式并嵌入对应二维码/条码图片；
    - 单行清单模板（用户自建列表样式）：每物料一行逐行展开。
    返回 (BytesIO, 文件名)；未注册返回 None。
    """
    spec = LABEL_EXCEL_PRINT_TYPES.get(target_code)
    if spec is None:
        return None
    if show_price is None:
        try:
            from app import price_dimension_enabled
            show_price = bool(price_dimension_enabled())
        except Exception:
            show_price = False
    from datetime import datetime
    from openpyxl import load_workbook
    from print_fill import _Filler  # 复用引擎内核（同包私有工具）
    from services.excel_print_layout import fit_print_rows
    path = _template_path_or_builtin(
        resolve_excel_template('label', target_code, template_id),
        static_folder, target_code)
    if not path:
        return None
    normalized = []
    for row in rows or []:
        if isinstance(row, dict):
            row_copy = dict(row)
            if not show_price:
                row_copy['price'] = ''
                row_copy['amount'] = ''
            normalized.append(SimpleNamespace(**row_copy))
        else:
            if not show_price:
                attrs = dict(getattr(row, '__dict__', {}))
                attrs['price'] = ''
                attrs['amount'] = ''
                normalized.append(SimpleNamespace(**attrs))
            else:
                normalized.append(row)
    order = SimpleNamespace(
        title=spec['label'], operator=SimpleNamespace(username=''),
        total_amount=0 if show_price else '')
    fill_date = date_str or datetime.now().strftime('%Y-%m-%d')
    wb = load_workbook(path)
    original_sheets = list(wb.worksheets)
    for ws in original_sheets:
        if _is_card_label_sheet(ws):
            from services.label_excel_preview import _standard_material_card, fit_label_rows
            standard = _standard_material_card(ws)
            if not normalized:
                _fill_card_label_sheet(ws, order, None, fill_date, qr_base_url=qr_base_url, show_price=show_price)
                fit_label_rows(ws, standard)
            else:
                base_title = (ws.title or spec['label'])[:24]
                targets = [ws]
                for idx in range(1, len(normalized)):
                    copied = wb.copy_worksheet(ws)
                    copied.title = f'{base_title}_{idx + 1}'[:31]
                    if ws.print_area:
                        copied.print_area = ws.print_area
                    targets.append(copied)
                for sheet, item in zip(targets, normalized):
                    _fill_card_label_sheet(sheet, order, item, fill_date, qr_base_url=qr_base_url, show_price=show_price)
                    fit_label_rows(sheet, standard)
        else:
            _Filler(order, normalized, fill_date).fill(ws)
            fit_print_rows(ws)
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    filename = f"{spec['label']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return output, filename
