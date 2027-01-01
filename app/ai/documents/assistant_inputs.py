"""AI-R08-F01 识别输入统一进入原有人工复核服务。"""
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101
from flask import url_for
from flask_login import current_user

from ai.documents.message_extraction import _ai_extract_document_from_text
from ai.documents.pasted_table import _ai_extract_document_table_from_text, _ai_is_excel_table_document_question
from ai.documents.purchase_context import (
    _ai_is_purchase_order_receive_request, _is_receipt_inquiry_or_refusal, _resolve_receipt_order,
)
from ai.reply_cards import _ai_json_response, _ai_permission_denied_response
from models.ai import AIMaterialAlias
from utils import normalize_stock_quantity, round_to_2_decimals


def _bind_document_inputs(*, _ai_capability_allowed, _ai_create_draft_from_extracted,
                          _ai_call_llm_document_extract):
    def _ai_purchase_order_receive_response(message, context=None):
        if not _ai_is_purchase_order_receive_request(message, context):
            return None
        if not _ai_capability_allowed('purchase_receive_draft'):
            return _ai_permission_denied_response('purchase_receive_draft')
        if current_user.role not in ('admin', 'warehouse', 'purchase'):
            return _ai_json_response('你当前账号没有生成采购入库单权限，请让仓库或采购权限账号操作。')

        order, reason = _resolve_receipt_order(message, context)
        if not order:
            return _ai_json_response(
                reason or '我需要知道是哪一张采购单。请在采购单详情页直接说“把这张采购单生成入库单”，或带上采购单号，例如“把 PO26050001 生成采购入库单”。',
                actions=[{'label': '采购订单', 'url': url_for('purchase_order_list')}],
            )
        if order.status in ('closed', 'completed'):
            return _ai_json_response(f'采购单 {order.order_no} 已关闭或完成，不能继续下推。')
        items = []
        for item in order.items:
            remaining = round_to_2_decimals((item.quantity or 0) - (item.received_quantity or 0))
            if remaining <= 0 or not item.material:
                continue
            items.append({
                'code': item.material.code or '',
                'name': item.material.name or '',
                'spec': item.material.spec or '',
                'quantity': remaining,
            })
        if not items:
            return _ai_json_response(
                f'采购单 {order.order_no} 没有可下推的剩余数量。',
                actions=[{'label': '打开采购单', 'url': url_for('purchase_order_detail', id=order.id)}],
            )
        extracted = {
            'document_type': 'in_order',
            'source_text': f'人工确认后从采购订单 {order.order_no} 下推采购入库草稿',
            'supplier': order.supplier.name if order.supplier else '',
            'items': items,
        }
        return _ai_create_draft_from_extracted(
            extracted,
            source='purchase_order',
            context={'page_url': f'/purchase_order/{order.id}', 'page_title': order.order_no},
        )

    def _ai_excel_table_document_response(message, context=None, force=False):
        if not force and not _ai_is_excel_table_document_question(message):
            return None
        extracted = _ai_extract_document_table_from_text(message)
        if not extracted:
            return _ai_json_response(
                '请把Excel里的表头和明细一起复制给我，并说明要生成什么单据，例如“表格生成领料单”或“Excel生成采购入库”。表头可带客户、供应商、仓库、调出仓库、调入仓库；明细建议列：物料编码、物料名称、规格、数量、单位、备注。',
                [],
                [
                    {'label': '领料示例', 'url': '#', 'prompt': '表格生成领料单\n仓库：A仓\n物料编码\t物料名称\t规格\t数量\t单位\nA001\t示例物料\t规格A\t10\t个'},
                    {'label': '销售出库示例', 'url': '#', 'prompt': '表格生成销售出库\n客户：华南客户\n仓库：成品仓\n物料编码\t物料名称\t规格\t数量\t单位\nA001\t示例物料\t规格A\t10\t个'},
                    {'label': '调拨示例', 'url': '#', 'prompt': '表格生成调拨单\n调出仓库：A仓\n调入仓库：B仓\n物料编码\t物料名称\t规格\t数量\t单位\nA001\t示例物料\t规格A\t10\t个'},
                ],
            )
        if extracted.get('needs_doc_type'):
            cards = []
            for item in extracted.get('items', [])[:8]:
                cards.append({
                    'title': f'{item.get("code") or item.get("name")} {item.get("name") or ""}'.strip(),
                    'meta': f'数量 {normalize_stock_quantity(item.get("quantity") or 0)} {item.get("unit") or ""}；请补充单据类型',
                })
            return _ai_json_response(
                f'已识别到 {len(extracted.get("items") or [])} 行表格明细，但还不知道要生成哪类单据。请说明“生成领料单/销售出库/采购入库/调拨/盘点/调整”。',
                cards,
                [
                    {'label': '生成领料单', 'url': '#', 'prompt': '表格生成领料单\n' + (message or '')[:1200]},
                    {'label': '生成采购入库', 'url': '#', 'prompt': 'Excel生成采购入库\n' + (message or '')[:1200]},
                ],
            )
        return _ai_create_draft_from_extracted(extracted, source='excel', context=context)

    def _ai_try_text_document_response(message, context=None):
        if _is_receipt_inquiry_or_refusal(message):
            return None
        receipt = _ai_purchase_order_receive_response(message, context)
        if receipt is not None:
            return receipt
        extracted = _ai_extract_document_from_text(message)
        if not extracted:
            return None
        return _ai_create_draft_from_extracted(extracted, source='text', context=context)

    def _ai_try_llm_document_response(message, context=None):
        if _is_receipt_inquiry_or_refusal(message):
            return None
        extracted = _ai_call_llm_document_extract(message)
        if not extracted:
            return None
        return _ai_create_draft_from_extracted(extracted, source='gpt', context=context)

    def _ai_alias_management_response(message):
        compact = (message or '').replace(' ', '').lower()
        if not any(word in compact for word in ('物料别名', 'ai别名', '匹配学习', '学习记录', '别名管理')):
            return None
        if not _ai_capability_allowed('alias_management'):
            return _ai_permission_denied_response('alias_management')
        alias_count = AIMaterialAlias.query.count()
        return _ai_json_response(
            f'当前已有 {alias_count} 条AI物料别名。可以在管理页查看、搜索、新增或删除错误映射。',
            [{'title': 'AI物料别名', 'meta': f'已学习 {alias_count} 条外部叫法', 'url': url_for('ai_material_alias_list')}],
            [{'label': '打开AI物料别名', 'url': url_for('ai_material_alias_list')}],
        )

    return (
        _ai_purchase_order_receive_response, _ai_excel_table_document_response,
        _ai_try_text_document_response, _ai_try_llm_document_response, _ai_alias_management_response,
    )
