"""库存、销售、采购与生产。保留 register-on-app 的 endpoint 和旧链接。"""
from routes.opening_stock import register_opening_stock_routes
from routes.label_barcode import register_label_barcode_routes
from routes.after_sale_out import register_after_sale_out_routes
from routes.transfer import register_transfer_routes
from routes.sales import register_sales_routes
from routes.sales_quote import register_sales_quote_routes
from routes.sales_return import register_sales_return_routes
from routes.requisition import register_requisition_routes
from routes.out_order import register_out_order_routes
from routes.in_order import register_in_order_routes
from routes.options_api import register_options_routes
from routes.subcontract import register_subcontract_routes
from routes.bom import register_bom_routes
from routes.work_order import register_work_order_routes
from routes.material_control import register_material_control_routes
from routes.mrp import register_mrp_routes
from routes.work_order_demand import register_work_order_demand_routes
from routes.check import register_check_routes
from routes.purchase_order import register_purchase_order_routes
from routes.purchase_request import register_purchase_request_routes
from routes.adjustment import register_adjustment_routes


def mount_sales(app):
    """期初、条码、调拨、销售和领料先于订单助手。"""
    register_opening_stock_routes(app)
    register_label_barcode_routes(app)
    register_after_sale_out_routes(app)
    register_transfer_routes(app)
    register_sales_routes(app)
    register_sales_quote_routes(app)
    register_sales_return_routes(app)
    register_requisition_routes(app)


def mount_operations(
    app, *,
    models, share_completed_receipt,
):
    """订单 AI 在出库前就绪。入库分享只在业务完成后触发。"""
    app.extensions['wms_order_ai_configured'] = lambda: models.configured()
    app.extensions['wms_order_ai_chat'] = lambda prompt: models.chat(prompt)
    register_out_order_routes(app)
    app.extensions['wms_share_completed_receipt'] = share_completed_receipt
    register_in_order_routes(
        app,
        _ai_call_llm_chat=models.chat,
        _ai_llm_configured=models.configured,
    )
    # AI-WMS-FILTER-001: universal keyword-match option source
    register_options_routes(app)
    register_subcontract_routes(app)
    register_bom_routes(app)
    register_work_order_routes(app)
    register_material_control_routes(app)
    register_mrp_routes(app)
    register_work_order_demand_routes(app)
    register_check_routes(app)
    register_purchase_order_routes(app)
    register_purchase_request_routes(app)
    register_adjustment_routes(app)
