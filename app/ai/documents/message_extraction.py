"""AI-C07 文本单据与微信送货通知。文本解析按需读取供应商或物料档案，不办理单据。"""
# AI_FIX_TASK: AI-C07-FIX-MESSAGE-20261230-001
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101
import re
from collections import Counter, defaultdict, deque

from ai.documents.constants import _recognized_adjustment_type, explicit_document_action
from ai.documents.ocr_fields import (
    _ai_collect_vision_ocr_text, _ai_extract_customer_from_text, _ai_item_value, _ai_ocr_confidence,
)
from db import db
from models import Material, Supplier
from utils import parse_float_value, round_to_2_decimals


def _ai_guess_doc_type_from_text(text):
    action = explicit_document_action(text)
    if action:
        return None if action == 'other' else action
    return 'in_order' if _ai_is_wechat_delivery_notice(text) else None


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
    if explicit_document_action(compact) not in (None, 'in_order'):
        return False
    return bool(_ai_parse_wechat_material_segments(compact))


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
    # parse_material_segments 只过滤明确且同值的复述，原始同料行须逐项交给人工确认。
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
            items.append({
                'code': code_val,
                'name': name_val,
                'spec': spec_val,
                'quantity': quantity,
                'unit': unit_text,
                'raw': raw_text,
                'raw_text': raw_text,
            })
        else:
            token = raw_name
            if not token or token in skip or token.lower() in skip:
                continue
            if re.fullmatch(r'\d+(?:\.\d+)?', token):
                continue
            parts = material_label_parts(token)
            name_val = parts['name']
            spec_val = parts['spec']
            items.append({
                'code': token,
                'name': name_val,
                'spec': spec_val,
                'quantity': quantity,
                'unit': unit_text,
                'raw': raw_text,
                'raw_text': raw_text,
            })
    if not items:
        return None
    extracted = {'document_type': doc_type, 'items': items, 'source_text': text}
    if doc_type == 'adjustment':
        extracted['adjustment_type'] = _recognized_adjustment_type(text)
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
    evidence = defaultdict(deque)
    if isinstance(raw, dict) and raw.get('items'):
        from ai.read_queries import parse_material_segments

        def row_key(row):
            return tuple(row.get(key, '') for key in ('code', 'name', 'spec', 'quantity', 'unit'))

        # 原文与结构化明细逐行抵消相同证据，同一来源的两行即使完全相同也保留。
        source = _ai_collect_vision_ocr_text({**raw, 'items': []}, message)
        remaining = Counter(row_key(row) for row in _ai_parse_wechat_material_segments(source))
        parts = [source]
        for item in raw['items']:
            if not isinstance(item, dict):
                continue
            line = str(_ai_item_value(item, 'raw_text') or '').strip()
            rows = parse_material_segments(line)
            if not rows:
                if line:
                    parts.append(line)
                code, name, spec, qty, unit = (
                    str(_ai_item_value(item, key) or '').strip()
                    for key in ('code', 'name', 'spec', 'quantity', 'unit')
                )
                # 无编码时把拆列的规格还原为“6204轴承”，避免把 6204 当成数量。
                if not code and name and spec:
                    name = name if spec in name else spec + name
                    spec = ''
                line = ' '.join(part for part in (code, name, spec if name else '', qty, unit) if part)
                rows = parse_material_segments(line)
            for row in rows:
                evidence[row_key(row)].append(item)
            if not any(remaining[row_key(row)] for row in rows):
                if line:
                    parts.append(line)
                continue
            for row in rows:
                key = row_key(row)
                if remaining[key]:
                    remaining[key] -= 1
                else:
                    parts.append(row['raw'])
        ocr_text = '\n'.join(parts).strip()
    extracted = _ai_extract_document_from_text(ocr_text)
    if not extracted:
        return None
    if evidence:
        # 与抵消原文重复证据使用同一键。逐行消耗，既不串给相邻行也不合并同料两笔。
        for row in extracted['items']:
            parsed = parse_material_segments(row['raw_text'])
            if len(parsed) != 1:
                continue
            matches = evidence.get(row_key(parsed[0]))
            if not matches:
                continue
            original = matches.popleft()
            row['confidence'] = _ai_ocr_confidence(_ai_item_value(original, 'confidence'))
            for key in ('barcode', 'batch_no', 'box_count', 'pcs_per_box', 'remark'):
                value = _ai_item_value(original, key)
                if value:
                    row[key] = value
    extracted['extracted_by'] = 'vision_ocr_text'
    return extracted


# AI-C07 旧文本草稿按编码、名称和唯一模糊命中取数，保留 ORM 实体。
def _ai_parse_material_lines(message):
    text = (message or '').strip()
    text = re.sub(r'[，,；;、\n]+', ' ', text)
    parsed = []
    seen = set()
    pattern = re.compile(r'([A-Za-z0-9_\-\u4e00-\u9fff]{2,})\s*(?:数量|qty|x|X|\\*)?\s*([0-9]+(?:\.[0-9]+)?)')
    for code, qty_text in pattern.findall(text):
        if code in {'生成', '创建', '新增', '入库', '出库', '领用', '领料', '给', '采购', '做一张', '开一张'}:
            continue
        material = Material.query.filter(db.func.lower(Material.code) == code.lower()).first()
        if not material:
            material = Material.query.filter(Material.name == code).first()
        if not material:
            like = f'%{code}%'
            matches = Material.query.filter(db.or_(Material.code.ilike(like), Material.name.ilike(like), Material.spec.ilike(like))).limit(2).all()
            material = matches[0] if len(matches) == 1 else None
        if not material or material.id in seen:
            continue
        quantity = round_to_2_decimals(parse_float_value(qty_text, 0))
        if quantity <= 0:
            continue
        parsed.append((material, quantity))
        seen.add(material.id)
    return parsed
