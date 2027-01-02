"""库存、收发和采购报表的静态列定义。每次构造独立列表，供查询、导出与打印使用。"""


def _in_detail_columns():
    return [
        {'field': 'date', 'title': '日期'},
        {'field': 'order_no', 'title': '入库单号', 'link_field': 'order_url'},
        {'field': 'business_type', 'title': '业务类型'},
        {'field': 'contract_no', 'title': '合同编号'},
        {'field': 'project_name', 'title': '工程名称'},
        {'field': 'supplier', 'title': '供应商'},
        {'field': 'customer', 'title': '客户'},
        {'field': 'warehouse', 'title': '仓库'},
        {'field': 'location', 'title': '库位'},
        {'field': 'is_customer_supplied', 'title': '客供'},
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'batch_no', 'title': '批次号'},
        {'field': 'expiry_date', 'title': '有效期'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'quantity', 'title': '数量'},
        {'field': 'price', 'title': '单价', 'type': 'money'},
        {'field': 'amount', 'title': '金额', 'type': 'money'},
        {'field': 'status', 'title': '状态', 'type': 'status'},
        {'field': 'operator', 'title': '操作人'},
        {'field': 'remark', 'title': '单据备注'},
        {'field': 'item_remark', 'title': '明细备注'},
        {'field': 'trace_text', 'title': '流水追溯', 'link_field': 'trace_link'},
    ]


def _out_detail_columns(report_type='out_detail'):
    if report_type == 'requisition_detail':
        return [
            {'field': 'date', 'title': '日期'},
            {'field': 'order_no', 'title': '领料单号', 'link_field': 'order_url'},
            {'field': 'customer', 'title': '领料部门'},
            {'field': 'picker', 'title': '领料人'},
            {'field': 'purpose', 'title': '用途'},
            {'field': 'contract_no', 'title': '合同编号'},
            {'field': 'project_name', 'title': '工程名称'},
            {'field': 'warehouse', 'title': '仓库'},
            {'field': 'location', 'title': '库位'},
            {'field': 'material_code', 'title': '物料编码'},
            {'field': 'material_name', 'title': '物料名称'},
            {'field': 'spec', 'title': '规格型号'},
            {'field': 'unit', 'title': '单位'},
            {'field': 'quantity', 'title': '数量'},
            {'field': 'price', 'title': '单价', 'type': 'money'},
            {'field': 'amount', 'title': '金额', 'type': 'money'},
            {'field': 'status', 'title': '状态', 'type': 'status'},
            {'field': 'operator', 'title': '操作人'},
            {'field': 'remark', 'title': '单据备注'},
            {'field': 'item_remark', 'title': '明细备注'},
            {'field': 'trace_text', 'title': '流水追溯', 'link_field': 'trace_link'},
        ]
    if report_type == 'other_out_detail':
        return [
            {'field': 'date', 'title': '日期'},
            {'field': 'order_no', 'title': '其他出库单号', 'link_field': 'order_url'},
            {'field': 'customer', 'title': '客户/领用单位'},
            {'field': 'picker', 'title': '领用人/经办人'},
            {'field': 'purpose', 'title': '用途'},
            {'field': 'contract_no', 'title': '合同编号'},
            {'field': 'project_name', 'title': '工程名称'},
            {'field': 'warehouse', 'title': '仓库'},
            {'field': 'location', 'title': '库位'},
            {'field': 'material_code', 'title': '物料编码'},
            {'field': 'material_name', 'title': '物料名称'},
            {'field': 'spec', 'title': '规格型号'},
            {'field': 'unit', 'title': '单位'},
            {'field': 'quantity', 'title': '数量'},
            {'field': 'price', 'title': '单价', 'type': 'money'},
            {'field': 'amount', 'title': '金额', 'type': 'money'},
            {'field': 'status', 'title': '状态', 'type': 'status'},
            {'field': 'operator', 'title': '操作人'},
            {'field': 'remark', 'title': '单据备注'},
            {'field': 'item_remark', 'title': '明细备注'},
            {'field': 'trace_text', 'title': '流水追溯', 'link_field': 'trace_link'},
        ]
    return [
        {'field': 'date', 'title': '日期'},
        {'field': 'order_no', 'title': '出库单号', 'link_field': 'order_url'},
        # BUG-2026-09-22-013：补业务类型列，与入库明细报表（'业务类型'）对齐
        {'field': 'business_type', 'title': '业务类型'},
        {'field': 'contract_no', 'title': '合同编号'},
        {'field': 'project_name', 'title': '工程名称'},
        {'field': 'customer', 'title': '客户/部门'},
        {'field': 'picker', 'title': '领料人'},
        {'field': 'warehouse', 'title': '仓库'},
        {'field': 'location', 'title': '库位'},
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'quantity', 'title': '数量'},
        {'field': 'price', 'title': '单价', 'type': 'money'},
        {'field': 'amount', 'title': '金额', 'type': 'money'},
        {'field': 'status', 'title': '状态', 'type': 'status'},
        {'field': 'operator', 'title': '操作人'},
        {'field': 'purpose', 'title': '用途'},
        {'field': 'remark', 'title': '单据备注'},
        {'field': 'item_remark', 'title': '明细备注'},
        {'field': 'trace_text', 'title': '流水追溯', 'link_field': 'trace_link'},
    ]


def _summary_columns():
    return [
        {'field': 'date', 'title': '日期'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'in_count', 'title': '入库明细行数'},
        {'field': 'in_quantity', 'title': '入库数量'},
        {'field': 'in_amount', 'title': '入库金额', 'type': 'money'},
        {'field': 'out_count', 'title': '领料明细行数'},
        {'field': 'out_quantity', 'title': '领料数量'},
        {'field': 'out_amount', 'title': '领料金额', 'type': 'money'},
        {'field': 'net_quantity', 'title': '净变动数量'},
        {'field': 'net_amount', 'title': '净变动金额', 'type': 'money'},
    ]


def _check_columns():
    return [
        {'field': 'date', 'title': '日期'},
        {'field': 'source_label', 'title': '盘点来源'},
        {'field': 'check_no', 'title': '盘点单号', 'link_field': 'order_url'},
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'area', 'title': '卡板 / 区域'},
        {'field': 'system_stock', 'title': '系统库存'},
        {'field': 'actual_stock', 'title': '实盘库存'},
        {'field': 'difference', 'title': '差异数量'},
        {'field': 'diff_amount', 'title': '差异参考金额', 'type': 'money'},
        {'field': 'adjustment_no', 'title': '关联调整单号', 'link_field': 'adjustment_url'},
        {'field': 'adjustment_status', 'title': '过账状态'},
        {'field': 'status', 'title': '状态', 'type': 'status'},
        {'field': 'operator', 'title': '操作人'},
        {'field': 'reason', 'title': '原因'},
    ]


def _ledger_columns():
    return [
        {'field': 'date', 'title': '日期'},
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'reference_type', 'title': '单据类型'},
        {'field': 'reference_no', 'title': '单据编号', 'link_field': 'reference_url'},
        # FEAT-2026-09-24-001：合同编号——紧随单据编号，符合「这张单属于哪张合同」
        # 的阅读顺序。注意：本列随 columns 同时作用于页面表格 / 打印 / 导出 Excel
        # （三条消费路径共用同一份 _ledger_columns，见 _build_report_excel_download
        # 的 worksheet.append([column['title'] ...])），无需分别改动。
        {'field': 'contract_no', 'title': '合同编号'},
        {'field': 'project_name', 'title': '工程名称'},
        {'field': 'trace_text', 'title': '流水追溯', 'link_field': 'trace_link'},
        {'field': 'opening_quantity', 'title': '期初数量', 'type': 'number'},
        {'field': 'in_quantity', 'title': '入库', 'type': 'number'},
        {'field': 'out_quantity', 'title': '出库', 'type': 'number'},
        {'field': 'balance_quantity', 'title': '结存', 'type': 'number'},
        {'field': 'remark', 'title': '备注'},
    ]


def _purchase_order_execution_columns():
    return [
        {'field': 'date', 'title': '采购日期'},
        {'field': 'order_no', 'title': '采购单号', 'link_field': 'order_url'},
        {'field': 'supplier', 'title': '供应商'},
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'order_quantity', 'title': '采购数量'},
        {'field': 'received_quantity', 'title': '已入库数量'},
        {'field': 'returned_quantity', 'title': '已退货数量'},
        {'field': 'remaining_quantity', 'title': '未入库数量'},
        {'field': 'pending_receive_quantity', 'title': '待办入库数量'},
        {'field': 'remaining_to_push', 'title': '原单可下推'},
        {'field': 'price', 'title': '单价', 'type': 'money'},
        {'field': 'amount', 'title': '采购金额', 'type': 'money'},
        {'field': 'received_amount', 'title': '已入库金额', 'type': 'money'},
        {'field': 'remaining_amount', 'title': '未入库金额', 'type': 'money'},
        {'field': 'original_due', 'title': '原交期'},
        {'field': 'confirmed_remaining', 'title': '已确认待到'},
        {'field': 'confirmed_due', 'title': '承诺日'},
        {'field': 'unconfirmed_remaining', 'title': '未确认'},
        {'field': 'overdue_quantity', 'title': '逾期数量'},
        {'field': 'expected_date', 'title': '预计到货'},
        {'field': 'overdue_days', 'title': '逾期天数'},
        {'field': 'status', 'title': '状态', 'type': 'status'},
        {'field': 'source_request_no', 'title': '来源申请'},
        {'field': 'remark', 'title': '备注'},
    ]


def _supplier_purchase_summary_columns():
    return [
        {'field': 'supplier_code', 'title': '供应商编码'},
        {'field': 'supplier', 'title': '供应商'},
        {'field': 'order_count', 'title': '采购单数'},
        {'field': 'material_count', 'title': '物料数'},
        {'field': 'order_quantity', 'title': '采购数量'},
        {'field': 'received_quantity', 'title': '已入库数量'},
        {'field': 'remaining_quantity', 'title': '未入库数量'},
        {'field': 'amount', 'title': '采购金额', 'type': 'money'},
        {'field': 'received_amount', 'title': '已入库金额', 'type': 'money'},
        {'field': 'remaining_amount', 'title': '未入库金额', 'type': 'money'},
        {'field': 'avg_price', 'title': '平均单价', 'type': 'money'},
        {'field': 'overdue_count', 'title': '逾期未到货行数'},
        {'field': 'last_purchase_date', 'title': '最近采购日期'},
    ]


def _material_purchase_summary_columns():
    return [
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'supplier_count', 'title': '供应商数'},
        {'field': 'order_count', 'title': '采购单数'},
        {'field': 'order_quantity', 'title': '采购数量'},
        {'field': 'received_quantity', 'title': '已入库数量'},
        {'field': 'remaining_quantity', 'title': '未入库数量'},
        {'field': 'amount', 'title': '采购金额', 'type': 'money'},
        {'field': 'received_amount', 'title': '已入库金额', 'type': 'money'},
        {'field': 'remaining_amount', 'title': '未入库金额', 'type': 'money'},
        {'field': 'avg_price', 'title': '平均单价', 'type': 'money'},
        {'field': 'last_supplier', 'title': '最近供应商'},
        {'field': 'last_purchase_date', 'title': '最近采购日期'},
    ]


def _purchase_price_analysis_columns():
    return [
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'supplier', 'title': '供应商'},
        {'field': 'purchase_times', 'title': '采购次数'},
        {'field': 'quantity', 'title': '采购数量'},
        {'field': 'amount', 'title': '采购金额', 'type': 'money'},
        {'field': 'avg_price', 'title': '平均单价', 'type': 'money'},
        {'field': 'min_price', 'title': '最低单价', 'type': 'money'},
        {'field': 'max_price', 'title': '最高单价', 'type': 'money'},
        {'field': 'price_range', 'title': '价差', 'type': 'money'},
        {'field': 'last_price', 'title': '最近采购价', 'type': 'money'},
        {'field': 'last_purchase_date', 'title': '最近采购日期'},
        {'field': 'last_order_no', 'title': '最近采购单', 'link_field': 'last_order_url'},
    ]


def _inventory_analysis_columns():
    return [
        {'field': 'code', 'title': '物料编码'},
        {'field': 'name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'category', 'title': '分类'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'supplier', 'title': '供应商'},
        {'field': 'stock', 'title': '当前库存'},
        {'field': 'price', 'title': '单价', 'type': 'money'},
        {'field': 'stock_value', 'title': '库存金额', 'type': 'money'},
        # AI-CI-GREEN-005-F01：该列取 min_stock，标题必须是「最低库存」
        {'field': 'min_stock', 'title': '最低库存'},
        {'field': 'stock_status', 'title': '库存状态'},
        {'field': 'suggest_qty', 'title': '补至上限（未设则补至最低库存）'},
        {'field': 'abc_class', 'title': 'ABC 分类'},
        {'field': 'last_out_date', 'title': '最后出库日期'},
        {'field': 'idle_days', 'title': '呆滞天数'},
        {'field': 'idle_flag', 'title': '呆滞标记'},
    ]


def _subcontract_columns():
    return [
        {'field': 'order_no', 'title': '委外单号', 'link_field': 'order_url'},
        {'field': 'date', 'title': '日期'},
        {'field': 'supplier', 'title': '加工厂商'},
        {'field': 'status', 'title': '状态'},
        {'field': 'plan_qty', 'title': '计划委外量'},
        {'field': 'issue_qty', 'title': '发料数量'},
        {'field': 'receive_qty', 'title': '收货数量'},
        {'field': 'scrap_qty', 'title': '报废/损耗量'},
        {'field': 'returned_qty', 'title': '余料退回量'},
        {'field': 'fee_amount', 'title': '已完成加工费', 'type': 'money'},
        {'field': 'remark', 'title': '备注'},
    ]


def _requisition_columns():
    return [
        {'field': 'req_no', 'title': '工单领料单号', 'link_field': 'order_url'},
        {'field': 'date', 'title': '日期'},
        {'field': 'production_order', 'title': '生产工单号'},
        {'field': 'bom_no', 'title': 'BOM单号'},
        {'field': 'picker', 'title': '领料人'},
        {'field': 'status', 'title': '状态'},
        {'field': 'quantity', 'title': '工单领料数量'},
        {'field': 'return_quantity', 'title': '生产退料量'},
        {'field': 'net_quantity', 'title': '净领用量'},
        {'field': 'amount', 'title': '工单领料金额', 'type': 'money'},
        {'field': 'operator', 'title': '操作人'},
        {'field': 'remark', 'title': '备注'},
    ]
