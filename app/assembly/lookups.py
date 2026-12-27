"""物料、工程用料采购及历史单据跳转。分别在对应服务就绪后挂载。"""


def mount_material_lookup(
    app, *,
    web_or_api_required,
):
    from services.mobile_payloads import build_material_locations_map, api_material_payload
    from services.warehouse_validation import validate_inventory_warehouse

    from routes.material_lookup import register_material_lookup_routes
    register_material_lookup_routes(
        app, web_or_api_required=web_or_api_required, build_material_locations_map=build_material_locations_map,
        api_material_payload=api_material_payload, validate_inventory_warehouse=validate_inventory_warehouse,
    )


def mount_procurement(app):
    from services.order_numbering import generate_order_no
    from services.warehouse_validation import validate_inventory_warehouse
    from routes.purchase_order import purchase_order_read_required
    from services.purchase_monitor import build_purchase_order_todo_summary, purchase_order_status_label

    from routes.project_bom_operations import register_project_bom_operations
    from routes.purchase_order_lookup import register_purchase_order_lookup_routes
    register_project_bom_operations(
        app,
        generate_order_no=generate_order_no,
        validate_inventory_warehouse=validate_inventory_warehouse,
    )
    register_purchase_order_lookup_routes(
        app,
        purchase_order_read_required=purchase_order_read_required,
        build_purchase_order_todo_summary=build_purchase_order_todo_summary,
        purchase_order_status_label=purchase_order_status_label,
    )


def mount_navigation(app):
    from services.document_watch import (
        DOCUMENT_NAVIGATION_MODULES,
        _serialize_document_nav_item,
        _document_nav_matches,
    )
    from services.report_request import OUT_LEGACY_SCAN_BUSINESS_TYPE

    from routes.document_navigation import register_document_navigation_routes
    register_document_navigation_routes(
        app, modules=DOCUMENT_NAVIGATION_MODULES, serialize_item=_serialize_document_nav_item,
        matches=_document_nav_matches, legacy_scan_type=OUT_LEGACY_SCAN_BUSINESS_TYPE,
    )
