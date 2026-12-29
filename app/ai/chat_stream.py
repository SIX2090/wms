"""AI-C01 流式请求的优先响应、业务回退与上游生命周期。"""
# AI_TASK: AI-C01
import requests
from flask import Response, current_app as app, jsonify, request, stream_with_context
from flask_login import current_user

from ai.assistant_actions import AssistantActions
from ai.documents.attachments import _ai_normalize_file_attachments
from ai.history import _ai_question_history
from ai.inventory_intents import _ai_is_inventory_discrepancy_question
from ai.message_routing import _ai_strip_general_chat_marker
from ai.model_errors import public_failure as _ai_llm_error_message
from ai.model_requests import _ai_chat_effort
from ai.model_settings import ModelGateway
from ai.model_usage import _ai_note_usage
from ai.policies import detect_ai_high_risk_operation
from ai.prompts import get_prompt_spec
from ai.streaming import (
    _ai_stream_messages, _stream_model_tokens, _stream_request_body, sse_event, stream_response_payload,
)
from ai.text_models import _AI_OUTPUT_LIMIT_NOTE
from db import db


def _bind_chat_stream(tools: AssistantActions, gateway: ModelGateway, *,
                      _ai_global_enabled, _ai_high_risk_denied_response,
                      _ai_understand_question, _ai_execute_intent, _ai_append_history,
                      _ai_basic_conversation_response, _ai_try_text_document_response,
                      _ai_try_llm_document_response, _ai_try_local_skills,
                      _ai_should_try_llm_document, _ai_should_try_general_chat, _ai_should_try_business_chat):
    _ai_llm_configured = gateway.configured
    _ai_llm_model = gateway.model
    _ai_llm_max_tokens = gateway.max_tokens
    _ai_llm_headers = gateway.headers
    _ai_llm_endpoint = gateway.endpoint
    _ai_llm_timeout_seconds = gateway.timeout
    safe_ai_post = gateway.post

    def _ai_handle_chat_stream_request(payload):
        """流式返回 AI 回答（SSE），支持多轮对话上下文。
        统一通道：闲聊问题走 LLM 流式；业务关键词命中时不再 redirect 回退，
        而是在 SSE 内直接执行业务意图，把 reply 文本按字符拆分流式输出，
        最后追加 cards/actions 事件，避免"流式光标闪一下→清空→重新 loading"的割裂体验。
        """
        payload = payload or {}
        message = (payload.get('message') or '').strip()
        page_url = (payload.get('page_url') or '').strip()
        page_title = (payload.get('page_title') or '').strip()
        user_id = current_user.id if current_user.is_authenticated else 0

        if not message and not payload.get('files'):
            return jsonify({'status': 'error', 'msg': '请输入要查询或处理的内容'}), 400

        if not _ai_global_enabled():
            return jsonify({'status': 'error', 'msg': 'AI功能当前已由管理员关闭。WMS主业务不受影响。'}), 503
        high_risk_response = _ai_high_risk_denied_response(message)
        # AI_FIX_TASK: AI-C01-FIX-DELETE-20261229-001
        if not high_risk_response and payload.get('files'):
            files, error = _ai_normalize_file_attachments(payload['files'])
            if error:
                return jsonify(status='error', msg=error), 400
            attachment_text = '\n'.join(f['text'] for f in files)
            if detect_ai_high_risk_operation(attachment_text) == 'delete':
                high_risk_response = _ai_high_risk_denied_response(attachment_text)
        if not message and not high_risk_response:
            return jsonify(status='error', msg='请输入要查询或处理的内容'), 400
        if high_risk_response:
            def denied_generate():
                body = high_risk_response.get_json(silent=True) or {}
                yield from stream_response_payload(body.get('reply'), body.get('cards'), body.get('actions'))

            return Response(
                stream_with_context(denied_generate()),
                content_type='text/event-stream; charset=utf-8',
                headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
            )

        context = {'page_url': page_url, 'page_title': page_title}
        from ai.read_queries import history_summary, read_query_response
        query_history = _ai_question_history(payload, user_id)
        intent_payload, query_response = _ai_understand_question(message)
        if query_response is None:
            query_response = read_query_response(message, context, query_history, intent_payload)
        def stream_turn(text, reply, *, summary=None):
            if reply:
                cid = _ai_append_history(user_id, 'user', text)
                _ai_append_history(user_id, 'assistant', summary or reply)
                if cid:
                    yield sse_event('metadata', {'conversation_id': cid})

        if query_response is not None:
            def _query_generate():
                body = query_response.get_json(silent=True) or {}
                reply = str(body.get('reply') or '')
                yield from stream_turn(message, reply, summary=history_summary(body))
                yield from stream_response_payload(reply, body.get('cards'), body.get('actions'))
            return Response(stream_with_context(_query_generate()), content_type='text/event-stream; charset=utf-8',
                            headers={'Cache-Control':'no-cache', 'X-Accel-Buffering':'no'})
        # PC-P1-16：流式对话入口与 /api/ai/warehouse_assistant 对齐，文本制单先走确认台响应
        priority_response = _ai_try_text_document_response(message, context)
        force_general_chat = False
        if priority_response is None:
            force_general_chat = bool(
                intent_payload
                and intent_payload.get('intent') == 'general_chat'
                and not _ai_is_inventory_discrepancy_question(message)
            )
        if priority_response is None and intent_payload and not force_general_chat:
            priority_response = _ai_execute_intent(message, intent_payload, context)
        if priority_response is None and not force_general_chat:
            priority_response = _ai_basic_conversation_response(message)
        if priority_response is None and not force_general_chat:
            priority_response = tools.stream_response(message, context, stock_query=True)
        if priority_response is None and not force_general_chat:
            priority_response = _ai_try_text_document_response(message, context)
        if priority_response is None and not force_general_chat and _ai_should_try_llm_document(message):
            priority_response = _ai_try_llm_document_response(message, context)
        if priority_response is not None:
            def priority_generate():
                body = priority_response.get_json(silent=True) or {}
                reply_text = str(body.get('reply') or '')
                yield from stream_turn(message, reply_text)
                yield from stream_response_payload(reply_text, body.get('cards'), body.get('actions'))

            return Response(stream_with_context(priority_generate()), content_type='text/event-stream; charset=utf-8',
                            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

        if (
            not intent_payload
            and not force_general_chat
            and not _ai_should_try_general_chat(message)
            and not _ai_should_try_business_chat(message)
        ):
            context = {'page_url': page_url, 'page_title': page_title}
            augmented_message = message

            def business_generate():
                try:
                    local_response = tools.stream_response(augmented_message, context, stock_query=False)
                    if local_response is None:
                        local_response = _ai_try_text_document_response(augmented_message, context)
                    if local_response is None:
                        local_response, _skill_name = _ai_try_local_skills(augmented_message, context)
                    llm_response = local_response
                    if llm_response is None:
                        yield sse_event('error', '未能处理该问题，请换种说法或到系统设置确认 AI 已配置')
                        return

                    # llm_response 是 Flask Response 对象，需要提取 json 数据
                    body = llm_response.get_json(silent=True) or {}
                    reply_text = str(body.get('reply') or '')
                    cards = body.get('cards') or []
                    actions = body.get('actions') or []

                    yield from stream_turn(message, reply_text)
                    yield from stream_response_payload(reply_text, cards, actions)

                except Exception as exc:
                    db.session.rollback()
                    app.logger.exception('AI stream business intent failed: %s', exc)
                    yield sse_event('error', 'AI助手处理失败，请稍后重试')

            return Response(stream_with_context(business_generate()), content_type='text/event-stream; charset=utf-8',
                            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

        # 闲聊和非确定性业务咨询走 LLM 流式；确定性的查询/建单/查待办仍优先走本地工具。
        if not _ai_llm_configured():
            return jsonify({'status': 'error', 'msg': 'AI大模型未配置，请到系统设置配置接口地址、模型和API Key'}), 503

        # 构建多轮上下文：系统提示 + 历史 + 当前问题
        base_prompt = get_prompt_spec().system_prompt
        question_turns = request.environ.get('wms.ai.question_turns', [])
        chat_message = _ai_strip_general_chat_marker(message)
        messages = _ai_stream_messages(base_prompt, question_turns, chat_message)

        payload_body = _stream_request_body(
            messages, chat_message, _ai_llm_model(purpose='text'), _ai_llm_max_tokens(), _ai_chat_effort)
        headers = _ai_llm_headers()

        def generate():
            full_reply = []
            try:
                from ai.model_errors import post_text
                with post_text(lambda: safe_ai_post(
                    _ai_llm_endpoint(),
                    headers=headers,
                    json=payload_body,
                    stream=True,
                    timeout=max(_ai_llm_timeout_seconds(), 10),
                )) as resp:
                    if not resp.ok:
                        err_msg = '大模型请求失败：' + _ai_llm_error_message(resp)
                        yield sse_event('error', err_msg)
                        return
                    resp.encoding = 'utf-8'
                    finished = yield from _stream_model_tokens(resp, full_reply, _ai_note_usage, _AI_OUTPUT_LIMIT_NOTE)
                    if finished is None:
                        return
            except requests.exceptions.Timeout:
                yield sse_event('error', '大模型响应超时，请稍后重试或调高超时设置')
                return
            except Exception as exc:
                app.logger.warning('AI stream chat failed: %s', type(exc).__name__)
                yield sse_event('error', '模型连接已停止，回答未完成，请稍后重试。')
                return

            reply_text = ''.join(full_reply).strip()
            if not finished or not reply_text:
                yield sse_event('error', '模型回答不完整或为空，请稍后重试。')
                return
            yield from stream_turn(chat_message, reply_text)
            yield sse_event('done', reply_text)

        return Response(stream_with_context(generate()), content_type='text/event-stream; charset=utf-8',
                        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    return _ai_handle_chat_stream_request
