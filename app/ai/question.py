"""AI-C01 识别当前轮问题。意图识别失败时给出原有错误，停止后续推理。"""
import re
import requests
from flask import request

from ai.local_replies import _ai_clock_response, _ai_identity_response
from ai.reply_cards import _ai_json_response


def _bind_question(*, _ai_call_llm_intent, _ai_llm_configured, _ai_model_status_text):
    def _ai_basic_conversation_response(message):
        compact = (message or '').strip().replace(' ', '').lower()
        if not compact:
            return None
        identity = _ai_identity_response(message)
        if identity is not None:
            return identity
        clock = _ai_clock_response(message)
        if clock is not None:
            return clock
        greetings = {'你好', '您好', 'hello', 'hi', '嗨', '在吗', '在不在'}
        if compact.rstrip('，,。！!？?～~') in greetings:
            return _ai_json_response('你好，我是AI助手。你可以问我库存、单据、今日概况、待处理事项，也可以让我生成入库单、领料单、调拨单、盘点单、调整单草稿。')
        if any(word in compact for word in ('什么模型', '哪个模型', '大模型', 'gpt', '模型状态', '模型叫什么', '模型名称')):
            return _ai_json_response(_ai_model_status_text())
        return None

    def _ai_understand_question(message):
        if re.fullmatch(r'(?:你好|您好|hello|hi|嗨|在吗|在不在)[，,。！!？?～~]*', message.strip(), re.I):
            return None, _ai_basic_conversation_response(message)
        try:
            configured = _ai_llm_configured()
            intent = _ai_call_llm_intent(message) if configured else None
        except (requests.Timeout, TimeoutError):
            request.environ['wms.ai.intent_error'] = '模型服务超时，请稍后重试。'
            return None, _ai_json_response(request.environ['wms.ai.intent_error'])
        except requests.RequestException:
            request.environ['wms.ai.intent_error'] = '模型服务连接失败，请稍后重试。'
            return None, _ai_json_response(request.environ['wms.ai.intent_error'])
        if configured and not intent:
            error = request.environ.setdefault('wms.ai.intent_error', '模型未返回有效意图，请重新提问。')
            return None, _ai_json_response(error)
        identity = _ai_identity_response(message)
        if identity is not None:
            return intent, identity
        if intent and intent.get('intent') in ('help', 'greeting'):
            intent = {'intent': 'general_chat', 'params': {}}
        return intent, _ai_clock_response(message, intent)

    return _ai_basic_conversation_response, _ai_understand_question
