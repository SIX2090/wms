"""按原有顺序装配打印、设置、报表及导入导出。"""
from routes.doc_print_excel import register_doc_print_excel_routes
from routes.system_settings import SystemSettingsActions, register_system_settings_routes
from routes.report import register_report_routes
from routes.export import register_export_routes
from routes.batch_import import register_batch_import_routes
from routes.stock_query import register_stock_query_routes
from routes.inventory_alert import register_inventory_alert_routes
from routes.label import register_label_routes
from routes.print_queue import register_print_queue_routes
from routes.print_routing import register_print_routing_routes
from routes.print_alerts import PrintAlertActions, register_print_alert_routes
from routes.print_template_editor import register_print_template_editor_routes
from routes.print_template_center import register_print_template_center_routes
from routes.pending_documents import register_pending_documents_routes
from routes.unit_supplier_import import register_unit_supplier_import_routes


def mount_reporting(
    app, *,
    models, build_report_excel_download, build_report_filters, build_report_payload,
    collect_report_export_rows, serialize_excel_value, build_report_dashboard_context,
    definitions, encrypt, encryption_error, llm_test_vision, init_confirm_phrase,
    init_business_data, share_config, share_image, share_font, share_output_dir,
):
    """单据打印、系统运行状态和模板静态资源保护均会安装钩子，不可调序。"""
    # 全模块单据 Excel 模板打印路由：/check|transfer|requisition|purchase_order|sales|
    # adjustment|subcontract(_issue|_receive)|after_sale_out/<id>/print_excel + 模板列表 JSON。
    register_doc_print_excel_routes(app)
    register_system_settings_routes(
        app,
        actions=SystemSettingsActions(
            definitions=definitions,
            encrypt=encrypt,
            encryption_error=encryption_error,
            llm_configured=models.configured,
            llm_endpoint=models.endpoint,
            llm_model=models.model,
            llm_test_vision=llm_test_vision,
            llm_call_intent=models.intent,
            init_confirm_phrase=init_confirm_phrase,
            init_business_data=init_business_data,
        ),
    )
    register_report_routes(
        app,
        _ai_call_llm_chat=models.chat,
        _ai_llm_configured=models.configured,
        _build_report_excel_download=build_report_excel_download,
        _build_report_filters=build_report_filters,
        _build_report_payload=build_report_payload,
        _collect_report_export_rows=collect_report_export_rows,
        _serialize_excel_value=serialize_excel_value,
        build_report_dashboard_context=build_report_dashboard_context,
    )
    register_export_routes(app)
    register_batch_import_routes(app)
    register_stock_query_routes(app)
    register_inventory_alert_routes(app)
    register_label_routes(app)
    register_print_queue_routes(app)
    register_print_routing_routes(app)
    # 打印告警（print_alerts）域路由：PRINT-ROUTING-F01-P7，失败/滞留/离线告警与列表页。
    register_print_alert_routes(
        app,
        actions=PrintAlertActions(
            share_config=share_config,
            share_image=share_image,
            share_font=share_font,
            share_output_dir=share_output_dir,
        ),
    )
    register_print_template_editor_routes(
        app,
        build_report_payload=build_report_payload,
    )
    register_print_template_center_routes(
        app,
        build_report_payload=build_report_payload,
    )
    register_pending_documents_routes(app)
    register_unit_supplier_import_routes(app)
