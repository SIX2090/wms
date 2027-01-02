"""AI-C01 按编号检索各业务单据和待处理事项。"""
import re
from flask import url_for
from sqlalchemy import func
from models import (
    AdjustmentOrder,
    AfterSaleOutOrder,
    InOrder,
    InventoryCheck,
    OutOrder,
    ProductionRequisition,
    PurchaseOrder,
    PurchaseRequest,
    SubcontractIssue,
    SubcontractOrder,
    SubcontractReceive,
    TransferOrder,
)


def _ai_order_payload(label, order, endpoint):
    order_no = getattr(order, 'order_no', '') or getattr(order, 'request_no', '') or getattr(order, 'transfer_no', '') or getattr(order, 'adjustment_no', '') or getattr(order, 'check_no', '') or getattr(order, 'bom_no', '') or getattr(order, 'req_no', '') or getattr(order, 'issue_no', '') or getattr(order, 'receive_no', '')
    order_date = getattr(order, 'date', None)
    date_text = order_date.strftime('%Y-%m-%d') if hasattr(order_date, 'strftime') else (str(order_date) if order_date else '')
    return {
        'type': label,
        'order_no': order_no,
        'status': getattr(order, 'status', '') or '',
        'date': date_text,
        'url': url_for(endpoint, id=order.id),
    }


def _partial_order_query(message):
    """只有用户明确要候选或给出部分编号时，才扩大完整单号的匹配范围。"""
    return bool(re.search('候选|前缀|没看清|部分编号|模糊查', message))


# AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
def _ai_find_orders(message, limit=8, *, exact=False, with_total=False):
    from ai.read_answers import can_query
    text = (message or '').strip()
    tokens = re.findall(r'[A-Za-z]{1,8}\d{2,}|[\u4e00-\u9fffA-Za-z0-9_-]{4,}', text)
    stop_words = {'查询单据', '查单据', '打开单据', '单号', '今天有哪些', '有哪些异常', '待处理单据'}
    keywords = [token for token in tokens if token not in stop_words]
    if not keywords:
        return ([], 0) if with_total else []
    keyword = text if exact else keywords[0]
    like = '%' + keyword.replace('_', r'\_') + '%'
    configs = [
        ('入库单', InOrder, InOrder.order_no, 'in_order_detail'),
        ('领料单', OutOrder, OutOrder.order_no, 'out_order_detail'),
        ('售后出库单', AfterSaleOutOrder, AfterSaleOutOrder.order_no, 'after_sale_out_detail'),
        ('采购申请单', PurchaseRequest, PurchaseRequest.request_no, 'purchase_request_detail'),
        ('采购订单', PurchaseOrder, PurchaseOrder.order_no, 'purchase_order_detail'),
        ('调拨单', TransferOrder, TransferOrder.transfer_no, 'transfer_detail'),
        ('调整单', AdjustmentOrder, AdjustmentOrder.adjustment_no, 'adjustment_detail'),
        ('盘点单', InventoryCheck, InventoryCheck.check_no, 'check_detail'),
        ('工单领料', ProductionRequisition, ProductionRequisition.req_no, 'requisition_detail'),
        ('委外加工单', SubcontractOrder, SubcontractOrder.order_no, 'subcontract_detail'),
        ('委外发料单', SubcontractIssue, SubcontractIssue.issue_no, 'subcontract_issue_list'),
        ('委外入库单', SubcontractReceive, SubcontractReceive.receive_no, 'subcontract_receive_list'),
    ]
    results = []
    total = 0
    allowed = {}
    for label, model, field, endpoint in configs:
        scope = 'purchase_insights' if model in (PurchaseOrder, PurchaseRequest) else 'warehouse_insights'
        if scope not in allowed:
            allowed[scope] = can_query(scope)
        if not allowed[scope]:
            continue
        query = model.query.filter(field.ilike(keyword if exact else like, escape='\\'))
        if model is AdjustmentOrder:
            query = query.filter(AdjustmentOrder.status.is_distinct_from('deleted'))
        if len(results) >= limit:
            if not with_total:
                break
            total += query.count()
            continue
        matches = query.add_columns(func.count().over()).order_by(model.id.desc()).limit(limit - len(results)).all()
        if matches:
            total += matches[0][1]
        for order, _ in matches:
            payload = _ai_order_payload(label, order, endpoint) if endpoint not in {'subcontract_issue_list', 'subcontract_receive_list'} else {
                'type': label,
                'order_no': getattr(order, 'issue_no', '') or getattr(order, 'receive_no', ''),
                'status': getattr(order, 'status', '') or '',
                'url': url_for(endpoint),
            }
            if model is OutOrder:
                payload['type'] = order.business_type or '出库单（类别未填）'
            results.append(payload)
    return (results, total) if with_total else results


def _ai_pending_documents(limit=12):
    from ai.analysis.task_list import _ai_pending_document_cards
    return _ai_pending_document_cards(limit=limit)
