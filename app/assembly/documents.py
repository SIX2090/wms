"""AI-C01 / AI-R01 识别、确认、分享和反馈入口。"""


def mount_document_jobs(
    app, *,
    ai_call_llm_document_extract, ai_create_draft_from_extracted,
    ai_document_confirm_allowed, models, ai_record_document_attempt,
    ai_create_confirmed_document_draft, ai_draft_idempotency,
):
    """识别任务、物料别名、人工确认及草稿幂等服务。"""
    from ai.documents.confirmation_payloads import _ai_document_job_confirmation_payload
    from ai.documents.draft_references import (
        _ai_document_job_url,
        _ai_draft_url_if_exists,
        _ai_find_same_content_draft,
    )
    from ai.documents.message_extraction import _ai_extract_document_from_text
    from ai.documents.matching import (
        _ai_match_extracted_items,
        _ai_learn_material_alias,
        _ai_confirmation_material_candidates,
    )
    from ai.documents.field_confirmations import (
        _ai_update_document_job,
        _ai_save_field_confirmations_from_form,
    )
    from services.document_line_values import _clean_int
    from ai.documents.confirmation_session import _ai_mark_document_job_draft_created
    from ai.documents.material_suggestions import _ai_prepare_new_material_suggestions

    from routes.ai_document_jobs import register_ai_document_jobs_routes
    register_ai_document_jobs_routes(
        app,
        _ai_call_llm_document_extract=ai_call_llm_document_extract,
        _ai_create_draft_from_extracted=ai_create_draft_from_extracted,
        _ai_document_confirm_allowed=ai_document_confirm_allowed,
        _ai_document_job_confirmation_payload=_ai_document_job_confirmation_payload,
        _ai_document_job_url=_ai_document_job_url,
        _ai_extract_document_from_text=_ai_extract_document_from_text,
        _ai_llm_configured=models.configured,
        _ai_match_extracted_items=_ai_match_extracted_items,
        _ai_record_document_attempt=ai_record_document_attempt,
        _ai_update_document_job=_ai_update_document_job,
    )

    from routes.ai_material_aliases import register_ai_material_aliases_routes
    register_ai_material_aliases_routes(
        app,
        _ai_learn_material_alias=_ai_learn_material_alias,
        _clean_int=_clean_int,
    )

    from routes.ai_document_confirmation import register_ai_document_confirmation_routes
    register_ai_document_confirmation_routes(
        app,
        _ai_confirmation_material_candidates=_ai_confirmation_material_candidates,
        _ai_create_confirmed_document_draft=ai_create_confirmed_document_draft,
        _ai_document_confirm_allowed=ai_document_confirm_allowed,
        _ai_draft_idempotency=ai_draft_idempotency,
        _ai_draft_url_if_exists=_ai_draft_url_if_exists,
        _ai_find_same_content_draft=_ai_find_same_content_draft,
        _ai_mark_document_job_draft_created=_ai_mark_document_job_draft_created,
        _ai_prepare_new_material_suggestions=_ai_prepare_new_material_suggestions,
        _ai_save_field_confirmations_from_form=_ai_save_field_confirmations_from_form,
        _ai_update_document_job=_ai_update_document_job,
        _clean_int=_clean_int,
    )


def mount_sharing(
    app, *,
    build_order_share_image, build_order_share_pdf, wechat_helper_authorized,
    wechat_share_output_dir, csrf,
):
    """订单图片和 PDF 分享与微信助手使用原授权及 CSRF 策略。"""
    from services.document_share_queries import _load_share_order
    from services.wechat_transport import _wechat_helper_task_payload

    from routes.document_share import register_document_share_routes
    register_document_share_routes(
        app,
        _build_order_share_image=build_order_share_image,
        _build_order_share_pdf=build_order_share_pdf,
        _load_share_order=_load_share_order,
    )

    from routes.wechat_helper_api import register_wechat_helper_api_routes
    register_wechat_helper_api_routes(
        app,
        _wechat_helper_authorized=wechat_helper_authorized,
        _wechat_helper_task_payload=_wechat_helper_task_payload,
        _wechat_share_output_dir=wechat_share_output_dir,
        csrf=csrf,
    )


def mount_ocr(
    app, *,
    models, ai_record_document_job, csrf, web_or_api_role_required,
):
    """H5 与原生 OCR、字段反馈共用请求时模型。"""
    from ai.documents.confirmation_session import _ai_confirmation_action
    from ai.documents.draft_references import _ai_dc_query_existing_drafts
    from ai.ops.rollout_runtime import _ai_force_fallback
    from ai.documents.matching import _ai_match_extracted_items
    from ai.material_lookup import _ai_material_query
    from ai.documents.governance_queries import (
        _ai_mg_query_aliases,
        _ai_mg_query_materials_by_codes,
        _ai_mg_query_materials_by_name,
    )
    from ai.documents.delivery_queries import (
        _ai_query_open_purchase_orders_for_delivery,
        _ai_query_purchase_order_by_no,
    )
    from ai.documents.feedback_store import _ai_ff_query_feedback_records, _ai_ff_save_feedback_record
    from services.document_line_values import _clean_int

    from routes.ai_document_ocr import register_ai_document_ocr_routes
    register_ai_document_ocr_routes(
        app,
        _ai_call_llm_vision=models.call_vision,
        _ai_confirmation_action=_ai_confirmation_action,
        _ai_dc_query_existing_drafts=_ai_dc_query_existing_drafts,
        _ai_force_fallback=_ai_force_fallback,
        _ai_llm_configured=models.configured,
        _ai_llm_model=models.model,
        _ai_llm_vision_enabled=models.vision_enabled,
        _ai_match_extracted_items=_ai_match_extracted_items,
        _ai_material_query=_ai_material_query,
        _ai_mg_query_aliases=_ai_mg_query_aliases,
        _ai_mg_query_materials_by_codes=_ai_mg_query_materials_by_codes,
        _ai_mg_query_materials_by_name=_ai_mg_query_materials_by_name,
        _ai_query_open_purchase_orders_for_delivery=_ai_query_open_purchase_orders_for_delivery,
        _ai_query_purchase_order_by_no=_ai_query_purchase_order_by_no,
        _ai_record_document_job=ai_record_document_job,
        csrf=csrf,
        web_or_api_role_required=web_or_api_role_required,
    )

    from routes.ai_field_feedback import register_ai_field_feedback_routes
    register_ai_field_feedback_routes(
        app,
        _ai_ff_query_feedback_records=_ai_ff_query_feedback_records,
        _ai_ff_save_feedback_record=_ai_ff_save_feedback_record,
        _ai_llm_configured=models.configured,
        _ai_llm_model=models.model,
        _clean_int=_clean_int,
    )
