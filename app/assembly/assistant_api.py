"""AI-C01、AI-C02、AI-R01 问答、审核与访问控制的原有接口。"""

from dataclasses import dataclass
from typing import Any, Callable

from ai.ops.rollout_runtime import _ai_record_rollout_denied_audit
from ai.capabilities import _ai_record_capability_audit, _bind_access, _bind_draft_access
from ai.documents.draft_keys import _ai_draft_business_key_from_items, _ai_draft_identity_extra

# 助手、视觉识别和物料候选工具仍通过原有名称调用。
from ai.material_lookup import _ai_material_query, _ai_query_materials_by_intent
from ai.order_lookup import _ai_order_payload, _ai_find_orders, _ai_pending_documents
from ai.analysis.inventory_answers import (
    _ai_analysis_category_summary, _ai_analysis_consumption_trend, _ai_analysis_inventory_turnover,
    _ai_analysis_low_stock_report, _ai_analysis_stock_value, _ai_analysis_supplier,
    _analysis_warehouse,
)

# AI_TASK: AI-C01
# 关价输出子修复 AI-C01-FIX-PRICE-20261216-001，验收见开发台账。
from ai.analysis.report_replies import _bind_reports
from ai.analysis.stock_reports import (
    _ai_report_mom_insights, _ai_report_page, _ai_stage4_shortage_report,
    _ai_stage4_supplier_performance_report, _resolve_optional_ai_warehouse,
)
from ai.analysis.inventory_health import (
    _ai_analyze_out_order_anomalies as _service_analyze_out_order_anomalies,
    _ai_inventory_health_report as _service_inventory_health_report,
)
from ai.analysis.stock_reports import (
    _ai_stage4_out_qty_by_material,
    _ai_stage4_days_of_supply_report,
    _ai_stage4_stocktake_variance_report,
)
from ai.analysis.task_list import _ai_pending_document_cards, _ai_pending_document_count, _ai_today_summary
from ai.daily_movements import (
    _ai_today_received_materials,
    _ai_today_issued_materials,
    _ai_supplier_deliveries,
    _ai_stock_transactions,
)
from ai.material_terms import (
    _ai_guess_keyword,
    _ai_extract_material_candidates,
    _ai_spec_matches,
)
from ai.material_lookup import _ai_find_materials_from_message, _ai_intent_material_params
from ai.documents.purchase_context import (
    _ai_context_value,
    _ai_material_from_context,
    _ai_is_purchase_order_receive_request,
    _ai_purchase_order_from_context_or_message,
)
from services.purchase_fulfillment import _locked_purchase_push_items
from services.purchase_receipt_draft import _create_in_order_from_purchase_order_core
from ai.documents.message_extraction import _ai_parse_material_lines
from ai.documents.warehouse_match import _ai_match_warehouse, _ai_extract_transfer_locations
from ai.documents.warehouse_match import _ai_default_warehouse, _ai_resolve_draft_warehouse, _ai_warehouse_error
from ai.contracts import _ai_extract_external_message_id, _ai_normalize_source_text
from ai.documents.draft_commit import _ai_commit_draft_with_idempotency

# AI-R01-FIX-20261220-001 任务回写和原单查找使用同一套模型、业务单号和详情入口。
from ai.documents.draft_references import (
    _AI_DRAFT_MODELS, _ai_dc_query_existing_drafts, _ai_document_job_url, _ai_draft_url_if_exists,
    _ai_find_completed_draft_by_external_message_id, _ai_find_same_content_draft,
    _ai_generated_document_ref,
)
from ai.documents.receipt_issue_drafts import _bind_receipt_issue_drafts
from ai.documents.stock_drafts import _bind_stock_drafts
from ai.documents.draft_review import _adjustment_kind
from ai.contracts import AI_ASSISTANT_INTENTS, _ai_normalize_intent
from ai.reply_cards import (
    _ai_json_response,
    _ai_data_source_footer,
    _ai_append_data_source,
    _ai_card,
    _ai_material_payload,
    _ai_permission_denied_text,
    _ai_permission_denied_response,
    _ai_manual_confirmation_required_text,
    _ai_high_risk_denied_response,
)
from ai.analysis.usage_help import _ai_knowledge_response
from ai.model_status import _bind_model_status
from ai.api_catalog import (
    AI_SYSTEM_API_GROUP_ORDER, _ai_system_api_catalog, _ai_system_api_catalog_response,
)
from ai.api_catalog import _ai_is_api_route, _ai_api_route_group
from ai.local_replies import _ai_clock_response, _ai_identity_response
from ai.history import _ai_question_history
from ai.question import _bind_question
from ai.analysis.usage_help import (
    _ai_material_not_found_response, _ai_stock_shortage_help_response, _ai_usage_help_response,
)
from ai.documents.assistant_inputs import _bind_document_inputs
from ai.local_skills import _bind_local_skills


@dataclass(frozen=True)
class AssistantInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    AI_LOCAL_SKILLS: Any
    _ai_allowed_user_ids: Any
    _ai_call_llm_document_extract: Any
    _ai_call_llm_intent: Any
    _ai_capability_allowed: Any
    _ai_create_draft_from_extracted: Any
    _ai_feature_enabled: Any
    _ai_global_enabled: Any
    _ai_llm_api_key: Any
    _ai_llm_configured: Any
    _ai_llm_enabled: Any
    _ai_llm_endpoint: Any
    _ai_llm_model: Any
    _ai_llm_timeout_seconds: Any
    _ai_llm_vision_enabled: Any
    _ai_record_capability_audit: Any
    _ai_record_rollout_denied_audit: Any
    _ai_rollout_mode: Any
    price_dimension_enabled: Any


def _assemble_assistant(
    AIDraftIdempotency, AIRequestIdempotency, AIRun, AIToolCall, configure_ai_draft_idempotency_service,
    configure_ai_idempotency_service, db, get_ai_draft_idempotency_service,
    current: Callable[[], AssistantInputs],
):
    """AI-C01、AI-C02、AI-R01 问答、审核与访问控制的原有接口。"""
    _ai_capability_allowed_by_rollout, _ai_capability_allowed = _bind_access(
        _ai_global_enabled=lambda: current()._ai_global_enabled(),
        _ai_feature_enabled=lambda *a, **kw: current()._ai_feature_enabled(*a, **kw),
        _ai_rollout_mode=lambda: current()._ai_rollout_mode(),
        _ai_allowed_user_ids=lambda: current()._ai_allowed_user_ids(),
        _ai_record_rollout_denied_audit=lambda *a, **kw: current()._ai_record_rollout_denied_audit(*a, **kw),
        _ai_record_capability_audit=lambda *a, **kw: current()._ai_record_capability_audit(*a, **kw),
    )
    _ai_draft_execution_allowed, _ai_document_confirm_allowed = _bind_draft_access(
        lambda capability: current()._ai_capability_allowed(capability),
    )
    _ai_idempotency = configure_ai_idempotency_service(
        db=db,
        run_model=AIRun,
        request_model=AIRequestIdempotency,
        model_name_getter=lambda: current()._ai_llm_model(),
        tool_call_model=AIToolCall,
        global_enabled=lambda: current()._ai_global_enabled(),
        capability_allowed=lambda capability, **kwargs: current()._ai_capability_allowed(capability, **kwargs),
    )
    _ai_idempotent_request = _ai_idempotency.idempotent_request
    _ai_idempotency_error = _ai_idempotency.error
    _ai_idempotency_replay = _ai_idempotency.replay
    _ai_finish_run = _ai_idempotency.finish_run
    _ai_finish_idempotent_request = _ai_idempotency.finish_request

    # AI-R01: 统一草稿幂等与审计闭环服务
    configure_ai_draft_idempotency_service(
        db=db,
        draft_model=AIDraftIdempotency,
        run_model=AIRun,
        tool_call_model=AIToolCall,
    )
    _ai_draft_idempotency = get_ai_draft_idempotency_service
    _ai_fail_idempotent_request = _ai_idempotency.fail_request
    (
        _ai_report_prices_visible, _ai_inventory_health_report, _ai_analyze_out_order_anomalies,
        _ai_stage4_slow_moving_report, _ai_stage4_deep_analysis_response,
    ) = _bind_reports(
        price_dimension_enabled=lambda: current().price_dimension_enabled(),
        _ai_capability_allowed=lambda capability: current()._ai_capability_allowed(capability),
    )
    _ai_create_out_order_draft, _ai_create_in_order_draft = _bind_receipt_issue_drafts(
        _ai_draft_execution_allowed=_ai_draft_execution_allowed,
    )
    _ai_create_transfer_draft, _ai_create_check_draft, _ai_create_adjustment_draft = _bind_stock_drafts(
        _ai_draft_execution_allowed=_ai_draft_execution_allowed,
    )
    _ai_model_status_text, _ai_vision_status_response = _bind_model_status(
        _ai_llm_configured=lambda: current()._ai_llm_configured(),
        _ai_llm_model=lambda: current()._ai_llm_model(),
        _ai_llm_api_key=lambda: current()._ai_llm_api_key(),
        _ai_llm_enabled=lambda: current()._ai_llm_enabled(),
        _ai_llm_endpoint=lambda: current()._ai_llm_endpoint(),
        _ai_llm_timeout_seconds=lambda: current()._ai_llm_timeout_seconds(),
        _ai_llm_vision_enabled=lambda: current()._ai_llm_vision_enabled(),
    )
    _ai_basic_conversation_response, _ai_understand_question = _bind_question(
        _ai_call_llm_intent=lambda message: current()._ai_call_llm_intent(message),
        _ai_llm_configured=lambda: current()._ai_llm_configured(),
        _ai_model_status_text=_ai_model_status_text,
        text_model=lambda: current()._ai_llm_model(purpose='text'),
    )
    (
        _ai_purchase_order_receive_response, _ai_excel_table_document_response,
        _ai_try_text_document_response, _ai_try_llm_document_response, _ai_alias_management_response,
    ) = _bind_document_inputs(
        _ai_capability_allowed=lambda capability: current()._ai_capability_allowed(capability),
        _ai_create_draft_from_extracted=lambda *a, **kw: current()._ai_create_draft_from_extracted(*a, **kw),
        _ai_call_llm_document_extract=lambda message: current()._ai_call_llm_document_extract(message),
    )
    _ai_skill_catalog_response, _ai_try_local_skills = _bind_local_skills(lambda: current().AI_LOCAL_SKILLS)

    return (
        _ai_capability_allowed_by_rollout, _ai_capability_allowed, _ai_draft_execution_allowed,
        _ai_document_confirm_allowed, _ai_idempotency, _ai_idempotent_request, _ai_idempotency_error,
        _ai_idempotency_replay, _ai_finish_run, _ai_finish_idempotent_request, _ai_draft_idempotency,
        _ai_fail_idempotent_request, _ai_report_prices_visible, _ai_inventory_health_report,
        _ai_analyze_out_order_anomalies, _ai_stage4_slow_moving_report, _ai_stage4_deep_analysis_response,
        _ai_create_out_order_draft, _ai_create_in_order_draft, _ai_create_transfer_draft, _ai_create_check_draft,
        _ai_create_adjustment_draft, _ai_model_status_text, _ai_vision_status_response,
        _ai_basic_conversation_response, _ai_understand_question, _ai_purchase_order_receive_response,
        _ai_excel_table_document_response, _ai_try_text_document_response, _ai_try_llm_document_response,
        _ai_alias_management_response, _ai_skill_catalog_response, _ai_try_local_skills,
    )
