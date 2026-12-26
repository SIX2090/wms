from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from flask import current_app, has_app_context


@dataclass(frozen=True)
class AssistantEndpoints:
    """AI-C01 只绑定请求处理函数，每次调用使用当前请求的身份。"""
    check_draft: Callable
    assistant: Callable
    stream: Callable


def draft_check_response(message: str, context: dict[str, object] | None = None):
    return current_app.extensions['wms_assistant'].check_draft(message, context)


def warehouse_assistant_request(payload: dict[str, object]):
    return current_app.extensions['wms_assistant'].assistant(payload)


def chat_stream_request(payload: dict[str, object]):
    return current_app.extensions['wms_assistant'].stream(payload)


# AI_TASK: AI-C01
# 关价输出子修复 AI-C01-FIX-PRICE-20261216-001
def report_prices_visible() -> bool:
    if not has_app_context():
        return False
    visibility = current_app.extensions.get('wms_ai_prices_visible')
    return visibility() if visibility is not None else False


def business_access(capability: str = 'chat') -> bool:
    from flask_login import current_user
    from ai.ops.rollout_runtime import _ai_global_enabled

    if not current_user.is_authenticated or not _ai_global_enabled():
        return False
    if capability == 'purchase_insights':
        # 工作台与待收接口沿用采购订单列表的只读岗位，不能用更窄的聊天工具权限挡住仓管。
        view = current_app.view_functions.get('purchase_order_list')
        if current_user.role != 'admin' and current_user.role not in getattr(view, '_required_roles', ()):
            return False
    return current_app.extensions['wms_ai_rollout_allowed'](capability, current_user.role, current_user.id)
