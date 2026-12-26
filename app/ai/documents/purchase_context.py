"""AI-C07 单据提取中的选择上下文及采购订单匹配"""
import re
from db import db
from models import Material, PurchaseOrder, PurchaseOrderItem
from sqlalchemy.orm import joinedload


def _ai_context_value(context, key):
    if isinstance(context, dict):
        return str(context.get(key) or '').strip()
    return ''


def _ai_material_from_context(context):
    """从当前页面上下文推断用户正在查看的物料。
    支持 URL 形如 /material/<id>、/material/edit/<id>、/material_detail/<id>。
    """
    page_url = _ai_context_value(context, 'page_url') or _ai_context_value(context, 'url')
    if not page_url:
        return None
    match = re.search(r'/material(?:_detail|/edit)?/(\d+)(?:\D|$)', page_url)
    if not match:
        return None
    try:
        material_id = int(match.group(1))
    except (ValueError, TypeError):
        return None
    return Material.query.get(material_id)


def _ai_is_purchase_order_receive_request(message, context=None):
    compact = (message or '').strip().replace(' ', '')
    if not compact:
        return False
    compact_lower = compact.lower()
    page_url = _ai_context_value(context, 'page_url') or _ai_context_value(context, 'url')
    on_purchase_order_page = bool(re.search(r'/purchase_order/\d+(?:\D|$)', page_url or ''))
    purchase_words = ('采购单', '采购订单', 'po')
    receive_words = ('入库单', '采购入库', '入库', '下推', '生成入库', '生成采购入库')
    action_words = ('生成', '创建', '下推', '转', '做', '开')
    context_words = ('这张', '这个', '当前', '本单', '该单')
    has_purchase = any(word in compact_lower for word in purchase_words)
    has_receive = any(word in compact for word in receive_words)
    has_action = any(word in compact for word in action_words) or any(word in compact for word in context_words)
    return has_receive and has_action and (has_purchase or on_purchase_order_page)


def _ai_purchase_order_from_context_or_message(message, context=None):
    page_url = _ai_context_value(context, 'page_url') or _ai_context_value(context, 'url')
    candidates = []
    if page_url:
        match = re.search(r'/purchase_order/(\d+)(?:\D|$)', page_url)
        if match:
            try:
                candidates.append(('id', int(match.group(1))))
            except ValueError:
                pass
    for order_no in re.findall(r'\bPO\d{4,}\b', message or '', flags=re.IGNORECASE):
        candidates.append(('order_no', order_no.upper()))

    for kind, value in candidates:
        query = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material).joinedload(Material.unit),
            joinedload(PurchaseOrder.supplier),
        )
        if kind == 'id':
            order = query.get(value)
        else:
            order = query.filter(db.func.upper(PurchaseOrder.order_no) == value).first()
        if order:
            return order
    return None
