# -*- coding: utf-8 -*-
# AI_FIX_TASK: AI-C07-FIX-MESSAGE-20261230-001
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101
"""AI 文档链路共享阈值。

BUG-2026-10-17-011-F06：低置信度阈值曾在三处漂移（0.80 / 0.85 / 0.85），
同一行在两处判定相反，验收指标与门禁不同源。统一到这里，任何地方只导入不重复定义。
"""
import re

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


def explicit_document_action(text):
    """只认明示业务，多个方向同时出现时不让时间词将其改判为送货。"""
    # “编码 品名 数量”中的品名（如调整垫片）以及“收货客户”表头都不是动作。
    # 先按原始列分隔符识别明细，保留同一行中位于编码之前的指令。
    instructions = re.sub(
        r'(?<![^\s,，;；、])[A-Za-z0-9][A-Za-z0-9_.*/×-]*[ \t,，]+'
        r'[^\d\s,，;；、][^\s,，;；、]*[ \t,，]+(?=\d)',
        ' ', text or '',
    )
    compact = ''.join(instructions.split()).replace('收货客户', '客户')
    words = {
        'in_order': ('送货单', '到货', '采购入库', '供应商发货', '来货', '收货'),
        'sales_out_order': ('销售出库', '客户发货', '发给客户', '发货给客户', '发往客户', '客户要货'),
        'out_order': ('领料', '发料', '生产出库', '材料出库'),
        'transfer': ('调拨', '移库', '转库'),
        'check': ('盘点', '盘库'),
        'adjustment': ('报废', '损坏', '盘亏', '盘盈', '调整'),
    }
    found = [kind for kind, hints in words.items() if any(word in compact for word in hints)]
    if len(found) > 1:
        return 'other'
    return found[0] if found else None


def _recognized_adjustment_type(text, proposed=''):
    """冲突、否定或未说明增减时交由确认台选择，不能默认盘亏。"""
    text = text or ''
    loss = any(word in text for word in ('报废', '损坏', '盘亏', '损耗', '丢失', '少了'))
    surplus = any(word in text for word in ('盘盈', '多出', '溢余', '多了'))
    if (loss and surplus) or re.search(r'(?:不|非|没有|不是)(?:盘亏|盘盈|报废)', text):
        return ''
    inferred = 'loss' if loss else 'surplus' if surplus else ''
    if proposed and (proposed not in ('loss', 'surplus') or inferred and proposed != inferred):
        return ''
    return inferred or proposed or ''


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
