"""AI-C01 识别当前轮问题。意图识别失败时给出原有错误，停止后续推理。"""
import re
from time import perf_counter
import requests
from flask import request, url_for

from ai.local_replies import _ai_clock_response, _ai_identity_response, is_identity_question
from ai.reply_cards import _ai_json_response
from ai.read_answers import can_query
from ai.read_scope import _explicit_materials, _movement_materials, _warehouse


# AI_FIX_TASK: AI-C01-FIX-LATENCY-20261228-001
# 只省去无业务参数的独立咨询的分类请求。整句匹配，答复仍来自配置的文本模型。
_DIRECT_CHAT = re.compile(
    r'(?:(?:你好|您好|请问)[，,！! ]*)?(?:你好|您好|hello|hi|嗨|在吗|在不在|谢谢(?:你)?|'
    r'你能做什么|你会什么|你有哪些功能|'
    r'(?:如何|怎么)(?:安排|整理|规划|布置|优化)(?:货架|库位|仓库布局)|'
    r'(?:请)?介绍一下(?:高效)?整理货架的方法)[，,。！!？?～~]*', re.I,
)


def _bind_question(*, _ai_call_llm_intent, _ai_llm_configured, _ai_model_status_text, text_model):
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

    def _intent_error(message, error):
        # 只提供人工入口，缺少唯一的仓库或编码时不带筛选条件，不代查库存。
        if (re.search(r'采购单|采购订单|PO\d', message, re.I) and can_query('purchase_insights')
                and not re.search('生成|创建|下推|修改|删除|提交|入库|办理', message)):
            return _ai_json_response(error + ' 可在采购订单中人工核对进度。', actions=[{
                'label': '打开采购订单', 'url': url_for('purchase_order_list'),
            }])
        if ('库存' not in message or not can_query('warehouse_insights')
                or re.search(r'保存|新建|生成|修改|调整|导入|导出|盘点|调拨|删除|下单|办理|入库|出库', message)):
            return _ai_json_response(error)
        warehouse, reason = _warehouse(message)
        hint = error + ' 也可打开库存查询，先选择仓库再核对物料编码。'
        if reason or not warehouse:
            return _ai_json_response(hint)
        materials = _movement_materials(message, warehouse)
        if not materials or len(materials) != 1 or materials[0] not in _explicit_materials(message):
            return _ai_json_response(hint)
        return _ai_json_response(error + ' 可在库存查询中人工核对。', actions=[{
            'label': '打开库存查询',
            'url': url_for('stock_query', warehouse_id=warehouse.id, search=materials[0].code),
        }])

    def _ai_understand_question(message):
        try:
            configured = _ai_llm_configured()
            if (configured and (_DIRECT_CHAT.fullmatch(message.strip()) or is_identity_question(message))
                    and text_model() == 'gpt-6.3-astra'):
                return {'intent': 'general_chat', 'params': {}}, None
            if re.fullmatch(r'(?:你好|您好|hello|hi|嗨|在吗|在不在)[，,。！!？?～~]*', message.strip(), re.I):
                return None, _ai_basic_conversation_response(message)
            intent = None
            if configured:
                start = perf_counter()
                try:
                    intent = _ai_call_llm_intent(message)
                finally:
                    request.environ['wms.ai.intent_ms'] = round((perf_counter() - start) * 1000)
        except (requests.Timeout, TimeoutError):
            request.environ['wms.ai.intent_error'] = '模型服务超时，请稍后重试。'
            return None, _intent_error(message, request.environ['wms.ai.intent_error'])
        except requests.RequestException:
            request.environ['wms.ai.intent_error'] = '模型服务连接失败，请稍后重试。'
            return None, _intent_error(message, request.environ['wms.ai.intent_error'])
        if configured and not intent:
            error = request.environ.setdefault('wms.ai.intent_error', '模型未返回有效意图，请重新提问。')
            return None, _intent_error(message, error)
        identity = _ai_identity_response(message)
        if identity is not None:
            return intent, identity
        if intent and intent.get('intent') in ('help', 'greeting'):
            intent = {'intent': 'general_chat', 'params': {}}
        return intent, _ai_clock_response(message, intent)

    return _ai_basic_conversation_response, _ai_understand_question
