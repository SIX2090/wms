"""报表定义与构建器装配。绑定的代理保留入口的实时配置和替换契约。"""


def _build_report_registry(
    *,
    inventory,
    inventory_analysis,
    return_quality_analysis,
    in_detail,
    purchase_in_detail,
    supplier_reconciliation,
    customer_reconciliation,
    all_outbound_detail,
    actual_purchase_in_by_supplier,
    actual_purchase_in_by_material,
    out_detail,
    requisition_detail,
    other_out_detail,
    check,
    ledger,
    purchase_order_execution,
    supplier_purchase,
    material_purchase,
    purchase_price,
    subcontract_fee_reconciliation,
):
    """补齐两种附加报表定义并固定内存构建器的展示顺序。"""
    from services.in_out_summary_report import _build_summary_report
    from services.inventory_aging_report import _build_inventory_aging_report
    from services.inventory_turnover_report import (
        build_inventory_turnover_report,
        DEFINITION as _TURNOVER_DEFINITION,
    )
    from services.material_movement_report import (
        _build_material_movement_report,
        DEFINITION as _MATERIAL_MOVEMENT_DEFINITION,
    )
    from services.report_catalog import REPORT_DEFINITIONS
    from services.requisition_report import _build_requisition_report
    from services.requisition_variance_report import _build_requisition_variance_report
    from services.subcontract_report import _build_subcontract_report
    from services.warehouse_monthly_report import _build_warehouse_monthly_report

    REPORT_DEFINITIONS['inventory_turnover'] = _TURNOVER_DEFINITION
    REPORT_DEFINITIONS['material_movement'] = _MATERIAL_MOVEMENT_DEFINITION
    return {
        'inventory_turnover': build_inventory_turnover_report,
        'material_movement': _build_material_movement_report,
        'inventory': inventory,
        'inventory_analysis': inventory_analysis,
        'inventory_aging': _build_inventory_aging_report,
        'return_quality_analysis': return_quality_analysis,
        'in_detail': in_detail,
        'purchase_in_detail': purchase_in_detail,
        'supplier_reconciliation': supplier_reconciliation,
        'customer_reconciliation': customer_reconciliation,
        'all_outbound_detail': all_outbound_detail,
        'actual_purchase_in_by_supplier': actual_purchase_in_by_supplier,
        'actual_purchase_in_by_material': actual_purchase_in_by_material,
        'out_detail': out_detail,
        'requisition_detail': requisition_detail,
        'other_out_detail': other_out_detail,
        'summary': _build_summary_report,
        'check': check,
        'ledger': ledger,
        'warehouse_monthly': _build_warehouse_monthly_report,
        'purchase_order_execution': purchase_order_execution,
        'supplier_purchase_summary': supplier_purchase,
        'material_purchase_summary': material_purchase,
        'purchase_price_analysis': purchase_price,
        'subcontract': _build_subcontract_report,
        'subcontract_fee_reconciliation': subcontract_fee_reconciliation,
        'requisition': _build_requisition_report,
        'requisition_variance': _build_requisition_variance_report,
    }


def _build_sql_report_registry(
    *,
    in_detail,
    purchase_in_detail,
    out_detail,
    requisition_detail,
    other_out_detail,
    check,
    purchase_execution,
    inventory_analysis,
):
    """保留全量汇总和数据库分页共用的报表子集。"""
    from services.in_out_summary_report import _sql_paged_summary_report
    from services.material_movement_report import _sql_paged_material_movement_report
    from services.material_purchase_report import _sql_paged_material_purchase_report
    from services.purchase_price_analysis_report import _sql_paged_purchase_price_analysis_report
    from services.requisition_report import _sql_paged_requisition_report
    from services.subcontract_report import _sql_paged_subcontract_report
    from services.supplier_purchase_report import _sql_paged_supplier_purchase_report

    return {
        'material_movement': _sql_paged_material_movement_report,
        'in_detail': in_detail,
        'purchase_in_detail': purchase_in_detail,
        'out_detail': out_detail,
        'requisition_detail': requisition_detail,
        'other_out_detail': other_out_detail,
        'check': check,
        'purchase_order_execution': purchase_execution,
        'summary': _sql_paged_summary_report,
        'supplier_purchase_summary': _sql_paged_supplier_purchase_report,
        'material_purchase_summary': _sql_paged_material_purchase_report,
        'purchase_price_analysis': _sql_paged_purchase_price_analysis_report,
        'requisition': _sql_paged_requisition_report,
        'subcontract': _sql_paged_subcontract_report,
        'inventory_analysis': inventory_analysis,
    }
