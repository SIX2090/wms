"""AI-C01、AI-C12 库存问答、建议和本地工具。"""

from dataclasses import dataclass
from typing import Any, Callable

from ai.documents.draft_review import (
    _ai_context_order_from_url,
    _ai_check_draft,
    _ai_draft_check_response,
    _ai_handle_draft_check_request,
)
from ai.analysis.discrepancy_answers import (
    _ai_exception_explain_response,
    _ai_inventory_discrepancy_response,
)
from ai.material_lookup import _materials_sharing_name

# 沿用旧提示词入口，模型与权限仍由请求侧选择。
from ai.inventory_replies import _build_stock_query_llm_prompt, movement_reply, stock_reply
from ai.inventory_answers import InventoryAnswers
from ai.stock_intent import _bind_stock_intent
from ai.analysis.task_list import _ai_exception_workbench_response
from ai.analysis.workbench_answers import _ai_agent_patrol_response
from ai.purchase_workbench_queries import (
    _ai_purchase_price_risk_cards, _ai_top_supplier_by_recent_purchase,
)
from ai.analysis.replenishment import (
    _ai_pending_request_qty_by_material, _ai_purchase_replenishment_candidates,
    _ai_purchase_replenishment_cards, _ai_replenishment_open_qty,
)
from ai.documents.purchase_prompts import _ai_create_purchase_request_draft_response
from ai.analysis.consumption import (
    _ai_warehouse_txn_filter,
    _ai_net_consumption_by_material,
    _ai_recent_inbound_material_ids,
    _ai_sales_committed_qty_by_material,
)
from ai.analysis.consumption import _ai_replenishment_out_qty_by_material
from ai.analysis.replenishment_answers import AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD
from ai.analysis.replenishment_answers import _ai_smart_replenishment_report
from assembly.assistant import bind_replenishment
from ai.analysis.replenishment_answers import _ai_replenishment_planning_response
from ai.analysis.supplier_followup import (
    _ai_supplier_from_message,
    _ai_purchase_followup_orders,
    _ai_supplier_followup_response,
)
from ai.analysis.supplier_followup import _ai_supplier_profile_response
from ai.analysis.master_data_answers import (
    _ai_duplicate_group_count,
    _ai_master_data_health_response,
    _ai_material_master_issues,
    _ai_master_data_fix_list_response,
    _ai_master_data_import_response,
)
from ai.ops.health_answers import _ai_system_health_response
from ai.ops.health_answers import _ai_system_fix_list_response
from ai.analysis.admin_answers import (
    _ai_role_label,
    _ai_user_permission_response,
    _ai_operation_audit_response,
)
from ai.analysis.suggestions import _ai_product_suggestion_response
from assembly.assistant import bind_status
from ai.analysis.suggestions import _ai_benchmark_roadmap_response
from ai.task_labels import _ai_task_priority_label
from ai.analysis.task_list import _build_task_list
from ai.analysis.suggestions import _ai_task_list_response
from ai.navigation import _ai_safe_url_for, _ai_page_navigation_catalog, _ai_page_navigation_response
from ai.analysis.workbench_answers import _ai_purchase_workbench_response
from ai.analysis.workbench_answers import _ai_sales_workbench_response
from ai.documents.purchase_prompts import _ai_delivery_note_inbound_response
from ai.local_skills import _build_local_skills
from ai.tools.query_dispatch import QueryRouter
from ai.insights import _ai_warehouse_insights_response
from assembly.assistant import bind_insights
from ai.insights import _ai_purchase_insights_response
from ai.insights import _ai_sales_insights_response
from ai.analysis.master_data_answers import _ai_master_data_insights_response
from ai.insights import _ai_admin_insights_response
from ai.orchestrator import _build_tool_dispatchers
from ai.orchestrator import _bind_registered_tools


@dataclass(frozen=True)
class QueryInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    AI_LOCAL_SKILLS: Any
    AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD: Any
    _ai_capability_allowed: Any
    _ai_degrade_local_only: Any
    _ai_fast_route_response: Any
    _ai_find_materials_from_message: Any
    _ai_flow_query_response: Any
    _ai_is_flow_query_question: Any
    _ai_is_stock_query_question: Any
    _ai_llm_model: Any
    _ai_llm_parse_stock_intent: Any
    _ai_registered_backup_files: Any
    _ai_replenishment_out_qty_by_material: Any
    _ai_smart_replenishment_report: Any
    _ai_stage4_deep_analysis_response: Any
    _ai_stock_query_response: Any
    _ai_tool_call_dispatch_response: Any
    _build_stock_query_llm_prompt: Any
    _voice_llm_chat: Any
    get_default_warehouse: Any
    get_warehouse_stock_quantities: Any
    price_dimension_enabled: Any


def _assemble_query(
    _ai_basic_conversation_response, _ai_create_draft_from_extracted, _ai_excel_table_document_response,
    _ai_purchase_order_receive_response, _ai_skill_catalog_response, _ai_stage4_deep_analysis_response,
    _ai_vision_status_response, _model_gateway, _route_models, app, current: Callable[[], QueryInputs],
):
    """AI-C01、AI-C12 库存问答、建议和本地工具。"""
    _inventory_answers = InventoryAnswers(
        parse_intent=lambda message: current()._ai_llm_parse_stock_intent(message),
        complete=lambda prompt: current()._voice_llm_chat(prompt, force_model=current()._ai_llm_model(purpose='text')),
        find_materials=lambda message, limit: current()._ai_find_materials_from_message(message, limit=limit),
        default_warehouse=lambda: current().get_default_warehouse(),
        quantities=lambda warehouse: current().get_warehouse_stock_quantities(warehouse),
        build_prompt=lambda *args, **kwargs: current()._build_stock_query_llm_prompt(*args, **kwargs),
    )
    _ai_flow_query_response = _inventory_answers._ai_flow_query_response
    _ai_llm_parse_stock_intent = _bind_stock_intent(
        _voice_llm_chat=lambda *a, **kw: current()._voice_llm_chat(*a, **kw),
        _ai_llm_model=_model_gateway.model, logger=app.logger,
    )
    _ai_stock_query_response = _inventory_answers._ai_stock_query_response

    def _ai_replenishment_report(days=30, coverage_days=30, limit=100, only_action=False, warehouse=None):
        """兼容适配层：老页面 /ai/replenishment 与 insights 卡片共用。

        AI-DEDUP-REPLENISH-001：补货报告的唯一实现在
        _ai_smart_replenishment_report（ai.analysis.replenishment，超集：多趋势/优先级/系统建议），
        此处只做委托转发，禁止再复制业务逻辑。
        """
        return current()._ai_smart_replenishment_report(
            days=days,
            coverage_days=coverage_days,
            limit=limit,
            only_action=only_action,
            warehouse=warehouse,
        )

    _ai_smart_replenishment_out_qty_by_material = _ai_net_consumption_by_material
    bind_replenishment(
        app,
        create_draft=_ai_create_draft_from_extracted,
        replenishment_threshold=lambda: current().AI_SUGGESTION_CONFIDENCE_REVIEW_THRESHOLD,
        replenishment_prices=lambda: current().price_dimension_enabled(),
        replenishment_out=lambda days, **kw: current()._ai_replenishment_out_qty_by_material(days, **kw),
    )
    bind_status(
        app,
        models=_route_models,
        local_only=lambda: current()._ai_degrade_local_only(),
        backups=lambda: current()._ai_registered_backup_files(),
        skills=lambda: current().AI_LOCAL_SKILLS,
    )
    AI_LOCAL_SKILLS = _build_local_skills(
        skill_catalog_response=_ai_skill_catalog_response,
        stage4_deep_analysis_response=_ai_stage4_deep_analysis_response,
        vision_status_response=_ai_vision_status_response,
        purchase_order_receive_response=_ai_purchase_order_receive_response,
        basic_conversation_response=_ai_basic_conversation_response,
        excel_table_document_response=_ai_excel_table_document_response,
    )
    _query_router = QueryRouter(
        allowed=lambda capability: current()._ai_capability_allowed(capability),
        is_flow=lambda message: current()._ai_is_flow_query_question(message),
        is_stock=lambda message: current()._ai_is_stock_query_question(message),
        flow=lambda message, context: current()._ai_flow_query_response(message, context),
        stock=lambda message, context: current()._ai_stock_query_response(message, context),
        analysis=lambda message, context: current()._ai_stage4_deep_analysis_response(message, context),
        complete=lambda prompt: current()._voice_llm_chat(prompt, force_model=current()._ai_llm_model(purpose='text')),
        logger=app.logger,
    )
    _ai_fast_route_response = _query_router._ai_fast_route_response
    _ai_tool_call_dispatch_response = _query_router._ai_tool_call_dispatch_response
    bind_insights(
        app,
        fast_route=lambda message, context: current()._ai_fast_route_response(message, context),
        tool_call=lambda message, context: current()._ai_tool_call_dispatch_response(message, context),
        router=_query_router,
    )
    AI_TOOL_DISPATCHERS = _build_tool_dispatchers(
        stock_query_response=_ai_stock_query_response,
        flow_query_response=_ai_flow_query_response,
    )
    _ai_dispatch_registered_tool = _bind_registered_tools(AI_TOOL_DISPATCHERS, app.logger)

    return (
        _inventory_answers, _ai_flow_query_response, _ai_llm_parse_stock_intent, _ai_stock_query_response,
        _ai_replenishment_report, _ai_smart_replenishment_out_qty_by_material, AI_LOCAL_SKILLS, _query_router,
        _ai_fast_route_response, _ai_tool_call_dispatch_response, AI_TOOL_DISPATCHERS, _ai_dispatch_registered_tool,
    )
