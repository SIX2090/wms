"""Shared spreadsheet-template registries; no engine or route imports."""
from services.print_registry import build_doc_excel_print_types


# ==================== 单据注册表（由 services.print_registry 唯一派生） ====================
DOC_EXCEL_PRINT_TYPES = build_doc_excel_print_types()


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
