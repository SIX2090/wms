# -*- coding: utf-8 -*-
"""AI 视觉提取、JSON 代码块解析与物料别名键归一化纯函数（零 Flask / 零 DB 依赖）。"""
from __future__ import annotations

import json
import re

from ai.documents.constants import AI_DOC_TYPE_LABELS


def _ai_extract_json_object(text):
    text = (text or '').strip()
    if not text:
        return None
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text, flags=re.IGNORECASE)
        text = re.sub(r'\s*```$', '', text)
    try:
        return json.loads(text)
    except ValueError:
        start = text.find('{')
        end = text.rfind('}')
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                return None
    return None


def _ai_vision_parse_extracted(content):
    """从视觉模型回复中解析末尾的 JSON 代码块，返回 (clean_reply, extracted_or_none)"""
    if not content:
        return '', None
    # 兼容 ```json\n...```、```json...```、```...``` 等多种写法，不强求换行符
    match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', content)
    if not match:
        return content.strip(), None
    json_str = match.group(1).strip()
    try:
        extracted = json.loads(json_str)
        if isinstance(extracted, dict):
            clean = content[:match.start()].rstrip()
            return clean, extracted
    except (ValueError, TypeError):
        pass
    return content.strip(), None


def _ai_vision_extracted_fallback_reply(extracted):
    """BUG-2026-10-07-004：视觉模型只返回结构化提取（无文字说明）时的兜底回复。

    模型按 doc prompt 输出纯 JSON 时，主链路不应把提取结果当成「模型没有返回」。
    这里把 items 渲染成用户可读的明细列表，供后续建单/确认流程继续走。
    """
    if not isinstance(extracted, dict):
        return ''
    items = extracted.get('items') or []
    lines = ['图片已识别，提取到以下内容：']
    doc_type = str(extracted.get('document_type') or '').strip()
    if doc_type:
        label = AI_DOC_TYPE_LABELS.get(doc_type) or doc_type
        lines.append(f'单据类型：{label}')
    for field in ('order_no', 'delivery_no', 'supplier', 'customer'):
        value = str(extracted.get(field) or '').strip()
        if value:
            lines.append(f'{field}：{value}')
    for item in items[:20]:
        if not isinstance(item, dict):
            continue
        bits = []
        for key, label in (('code', '编码'), ('name', '名称'), ('spec', '规格'), ('quantity', '数量'), ('unit', '单位')):
            value = str(item.get(key) or '').strip()
            if value and value not in ('0', '0.0'):
                bits.append(f'{label} {value}')
        if bits:
            lines.append('・' + '，'.join(bits))
    if len(items) > 20:
        lines.append(f'……共 {len(items)} 条明细')
    if not extracted.get('order_no') and not items:
        return ''
    return '\n'.join(lines)


def _ai_material_alias_key(value):
    value = (value or '').strip().lower()
    value = re.sub(r'[\s\-_/#:：，,;；]+', '', value)
    return value[:120]


def _is_valid_document_extract(doc):
    if not doc or not isinstance(doc, dict):
        return False
    doc_type = str(doc.get('document_type') or '').strip().lower()
    # label/other 类型且没有实际业务字段 → 不是有效单据
    if doc_type in ('label', 'other', ''):
        has_business_fields = any([
            doc.get('supplier'), doc.get('order_no'), doc.get('items'),
            doc.get('materials'), doc.get('warehouse'), doc.get('quantity'),
        ])
        if not has_business_fields:
            return False
    # items 为空或只有空对象 → 不是有效单据
    items = doc.get('items') or []
    if not items:
        return False
    return True


def _vision_document_reply(body, extracted_doc):
    reply_text = str(body.get('reply') or '')
    if extracted_doc.get('supplier') or extracted_doc.get('order_no'):
        header_bits = []
        if extracted_doc.get('supplier'):
            header_bits.append(f'供应商：{extracted_doc.get("supplier")}')
        if extracted_doc.get('order_no'):
            header_bits.append(f'单号：{extracted_doc.get("order_no")}')
        reply_text = '图片识别到' + '，'.join(header_bits) + '。\n' + reply_text
    return reply_text
