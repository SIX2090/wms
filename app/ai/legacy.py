from __future__ import annotations

from importlib import import_module
from typing import Any


def _legacy_app():
    return import_module('app')


def call_legacy_ai_function(name: str, *args, **kwargs) -> Any:
    handler = getattr(_legacy_app(), name)
    return handler(*args, **kwargs)


def draft_check_response(message: str, context: dict[str, object] | None = None):
    return call_legacy_ai_function('_ai_draft_check_response', message, context)


def warehouse_assistant_request(payload: dict[str, object]):
    return call_legacy_ai_function('_ai_handle_warehouse_assistant_request', payload)


def chat_stream_request(payload: dict[str, object]):
    return call_legacy_ai_function('_ai_handle_chat_stream_request', payload)


# AI_TASK: AI-C01
# 关价输出子修复 AI-C01-FIX-PRICE-20261216-001
def report_prices_visible() -> bool:
    return call_legacy_ai_function('_ai_report_prices_visible')


def business_access(capability: str = 'chat') -> bool:
    from flask_login import current_user
    from ai.ops.rollout_runtime import _ai_global_enabled

    if not current_user.is_authenticated or not _ai_global_enabled():
        return False
    if capability == 'purchase_insights':
        return call_legacy_ai_function('_ai_capability_allowed', capability)
    return call_legacy_ai_function('_ai_capability_allowed_by_rollout', capability,
                                   current_user.role, current_user.id)
