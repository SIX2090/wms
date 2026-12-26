# -*- coding: utf-8 -*-
"""AI 文档链路共享阈值。

BUG-2026-10-17-011-F06：低置信度阈值曾在三处漂移（0.80 / 0.85 / 0.85），
同一行在两处判定相反，验收指标与门禁不同源。统一到这里，任何地方只导入不重复定义。
"""

# 低于该值视为"低置信度"，必须人工确认后才允许建单。
LOW_CONFIDENCE_THRESHOLD = 0.80


AI_DOC_TYPE_LABELS = {
    'in_order': '入库单',
    'out_order': '出库单',
    'sales_out_order': '销售出库单',
    'transfer': '调拨单',
    'adjustment': '调整单',
    'check': '盘点单',
    'purchase_request': '采购申请',
}


def _document_draft_capability(doc_type):
    return {
        'in_order': 'purchase_receive_draft',
        'out_order': 'out_order_draft',
        'sales_out_order': 'sales_out_draft',
        'transfer': 'transfer_draft',
        'check': 'check_draft',
        'adjustment': 'adjustment_draft',
        'purchase_request': 'purchase_request_draft',
    }.get(doc_type)
