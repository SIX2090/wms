"""首页与 AI 运营视图。仅引用已初始化的查询和任务服务。"""


def mount_dashboard(
    app, *,
    build_purchase_order_todo_summary, inventory_alert_enabled, generate_order_no, models,
    ai_capability_allowed, ai_inventory_health_report, ai_replenishment_report,
    price_dimension_enabled,
):
    """首页、快捷委外、AI 库存分析及跟进任务。"""
    from services.stock_predicates import _alert_filter_warehouse, _material_low_stock_filter
    from services.warehouse_validation import validate_inventory_warehouse
    from ai.ops.dashboard_queries import _ai_ops_metrics, _ai_prelaunch_checks
    from ai.reply_cards import _ai_permission_denied_text
    from ai.analysis.stock_reports import _ai_report_page, _resolve_optional_ai_warehouse
    from ai.analysis.replenishment_answers import _ai_smart_replenishment_report
    from ai.ops.agent_tasks import _ai_agent_task_query
    from ai.agents.followup_tasks import (
        _ai_run_purchase_followup_agent,
        _ai_run_sales_followup_agent,
        _ai_run_warehouse_patrol_agent,
    )

    from routes.home_dashboard import register_home_dashboard_routes
    register_home_dashboard_routes(
        app,
        _alert_filter_warehouse=_alert_filter_warehouse,
        _material_low_stock_filter=_material_low_stock_filter,
        build_purchase_order_todo_summary=build_purchase_order_todo_summary,
        inventory_alert_enabled=inventory_alert_enabled,
    )

    from routes.subcontract_quick import register_subcontract_quick_routes
    register_subcontract_quick_routes(
        app,
        generate_order_no=generate_order_no,
        validate_inventory_warehouse=validate_inventory_warehouse,
    )

    from routes.ai_overview import register_ai_overview_routes
    register_ai_overview_routes(
        app,
        _ai_ops_metrics=_ai_ops_metrics,
        _ai_prelaunch_checks=_ai_prelaunch_checks,
    )

    from routes.ai_inventory_reports import register_ai_inventory_reports_routes
    register_ai_inventory_reports_routes(
        app,
        _ai_call_llm_chat=models.chat,
        _ai_capability_allowed=ai_capability_allowed,
        _ai_inventory_health_report=ai_inventory_health_report,
        _ai_permission_denied_text=_ai_permission_denied_text,
        _ai_replenishment_report=ai_replenishment_report,
        _ai_report_page=_ai_report_page,
        _ai_smart_replenishment_report=_ai_smart_replenishment_report,
        _resolve_optional_ai_warehouse=_resolve_optional_ai_warehouse,
        price_dimension_enabled=price_dimension_enabled,
    )

    from routes.ai_agent_tasks import register_ai_agent_tasks_routes
    register_ai_agent_tasks_routes(
        app,
        _ai_agent_task_query=_ai_agent_task_query,
        _ai_capability_allowed=ai_capability_allowed,
        _ai_run_purchase_followup_agent=_ai_run_purchase_followup_agent,
        _ai_run_sales_followup_agent=_ai_run_sales_followup_agent,
        _ai_run_warehouse_patrol_agent=_ai_run_warehouse_patrol_agent,
    )
