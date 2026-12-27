"""AI-C02 对话与意图分派的兼容输入。"""

from dataclasses import dataclass
from typing import Any, Callable

from ai.ops.monitor import _ai_percentile
from ai.ops.dashboard_queries import _ai_ops_metrics
from ai.ops.launch_acceptance import _ai_prelaunch_add_check
from ai.ops.dashboard_queries import _bind_backup_listing
from ai.ops.acceptance_queries import _launch_check_results
from ai.ops.dashboard_queries import _ai_prelaunch_checks
from ai.task_labels import _ai_agent_label_zh, _ai_agent_text_zh, _ai_doc_label_zh

# 保留反馈页校验使用的入口名称，与过滤器共用同一份标签。
from services.ai_feedback_labels import AI_FEEDBACK_ERROR_TYPE_LABELS, AI_FEEDBACK_RATING_LABELS
from ai.ops.agent_tasks import (
    _ai_add_agent_step, _ai_agent_task_query, _ai_create_agent_task, _ai_fail_agent_task,
    _ai_finish_agent_task,
)
from ai.agents.followup_tasks import (
    _ai_run_warehouse_patrol_agent, _ai_run_purchase_followup_agent, _ai_run_sales_followup_agent,
)
from ai.model_errors import public_failure as _ai_llm_error_message
from ai.documents.draft_review import _draft_intent_response
from ai.intent_dispatch import _bind_intent_dispatch
from ai.business_advice import _bind_business_advice
from ai.documents.attachments import _attachment_question
from ai.documents.vision_parsing import _vision_document_reply
from ai.assistant_actions import AssistantActions
from ai.warehouse_assistant import _bind_warehouse_assistant
from ai.documents.assistant_images import _assistant_images
from ai.history import find_entry_conversation as _ai_find_entry_conversation
from ai.history import _ai_get_history
from ai.history import record_turn as _ai_append_history
from ai.streaming import _stream_model_tokens
from ai.chat_stream import _bind_chat_stream
from ai.conversation_actions import _ai_handle_chat_clear_request


@dataclass(frozen=True)
class ConversationInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    _ai_alias_management_response: Any
    _ai_analysis_stock_value: Any
    _ai_append_history: Any
    _ai_basic_conversation_response: Any
    _ai_benchmark_roadmap_response: Any
    _ai_call_llm_chat: Any
    _ai_call_llm_document_vision_extract: Any
    _ai_call_llm_intent: Any
    _ai_call_llm_vision: Any
    _ai_capability_allowed: Any
    _ai_create_adjustment_draft: Any
    _ai_create_check_draft: Any
    _ai_create_in_order_draft: Any
    _ai_create_out_order_draft: Any
    _ai_create_purchase_request_draft_response: Any
    _ai_create_transfer_draft: Any
    _ai_delivery_note_inbound_response: Any
    _ai_dispatch_registered_tool: Any
    _ai_draft_check_response: Any
    _ai_excel_table_document_response: Any
    _ai_execute_intent: Any
    _ai_feature_enabled: Any
    _ai_global_enabled: Any
    _ai_high_risk_denied_response: Any
    _ai_intent_material_params: Any
    _ai_llm_configured: Any
    _ai_normalize_image_attachments: Any
    _ai_product_suggestion_response: Any
    _ai_should_try_business_chat: Any
    _ai_should_try_general_chat: Any
    _ai_should_try_llm_document: Any
    _ai_supplier_deliveries: Any
    _ai_try_local_skills: Any
    _ai_try_text_document_response: Any
    _ai_vision_status_response: Any
    inventory_alert_enabled: Any


def _assemble_conversation(
    _ai_agent_patrol_response, _ai_basic_conversation_response, _ai_create_draft_from_extracted,
    _ai_delivery_note_inbound_response, _ai_model_status_text, _ai_try_llm_document_response,
    _ai_try_text_document_response, _ai_understand_question, _ai_vision_try_create_draft, _model_gateway, app,
    partial, current: Callable[[], ConversationInputs],
):
    """AI-C02 对话与意图分派的兼容输入。"""
    _ai_registered_backup_files = _bind_backup_listing(app.extensions['wms_maintenance_paths'])
    app.jinja_env.filters['ai_agent_text'] = _ai_agent_text_zh
    app.jinja_env.filters['ai_agent_label'] = _ai_agent_label_zh
    app.jinja_env.filters['ai_doc_label'] = _ai_doc_label_zh
    _ai_execute_intent = _bind_intent_dispatch(
        _ai_capability_allowed=lambda capability: current()._ai_capability_allowed(capability),
        _ai_intent_material_params=lambda *a: current()._ai_intent_material_params(*a),
        _ai_supplier_deliveries=lambda *a: current()._ai_supplier_deliveries(*a),
        _ai_analysis_stock_value=lambda **kw: current()._ai_analysis_stock_value(**kw),
        _ai_model_status_text=_ai_model_status_text,
        inventory_alert_enabled=lambda: current().inventory_alert_enabled(),
        _ai_create_in_order_draft=lambda message: current()._ai_create_in_order_draft(message),
        _ai_create_out_order_draft=lambda message: current()._ai_create_out_order_draft(message),
        _ai_create_check_draft=lambda message: current()._ai_create_check_draft(message),
        _ai_create_adjustment_draft=lambda message: current()._ai_create_adjustment_draft(message),
        _ai_create_transfer_draft=lambda message: current()._ai_create_transfer_draft(message),
        _ai_agent_patrol_response=_ai_agent_patrol_response,
        _ai_delivery_note_inbound_response=_ai_delivery_note_inbound_response,
    )
    _ai_should_try_business_chat = _bind_business_advice(
        _ai_llm_configured=lambda *args, **kwargs: current()._ai_llm_configured(*args, **kwargs),
    )
    _assistant_actions = AssistantActions(
        check_draft=lambda *a: current()._ai_draft_check_response(*a),
        vision_status=lambda *a: current()._ai_vision_status_response(*a),
        delivery_note=lambda *a: current()._ai_delivery_note_inbound_response(*a),
        excel=lambda *a: current()._ai_excel_table_document_response(*a),
        purchase_draft=lambda *a: current()._ai_create_purchase_request_draft_response(*a),
        suggestion=lambda *a: current()._ai_product_suggestion_response(*a),
        roadmap=lambda *a: current()._ai_benchmark_roadmap_response(*a),
        dispatch=lambda *a: current()._ai_dispatch_registered_tool(*a),
        aliases=lambda message: current()._ai_alias_management_response(message),
    )
    _ai_handle_warehouse_assistant_request = _bind_warehouse_assistant(
        _assistant_actions,
        _ai_global_enabled=lambda: current()._ai_global_enabled(),
        _assistant_images=partial(
            _assistant_images,
            _ai_feature_enabled=lambda *a: current()._ai_feature_enabled(*a),
            _ai_call_llm_document_vision_extract=lambda *a: current()._ai_call_llm_document_vision_extract(*a),
            _ai_create_draft_from_extracted=_ai_create_draft_from_extracted,
            _ai_append_history=lambda *a: current()._ai_append_history(*a),
            _ai_call_llm_vision=lambda *a, **kw: current()._ai_call_llm_vision(*a, **kw),
            _ai_llm_timeout_seconds=_model_gateway.timeout,
            _ai_vision_try_create_draft=_ai_vision_try_create_draft,
            _ai_llm_vision_enabled=_model_gateway.vision_enabled,
        ),
        _ai_understand_question=_ai_understand_question,
        _ai_append_history=lambda *a: current()._ai_append_history(*a),
        _ai_execute_intent=lambda *a: current()._ai_execute_intent(*a),
        _ai_basic_conversation_response=_ai_basic_conversation_response,
        _ai_should_try_business_chat=_ai_should_try_business_chat,
        _ai_try_text_document_response=_ai_try_text_document_response,
        _ai_try_llm_document_response=_ai_try_llm_document_response,
        _ai_call_llm_intent=lambda *a: current()._ai_call_llm_intent(*a),
        _ai_call_llm_chat=lambda *a: current()._ai_call_llm_chat(*a),
        _ai_normalize_image_attachments=lambda raw: current()._ai_normalize_image_attachments(raw),
    )
    _ai_handle_chat_stream_request = _bind_chat_stream(
        _assistant_actions, _model_gateway,
        _ai_global_enabled=lambda: current()._ai_global_enabled(),
        _ai_high_risk_denied_response=lambda message: current()._ai_high_risk_denied_response(message),
        _ai_understand_question=_ai_understand_question,
        _ai_execute_intent=lambda *a: current()._ai_execute_intent(*a),
        _ai_append_history=lambda *a: current()._ai_append_history(*a),
        _ai_basic_conversation_response=lambda message: current()._ai_basic_conversation_response(message),
        _ai_try_text_document_response=lambda *a: current()._ai_try_text_document_response(*a),
        _ai_try_llm_document_response=_ai_try_llm_document_response,
        _ai_try_local_skills=lambda *a: current()._ai_try_local_skills(*a),
        _ai_should_try_llm_document=lambda message: current()._ai_should_try_llm_document(message),
        _ai_should_try_general_chat=lambda message: current()._ai_should_try_general_chat(message),
        _ai_should_try_business_chat=lambda message: current()._ai_should_try_business_chat(message),
    )

    return (
        _ai_registered_backup_files, _ai_execute_intent, _ai_should_try_business_chat, _assistant_actions,
        _ai_handle_warehouse_assistant_request, _ai_handle_chat_stream_request,
    )
