"""单据操作与执行进度的兼容输入。"""

from services.bom_values import _bom_query_from_args, calculate_bom_cost_value
from services.template_actions import (
    _print_template_query_from_args, create_print_template, delete_print_template,
    set_default_print_template,
)
from services.incoming_links import (
    _in_order_push_history, _in_order_push_quantities, _in_order_push_source_type, _push_target_url,
    INBOUND_PUSH_TARGETS,
)
from services.in_order_completion import _active_in_order_push_lines
from services.in_order_completion import _source_has_active_push
from services.order_anomalies import _check_in_order_anomalies, _check_out_order_anomalies
from routes.material_lookup import MATERIAL_SEARCH_API_LIMIT
from assembly.lookups import mount_material_lookup
from services.warehouse_identity import _find_or_create_warehouse
from services.document_forms import (
    _build_check_batch_meta, _document_materials_json, _document_units_json, _material_line_data,
    _render_bom_form, _render_check_form, _render_requisition_form, _render_transfer_form,
)
from services.inventory_checks import (
    _apply_scan_to_batch, _create_adjustment_drafts_from_check,
    _create_adjustment_drafts_from_check_scan, _find_active_check_batch, _list_pending_check_orders,
    _void_check_scan,
)
from assembly.lookups import mount_procurement
from services.inventory_aging_report import _build_inventory_aging_report
from services.report_columns import (
    _in_detail_columns,
    _out_detail_columns,
    _summary_columns,
    _check_columns,
    _ledger_columns,
    _purchase_order_execution_columns,
    _supplier_purchase_summary_columns,
    _material_purchase_summary_columns,
    _purchase_price_analysis_columns,
    _subcontract_columns,
    _requisition_columns,
)
from services.report_catalog import (
    _get_report_definition, _serialize_excel_value, _status_label,
    REFERENCE_TYPE_LABELS, REPORT_DEFINITIONS,
    REPORT_TYPE_ORDER, STATUS_LABELS, TRANSACTION_TYPE_LABELS,
)
from services.ledger_references import (
    REPORT_REFERENCE_LINKS, _report_detail_url, _report_reference_info, ledger_reference_label,
)
from services.warehouse_monthly_report import _shift_month_start, _warehouse_monthly_columns

# 注册报表路由和旧脚本共用同一实现。
from services.report_dashboard import build_report_dashboard_context
from services.report_filters import _hide_report_prices, _parse_positive_int, _safe_float, _statement_scope_ready
from services.report_quantity_units import _apply_mixed_unit_summary
from services.report_request import (
    OUT_LEGACY_SCAN_BUSINESS_TYPE, REPORT_BUSINESS_TYPE_WHITELIST,
    _NEW_REPORT_TYPES, _OUT_DETAIL_REPORT_TYPES, _begin_report_read,
    _build_report_filters as _service_build_report_filters, _parse_date_arg,
)
from assembly.lookups import mount_navigation
