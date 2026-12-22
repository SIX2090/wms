"""AI-C07 文本单据与微信送货通知。只在解析供应商时读取主数据，返回候选字典。"""
import re

from ai.documents.ocr_fields import _ai_collect_vision_ocr_text, _ai_extract_customer_from_text
from models import Supplier


def _ai_guess_doc_type_from_text(text):
    compact = (text or '').replace(' ', '').lower()
    if _ai_is_wechat_delivery_notice(text):
        return 'in_order'
    if any(word in compact for word in ('送货单', '到货', '采购入库', '供应商发货', '来货', '收货')):
        return 'in_order'
    if any(word in compact for word in ('销售出库', '客户发货', '发给客户', '发货给客户', '客户要货')):
        return 'sales_out_order'
    if any(word in compact for word in ('领料', '发料', '生产出库', '材料出库')):
        return 'out_order'
    if any(word in compact for word in ('调拨', '移库', '转库')):
        return 'transfer'
    if any(word in compact for word in ('盘点', '盘库')):
        return 'check'
    if any(word in compact for word in ('报废', '损坏', '盘亏', '盘盈', '调整')):
        return 'adjustment'
    return None


def _ai_is_wechat_delivery_notice(text):
    """Detect short WeChat-style supplier shipment notices.

    Example: 明天发鑫达 6204轴承 100套，M8螺母 500个
    In this WMS, that means supplier delivery/arrival notice, so create an inbound draft.
    """
    compact = (text or '').strip()
    if not compact:
        return False
    if not re.search(r'(今天|明天|后天|上午|下午|晚上|到货|送货|发货|出货|发)\S{0,20}', compact):
        return False
    if not _ai_parse_wechat_material_segments(compact):
        return False
    # Exclude explicit customer outbound wording; those should become sales/outbound documents.
    if any(word in compact for word in ('发给客户', '发往客户', '客户要货', '销售出库')):
        return False
    return True


def _ai_parse_wechat_material_segments(text):
    text = (text or '').strip()
    if not text:
        return []
    from ai.read_queries import parse_material_segments
    supplier = _ai_extract_supplier_from_wechat_delivery_notice(text)
    if supplier:
        text = text.replace(supplier, '', 1)
    return parse_material_segments(text)


def _ai_extract_supplier_from_wechat_delivery_notice(text):
    text = (text or '').strip()
    if not text:
        return ''
    suppliers = Supplier.query.filter(Supplier.name != '').all()
    named = [s.name for s in suppliers if s.name and s.name in text]
    if named:
        return max(named, key=len)
    from ai.read_queries import supplier_label
    return supplier_label(text)


def _ai_extract_document_from_text(message):
    text = (message or '').strip()
    if not text:
        return None
    doc_type = _ai_guess_doc_type_from_text(text)
    if not doc_type:
        return None
    normalized = re.sub(r'[\r\n,\uff0c;\uff1b\u3001]+', ' ', text)
    normalized = re.sub(r'(?:\u6570\u91cf|qty|Qty|QTY|\uff1a|:|=|\u00d7)', ' ', normalized)
    skip = {
        '生成', '创建', '新增', '做一张', '开一张', '送货单', '采购入库', '领料单', '领料', '销售出库',
        '出库', '入库', '文本', '微信', '客户', '供应商', '发货', '到货', '数量', '草稿', '检查',
    }
    items = []
    seen_tokens = set()
    from ai.read_queries import parse_material_segments, material_label_parts
    parsed_segments = (_ai_parse_wechat_material_segments(text) if _ai_is_wechat_delivery_notice(text)
                       else parse_material_segments(text))
    for row in parsed_segments:
        raw_code = (row.get('code') or '').strip()
        raw_name = (row.get('name') or '').strip()
        raw_spec = (row.get('spec') or '').strip()
        quantity = row.get('quantity') or 0
        unit_text = (row.get('unit') or '').strip()
        raw_text = (row.get('raw') or raw_name or raw_code).strip()
        if quantity <= 0:
            continue
        if raw_code:
            name_val = (row.get('parsed_name') or raw_name).strip()
            spec_val = raw_spec or raw_code
            code_val = raw_code
            if not name_val or name_val in skip or name_val.lower() in skip:
                continue
            key = (code_val.lower(), name_val.lower(), spec_val.lower())
            if key in seen_tokens:
                continue
            items.append({
                'code': code_val,
                'name': name_val,
                'spec': spec_val,
                'quantity': quantity,
                'unit': unit_text,
                'raw': raw_text,
                'raw_text': raw_text,
            })
            seen_tokens.add(key)
        else:
            token = raw_name
            if not token or token in skip or token.lower() in skip:
                continue
            if re.fullmatch(r'\d+(?:\.\d+)?', token):
                continue
            parts = material_label_parts(token)
            name_val = parts['name']
            spec_val = parts['spec']
            key = (token.lower(), name_val.lower(), spec_val.lower())
            if key in seen_tokens:
                continue
            items.append({
                'code': token,
                'name': name_val,
                'spec': spec_val,
                'quantity': quantity,
                'unit': unit_text,
                'raw': raw_text,
                'raw_text': raw_text,
            })
            seen_tokens.add(key)
    if not items:
        return None
    extracted = {'document_type': doc_type, 'items': items, 'source_text': text}
    if doc_type == 'in_order':
        supplier = _ai_extract_supplier_from_wechat_delivery_notice(text)
        if supplier:
            extracted['supplier'] = supplier
            extracted['source_text'] = f'{text}\n供应商：{supplier}'
    if doc_type in ('sales_out_order', 'out_order'):
        extracted['customer'] = _ai_extract_customer_from_text(text)
    return extracted


def _ai_try_wechat_document_from_vision_json(raw, message=''):
    ocr_text = _ai_collect_vision_ocr_text(raw, message)
    if not ocr_text or not _ai_is_wechat_delivery_notice(ocr_text):
        return None
    extracted = _ai_extract_document_from_text(ocr_text)
    if not extracted:
        return None
    extracted['extracted_by'] = 'vision_ocr_text'
    return extracted
