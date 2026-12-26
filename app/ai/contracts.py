"""v1/v2 共享的请求边界。业务权限和资源归属仍由对应服务校验。"""
# AI_FIX_TASK: WMS-AI-THINK-001-FIX-CONTRACT
import re

from flask import has_request_context, jsonify, request
from flask_login import current_user


_RATINGS = {'helpful': 'helpful', 'not_helpful': 'not_helpful',
            'thumbs_up': 'helpful', 'thumbs_down': 'not_helpful'}
_LENGTHS = {'title': 200, 'content': 10000, 'role': 16, 'rating': 20, 'note': 500,
            'error_type': 50, 'reason': 500, 'confirmation_type': 50, 'idempotency_key': 80,
            'attachment_summary': 500, 'model': 100, 'prompt_version': 50, 'session_id': 200,
            'system_prompt': 16000, 'message': 32000, 'request_id': 80, 'page_url': 2048, 'page_title': 500}


def validate_ai_payload():
    if not current_user.is_authenticated:
        return
    if any(isinstance(n, int) and n > 2**63 - 1 for n in (request.view_args or {}).values()):
        return jsonify(status='error', msg='资源编号超出范围'), 400
    if request.method not in ('PUT', 'POST', 'PATCH'):
        return
    if not request.get_data() and request.path.endswith(('/clear', '/archive', '/confirm', '/revoke', '/reset')):
        return
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(status='error', msg='请求 JSON 必须是对象'), 400
    for key, maximum in _LENGTHS.items():
        if key not in data:
            continue
        value = data[key]
        if value is None and key in ('note', 'reason', 'error_type', 'attachment_summary', 'model',
                                     'prompt_version', 'idempotency_key', 'system_prompt'):
            continue
        if not isinstance(value, str) or len(value) > maximum:
            return jsonify(status='error', msg=f'{key} 必须为不超过 {maximum} 字符的文本'), 400
    for key in ('attachments', 'images', 'files'):
        if key in data and data[key] is not None and not isinstance(data[key], list):
            return jsonify(status='error', msg=f'{key} 必须是附件列表'), 400
    for key in ('ai_run_id', 'ai_message_id', 'conversation_id'):
        value = data.get(key)
        if value is None:
            continue
        if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19:
            value = int(value)
        if type(value) is not int or not 1 <= value < 2**63:
            return jsonify(status='error', msg=f'{key} 必须是正整数'), 400
    for key, low, high in [('expires_minutes', 1, 1440), ('token_count', 0, 2**31 - 1)]:
        if key in data and (type(data[key]) is not int or not low <= data[key] <= high):
            return jsonify(status='error', msg=f'{key} 必须是 {low} 至 {high} 的整数'), 400
    if request.path.endswith('/confirmations') and not isinstance(data.get('payload', {}), dict):
        return jsonify(status='error', msg='payload 必须是对象'), 400
    if request.path.endswith(('/confirm', '/revoke')) and data:
        return jsonify(status='error', msg='确认和撤销不可更改原始参数'), 400
    if request.path.endswith('/messages') and (data.get('prompt_version') or '').startswith('entry:'):
        return jsonify(status='error', msg='不可指定系统会话来源'), 400


# AI-C01 助手消息来源和已支持的意图。仅规范输入，执行仍由权限层决定。
AI_ASSISTANT_INTENTS = {
    'greeting',
    'assistant_identity',
    'model_status',
    'current_time',
    'general_chat',
    'inventory_discrepancy',
    'today_issued_materials',
    'today_received_materials',
    'today_summary',
    'create_out_order_draft',
    'create_in_order_draft',
    'create_transfer_draft',
    'create_check_draft',
    'create_adjustment_draft',
    'find_orders',
    'stock_alerts',
    'pending_documents',
    'query_material',
    'query_supplier_deliveries',
    'stock_transactions',
    'analysis_idle',
    'analysis_turnover',
    'analysis_stock_value',
    'analysis_supplier',
    'analysis_consumption_trend',
    'analysis_low_stock',
    'analysis_category',
    'exception_workbench',
    'agent_patrol',
    'delivery_note_inbound',
    'help',
}


def _ai_normalize_intent(raw):
    if not isinstance(raw, dict):
        return None
    intent = str(raw.get('intent') or '').strip()
    if intent not in AI_ASSISTANT_INTENTS:
        return None
    params = raw.get('params') if isinstance(raw.get('params'), dict) else {}
    return {'intent': intent, 'params': params}


def _ai_normalize_source_text(text):
    return re.sub(r'\s+', ' ', str(text or '').strip())


def _ai_extract_external_message_id(context=None):
    """提取跨重试保持稳定的原消息 ID（如微信消息 ID / 外部请求标识）。"""
    ctx = context if isinstance(context, dict) else {}
    for key in ('external_message_id', 'source_message_id', 'wechat_msg_id', 'msg_id', 'message_id'):
        val = ctx.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()[:120]
    if has_request_context():
        for header in ('X-WMS-Message-Id', 'X-Wechat-Message-Id', 'X-Arrival-Message-Id'):
            val = request.headers.get(header)
            if val and val.strip():
                return val.strip()[:120]
    return None
