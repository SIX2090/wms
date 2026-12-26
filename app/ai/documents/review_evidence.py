"""AI-R08 文档任务摘要、来源单据类型和人工复核提示。

任务字段和视觉提示各自保留原有阈值，调用方负责确认和写入。
"""
from ai.documents.ocr_fields import _ai_item_value, _ai_ocr_confidence
from ai.documents.matching import _ai_match_cards
from ai.reply_cards import _ai_json_response


def _ai_document_summary_text(extracted):
    text = str((extracted or {}).get('source_text') or (extracted or {}).get('ocr_text') or '').strip()
    if not text:
        parts = []
        for item in (extracted or {}).get('items') or []:
            if isinstance(item, dict):
                parts.append(str(item.get('raw_text') or item.get('name') or item.get('code') or '').strip())
        text = '\n'.join(part for part in parts if part)
    return text[:500]


def _ai_document_generated_type(doc_type):
    if doc_type == 'in_order':
        return 'in_order'
    if doc_type in ('out_order', 'sales_out_order'):
        return 'out_order'
    if doc_type == 'transfer':
        return 'transfer'
    if doc_type == 'adjustment':
        return 'adjustment'
    if doc_type == 'check':
        return 'check'
    if doc_type == 'purchase_request':
        return 'purchase_request'
    return doc_type or ''


def _ai_low_confidence_field_names(rows, threshold=0.80):
    """从 OCR 行里挑出低置信度字段名（供门禁判断是否已人工确认）。

    BUG-2026-10-17-011-F05：AIDocumentJob.low_confidence_fields 此前全仓没有写入点，
    门禁读到的永远是默认 '[]'，等于不设防。confidence=0 视为"未提供"而不是低置信，
    避免未配 LLM 的本地规则链路把所有草稿都判成风险。
    """
    names = set()
    for row in rows or []:
        item = (row or {}).get('item') or {}
        confidence = _ai_ocr_confidence(item.get('confidence'))
        if 0 < confidence < threshold:
            names.update(('material_id', 'quantity'))
    return sorted(names)


def _ai_vision_low_confidence_items(items, threshold=0.75):
    low_items = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        confidence = _ai_ocr_confidence(_ai_item_value(item, 'confidence'))
        if confidence and confidence < threshold:
            label = str(_ai_item_value(item, 'raw_text') or _ai_item_value(item, 'code') or _ai_item_value(item, 'name') or '').strip()
            low_items.append({'label': label[:80] or '未命名行', 'confidence': confidence})
    return low_items


def _ai_confirmation_actions(confirm_action, same_content_draft):
    extra_actions = []
    same_hint = ''
    if same_content_draft:
        extra_actions.append({
            'label': f'查看原草稿（{same_content_draft["order_no"]}）',
            'url': same_content_draft['url'],
        })
        confirm_action['label'] = '确认并作为新到货建稿'
        same_hint = (
            f'\n注意：此前已有相同内容草稿 {same_content_draft["order_no"]}。'
            '如属同一条通知补传，请点击“查看原草稿”；如确为新的独立到货，请打开确认页勾选确认后建新稿。'
        )
    actions = extra_actions + [confirm_action]
    return actions, same_hint


def _recognition_review_response(extracted, source, matched, unmatched, confirm_action, same_content_draft):
    actions, same_hint = _ai_confirmation_actions(confirm_action, same_content_draft)
    if not matched:
        return _ai_json_response(
            '已识别到单据内容，但没有物料能自动匹配。请打开确认页手工选择物料后再生成草稿。' + same_hint,
            _ai_match_cards(matched, unmatched),
            actions,
        )
    if unmatched:
        return _ai_json_response(
            f'已识别 {len(matched)} 条匹配物料、{len(unmatched)} 条未匹配物料。为避免生成缺行草稿，请先打开确认页处理未匹配项。' + same_hint,
            _ai_match_cards(matched, unmatched),
            actions,
        )
    low_confidence_items = _ai_vision_low_confidence_items(extracted.get('items') or []) if source == 'vision' else []
    if low_confidence_items:
        cards = _ai_match_cards(matched, unmatched)
        for item in low_confidence_items[:5]:
            cards.insert(0, {
                'title': f'低置信度识别 {item["label"]}',
                'meta': f'模型置信度 {item["confidence"]}，建议人工核对原始图片和数量。',
            })
        return _ai_json_response(
            f'已识别 {len(matched)} 条物料，但有 {len(low_confidence_items)} 条 OCR 置信度偏低。为避免错收，请先打开确认页核对后再生成草稿。' + same_hint,
            cards,
            actions,
        )
    return _ai_json_response(
        f'已识别 {len(matched)} 条物料。AI 不会直接创建业务草稿，请先打开确认页核对单据类型、物料和数量，再由当前登录人员明确点击“生成草稿”。' + same_hint,
        _ai_match_cards(matched, unmatched),
        actions,
    )
