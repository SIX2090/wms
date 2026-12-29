"""阶段1：AI v2 兼容层路由。

提供 /api/ai/v2/* 端点，使用新的 Provider 和工具模块，
同时保持与 v1 (/api/ai/*) 的 API 兼容。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user, login_required

from ai.legacy import report_prices_visible
from ai.policies import require_ai_role
from ai.reply_cards import _ai_high_risk_denied_response
from ai.providers import (
    OpenAICompatibleConfig,
    UnsafeLLMRedirect,
    call_llm_chat,
    call_llm_intent,
    call_llm_vision,
    get_all_breakers_status,
    reset_breakers,
)
from ai.tools.inventory import (
    inventory_health,
    low_stock_report,
    material_query,
    stock_transactions,
    stock_value_analysis,
)
from ai.tools.purchase import (
    pending_purchase_orders,
    purchase_insights,
    supplier_analysis,
)
from ai.tools.navigation import (
    skill_catalog,
    system_api_catalog,
    usage_help,
)

from ai.contracts import _RATINGS, validate_ai_payload
from ai.rate_guard import _rate_limited_response
from ai.tools import QueryUnavailable

logger = logging.getLogger(__name__)

v2_bp = Blueprint('ai_v2', __name__, url_prefix='/api/ai/v2')
_DECRYPT_SETTING_KEY = 'wms.ai_v2.decrypt_setting'


@v2_bp.before_request
def check_business_access():
    from ai.legacy import business_access
    if current_user.is_authenticated and request.path.startswith(('/api/ai/v2/tools/', '/api/ai/v2/llm/')):
        from ai.ops.rollout_runtime import _ai_global_enabled
        if '/llm/' in request.path and not _ai_global_enabled():
            return jsonify({'status': 'error', 'msg': 'AI 服务已关闭'}), 503
        capability = 'purchase_insights' if '/tools/purchase/' in request.path else 'chat'
        if not business_access(capability):
            return jsonify({'status': 'error', 'msg': '此 AI 功能未开放或无权限'}), 403


v2_bp.before_request(validate_ai_payload)


@v2_bp.before_request
def _limit_debug_calls():
    if current_user.is_authenticated and request.endpoint in ('ai_v2.v2_llm_chat', 'ai_v2.v2_llm_intent'):
        message = request.get_json().get('message', '')
        if not message.strip():
            return jsonify(status='error', msg='请输入问题'), 400
        return _rate_limited_response()


@v2_bp.errorhandler(QueryUnavailable)
def _query_unavailable(exc):
    from db import db
    db.session.rollback()
    return jsonify(status='error', msg='业务查询失败，暂时无法确认结果，请稍后重试'), 503


def register_ai_v2_routes(app, *, decrypt_setting):
    app.extensions[_DECRYPT_SETTING_KEY] = decrypt_setting
    app.register_blueprint(v2_bp)


# BUG-2026-08-12-002：调试接口自定义 system_prompt 长度上限
_DEBUG_SYSTEM_PROMPT_MAX_LEN = 2000


def _resolve_debug_system_prompt(payload: dict, default: str) -> str:
    """解析调试接口的 system_prompt。

    非 admin 用户（含 user/production 等低权限角色）提交的自定义
    system_prompt 一律忽略，回落到服务端默认提示词，防止绕过 WMS 角色与
    业务边界约束；admin 允许自定义（调试用），截断到上限并写审计日志。
    """
    custom = payload.get('system_prompt')
    if not custom or not isinstance(custom, str):
        return default
    if getattr(current_user, 'role', None) != 'admin':
        return default
    truncated = custom[:_DEBUG_SYSTEM_PROMPT_MAX_LEN]
    logger.warning(
        'admin debug system_prompt override: user_id=%s len=%d',
        getattr(current_user, 'id', None), len(truncated),
    )
    return truncated


def _safe_int(value, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    """安全解析整型参数。

    系统设置或 query string 中的数字字段可能传入空串、非数字字符串或 None，
    直接 ``int()`` 会抛 ``ValueError``/``TypeError`` 导致 500。这里统一兜底，
    解析失败或越界时回落到 ``default``，并对 ``minimum``/``maximum`` 做夹紧。
    """
    try:
        if value is None or value == '':
            parsed = default
        else:
            parsed = int(str(value))
    except (TypeError, ValueError):
        parsed = default
    if minimum is not None and parsed < minimum:
        parsed = minimum
    if maximum is not None and parsed > maximum:
        parsed = maximum
    return parsed


def _get_llm_config() -> OpenAICompatibleConfig:
    """从系统设置构建 LLM 配置。"""
    from models.core import SystemSetting

    decrypt_setting = current_app.extensions[_DECRYPT_SETTING_KEY]

    def _get(key, default=''):
        s = SystemSetting.query.filter_by(key=key).first()
        value = s.value if s and s.value else default
        # BUG-2026-08-16-019：API Key 为加密存储，读取时解密
        if key == 'ai_llm_api_key':
            return decrypt_setting(value)
        return value

    return OpenAICompatibleConfig(
        enabled=(_get('ai_feature_global_enabled', '1') == '1'
                 and _get('ai_degrade_local_only', '0') != '1'
                 and _get('ai_llm_enabled', '0') == '1'),
        endpoint=_get('ai_llm_base_url', ''),
        model=_get('ai_llm_model_text', '').strip() or _get('ai_llm_model', ''),
        api_key=_get('ai_llm_api_key', ''),
        # 系统设置中可能填入非数字字符串（如 "abc"），用 _safe_int 兜底避免 500
        timeout_seconds=_safe_int(_get('ai_llm_timeout_seconds', '30'), 30, minimum=1, maximum=600),
        max_tokens=_safe_int(_get('ai_llm_max_tokens', '512'), 512, minimum=1, maximum=8192),
        vision_enabled=_get('ai_llm_vision_enabled', '0') == '1',
    )


# ---- 工具查询 ----

@v2_bp.get('/tools/inventory/material')
@login_required
@require_ai_role
def v2_material_query():
    """物料库存查询。"""
    keyword = request.args.get('keyword', '').strip()
    limit = _safe_int(request.args.get('limit', '8'), 8, minimum=1, maximum=50)
    if not keyword:
        return jsonify({'status': 'error', 'msg': 'keyword is required'}), 400
    results = material_query(keyword, limit)
    return jsonify({'status': 'success', 'data': results, 'count': len(results)})


@v2_bp.get('/tools/inventory/transactions')
@login_required
@require_ai_role
def v2_stock_transactions():
    """物料流水查询。"""
    material_id = request.args.get('material_id', type=int)
    limit = _safe_int(request.args.get('limit', '8'), 8, minimum=1, maximum=50)
    if not material_id or not 0 < material_id < 2**63:
        return jsonify({'status': 'error', 'msg': 'material_id is required'}), 400
    results = stock_transactions(material_id, limit)
    return jsonify({'status': 'success', 'data': results, 'count': len(results)})


@v2_bp.get('/tools/inventory/health')
@login_required
@require_ai_role
def v2_inventory_health():
    """库存健康分析。"""
    days = _safe_int(request.args.get('days', '30'), 30, minimum=1, maximum=365)
    limit = _safe_int(request.args.get('limit', '200'), 200, minimum=1, maximum=1000)
    result = inventory_health(days, limit)
    return jsonify({'status': 'success', 'data': result})


@v2_bp.get('/tools/inventory/low-stock')
@login_required
@require_ai_role
def v2_low_stock():
    """低库存报告。"""
    results = low_stock_report()
    return jsonify({'status': 'success', 'data': results, 'count': len(results)})


@v2_bp.get('/tools/inventory/value')
@login_required
@require_ai_role
def v2_stock_value():
    """库存价值分析。"""
    category = request.args.get('category', '')
    # AI_TASK: AI-C01
    # 关价输出子修复 AI-C01-FIX-PRICE-20261216-001，验收见开发台账。
    result = stock_value_analysis(category or None)
    if not report_prices_visible():
        result.pop('total_value', None)
        for group in result['by_category'].values():
            group.pop('value', None)
    return jsonify({'status': 'success', 'data': result})


@v2_bp.get('/tools/purchase/insights')
@login_required
@require_ai_role
def v2_purchase_insights():
    """采购工作台概览。"""
    days = _safe_int(request.args.get('days', '30'), 30, minimum=1, maximum=365)
    result = purchase_insights(days)
    if not report_prices_visible():
        result.pop('total_amount', None)
        for supplier in result['suppliers'].values():
            supplier.pop('amount', None)
    return jsonify({'status': 'success', 'data': result})


@v2_bp.get('/tools/purchase/suppliers')
@login_required
@require_ai_role
def v2_supplier_analysis():
    """供应商分析。"""
    days = _safe_int(request.args.get('days', '90'), 90, minimum=1, maximum=365)
    limit = _safe_int(request.args.get('limit', '12'), 12, minimum=1, maximum=50)
    results = supplier_analysis(days, limit)
    if not report_prices_visible():
        for row in results:
            row.pop('total_amount', None)
    return jsonify({'status': 'success', 'data': results, 'count': len(results)})


@v2_bp.get('/tools/purchase/pending')
@login_required
@require_ai_role
def v2_pending_purchase_orders():
    """待处理采购单。"""
    limit = _safe_int(request.args.get('limit', '12'), 12, minimum=1, maximum=50)
    results = pending_purchase_orders(limit)
    if not report_prices_visible():
        for row in results:
            row.pop('total_amount', None)
    return jsonify({'status': 'success', 'data': results, 'count': len(results)})


@v2_bp.get('/tools/navigation/skills')
@login_required
@require_ai_role
def v2_skill_catalog():
    """AI技能清单。"""
    results = skill_catalog()
    return jsonify({'status': 'success', 'data': results, 'count': len(results)})


@v2_bp.get('/tools/navigation/apis')
@login_required
@require_ai_role
def v2_system_api_catalog():
    """系统API清单。"""
    if current_user.role != 'admin':
        return jsonify(status='error', msg='仅管理员可查看接口目录'), 403
    results = system_api_catalog()
    return jsonify({'status': 'success', 'data': results, 'count': len(results)})


@v2_bp.get('/tools/navigation/help')
@login_required
@require_ai_role
def v2_usage_help():
    """使用帮助。"""
    topic = request.args.get('topic', '')
    result = usage_help(topic)
    return jsonify({'status': 'success', 'data': result})


# ---- LLM 直接调用（调试/测试用） ----

@v2_bp.post('/llm/chat')
@login_required
@require_ai_role
def v2_llm_chat():
    """直接调用 LLM 对话（调试用）。"""
    payload = request.get_json(silent=True) or {}
    message = payload.get('message', '').strip()
    if not message:
        return jsonify({'status': 'error', 'msg': 'message is required'}), 400

    # AI_FIX_TASK: AI-C01-FIX-DELETE-20261229-001
    denied = _ai_high_risk_denied_response(message, only='delete')
    if denied is not None:
        return jsonify(status='error', msg=denied.get_json()['reply']), 403

    config = _get_llm_config()
    if not config.configured:
        return jsonify({'status': 'error', 'msg': 'LLM not configured'}), 503

    system_prompt = _resolve_debug_system_prompt(payload, '你是仓库管理系统的AI助手。')
    try:
        reply = call_llm_chat(config, system_prompt, message)
    except UnsafeLLMRedirect:
        return jsonify({'status': 'error', 'msg': '模型服务重定向超出原始服务，请求已停止'}), 502
    if not reply:
        return jsonify({'status': 'error', 'msg': 'LLM call failed'}), 502

    return jsonify({'status': 'success', 'data': {'reply': reply}})


@v2_bp.post('/llm/intent')
@login_required
@require_ai_role
def v2_llm_intent():
    """直接调用 LLM 意图解析（调试用）。"""
    payload = request.get_json(silent=True) or {}
    message = payload.get('message', '').strip()
    if not message:
        return jsonify({'status': 'error', 'msg': 'message is required'}), 400

    # AI_FIX_TASK: AI-C01-FIX-DELETE-20261229-001
    denied = _ai_high_risk_denied_response(message, only='delete')
    if denied is not None:
        return jsonify(status='error', msg=denied.get_json()['reply']), 403

    config = _get_llm_config()
    if not config.configured:
        return jsonify({'status': 'error', 'msg': 'LLM not configured'}), 503

    system_prompt = _resolve_debug_system_prompt(payload, '你是意图解析器，输出JSON。')
    try:
        result = call_llm_intent(config, system_prompt, message)
    except UnsafeLLMRedirect:
        return jsonify({'status': 'error', 'msg': '模型服务重定向超出原始服务，请求已停止'}), 502
    if not result:
        return jsonify({'status': 'error', 'msg': 'LLM intent call failed'}), 502

    return jsonify({'status': 'success', 'data': result})


# ---- 熔断器管理 ----

@v2_bp.get('/circuit-breakers')
@login_required
def v2_circuit_breakers():
    """查看熔断器状态（admin only）。"""
    if current_user.role != 'admin':
        return jsonify({'status': 'error', 'msg': 'admin only'}), 403
    return jsonify({'status': 'success', 'data': get_all_breakers_status()})


@v2_bp.post('/circuit-breakers/reset')
@login_required
def v2_reset_circuit_breakers():
    """重置熔断器（admin only）。"""
    if current_user.role != 'admin':
        return jsonify({'status': 'error', 'msg': 'admin only'}), 403
    from core.audit import log_operation
    log_operation('重置 AI 熔断器', '管理员请求重置 AI 模型熔断器')
    reset_breakers()
    return jsonify({'status': 'success', 'msg': 'Circuit breakers reset'})


# ---- 反馈 ----

@v2_bp.post('/feedback')
@login_required
def v2_feedback():
    """提交AI回复反馈。"""
    payload = request.get_json(silent=True) or {}
    from db import db
    from ai.models import AIFeedback
    from models.ai import AIRun
    raw_run_id = payload.get('ai_run_id')
    ai_run_id = _safe_int(raw_run_id, 0, minimum=0) or None if raw_run_id not in (None, '') else None
    if ai_run_id is not None:
        run_obj = db.session.get(AIRun, ai_run_id)
        if not run_obj:
            return jsonify({'status': 'error', 'msg': '关联的 AI 执行记录不存在'}), 404
        if run_obj.user_id != current_user.id:
            return jsonify({'status': 'error', 'msg': '无权对其他用户的 AI 记录提交反馈'}), 403
    from ai.routes import _validate_ai_message_owner
    message_id = payload.get('ai_message_id')
    if message_id and not _validate_ai_message_owner(message_id, current_user.id):
        return jsonify(status='error', msg='消息不存在或无权引用'), 403
    rating = _RATINGS.get(payload.get('rating'))
    if not rating:
        return jsonify(status='error', msg='反馈类型无效'), 400

    note_text = str(payload.get('note') or payload.get('reason') or '')[:500]
    error_type = str(payload.get('error_type') or '')[:50] or None
    feedback = AIFeedback(
        ai_message_id=message_id,
        ai_run_id=ai_run_id,
        user_id=current_user.id,
        rating=rating,
        error_type=error_type,
        note=note_text or None,
    )
    db.session.add(feedback)
    db.session.commit()
    return jsonify({'status': 'success', 'data': {'id': feedback.id}})


# ---- 对话历史（持久化） ----

@v2_bp.get('/conversations')
@login_required
def v2_conversations():
    """获取当前用户的对话历史。"""
    from db import db
    from ai.models import AIConversation, AIMessage

    session_id = (request.args.get('session_id') or '').strip()
    limit = _safe_int(request.args.get('limit', '50'), 50, minimum=1, maximum=200)

    query = db.session.query(AIMessage, AIConversation).join(
        AIConversation, AIMessage.conversation_id == AIConversation.id
    ).filter(AIConversation.user_id == current_user.id)
    if session_id:
        if session_id.isdigit():
            query = query.filter(db.or_(
                AIConversation.id == int(session_id),
                AIConversation.title == session_id,
            ))
        else:
            query = query.filter(AIConversation.title == session_id)

    from ai.history import visible_ai_history_content
    prices = report_prices_visible()
    rows = query.order_by(AIMessage.created_at.desc(), AIMessage.id.desc()).limit(limit).all()
    data = [
        {
            'id': msg.id,
            'conversation_id': conv.id,
            'session_id': conv.title or str(conv.id),
            'role': msg.role,
            'content': visible_ai_history_content(msg.role, msg.content, prices=prices),
            'created_at': msg.created_at.isoformat() if msg.created_at else None,
        }
        for msg, conv in rows
    ]
    return jsonify({'status': 'success', 'data': data, 'count': len(data)})


@v2_bp.post('/conversations')
@login_required
def v2_save_conversation():
    """保存对话记录。"""
    from db import db
    from ai.models import AIConversation, AIMessage

    payload = request.get_json(silent=True) or {}
    session_id = str(payload.get('session_id') or f'session-{current_user.id}-{datetime.now().strftime("%Y%m%d%H%M%S")}').strip()[:200]
    role = payload.get('role', 'user')
    content = str(payload.get('content') or '')

    # AUD-022：禁止前端写入 role='system' 防止系统提示词污染/注入
    if role not in ('user', 'assistant'):
        return jsonify({'status': 'error', 'msg': 'role must be user or assistant'}), 400
    if not content.strip():
        return jsonify({'status': 'error', 'msg': 'content is required'}), 400

    conv = AIConversation.query.filter_by(user_id=current_user.id, title=session_id).first()
    if conv is None and session_id.isascii() and session_id.isdigit() and len(session_id) <= 18:
        conv = AIConversation.query.filter_by(user_id=current_user.id, id=int(session_id)).first()
    if conv is not None and conv.status != 'active':
        return jsonify(status='error', msg='会话已归档'), 409
    if conv is None:
        conv = AIConversation(user_id=current_user.id, title=session_id, status='active')
        db.session.add(conv)
        db.session.flush()
    else:
        conv.touch_activity()

    attachment_summary = None
    if payload.get('tool_calls'):
        attachment_summary = json.dumps(payload['tool_calls'], ensure_ascii=False)[:500]
    elif payload.get('intent'):
        attachment_summary = str(payload.get('intent'))[:500]

    msg = AIMessage(
        conversation_id=conv.id,
        role=role,
        content=content[:10000],
        attachment_summary=attachment_summary,
    )
    db.session.add(msg)
    db.session.commit()
    return jsonify({'status': 'success', 'data': {'id': msg.id, 'conversation_id': conv.id, 'session_id': conv.title or str(conv.id)}})
