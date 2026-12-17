"""Explicit capabilities shared by native routes, without an application import."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from flask import current_app


NATIVE_API_BINDINGS_KEY = 'wms.native_api.bindings'


@dataclass(frozen=True)
class NativeApiBindings:
    """Application policy and adapter callbacks; domain functions are imported at source."""

    ledger_row_limit: Callable[[], int]
    login_ip_rate_limit_per_minute: Callable[[], int]
    mobile_api_page_size_default: Callable[[], int]
    mobile_api_page_size_max: Callable[[], int]
    stock_compare_epsilon: Callable[[], float]
    ai_allowed_user_ids: Callable[..., Any]
    ai_call_llm_intent: Callable[..., Any]
    ai_execute_intent: Callable[..., Any]
    ai_feature_enabled: Callable[..., Any]
    ai_global_enabled: Callable[..., Any]
    ai_handle_warehouse_assistant_request: Callable[..., Any]
    ai_high_risk_denied_response: Callable[..., Any]
    ai_llm_configured: Callable[..., Any]
    ai_llm_endpoint: Callable[..., Any]
    ai_llm_headers: Callable[..., Any]
    ai_llm_model: Callable[..., Any]
    ai_llm_timeout_seconds: Callable[..., Any]
    ai_material_alias_key: Callable[..., Any]
    ai_material_match_one: Callable[..., Any]
    ai_permission_denied_text: Callable[..., Any]
    ai_rollout_mode: Callable[..., Any]
    begin_report_read: Callable[..., Any]
    collect_ledger_rows: Callable[..., Any]
    ledger_out_order_labels: Callable[..., Any]
    mobile_paginate: Callable[..., Any]
    add_login_log: Callable[..., Any]
    api_role_required: Callable[..., Any]
    csrf: object
    get_bearer_user: Callable[..., Any]
    inventory_alert_enabled: Callable[..., Any]
    mobile_api_idempotent: Callable[..., Any]
    price_dimension_enabled: Callable[..., Any]
    purchase_in_order_requires_order: Callable[..., Any]
    web_or_api_required: Callable[..., Any]
    web_or_api_role_required: Callable[..., Any]



def native_api_bindings() -> NativeApiBindings:
    return current_app.extensions[NATIVE_API_BINDINGS_KEY]
