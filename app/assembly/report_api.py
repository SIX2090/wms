"""报表分页、汇总、台账、导出各自的服务实现。"""

from dataclasses import dataclass
from typing import Any, Callable

from services.out_detail_report import (
    OUT_NON_REQUISITION_BUSINESS_TYPES,
    _OUT_DETAIL_SORT_MAP,
    _build_other_out_detail_report as _service_build_other_out_detail_report,
    _build_out_detail_report as _service_build_out_detail_report,
    _build_requisition_detail_report as _service_build_requisition_detail_report,
    _collect_out_detail_rows as _service_collect_out_detail_rows,
    _filtered_out_detail_query,
    _out_detail_party_expression,
    _out_detail_row,
    _sql_paged_other_out_detail_report as _service_sql_paged_other_out_detail_report,
    _sql_paged_out_detail_report as _service_sql_paged_out_detail_report,
    _sql_paged_requisition_detail_report as _service_sql_paged_requisition_detail_report,
)
from services.report_filters import (
    _customer_like_clause, _document_warehouse_scope, _keyword_tokens,
    _material_filter_clause, _material_matches, _scope_statement_query,
    _supplier_filter_clause, _supplier_matches, _within_date_range,
)
from services.report_export_batches import (
    _bind_export_batches,
    _collect_report_export_rows as _collect_report_export_rows_service,
    _iter_report_export_batches as _iter_report_export_batches_service,
    _report_export_truncation as _report_export_truncation_service,
)
from services.report_excel_download import (
    _build_report_excel_download as _build_report_excel_download_service,
)
from services.report_filters import _paginate_rows, _sort_rows, sort_report_rows
from services.inventory_report_rows import (
    _build_inventory_report as _service_build_inventory_report,
    _collect_inventory_rows,
    _inventory_columns as _service_inventory_columns,
)

# 出库方向类型口径（与 _is_inbound_transaction 同源，SQL 侧复刻）
from services.stock_consumption import NON_CONSUMPTION_REVERSAL_TYPES as _REVERSAL_TXN_TYPES
from services.inventory_analysis_report import (
    INVENTORY_ANALYSIS_IDLE_DAYS_DEFAULT,
    _abc_classes,
    _inventory_analysis_page,
    _inventory_stock_status,
    _last_outbound_dates,
)
from services.inventory_analysis_report import _bind_analysis_builder
from services.in_detail_report import (
    _IN_DETAIL_SORT_MAP,
    _build_in_detail_report as _service_build_in_detail_report,
    _collect_in_detail_rows as _service_collect_in_detail_rows,
    _filtered_in_detail_query,
    _in_detail_row,
    _sql_paged_in_detail_report as _service_sql_paged_in_detail_report,
)
from services.stocktake_report_rows import (
    _CHECK_SORT_MAP,
    _adjustment_status_label,
    _build_check_report as _service_build_check_report,
    _check_adjustment_lookup,
    _check_row,
    _collect_check_rows as _service_collect_check_rows,
    _filtered_check_query,
    _independent_check_scan_rows,
    _sql_paged_check_report as _service_sql_paged_check_report,
)
from services.ledger_references import (
    _ledger_contract_no_map, _ledger_document_date_getters, _ledger_document_date_map,
    _ledger_out_order_labels,
)
from services.stock_warehouse_backfill import _bind_backfill_probe, backfill_stock_txn_warehouse_id
from services.report_filters import _warehouse_scoped_txn_condition
from services.report_paging import LEDGER_ROW_LIMIT, REPORT_ROW_LIMIT, REPORT_EXPORT_BATCH_SIZE
from services.report_paging import (
    _report_check_row_limit,
    _warn_report_row_limit,
    _sql_order_by,
)
from services.ledger_report import (
    _build_ledger_report as _service_build_ledger_report,
    _collect_ledger_rows as _service_collect_ledger_rows,
)
from services.purchase_execution import _purchase_order_item_query
from services.purchase_execution import _purchase_completed_receipts_subquery
from services.purchase_order_execution_report import (
    _PURCHASE_EXECUTION_SORT_MAP,
    _build_material_purchase_report as _service_build_material_purchase_report,
    _build_purchase_order_execution_report as _service_build_purchase_order_execution_report,
    _build_purchase_price_report as _service_build_purchase_price_report,
    _build_purchase_summary_row,
    _build_supplier_purchase_report as _service_build_supplier_purchase_report,
    _collect_purchase_order_execution_rows as _service_collect_purchase_order_execution_rows,
    _purchase_commitment_posted,
    _purchase_execution_row,
    _sql_paged_purchase_execution_report as _service_sql_paged_purchase_execution_report,
)
from services.supplier_reconciliation_report import (
    _build_actual_purchase_in_by_material_report as _build_actual_purchase_in_by_material_report_service,
    _build_actual_purchase_in_by_supplier_report as _build_actual_purchase_in_by_supplier_report_service,
    _build_supplier_reconciliation_report as _build_supplier_reconciliation_report_service,
)
from services.customer_reconciliation_report import (
    _append_customer_statement_row,
    _build_customer_reconciliation_report as _build_customer_reconciliation_report_service,
    _customer_statement_rows as _customer_statement_rows_service,
)
from services.all_outbound_report import (
    _append_all_outbound_row,
    _build_all_outbound_detail_report as _build_all_outbound_detail_report_service,
)
from services.in_out_summary_report import (
    _build_summary_report,
    _sql_paged_summary_report,
)
from services.warehouse_monthly_report import _month_start

# 保留原模块级名称，兼容按月迭代和历史流水方向判断入口。
from services.stock_predicates import _is_inbound_transaction
from services.warehouse_monthly_report import (
    WAREHOUSE_MONTHLY_PRICED_REFERENCE_TYPES, _iter_month_starts, _month_end, _monthly_txn_price_map,
)
from services.warehouse_monthly_report import _build_warehouse_monthly_report
from services.subcontract_report import (
    _build_subcontract_report,
    _sql_paged_subcontract_report,
)
from services.subcontract_fee_report import (
    _build_subcontract_fee_reconciliation_report as _service_build_subcontract_fee_reconciliation_report,
)
from services.requisition_variance_report import _build_requisition_variance_report
from services.requisition_report import (
    _build_requisition_report,
    _sql_paged_requisition_report,
)
from services.return_quality_report import (
    _build_return_quality_analysis_report as _service_build_return_quality_analysis_report,
)
from services.report_material_category import CATEGORY_FILTER_REPORTS, parse_report_category, report_category_clause
from services.inventory_turnover_report import (DEFINITION as _TURNOVER_DEFINITION,
                                                build_inventory_turnover_report, turnover_filters)
from services.material_movement_report import (DEFINITION as _MATERIAL_MOVEMENT_DEFINITION,
                                               _build_material_movement_report,
                                               _sql_paged_material_movement_report)
from services.report_registry import _build_report_registry

# BUG-2026-09-07-004：明细类报表 SQL 分页下沉。
# 原路径每次查询/翻页/排序都全量物化（最多 REPORT_ROW_LIMIT 行）再内存切片，
# 数据量大时每次翻页都重算全量；且汇总卡片与列表共享同一份截断数据（超限时失真）。
# SQL 路径：count/聚合/排序/分页全部在数据库层完成——翻页只取当页数据，
# 汇总基于筛选后全集（R2：汇总 = 明细全集），total 为真实总数不再截断；
# 导出仍受 REPORT_ROW_LIMIT 保护并沿用 BUG-2026-09-07-003 截断提示。
from services.report_detail_summary import _detail_unit_summary
from services.purchase_in_detail_query import (
    _build_purchase_in_detail_report as _service_build_purchase_in_detail_report,
    _filtered_purchase_in_detail_query,
    _purchase_in_detail_columns,
    _purchase_in_detail_returned_subquery,
    _purchase_in_detail_row,
    _sql_paged_purchase_in_detail_report as _service_sql_paged_purchase_in_detail_report,
)
from services.supplier_purchase_report import _sql_paged_supplier_purchase_report
from services.material_purchase_report import _sql_paged_material_purchase_report
from services.purchase_price_analysis_report import _sql_paged_purchase_price_analysis_report
from services.report_registry import _build_sql_report_registry
from services.report_payload import _build_report_payload as _report_payload


@dataclass(frozen=True)
class ReportInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    LEDGER_ROW_LIMIT: Any
    REPORT_BUILDERS: Any
    REPORT_EXPORT_BATCH_SIZE: Any
    REPORT_ROW_LIMIT: Any
    SQL_PAGED_REPORT_BUILDERS: Any
    _OUT_DETAIL_REPORT_TYPES: Any
    _build_actual_purchase_in_by_material_report_service: Any
    _build_actual_purchase_in_by_supplier_report_service: Any
    _build_all_outbound_detail_report_service: Any
    _build_customer_reconciliation_report_service: Any
    _build_report_excel_download_service: Any
    _build_supplier_reconciliation_report_service: Any
    _collect_inventory_rows: Any
    _collect_ledger_rows: Any
    _collect_report_export_rows_service: Any
    _customer_statement_rows_service: Any
    _get_report_definition: Any
    _inventory_analysis_page: Any
    _inventory_columns: Any
    _iter_report_export_batches: Any
    _report_export_truncation: Any
    _report_export_truncation_service: Any
    _report_payload: Any
    _serialize_excel_value: Any
    _service_build_check_report: Any
    _service_build_in_detail_report: Any
    _service_build_inventory_report: Any
    _service_build_ledger_report: Any
    _service_build_material_purchase_report: Any
    _service_build_other_out_detail_report: Any
    _service_build_out_detail_report: Any
    _service_build_purchase_in_detail_report: Any
    _service_build_purchase_order_execution_report: Any
    _service_build_purchase_price_report: Any
    _service_build_report_filters: Any
    _service_build_requisition_detail_report: Any
    _service_build_return_quality_analysis_report: Any
    _service_build_subcontract_fee_reconciliation_report: Any
    _service_build_supplier_purchase_report: Any
    _service_collect_check_rows: Any
    _service_collect_in_detail_rows: Any
    _service_collect_ledger_rows: Any
    _service_collect_out_detail_rows: Any
    _service_collect_purchase_order_execution_rows: Any
    _service_inventory_columns: Any
    _service_sql_paged_check_report: Any
    _service_sql_paged_in_detail_report: Any
    _service_sql_paged_other_out_detail_report: Any
    _service_sql_paged_out_detail_report: Any
    _service_sql_paged_purchase_execution_report: Any
    _service_sql_paged_purchase_in_detail_report: Any
    _service_sql_paged_requisition_detail_report: Any
    _sql_paged_inventory_analysis_report: Any
    get_default_warehouse: Any
    get_system_setting_int: Any
    inventory_alert_enabled: Any
    price_dimension_enabled: Any
    sort_report_rows: Any


def _assemble_report(
    OutOrder, app, current: Callable[[], ReportInputs],
):
    """报表分页、汇总、台账、导出各自的服务实现。"""

    # 看板、AI 环比与单据列表共用模型的历史类型判定。
    _ordinary_requisition_clause = OutOrder.requisition_filter

    def _build_report_filters(require_existing_warehouse=True, report_type=None):
        # 查询、导出、打印共用入口。请求期读取开关，保留调用方对价格策略的替换。
        return current()._service_build_report_filters(
            require_existing_warehouse, report_type, price_dimension_enabled=current().price_dimension_enabled,
            get_default_warehouse=current().get_default_warehouse,
        )

    _iter_report_export_batches = _bind_export_batches(
        _iter_report_export_batches_service, sql_builders=lambda: current().SQL_PAGED_REPORT_BUILDERS,
        builders=lambda: current().REPORT_BUILDERS, batch_size=lambda: current().REPORT_EXPORT_BATCH_SIZE,
        sort_rows=lambda *a: current().sort_report_rows(*a),
    )

    def _report_export_truncation(report_type, written):
        return current()._report_export_truncation_service(
            report_type,
            written,
            sql_paged_builders=current().SQL_PAGED_REPORT_BUILDERS,
        )


    def _collect_report_export_rows(report_type, filters):
        return current()._collect_report_export_rows_service(
            report_type,
            filters,
            iter_batches_fn=current()._iter_report_export_batches,
            truncation_fn=current()._report_export_truncation,
        )


    def _build_report_excel_download(report_type, filters):
        return current()._build_report_excel_download_service(
            report_type,
            filters,
            iter_batches_fn=current()._iter_report_export_batches,
            truncation_fn=current()._report_export_truncation,
            serialize_value_fn=current()._serialize_excel_value,
            get_definition_fn=current()._get_report_definition,
            out_detail_report_types=current()._OUT_DETAIL_REPORT_TYPES,
        )


    def _inventory_columns():
        return current()._service_inventory_columns(alert_enabled_fn=current().inventory_alert_enabled)


    def _sql_paged_inventory_analysis_report(filters, *, idle_only=False, idle_threshold=None,
                                             material_ids=None, aggregate=False):
        """保留报表注册和 AI 查询签名，在调用时传入应用设置读取器。"""
        return current()._inventory_analysis_page(
            filters, get_system_setting_int=current().get_system_setting_int, idle_only=idle_only,
            idle_threshold=idle_threshold, material_ids=material_ids, aggregate=aggregate,
        )

    _build_inventory_analysis_report = _bind_analysis_builder(
        lambda filters: current()._sql_paged_inventory_analysis_report(filters),
    )

    def _collect_in_detail_rows(filters):
        return current()._service_collect_in_detail_rows(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _collect_out_detail_rows(filters):
        return current()._service_collect_out_detail_rows(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _collect_check_rows(filters):
        return current()._service_collect_check_rows(filters, row_limit=current().REPORT_ROW_LIMIT)

    _stock_txn_backfill_ready = _bind_backfill_probe(app)

    def _collect_ledger_rows(filters):
        # 移动端、网页和导出共用调用时的上限，允许测试切换小样本阈值。
        return current()._service_collect_ledger_rows(filters, row_limit=current().LEDGER_ROW_LIMIT)


    def _collect_purchase_order_execution_rows(filters):
        return current()._service_collect_purchase_order_execution_rows(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_inventory_report(filters):
        return current()._service_build_inventory_report(
            filters,
            columns_fn=current()._inventory_columns,
            collect_rows_fn=current()._collect_inventory_rows,
        )


    def _build_in_detail_report(filters):
        return current()._service_build_in_detail_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_purchase_in_detail_report(filters):
        return current()._service_build_purchase_in_detail_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_supplier_reconciliation_report(filters):
        return current()._build_supplier_reconciliation_report_service(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_actual_purchase_in_by_supplier_report(filters):
        return current()._build_actual_purchase_in_by_supplier_report_service(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_actual_purchase_in_by_material_report(filters):
        return current()._build_actual_purchase_in_by_material_report_service(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _customer_statement_rows(filters):
        return current()._customer_statement_rows_service(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_customer_reconciliation_report(filters):
        return current()._build_customer_reconciliation_report_service(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_all_outbound_detail_report(filters):
        return current()._build_all_outbound_detail_report_service(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_out_detail_report(filters, report_type='out_detail'):
        return current()._service_build_out_detail_report(
            filters, report_type=report_type, row_limit=current().REPORT_ROW_LIMIT
        )


    def _build_requisition_detail_report(filters):
        return current()._service_build_requisition_detail_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_other_out_detail_report(filters):
        return current()._service_build_other_out_detail_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_check_report(filters):
        return current()._service_build_check_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_ledger_report(filters):
        # 报表注册表保留单参数协议，运行时解析与原生端相同的流水读取入口。
        return current()._service_build_ledger_report(filters, collect_rows=current()._collect_ledger_rows)


    def _build_purchase_order_execution_report(filters):
        return current()._service_build_purchase_order_execution_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_supplier_purchase_report(filters):
        return current()._service_build_supplier_purchase_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_material_purchase_report(filters):
        return current()._service_build_material_purchase_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_purchase_price_report(filters):
        return current()._service_build_purchase_price_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_subcontract_fee_reconciliation_report(filters):
        return current()._service_build_subcontract_fee_reconciliation_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _build_return_quality_analysis_report(filters):
        return current()._service_build_return_quality_analysis_report(filters, row_limit=current().REPORT_ROW_LIMIT)

    REPORT_BUILDERS = _build_report_registry(
        inventory=_build_inventory_report,
        inventory_analysis=_build_inventory_analysis_report,
        return_quality_analysis=_build_return_quality_analysis_report,
        in_detail=_build_in_detail_report,
        purchase_in_detail=_build_purchase_in_detail_report,
        supplier_reconciliation=_build_supplier_reconciliation_report,
        customer_reconciliation=_build_customer_reconciliation_report,
        all_outbound_detail=_build_all_outbound_detail_report,
        actual_purchase_in_by_supplier=_build_actual_purchase_in_by_supplier_report,
        actual_purchase_in_by_material=_build_actual_purchase_in_by_material_report,
        out_detail=_build_out_detail_report,
        requisition_detail=_build_requisition_detail_report,
        other_out_detail=_build_other_out_detail_report,
        check=_build_check_report,
        ledger=_build_ledger_report,
        purchase_order_execution=_build_purchase_order_execution_report,
        supplier_purchase=_build_supplier_purchase_report,
        material_purchase=_build_material_purchase_report,
        purchase_price=_build_purchase_price_report,
        subcontract_fee_reconciliation=_build_subcontract_fee_reconciliation_report,
    )

    def _sql_paged_in_detail_report(filters):
        return current()._service_sql_paged_in_detail_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _sql_paged_purchase_in_detail_report(filters):
        return current()._service_sql_paged_purchase_in_detail_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _sql_paged_out_detail_report(filters, report_type='out_detail'):
        return current()._service_sql_paged_out_detail_report(
            filters, report_type=report_type, row_limit=current().REPORT_ROW_LIMIT
        )


    def _sql_paged_check_report(filters):
        return current()._service_sql_paged_check_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _sql_paged_purchase_execution_report(filters):
        return current()._service_sql_paged_purchase_execution_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _sql_paged_requisition_detail_report(filters):
        return current()._service_sql_paged_requisition_detail_report(filters, row_limit=current().REPORT_ROW_LIMIT)


    def _sql_paged_other_out_detail_report(filters):
        return current()._service_sql_paged_other_out_detail_report(filters, row_limit=current().REPORT_ROW_LIMIT)

    SQL_PAGED_REPORT_BUILDERS = _build_sql_report_registry(
        in_detail=_sql_paged_in_detail_report,
        purchase_in_detail=_sql_paged_purchase_in_detail_report,
        out_detail=_sql_paged_out_detail_report,
        requisition_detail=_sql_paged_requisition_detail_report,
        other_out_detail=_sql_paged_other_out_detail_report,
        check=_sql_paged_check_report,
        purchase_execution=_sql_paged_purchase_execution_report,
        inventory_analysis=_sql_paged_inventory_analysis_report,
    )

    def _build_report_payload(report_type, filters):
        return current()._report_payload(report_type, filters, report_builders=current().REPORT_BUILDERS,
                               sql_builders=current().SQL_PAGED_REPORT_BUILDERS)


    return (
        _ordinary_requisition_clause, _build_report_filters, _iter_report_export_batches, _report_export_truncation,
        _collect_report_export_rows, _build_report_excel_download, _inventory_columns,
        _sql_paged_inventory_analysis_report, _build_inventory_analysis_report, _collect_in_detail_rows,
        _collect_out_detail_rows, _collect_check_rows, _stock_txn_backfill_ready, _collect_ledger_rows,
        _collect_purchase_order_execution_rows, _build_inventory_report, _build_in_detail_report,
        _build_purchase_in_detail_report, _build_supplier_reconciliation_report,
        _build_actual_purchase_in_by_supplier_report, _build_actual_purchase_in_by_material_report,
        _customer_statement_rows, _build_customer_reconciliation_report, _build_all_outbound_detail_report,
        _build_out_detail_report, _build_requisition_detail_report, _build_other_out_detail_report,
        _build_check_report, _build_ledger_report, _build_purchase_order_execution_report,
        _build_supplier_purchase_report, _build_material_purchase_report, _build_purchase_price_report,
        _build_subcontract_fee_reconciliation_report, _build_return_quality_analysis_report, REPORT_BUILDERS,
        _sql_paged_in_detail_report, _sql_paged_purchase_in_detail_report, _sql_paged_out_detail_report,
        _sql_paged_check_report, _sql_paged_purchase_execution_report, _sql_paged_requisition_detail_report,
        _sql_paged_other_out_detail_report, SQL_PAGED_REPORT_BUILDERS, _build_report_payload,
    )
