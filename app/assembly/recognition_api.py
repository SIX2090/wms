"""AI-R08-F01 识别、反馈与草稿确认依赖。"""

from dataclasses import dataclass
from typing import Any, Callable

from ai.documents.assistant_images import _ai_vision_try_create_draft
from ai.documents.constants import AI_DOC_TYPE_LABELS
from ai.documents.review_evidence import _ai_confirmation_actions
from ai.documents.matching import (
    _ai_confirmation_material_candidates,
    _ai_confirmation_key_items,
    _ai_learn_material_alias,
    _ai_material_match_one,
    _ai_match_extracted_items,
    _ai_match_cards,
    _ai_draft_message_from_matches,
)
from ai.documents.message_extraction import (
    _ai_extract_document_from_text,
    _ai_try_wechat_document_from_vision_json,
)
from ai.documents.ocr_fields import (
    _ai_collect_vision_ocr_text,
    _ai_extract_customer_from_text,
    _ai_item_value,
    _ai_normalize_document_extraction,
    _ai_ocr_confidence,
    _ai_ocr_number,
)
from ai.documents.pasted_table import (
    _ai_extract_document_table_from_text,
    _ai_is_excel_table_document_question,
)
from ai.documents.model_extraction import _bind_document_models
from ai.message_routing import (
    _ai_should_try_llm_document,
    _ai_should_try_general_chat,
    _ai_strip_general_chat_marker,
)
from ai.documents.review_evidence import (
    _ai_document_summary_text,
    _ai_document_generated_type,
    _ai_low_confidence_field_names,
    _ai_vision_low_confidence_items,
)
from ai.documents.recognition_jobs import _bind_recognition_jobs
from ai.documents.field_confirmations import _ai_update_document_job
from ai.documents.confirmation_session import (
    _ai_confirmation_action, _ai_mark_document_job_draft_created, _ai_store_document_confirmation,
)
from ai.documents.confirmation_payloads import (
    AI_MATCH_TYPE_LABELS,
    _ai_context_purchase_order_id,
    _ai_confirmation_payload,
    _ai_document_job_confirmation_payload,
)
from ai.documents.material_suggestions import _ai_prepare_new_material_suggestions
from ai.documents.field_confirmations import (
    _ai_check_draft_creation_gate, _ai_save_field_confirmations_from_form,
)

# AI_TASK: AI-R08-F02 确认台人工确认后生成入库/出库等单据草稿；
# inbound_business_type 承载确认台入库类型选择（其他入库/采购入库等）
from ai.documents.matching import _confirmed_material_rows
from ai.documents.confirmed_draft import _bind_confirmed_draft
from ai.documents.delivery_queries import (
    _ai_purchase_match_qty_map,
    _ai_find_purchase_order_candidates_for_matches,
    _ai_query_open_purchase_orders_for_delivery,
    _ai_query_purchase_order_by_no,
)
from ai.documents.governance_queries import (
    _ai_mg_query_materials_by_codes,
    _ai_mg_query_materials_by_name,
    _ai_mg_query_aliases,
)
from ai.documents.feedback_store import _ai_ff_save_feedback_record, _ai_ff_query_feedback_records
from ai.warehouse_workbench_queries import (
    _ai_ww_query_today_inbound_pending,
    _ai_ww_query_today_outbound_pending,
    _ai_ww_query_inventory_check_pending,
    _ai_ww_query_abnormal_stock,
    _ai_ww_query_documents_pending_confirmation,
    _ai_ww_query_failed_tasks,
    _ai_ww_query_unfinished_drafts,
)
from ai.purchase_workbench_queries import (
    _ai_pf_query_multi_order_candidates,
    _ai_pf_arrival_queue,
    _ai_pf_query_pending_arrival,
    _ai_pf_query_delayed_arrival,
    _purchase_item_short_delivery_basis,
    _purchase_item_effective_received_map,
    _ai_pf_query_short_delivery,
    _ai_pf_query_over_receive,
    _ai_pf_query_unlinked_notices,
    _ai_pf_query_supplier_followup_list,
)
from ai.sales_workbench_queries import (
    _ai_sf_query_pending_shipment,
    _ai_sf_query_overdue_shipment,
    _ai_sf_query_partial_stalled,
    _ai_sf_query_short_stock,
    _ai_sf_query_customer_urgency,
    _ai_sf_query_merge_candidates,
    _ai_sf_query_customer_followup_list,
)
from ai.ops.agent_run_store import (
    AI_AGENT_LOCK_STATUSES, AI_AGENT_HUMAN_CONFIRM_STATUSES,
    _ai_bc_acquire_lock,
    _ai_bc_release_lock,
    _ai_bc_query_lock,
    _ai_bc_save_retry_record,
    _ai_bc_query_retry_records,
    _ai_bc_save_human_confirmation,
    _ai_bc_update_human_confirmation,
    _ai_bc_query_human_confirmation,
)
from ai.ops.retention_store import (
    AI_CLEANUP_LOG_CATEGORIES,
    _ai_dr_query_expired,
    _ai_dr_resolve_system_executor_id,
    _ai_dr_save_log,
    _ai_dr_query_logs,
)
from ai.ops.retention_store import _ai_dr_delete_records
from ai.ops.quality_queries import (
    _parse_iso_cutoff,
    _ai_bq_query_samples,
    _ai_f02_query_daily_quality,
)
from ai.ops.acceptance_queries import (
    _ai_r17_acceptance_counts,
    _ai_f02_query_daily_counts,
    _ai_f02_query_rollout_info,
    _ai_f02_query_sample_lists,
    _ai_f02_query_rollback_events,
)
from ai.ops.acceptance_queries import _ai_f02_check_draft_adoption
from ai.documents.purchase_match_drafts import _ai_try_create_in_order_from_purchase_order_matches, _ai_try_create_in_order_from_context_purchase_order
from ai.documents.constants import _document_draft_capability
from ai.documents.review_evidence import _recognition_review_response
from ai.documents.extracted_draft import _bind_extracted_draft


@dataclass(frozen=True)
class RecognitionInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    _ai_capability_allowed: Any
    _ai_llm_configured: Any
    _ai_llm_model: Any


def _assemble_recognition(
    _ai_create_adjustment_draft, _ai_create_check_draft, _ai_create_in_order_draft, _ai_create_out_order_draft,
    _ai_create_transfer_draft, _model_gateway, app, current: Callable[[], RecognitionInputs],
):
    """AI-R08-F01 识别、反馈与草稿确认依赖。"""
    _ai_call_llm_document_extract, _ai_call_llm_document_vision_extract = _bind_document_models(
        _model_gateway, logger=app.logger,
    )
    _ai_record_document_job, _ai_record_document_attempt = _bind_recognition_jobs(
        _ai_llm_configured=lambda *args, **kwargs: current()._ai_llm_configured(*args, **kwargs),
        _ai_llm_model=lambda *args, **kwargs: current()._ai_llm_model(*args, **kwargs),
    )
    _ai_create_confirmed_document_draft = _bind_confirmed_draft(
        _ai_create_out_order_draft=_ai_create_out_order_draft,
        _ai_create_in_order_draft=_ai_create_in_order_draft,
        _ai_create_transfer_draft=_ai_create_transfer_draft,
        _ai_create_check_draft=_ai_create_check_draft,
        _ai_create_adjustment_draft=_ai_create_adjustment_draft,
    )
    _ai_create_draft_from_extracted = _bind_extracted_draft(
        _ai_capability_allowed=lambda *args, **kwargs: current()._ai_capability_allowed(*args, **kwargs),
        _ai_record_document_job=_ai_record_document_job,
        _ai_confirmation_action=_ai_confirmation_action,
    )

    return (
        _ai_call_llm_document_extract, _ai_call_llm_document_vision_extract, _ai_record_document_job,
        _ai_record_document_attempt, _ai_create_confirmed_document_draft, _ai_create_draft_from_extracted,
    )
