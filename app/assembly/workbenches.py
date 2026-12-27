"""按原顺序挂载三类工作台和销售核查，查询由既有领域服务负责。"""


def mount_workbenches(
    app, *,
    build_purchase_order_todo_summary, models, ai_capability_allowed,
    price_dimension_enabled, STOCK_COMPARE_EPSILON, ai_analyze_out_order_anomalies,
    ai_report_prices_visible,
):
    """仓库、采购、销售工作台与建议。查单与销售检查必须继续读取实时价格开关。"""
    from ai.purchase_workbench_queries import (
        _ai_pf_query_delayed_arrival,
        _ai_pf_query_multi_order_candidates,
        _ai_pf_query_over_receive,
        _ai_pf_query_pending_arrival,
        _ai_pf_query_short_delivery,
        _ai_pf_query_supplier_followup_list,
        _ai_pf_query_unlinked_notices,
    )
    from ai.sales_workbench_queries import (
        _ai_sf_query_customer_followup_list,
        _ai_sf_query_customer_urgency,
        _ai_sf_query_merge_candidates,
        _ai_sf_query_overdue_shipment,
        _ai_sf_query_partial_stalled,
        _ai_sf_query_pending_shipment,
        _ai_sf_query_short_stock,
    )
    from ai.warehouse_workbench_queries import (
        _ai_ww_query_abnormal_stock,
        _ai_ww_query_documents_pending_confirmation,
        _ai_ww_query_failed_tasks,
        _ai_ww_query_inventory_check_pending,
        _ai_ww_query_today_inbound_pending,
        _ai_ww_query_today_outbound_pending,
        _ai_ww_query_unfinished_drafts,
    )
    from ai.ops.page_access import _ai_page_capability_denied_response
    from ai.analysis.consumption import _ai_sales_committed_qty_by_material
    from services.document_line_values import _clean_int
    from ai.analysis.stock_reports import _resolve_optional_ai_warehouse
    from services.purchase_monitor import get_purchase_in_transit_by_material

    from routes.ai_workbenches import register_ai_workbenches_routes
    register_ai_workbenches_routes(
        app,
        _ai_pf_query_delayed_arrival=_ai_pf_query_delayed_arrival,
        _ai_pf_query_multi_order_candidates=_ai_pf_query_multi_order_candidates,
        _ai_pf_query_over_receive=_ai_pf_query_over_receive,
        _ai_pf_query_pending_arrival=_ai_pf_query_pending_arrival,
        _ai_pf_query_short_delivery=_ai_pf_query_short_delivery,
        _ai_pf_query_supplier_followup_list=_ai_pf_query_supplier_followup_list,
        _ai_pf_query_unlinked_notices=_ai_pf_query_unlinked_notices,
        _ai_sf_query_customer_followup_list=_ai_sf_query_customer_followup_list,
        _ai_sf_query_customer_urgency=_ai_sf_query_customer_urgency,
        _ai_sf_query_merge_candidates=_ai_sf_query_merge_candidates,
        _ai_sf_query_overdue_shipment=_ai_sf_query_overdue_shipment,
        _ai_sf_query_partial_stalled=_ai_sf_query_partial_stalled,
        _ai_sf_query_pending_shipment=_ai_sf_query_pending_shipment,
        _ai_sf_query_short_stock=_ai_sf_query_short_stock,
        _ai_ww_query_abnormal_stock=_ai_ww_query_abnormal_stock,
        _ai_ww_query_documents_pending_confirmation=_ai_ww_query_documents_pending_confirmation,
        _ai_ww_query_failed_tasks=_ai_ww_query_failed_tasks,
        _ai_ww_query_inventory_check_pending=_ai_ww_query_inventory_check_pending,
        _ai_ww_query_today_inbound_pending=_ai_ww_query_today_inbound_pending,
        _ai_ww_query_today_outbound_pending=_ai_ww_query_today_outbound_pending,
        _ai_ww_query_unfinished_drafts=_ai_ww_query_unfinished_drafts,
        build_purchase_order_todo_summary=build_purchase_order_todo_summary,
    )

    from routes.ai_advice import register_ai_advice_routes
    register_ai_advice_routes(
        app,
        _ai_call_llm_chat=models.chat,
        _ai_capability_allowed=ai_capability_allowed,
        _ai_page_capability_denied_response=_ai_page_capability_denied_response,
        _ai_sales_committed_qty_by_material=_ai_sales_committed_qty_by_material,
        _clean_int=_clean_int,
        _resolve_optional_ai_warehouse=_resolve_optional_ai_warehouse,
        get_purchase_in_transit_by_material=get_purchase_in_transit_by_material,
        price_dimension_enabled=price_dimension_enabled,
    )

    from routes.sales_order_lookup import register_sales_order_lookup_routes
    register_sales_order_lookup_routes(
        app,
        STOCK_COMPARE_EPSILON=STOCK_COMPARE_EPSILON,
        price_dimension_enabled=price_dimension_enabled,
    )

    from routes.ai_sales_checks import register_ai_sales_checks_routes
    register_ai_sales_checks_routes(
        app,
        _ai_analyze_out_order_anomalies=ai_analyze_out_order_anomalies,
        _ai_report_prices_visible=ai_report_prices_visible,
        price_dimension_enabled=price_dimension_enabled,
    )
