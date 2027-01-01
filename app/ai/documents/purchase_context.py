"""AI-C07 单据提取中的选择上下文及采购订单匹配"""
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101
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


def _is_receipt_inquiry_or_refusal(message):
    compact = ''.join((message or '').split())
    if not re.search(r'采购(?:订)?单|采购入库|入库单|下推|PO[0-9]', compact, re.I):
        return False
    return bool(re.search(
        r'不要|不用|不必|(?<!识)别|暂不|先不|请勿|禁止|如何|怎么|能否|吗|是否|为什么|[?？]'
        r'|打开|查看|查询|查一下|下推(?:结果|记录|明细|进度|状态|情况|失败|的)',
        compact,
    ))


def _ai_is_purchase_order_receive_request(message, context=None):
    compact = ''.join((message or '').split())
    if not compact or _is_receipt_inquiry_or_refusal(message):
        return False
    page_url = _ai_context_value(context, 'page_url') or _ai_context_value(context, 'url')
    has_source = re.search(r'采购(?:订)?单|(?<![A-Za-z0-9])PO', message or '', re.I)
    on_order = re.search(r'/purchase_order/\d+(?:[/?#]|$)', page_url)
    if not has_source and not (on_order and re.search(r'这张|这个|当前|本单|该单|下推', compact)):
        return False
    return bool(re.search(r'下推|(?:生成|创建|转成?|转为|做|开)(?:一张|个)?(?:采购)?入库', compact))


def _ai_purchase_order_from_context_or_message(message, context=None):
    order, _ = _resolve_receipt_order(message, context)
    return order


def _resolve_receipt_order(message, context=None):
    """显式单号必须独立成立。与当前页冲突时先澄清，不能任选一张收货。"""
    page_url = _ai_context_value(context, 'page_url') or _ai_context_value(context, 'url')
    match = re.search(r'/purchase_order/(\d{1,18})(?:[/?#]|$)', page_url)
    current = int(match.group(1)) if match else None
    numbers = set(re.findall(r'(?<![A-Z0-9])PO[A-Z0-9_-]+', (message or '').upper()))
    if len(numbers) > 1:
        return None, '识别到多个采购单号，请明确一张采购单后再下推。'
    query = PurchaseOrder.query.options(
        joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material).joinedload(Material.unit),
        joinedload(PurchaseOrder.supplier),
    )
    if numbers:
        number = numbers.pop()
        order = query.filter(db.func.upper(PurchaseOrder.order_no) == number).first()
        if not order:
            return None, f'未找到采购单 {number}，请核对单号。'
        if current is not None and order.id != current:
            return None, f'指定的采购单 {number} 与当前页面不一致，请核对并打开要收货的采购单后再下推。'
        return order, ''
    if re.search(r'(?<![A-Za-z0-9])PO', message or '', re.I):
        return None, '未找到完整的采购单号，请核对后重新输入。'
    return (query.get(current) if current else None), ''
