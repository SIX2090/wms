"""AI-C07 单据字段别名、视觉文本与数量归一化，保留草稿所需的原始值。"""
import re

from ai.documents.constants import AI_DOC_TYPE_LABELS
from utils import round_to_2_decimals


_AI_ITEM_FIELD_ALIASES = {
    'code': ('code', 'material_code', 'materialCode', 'item_code', 'sku', 'part_no', 'partNo', 'product_code', 'productCode', '\u7269\u6599\u7f16\u7801', '\u7f16\u7801', '\u6599\u53f7', '\u54c1\u53f7', '\u8d27\u53f7', '\u4ea7\u54c1\u7f16\u7801', '\u578b\u53f7\u7f16\u7801'),
    'name': ('name', 'material_name', 'materialName', 'item_name', 'product_name', 'productName', 'description', '\u7269\u6599\u540d\u79f0', '\u54c1\u540d', '\u540d\u79f0', '\u4ea7\u54c1\u540d\u79f0', '\u8d27\u54c1\u540d\u79f0', '\u63cf\u8ff0'),
    'spec': ('spec', 'specification', 'model', 'model_no', 'modelNo', 'size', '\u89c4\u683c', '\u89c4\u683c\u578b\u53f7', '\u578b\u53f7', '\u5c3a\u5bf8'),
    'quantity': ('quantity', 'qty', 'count', 'amount_qty', 'actual_qty', 'total_qty', 'totalQuantity', '\u6570\u91cf', '\u9001\u8d27\u6570\u91cf', '\u5b9e\u9001\u6570\u91cf', '\u5165\u5e93\u6570\u91cf', '\u5408\u8ba1\u6570\u91cf', '\u603b\u6570\u91cf'),
    'unit': ('unit', 'uom', '\u5355\u4f4d', '\u8ba1\u91cf\u5355\u4f4d'),
    'remark': ('remark', 'remarks', 'note', 'memo', '\u5907\u6ce8', '\u8bf4\u660e'),
    'raw_text': ('raw_text', 'rawText', 'ocr_text', 'line_text', 'source_line', '\u539f\u59cb\u884c', '\u8bc6\u522b\u539f\u6587'),
    'barcode': ('barcode', 'bar_code', 'ean', '\u6761\u7801'),
    'batch_no': ('batch_no', 'batchNo', 'lot_no', 'lotNo', '\u6279\u53f7', '\u6279\u6b21', '\u7089\u6279\u53f7'),
    'box_count': ('box_count', 'boxCount', 'cartons', 'package_count', '\u7bb1\u6570', '\u4ef6\u6570', '\u5305\u6570'),
    'pcs_per_box': ('pcs_per_box', 'pcsPerBox', 'per_box', 'perPackageQty', '\u6bcf\u7bb1\u6570', '\u6bcf\u4ef6\u6570', '\u5305\u88c5\u6570', '\u5355\u7bb1\u6570'),
    'confidence': ('confidence', 'score', '\u7f6e\u4fe1\u5ea6'),
}


def _ai_extract_customer_from_text(text):
    text = (text or '').strip()
    if not text:
        return ''
    patterns = (
        r'(?:\u5ba2\u6237|\u5ba2\u6237\u540d\u79f0|\u6536\u8d27\u5ba2\u6237)\s*[:\uff1a]?\s*([\u4e00-\u9fffA-Za-z0-9_\-]{2,40})',
        r'(?:\u53d1\u7ed9|\u53d1\u8d27\u7ed9|\u9001\u5230|\u53d1\u5f80)\s*([\u4e00-\u9fffA-Za-z0-9_\-]{2,40})',
    )
    bad_prefixes = ('\u53d1\u8d27', '\u8981\u8d27', '\u51fa\u5e93', '\u9886\u6599')
    for pattern in patterns:
        match = re.search(pattern, text)
        if not match:
            continue
        value = (match.group(1) or '').strip()
        if not value or any(value.startswith(prefix) for prefix in bad_prefixes):
            continue
        return value[:100]
    return ''


def _ai_item_value(item, field, default=''):
    for key in _AI_ITEM_FIELD_ALIASES.get(field, (field,)):
        if key in item and item.get(key) not in (None, ''):
            return item.get(key)
    return default


def _ai_ocr_text(value):
    table = str.maketrans('０１２３４５６７８９．，,＊×Xx', '0123456789.,,****')
    return str(value or '').translate(table).strip()


def _ai_ocr_number(value, default=0):
    from services.document_ocr_numbers import parse_ocr_number
    return parse_ocr_number(_ai_ocr_text(value), default)


def _ai_ocr_confidence(value):
    confidence = _ai_ocr_number(value, 0)
    if confidence > 1 and confidence <= 100:
        confidence = round_to_2_decimals(confidence / 100)
    return confidence if 0 <= confidence <= 1 else 0


def _ai_normalize_document_extraction(raw, source_text=''):
    if not isinstance(raw, dict):
        return None
    doc_type = str(raw.get('document_type') or '').strip().lower()
    if doc_type == 'sales_out':
        doc_type = 'sales_out_order'
    if doc_type not in AI_DOC_TYPE_LABELS:
        return None
    items = raw.get('items') or []
    if not isinstance(items, list):
        return None
    normalized_items = []
    for item in items:
        if not isinstance(item, dict):
            continue
        quantity = _ai_ocr_number(_ai_item_value(item, 'quantity'), 0)
        box_count = _ai_ocr_number(_ai_item_value(item, 'box_count'), 0)
        pcs_per_box = _ai_ocr_number(_ai_item_value(item, 'pcs_per_box'), 0)
        if quantity == 0 and box_count > 0 and pcs_per_box > 0:
            from services.document_ocr_numbers import packaged_ocr_quantity
            quantity = packaged_ocr_quantity(box_count, pcs_per_box)
        code = str(_ai_item_value(item, 'code') or '').strip()
        name = str(_ai_item_value(item, 'name') or '').strip()
        spec = str(_ai_item_value(item, 'spec') or '').strip()
        barcode = str(_ai_item_value(item, 'barcode') or '').strip()
        batch_no = str(_ai_item_value(item, 'batch_no') or '').strip()
        raw_text = str(_ai_item_value(item, 'raw_text') or '').strip()
        if not code and not name and spec:
            name = spec
        if not code and barcode:
            code = barcode
        if not code and not name:
            continue
        remark_parts = [str(_ai_item_value(item, 'remark') or '').strip()]
        if batch_no:
            remark_parts.append(f'batch:{batch_no}')
        if box_count > 0 and pcs_per_box > 0:
            remark_parts.append(f'package:{box_count}*{pcs_per_box}')
        if raw_text:
            remark_parts.append(f'raw:{raw_text[:120]}')
        normalized_items.append({
            'code': code,
            'name': name,
            'spec': spec,
            'raw_quantity': item.get('raw_quantity') or _ai_item_value(item, 'quantity'),
            'quantity': round_to_2_decimals(quantity),
            'unit': str(_ai_item_value(item, 'unit') or '').strip()[:20],
            'remark': '; '.join(part for part in remark_parts if part)[:300],
            'raw_text': raw_text[:200],
            'barcode': barcode[:80],
            'batch_no': batch_no[:80],
            'box_count': box_count,
            'pcs_per_box': pcs_per_box,
            'confidence': _ai_ocr_confidence(_ai_item_value(item, 'confidence')),
        })
    if not normalized_items:
        return None
    result = {
        'document_type': doc_type,
        'items': normalized_items,
        'source_text': source_text or str(raw.get('source_text') or raw.get('remarks') or '').strip(),
        'customer': str(raw.get('customer') or '').strip()[:100],
        'supplier': str(raw.get('supplier') or '').strip()[:100],
        'warehouse': str(raw.get('warehouse') or '').strip()[:100],
        'from_location': str(raw.get('from_location') or '').strip()[:100],
        'to_location': str(raw.get('to_location') or '').strip()[:100],
        'order_no': str(raw.get('order_no') or raw.get('delivery_no') or '').strip()[:100],
        'remarks': str(raw.get('remarks') or '').strip()[:300],
        'adjustment_type': str(raw.get('adjustment_type') or '').strip().lower(),
        'extracted_by': str(raw.get('extracted_by') or 'llm').strip()[:30],
    }
    if not result['customer'] and doc_type in ('sales_out_order', 'out_order'):
        result['customer'] = _ai_extract_customer_from_text(source_text)
    return result


def _ai_collect_vision_ocr_text(raw, message=''):
    parts = []
    if message:
        parts.append(str(message).strip())
    if isinstance(raw, dict):
        for key in ('source_text', 'ocr_text', 'raw_text', 'text', 'message_text', 'chat_text', 'remarks'):
            value = str(raw.get(key) or '').strip()
            if value:
                parts.append(value)
        for item in raw.get('items') or []:
            if not isinstance(item, dict):
                continue
            line_parts = []
            for field in ('raw_text', 'name', 'spec', 'code', 'quantity', 'unit', 'remark'):
                value = str(_ai_item_value(item, field) or '').strip()
                if value:
                    line_parts.append(value)
            if line_parts:
                parts.append(' '.join(line_parts))
    seen = set()
    clean_parts = []
    for part in parts:
        key = part.lower()
        if key and key not in seen:
            clean_parts.append(part)
            seen.add(key)
    return '\n'.join(clean_parts).strip()
