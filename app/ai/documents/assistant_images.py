"""普通助手图片识别及人工复核应答。"""
# AI_TASK: AI-R08-F01
import re
from ai.documents.vision_parsing import (
    _ai_vision_extracted_fallback_reply,
    _is_valid_document_extract,
    _vision_document_reply,
)
from ai.reply_cards import _ai_json_response
from flask import url_for


def _assistant_images(message, images, context, user_id, *,
                      _ai_feature_enabled,
                      _ai_call_llm_document_vision_extract,
                      _ai_create_draft_from_extracted,
                      _ai_append_history,
                      _ai_call_llm_vision,
                      _ai_llm_timeout_seconds,
                      _ai_vision_try_create_draft,
                      _ai_llm_vision_enabled):
    if not _ai_feature_enabled('ai_feature_vision_enabled', True):
        return _ai_json_response(
            'AI视觉识别当前处于灰度关闭状态。请改用文字描述、Excel粘贴，或进入对应业务页面手工录入。',
            actions=[{'label': 'AI助手参数', 'url': url_for('system_settings_page')}],
        )
    document_requested = bool(re.search(r'单据|送货单|出库单|入库单|领料单|调拨单|盘点单|收货单|生成草稿|建单', message))
    extracted_doc = None
    if document_requested:
        extracted_doc, doc_vision_error = _ai_call_llm_document_vision_extract(message, images, context)
        if doc_vision_error:
            from services.document_ocr_feedback import public_ocr_error_message
            return _ai_json_response(public_ocr_error_message(doc_vision_error))
    # 判断提取结果是否有效单据：至少要有实际业务字段（物料/供应商/单号/数量等）
    # 避免把普通产品照片误判为 label 类型单据
    if extracted_doc and _is_valid_document_extract(extracted_doc):
        structured_response = _ai_create_draft_from_extracted(extracted_doc, source='vision', context=context)
        if structured_response:
            body = structured_response.get_json(silent=True) or {}
            reply_text = _vision_document_reply(body, extracted_doc)
            _ai_append_history(user_id, 'user', message or '(上传图片)')
            _ai_append_history(user_id, 'assistant', reply_text)
            return _ai_json_response(reply_text, body.get('cards') or [], body.get('actions') or [])

    if document_requested:
        return _ai_json_response('未能确认有效的单据明细，请核对图片或手动填写。')
    vision_reply, extracted, vision_error = _ai_call_llm_vision(
        message, images, context, chat_timeout=_ai_llm_timeout_seconds())
    if not vision_reply and extracted:
        vision_reply = _ai_vision_extracted_fallback_reply(extracted)
    if vision_reply:
        # 优先返回结构化识别结果供人工确认
        structured_response = _ai_create_draft_from_extracted(extracted, source='vision', context=context)
        if structured_response:
            body = structured_response.get_json(silent=True) or {}
            full_reply = vision_reply + '\n\n' + str(body.get('reply') or '')
            _ai_append_history(user_id, 'user', message or '(上传图片)')
            _ai_append_history(user_id, 'assistant', full_reply)
            return _ai_json_response(full_reply, body.get('cards') or [], body.get('actions') or [])
        draft_result = _ai_vision_try_create_draft(extracted, message)
        if draft_result:
            draft_reply, draft_cards, draft_actions = draft_result
            full_reply = vision_reply + '\n\n' + draft_reply
            _ai_append_history(user_id, 'user', message or '(上传图片)')
            _ai_append_history(user_id, 'assistant', full_reply)
            return _ai_json_response(full_reply, draft_cards, draft_actions)
        _ai_append_history(user_id, 'user', message or '(上传图片)')
        _ai_append_history(user_id, 'assistant', vision_reply)
        return _ai_json_response(vision_reply)
    if not _ai_llm_vision_enabled():
        return _ai_json_response(
            '图片已收到，但系统设置里没有启用图片识别。请到“系统管理 - 系统设置 - AI助手参数”打开“启用图片识别”，并填写支持视觉/图片理解的模型后再测试。'
        )
    detail = f'供应商返回：{vision_error}' if vision_error else '没有返回具体错误。'
    return _ai_json_response(
        '图片已收到，但当前大模型没有成功返回图片分析结果。'
        + detail
        + ' 请确认这张图片格式有效、图片内容清晰，并到“系统管理 - 系统设置 - AI助手参数”点击“测试图片识别”确认通道可用。'
    )


def _ai_vision_try_create_draft(extracted, message):
    """旧路径只做匹配，不得绕过确认台直接建单。
    """
    if not extracted or not isinstance(extracted, dict):
        return None
    doc_type = str(extracted.get('document_type') or '').strip().lower()
    items_raw = extracted.get('items') or []
    if not items_raw or not isinstance(items_raw, list):
        return None
    from ai.material_lookup import _ai_material_query
    if doc_type not in ('in_order', 'out_order', 'transfer', 'check', 'adjustment'):
        return None

    matched = []
    unmatched = []
    for item in items_raw:
        if not isinstance(item, dict):
            continue
        code = str(item.get('code') or '').strip()
        name = str(item.get('name') or '').strip()
        qty = item.get('quantity')
        try:
            qty = float(qty) if qty is not None else None
        except (ValueError, TypeError):
            qty = None
        if not code and not name:
            continue
        material = _ai_material_query(code or name, limit=1)
        if not material and name and name != code:
            material = _ai_material_query(name, limit=1)
        if material and qty is not None and qty > 0:
            matched.append({'material': material[0], 'quantity': qty})
        else:
            # 物料未匹配或数量无效（None/0/负数）→ 归入未匹配，提示用户手工补录
            unmatched.append({'code': code, 'name': name, 'quantity': qty})

    # 匹配成功也不能替代人工确认。
    return None
