"""报表定义、可选顺序和公共状态文案。"""




REPORT_DEFINITIONS = {
    'inventory': {
        'title': '库存报表',
        'description': '查看当前库存、单价和库存金额。',
        'icon': 'bi-box-seam',
        'accent': 'primary',
        'summary_labels': {
            'count': '物料数',
            'quantity': '库存数量',
            'amount': '库存金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': False,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': False,
        },
    },
    'inventory_analysis': {
        'title': '呆滞料分析报表',
        'description': '查看物料的最近出库日期、呆滞天数及呆滞标记。',
        'icon': 'bi-graph-up-arrow',
        'accent': 'danger',
        'summary_labels': {
            'count': '物料数',
            'quantity': '库存数量',
            'amount': '库存金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': False,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': False,
        },
    },
    'in_detail': {
        'title': '入库明细表',
        'description': '按单据和物料查看全部入库明细（含采购入库、产品入库、其他入库、销售退货入库）。',
        'icon': 'bi-box-arrow-in-down',
        'accent': 'success',
        'summary_labels': {
            'count': '明细行数',
            'quantity': '入库数量',
            'amount': '入库金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': True,
            'status': True,
        },
    },
    'out_detail': {
        'title': '出库明细报表',
        'description': '按单据和物料查看各类出库明细。',
        'icon': 'bi-box-arrow-up',
        'accent': 'info',
        'summary_labels': {
            'count': '记录数',
            'quantity': '出库数量',
            'amount': '出库金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': False,
            'customer': True,
            'picker': True,
            'status': True,
        },
    },
    'requisition_detail': {
        'title': '领料明细报表',
        'description': '按领料单查看领料部门、领料人、工程合同与领料明细。',
        'icon': 'bi-box-arrow-up',
        'accent': 'info',
        'summary_labels': {
            'count': '领料行数',
            'quantity': '领料数量',
            'amount': '领料金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': False,
            'customer': False,
            'department': True,
            'picker': True,
            'status': True,
        },
    },
    'other_out_detail': {
        'title': '其他出库明细报表',
        'description': '按其他出库单查看领用单位、领用人、用途与出库明细。',
        'icon': 'bi-card-list',
        'accent': 'info',
        'summary_labels': {
            'count': '记录数',
            'quantity': '出库数量',
            'amount': '出库金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': False,
            'customer': True,
            'picker': True,
            'status': True,
        },
    },
    'summary': {
        'title': '出入库汇总报表',
        'description': '按日期汇总普通入库单与普通出库单的单量、数量和金额；全口径收发存请使用「物料收发存汇总表」或「仓库月报」。',
        'icon': 'bi-clipboard-data',
        'accent': 'warning',
        'summary_labels': {
            'count': '日期数',
            'quantity': '出入库累计数量',
            'amount': '出入库累计金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': True,
            'status': True,
        },
    },
    'check': {
        'title': '盘点报表',
        'description': '查看电脑盘点与手机独立扫码盘点记录、实盘差异、关联调整单及盈亏参考金额。',
        'icon': 'bi-clipboard-check',
        'accent': 'danger',
        'summary_labels': {
            'count': '记录数',
            'quantity': '实盘数量',
            'amount': '各物料净差异绝对值合计',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'number',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': False,
            'customer': False,
            'status': True,
        },
    },
    'ledger': {
        'title': '库存台账',
        'description': '查看库存变动流水和单据来源。',
        'icon': 'bi-journal-text',
        'accent': 'secondary',
        'summary_labels': {
            'count': '流水数',
            'quantity': '出入库数量',
            'amount': '期末结存',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'number',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': False,
            'customer': False,
            'status': False,
        },
    },
    'warehouse_monthly': {
        'title': '收发存汇总表',
        'description': '按所选月份期间汇总，每种物料一行，核对期间期初、收发、期末结存及金额；页内可一键切换按任意日期纯数量收发存或按日出入库统计。',
        'icon': 'bi-calendar3',
        'accent': 'primary',
        'summary_labels': {
            'count': '物料数',
            'beginning_quantity': '期初结存',
            'in_quantity': '期间入库',
            'out_quantity': '期间出库',
            'ending_quantity': '期末结存',
        },
        'summary_types': {
            'count': 'number',
            'beginning_quantity': 'text', 'in_quantity': 'text',
            'out_quantity': 'text', 'ending_quantity': 'text',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': False,
        },
    },
    'subcontract': {
        'title': '委外加工执行表',
        'description': '查看委外加工计划、发料、合格收货、报废损耗、余料退回与已完成加工费。',
        'icon': 'bi-tools',
        'accent': 'info',
        'summary_labels': {
            'count': '委外单数',
            'quantity': '发料数量',
            'amount': '收货数量',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'number',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': True,
        },
    },
    'subcontract_fee_reconciliation': {
        'title': '委外加工费对账单',
        'description': '按委外商、仓库与期间汇总已完成委外收货的合格量、报废损耗与应付加工费（支持单价/金额开关与反提交冲减）。',
        'icon': 'bi-receipt-cutoff',
        'accent': 'primary',
        'summary_labels': {
            'count': '收货明细行',
            'quantity': '合格收货量',
            'amount': '应付加工费合计',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': False,
        },
    },
    'requisition': {
        'title': '工单领退料明细表',
        'description': '查看工单领料单、生产工单号、领料人、生产退料冲减与净领用情况。',
        'icon': 'bi-box-arrow-up',
        'accent': 'warning',
        'summary_labels': {
            'count': '工单领料单数',
            'quantity': '工单领料数量',
            'amount': '工单领料金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number', 'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': False,
            'customer': False,
            'status': True,
        },
    },
    'requisition_variance': {
        'title': '工单用料分析表',
        'description': '按仓库与期间对比多级BOM计划用量与工单实际净领用（实领减生产退料），分析超领与节料差异（不改写物料成本）。',
        'icon': 'bi-diagram-3',
        'accent': 'warning',
        'summary_labels': {
            'count': '核销物料数',
            'quantity': '实际净领用量',
            'amount': '超领物料数',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'number',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': False,
            'customer': False,
            'status': False,
        },
    },
    'purchase_order_execution': {
        'title': '采购订单执行明细表',
        'description': '按采购单和物料查看订购、已入库、未入库和逾期情况；页内可切换按供应商汇总或按物料汇总。',
        'icon': 'bi-bag-check',
        'accent': 'primary',
        'summary_labels': {
            'count': '明细行数',
            'quantity': '采购数量',
            'amount': '采购金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': True,
        },
    },
    'supplier_purchase_summary': {
        'title': '供应商采购汇总表',
        'description': '按供应商汇总采购订单、数量、金额和未到货情况。',
        'icon': 'bi-building',
        'accent': 'success',
        'summary_labels': {
            'count': '供应商数',
            'quantity': '采购数量',
            'amount': '采购金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': True,
        },
    },
    'material_purchase_summary': {
        'title': '物料采购汇总表',
        'description': '按物料编号、名称和规格汇总采购数量、金额和供应商数。',
        'icon': 'bi-box',
        'accent': 'info',
        'summary_labels': {
            'count': '物料数',
            'quantity': '采购数量',
            'amount': '采购金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': True,
        },
    },
    'purchase_price_analysis': {
        'title': '采购价格分析表',
        'description': '按物料和供应商分析采购均价、最低价、最高价和最近采购价。',
        'icon': 'bi-currency-yen',
        'accent': 'warning',
        'summary_labels': {
            'count': '价格组数',
            'quantity': '采购数量',
            'amount': '采购金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': True,
        },
    },
    'purchase_in_detail': {
        'title': '采购入库明细表',
        'description': '按采购入库单据与明细行查询到货数量、已退货、净入库、来源采购单号及供应商对账明细。',
        'icon': 'bi-box-arrow-in-down',
        'accent': 'primary',
        'summary_labels': {
            'count': '入库行数',
            'quantity': '入库数量',
            'returned_quantity': '已退货数量',
            'net_quantity': '净入库数量',
            'amount': '净入库金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'returned_quantity': 'number',
            'net_quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': True,
        },
    },
    'supplier_reconciliation': {
        'title': '供应商往来对账单',
        'description': '按供应商、期间与仓库汇总已完成采购入库（正数）与已完成采购退货（红字负数），列示来源采购单、单价、金额及本期应结净额，可打印发给供应商盖章核对。',
        'icon': 'bi-journal-check',
        'accent': 'primary',
        'summary_labels': {
            'count': '对账行数',
            'quantity': '净对账数量',
            'amount': '本期应结净额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': False,
        },
    },
    'customer_reconciliation': {
        'title': '客户往来对账单',
        'description': '按客户、期间与仓库汇总已完成销售出库（含无来源直接出库，正数）与已完成销售退货入库（红字负数），列示合同号、工程名称、税率、未税/税额/含税金额及本期对账净额。内部三单勾稽请使用销售三单对账表。',
        'icon': 'bi-receipt',
        'accent': 'success',
        'summary_labels': {
            'count': '对账行数',
            'quantity': '净对账数量',
            'amount': '本期对账净额（含税）',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': False,
            'customer': True,
            'status': False,
        },
    },
    'all_outbound_detail': {
        'title': '出库明细表',
        'description': '统一聚合销售出库、领料、工单领料、售后出库、委外发料、其他出库与采购退货全部已完成单据，按出库类别、仓库、期间、往来对象与物料查询。',
        'icon': 'bi-box-arrow-up',
        'accent': 'warning',
        'summary_labels': {
            'count': '出库行数',
            'quantity': '出库数量',
            'amount': '出库金额（仅含有单据价格的行）',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': False,
            'customer': True,
            'status': False,
        },
    },
    'actual_purchase_in_by_supplier': {
        'title': '采购汇总表',
        'description': '按供应商汇总已完成采购入库减采购退货（含无采购订单的手工直接入库），输出实收、已退、净入库数量金额与加权均价；页内可切换按物料汇总。',
        'icon': 'bi-building-check',
        'accent': 'info',
        'summary_labels': {
            'count': '汇总行数',
            'quantity': '净入库数量',
            'amount': '净入库金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': False,
        },
    },
    'actual_purchase_in_by_material': {
        'title': '采购汇总表（按物料）',
        'description': '以已完成采购入库单减已完成采购退货为数据源，纳入不走采购订单的手工直接入库，按物料输出实收、已退、净入库数量金额与加权均价（均价与最低价不含零价赠品）。',
        'icon': 'bi-box-seam',
        'accent': 'info',
        'summary_labels': {
            'count': '汇总行数',
            'quantity': '净入库数量',
            'amount': '净入库金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': False,
            'status': False,
        },
    },
    'inventory_aging': {
        'title': '库龄分析表',
        'description': '按分仓库存与入库流水业务日期 FIFO 倒推 0-30/31-90/91-180/180 天以上库龄数量与资金占比，联动呆滞料预警。',
        'icon': 'bi-hourglass-bottom',
        'accent': 'warning',
        'summary_labels': {
            'count': '物料数',
            'quantity': '正库存总量',
            'amount': '库存总金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': False,
            'customer': False,
            'status': False,
        },
    },
    'return_quality_analysis': {
        'title': '退货分析表',
        'description': '按期间与仓库分项统计采购退货（供应商/物料）与销售退货（客户/物料）的退货次数、退货量、退货金额、退货率与退货原因分布。',
        'icon': 'bi-arrow-counterclockwise',
        'accent': 'danger',
        'summary_labels': {
            'count': '分析行数',
            'quantity': '退货总量',
            'amount': '退货总金额',
        },
        'summary_types': {
            'count': 'number',
            'quantity': 'number',
            'amount': 'money',
        },
        'filters': {
            'date': True,
            'material': True,
            'supplier': True,
            'customer': True,
            'status': False,
        },
    },
}


REPORT_TYPE_ORDER = [
    'inventory',
    'inventory_analysis',
    'inventory_aging',
    'inventory_turnover',
    'in_detail',
    'requisition_detail',
    'other_out_detail',
    'out_detail',
    'summary',
    'check',
    'ledger',
    'warehouse_monthly',
    'subcontract',
    'subcontract_fee_reconciliation',
    'requisition',
    'requisition_variance',
    'purchase_order_execution',
    'supplier_purchase_summary',
    'material_purchase_summary',
    'purchase_price_analysis',
    'purchase_in_detail',
    'actual_purchase_in_by_supplier',
    'actual_purchase_in_by_material',
    'supplier_reconciliation',
    'customer_reconciliation',
    'all_outbound_detail',
    'return_quality_analysis',
]


STATUS_LABELS = {
    'pending': '待处理',
    'partial': '部分入库',
    'completed': '已完成',
    'closed': '已关闭',
    'approved': '已审批',
    'rejected': '已驳回',
    'draft': '草稿',
    'released': '已下达',
    'in_progress': '生产中',
    'confirmed': '已确认',
    'processing': '进行中',
    'cancelled': '已撤回',
    'void': '已作废',
    'deleted': '已删除',
}


TRANSACTION_TYPE_LABELS = {
    'in': '入库',
    'out': '出库',
    'transfer_in': '调拨入库',
    'transfer_out': '调拨出库',
    'revert_transfer_in': '调拨入库冲回',
    'revert_transfer_out': '调拨出库冲回',
    'adjustment_in': '库存调整入库',
    'adjustment_out': '库存调整出库',
    'revert_adjustment_in': '库存调整入库冲回',
    'revert_adjustment_out': '库存调整出库冲回',
    'revert_in': '入库冲回',
    'revert_out': '出库冲回',
    'revert_after_sale_out': '售后出库冲回',
    'revert_requisition': '工单领料冲回',
    'adjust_in_item': '入库更正',
    'delete_in_item': '入库更正（删行）',
    'add_in_item': '入库更正（补录）',
    'check': '盘点调整',
    'check_in': '盘盈调整入库',
    'check_out': '盘亏调整出库',
    'requisition': '工单领料出库',
    'subcontract_issue': '委外发料出库',
    'subcontract_receive': '委外收货入库',
    'revert_subcontract_issue': '委外发料冲回',
    'revert_subcontract_receive': '委外收货冲回',
    'after_sale_out': '售后出库',
}


REFERENCE_TYPE_LABELS = {
    'opening_stock': '期初库存',
    'material_initial': '物料初始库存',
    'in_order': '入库单',
    'out_order': '领料单',
    'transfer': '调拨单',
    'adjustment': '调整单',
    'check': '盘点单',
    'inventory_check': '盘点单',
    'inventory_check_scan': '扫码盘点单',
    'stock_transaction': '库存流水',
    'after_sale_out_order': '售后出库单',
    'subcontract': '委外单',
    'subcontract_issue': '委外发料单',
    'subcontract_receive': '委外入库单',
    'requisition': '工单领料单',
}


def _get_report_definition(report_type, business_type=None):
    definition = REPORT_DEFINITIONS.get(report_type)
    if (report_type, business_type) in (('in_detail', '其他入库'), ('out_detail', '其他出库')):
        return dict(definition, title=f'{business_type}明细报表')
    return definition


def _status_label(status):
    return STATUS_LABELS.get(status, status or '-')


def _serialize_excel_value(column, row):
    value = row.get(column['field'])
    if value is None:
        return ''
    if column.get('type') == 'status':
        return _status_label(value)
    return value
