"""AI-C01 普通对话的入口顺序、附件安全检查、历史记录及异常回滚。"""
# AI_TASK: AI-C01
from flask import current_app as app, jsonify, request
from flask_login import current_user

from ai.assistant_actions import AssistantActions
from ai.documents.attachments import _ai_normalize_file_attachments, _attachment_question
from ai.history import _ai_question_history
from ai.inventory_intents import _ai_is_inventory_discrepancy_question
from ai.message_routing import (
    _ai_should_try_general_chat, _ai_should_try_llm_document, _ai_strip_general_chat_marker,
)
from ai.reply_cards import _ai_high_risk_denied_response, _ai_json_response
from db import db


def _bind_warehouse_assistant(actions: AssistantActions, *, _ai_global_enabled, _assistant_images,
                              _ai_understand_question, _ai_append_history, _ai_execute_intent,
                              _ai_basic_conversation_response, _ai_should_try_business_chat,
                              _ai_try_text_document_response, _ai_try_llm_document_response,
                              _ai_call_llm_intent, _ai_call_llm_chat, _ai_normalize_image_attachments):
    def _ai_handle_warehouse_assistant_request(payload):
        payload = payload or {}
        message = (payload.get('message') or '').strip()
        context = {
            'page_url': (payload.get('page_url') or '').strip(),
            'page_title': (payload.get('page_title') or '').strip(),
        }
        # BUG-2026-10-07-009：App 端传 images/files，PC 端传 attachments，统一处理
        images, image_error = _ai_normalize_image_attachments(payload.get('attachments') or payload.get('images'))
        if image_error:
            return jsonify({'status': 'error', 'msg': image_error}), 400
        files, file_error = _ai_normalize_file_attachments(payload.get('files'))
        if file_error:
            return jsonify({'status': 'error', 'msg': file_error}), 400
        if not message and not images and not files:
            return jsonify({'status': 'error', 'msg': '请输入要查询或处理的内容'}), 400

        if not _ai_global_enabled():
            return _ai_json_response('AI功能当前已由管理员关闭。WMS主业务不受影响，请使用对应业务页面手工查询或处理。')
        high_risk_response = _ai_high_risk_denied_response(message)
        if high_risk_response:
            return high_risk_response

        user_id = current_user.id if current_user.is_authenticated else 0
        # 历史仅供只读查询解析上下文，草稿和高风险检查使用本轮原文。
        augmented_message = message

        try:
            if not images and not files:
                from ai.read_queries import history_summary, read_query_response
                query_history = _ai_question_history(payload, user_id)
                intent_payload, query_response = _ai_understand_question(message)
                if query_response is None:
                    query_response = read_query_response(message, context, query_history, intent_payload)
                if query_response is not None:
                    body = query_response.get_json(silent=True) or {}
                    _ai_append_history(user_id, 'user', message)
                    _ai_append_history(user_id, 'assistant', history_summary(body))
                    return query_response
            # BUG-2026-10-07-009 / PC-P1-17：文件内容拼到 message 前面后再次执行高风险指令拦截
            if files:
                augmented_message = _attachment_question(message, files)
                file_high_risk = _ai_high_risk_denied_response(augmented_message)
                if file_high_risk:
                    return file_high_risk
            else:
                augmented_message = message

            if images:
                return _assistant_images(message, images, context, user_id)

            text_doc_response = _ai_try_text_document_response(augmented_message, context)
            if text_doc_response:
                body = text_doc_response.get_json(silent=True) or {}
                reply_text = str(body.get('reply') or '')
                if reply_text:
                    _ai_append_history(user_id, 'user', message)
                    _ai_append_history(user_id, 'assistant', reply_text)
                return text_doc_response

            if files:
                intent_payload = _ai_call_llm_intent(augmented_message)
                if request.environ.get('wms.ai.intent_error'):
                    return _ai_json_response(request.environ['wms.ai.intent_error'] + '本次附件未处理。')
            if (
                intent_payload
                and intent_payload.get('intent') == 'general_chat'
                and not _ai_is_inventory_discrepancy_question(augmented_message)
            ):
                chat_reply = _ai_call_llm_chat(_ai_strip_general_chat_marker(augmented_message))
                if chat_reply:
                    _ai_append_history(user_id, 'user', message)
                    _ai_append_history(user_id, 'assistant', chat_reply)
                    return _ai_json_response(chat_reply)
            elif intent_payload:
                llm_response = _ai_execute_intent(augmented_message, intent_payload, context)
                if llm_response:
                    body = llm_response.get_json(silent=True) or {}
                    reply_text = str(body.get('reply') or '')
                    if reply_text:
                        _ai_append_history(user_id, 'user', message)
                        _ai_append_history(user_id, 'assistant', reply_text)
                    return llm_response

            for response in actions.candidates(augmented_message, context, stock_query=False):
                if response:
                    return response

            if _ai_should_try_business_chat(augmented_message):
                chat_reply = _ai_call_llm_chat(_ai_strip_general_chat_marker(augmented_message))
                if chat_reply:
                    _ai_append_history(user_id, 'user', message)
                    _ai_append_history(user_id, 'assistant', chat_reply)
                    return _ai_json_response(chat_reply)


            if _ai_should_try_llm_document(augmented_message):
                llm_doc_response = _ai_try_llm_document_response(augmented_message, context)
                if llm_doc_response:
                    return llm_doc_response

            if _ai_should_try_general_chat(augmented_message):
                basic_response = _ai_basic_conversation_response(message)
                if basic_response:
                    return basic_response
                chat_reply = _ai_call_llm_chat(_ai_strip_general_chat_marker(augmented_message))
                if chat_reply:
                    _ai_append_history(user_id, 'user', message)
                    _ai_append_history(user_id, 'assistant', chat_reply)
                    return _ai_json_response(chat_reply)
                return _ai_json_response('当前大模型聊天没有连通。请到“系统管理 - 系统设置 - AI助手参数”点击“测试连接”，确认接口地址、模型名称和 API Key 可用。')

            return _ai_json_response('暂未取得可核实的业务结果，请补充物料编码、单号或仓库。')
        except Exception as exc:
            db.session.rollback()
            app.logger.exception('AI warehouse assistant failed: %s', exc)
            return jsonify({'status': 'error', 'msg': 'AI助手处理失败，请稍后重试'}), 500

    return _ai_handle_warehouse_assistant_request
