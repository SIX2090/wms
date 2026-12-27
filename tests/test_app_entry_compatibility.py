"""从 2026.12.477 锁定的 49 个旧接口。仅测试合成对象，不执行下游业务。"""
import ast
import inspect
from unittest.mock import create_autospec

import pytest

import app as wms
from ai import read_queries


# 接口、原参数声明、可替换目标、位置实参来源和关键字实参来源。
# 参数名来自本次调用，其余名称必须在调用时从入口读取。
CONTRACTS = (
    ('backfill_empty_warehouse_documents', 'db_path: str | None=None',
     '_backfill_single_warehouse', ('db_path',), {
         'logger': 'app.logger',
         'resolve_path': '_resolve_sqlite_db_path',
     }),
    ('get_system_setting_bool', 'key, default=False',
     '_core_get_system_setting_bool', ('key', 'default'), {'_getter': 'get_system_setting'}),
    ('get_system_setting_int', 'key, default=0',
     '_core_get_system_setting_int', ('key', 'default'), {'_getter': 'get_system_setting'}),
    ('get_system_setting_float', 'key, default=0.0',
     '_core_get_system_setting_float', ('key', 'default'), {'_getter': 'get_system_setting'}),
    ('resolve_document_batch_no', 'value, previous=None',
     '_core_resolve_document_batch_no', ('value', 'previous'), {'_get_bool': 'get_system_setting_bool'}),
    ('purchase_return_requires_order', '',
     '_core_purchase_return_requires_order', (), {'_get_bool': 'get_system_setting_bool'}),
    ('_ensure_default_print_templates_unconditional', 'db_path=None',
     '_sync_default_print_templates', ('db_path',), {
         'logger': 'app.logger',
         'resolve_path': '_resolve_sqlite_db_path',
         'inbound': 'DEFAULT_IN_ORDER_HTML_TEMPLATE',
         'outbound': 'DEFAULT_OUT_ORDER_HTML_TEMPLATE',
         'ensure_excel': '_ensure_builtin_excel_template_file',
     }),
    ('_ai_rule_based_response', 'message',
     '_period_query', ('message',), {}),
    ('_ai_replenishment_report',
     'days=30, coverage_days=30, limit=100, only_action=False, warehouse=None',
     '_ai_smart_replenishment_report', (), {
         'days': 'days',
         'coverage_days': 'coverage_days',
         'limit': 'limit',
         'only_action': 'only_action',
         'warehouse': 'warehouse',
     }),
    ('_build_order_share_pdf', 'order, module_key',
     '_render_order_pdf', ('order', 'module_key'), {
         'order_labels': '_share_order_labels',
         'price_dimension_enabled': 'price_dimension_enabled',
     }),
    ('_build_order_share_image', 'order, module_key',
     '_render_order_image', ('order', 'module_key'), {
         'order_labels': '_share_order_labels',
         'price_dimension_enabled': 'price_dimension_enabled',
         '_share_image_font': '_share_image_font',
     }),
    ('_build_report_filters', 'require_existing_warehouse=True, report_type=None',
     '_service_build_report_filters', ('require_existing_warehouse', 'report_type'), {
         'price_dimension_enabled': 'price_dimension_enabled',
         'get_default_warehouse': 'get_default_warehouse',
     }),
    ('_report_export_truncation', 'report_type, written',
     '_report_export_truncation_service', ('report_type', 'written'), {
         'sql_paged_builders': 'SQL_PAGED_REPORT_BUILDERS',
     }),
    ('_collect_report_export_rows', 'report_type, filters',
     '_collect_report_export_rows_service', ('report_type', 'filters'), {
         'iter_batches_fn': '_iter_report_export_batches',
         'truncation_fn': '_report_export_truncation',
     }),
    ('_build_report_excel_download', 'report_type, filters',
     '_build_report_excel_download_service', ('report_type', 'filters'), {
         'iter_batches_fn': '_iter_report_export_batches',
         'truncation_fn': '_report_export_truncation',
         'serialize_value_fn': '_serialize_excel_value',
         'get_definition_fn': '_get_report_definition',
         'out_detail_report_types': '_OUT_DETAIL_REPORT_TYPES',
     }),
    ('_inventory_columns', '',
     '_service_inventory_columns', (), {'alert_enabled_fn': 'inventory_alert_enabled'}),
    ('_sql_paged_inventory_analysis_report',
     'filters, *, idle_only=False, idle_threshold=None, material_ids=None, aggregate=False',
     '_inventory_analysis_page', ('filters',), {
         'get_system_setting_int': 'get_system_setting_int',
         'idle_only': 'idle_only',
         'idle_threshold': 'idle_threshold',
         'material_ids': 'material_ids',
         'aggregate': 'aggregate',
     }),
    ('_collect_in_detail_rows', 'filters',
     '_service_collect_in_detail_rows', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_collect_out_detail_rows', 'filters',
     '_service_collect_out_detail_rows', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_collect_check_rows', 'filters',
     '_service_collect_check_rows', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_collect_ledger_rows', 'filters',
     '_service_collect_ledger_rows', ('filters',), {'row_limit': 'LEDGER_ROW_LIMIT'}),
    ('_collect_purchase_order_execution_rows', 'filters',
     '_service_collect_purchase_order_execution_rows', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_inventory_report', 'filters',
     '_service_build_inventory_report', ('filters',), {
         'columns_fn': '_inventory_columns',
         'collect_rows_fn': '_collect_inventory_rows',
     }),
    ('_build_in_detail_report', 'filters',
     '_service_build_in_detail_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_purchase_in_detail_report', 'filters',
     '_service_build_purchase_in_detail_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_supplier_reconciliation_report', 'filters',
     '_build_supplier_reconciliation_report_service', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_actual_purchase_in_by_supplier_report', 'filters',
     '_build_actual_purchase_in_by_supplier_report_service', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_actual_purchase_in_by_material_report', 'filters',
     '_build_actual_purchase_in_by_material_report_service', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_customer_statement_rows', 'filters',
     '_customer_statement_rows_service', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_customer_reconciliation_report', 'filters',
     '_build_customer_reconciliation_report_service', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_all_outbound_detail_report', 'filters',
     '_build_all_outbound_detail_report_service', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_out_detail_report', "filters, report_type='out_detail'",
     '_service_build_out_detail_report', ('filters',), {
         'report_type': 'report_type',
         'row_limit': 'REPORT_ROW_LIMIT',
     }),
    ('_build_requisition_detail_report', 'filters',
     '_service_build_requisition_detail_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_other_out_detail_report', 'filters',
     '_service_build_other_out_detail_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_check_report', 'filters',
     '_service_build_check_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_ledger_report', 'filters',
     '_service_build_ledger_report', ('filters',), {'collect_rows': '_collect_ledger_rows'}),
    ('_build_purchase_order_execution_report', 'filters',
     '_service_build_purchase_order_execution_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_supplier_purchase_report', 'filters',
     '_service_build_supplier_purchase_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_material_purchase_report', 'filters',
     '_service_build_material_purchase_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_purchase_price_report', 'filters',
     '_service_build_purchase_price_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_subcontract_fee_reconciliation_report', 'filters',
     '_service_build_subcontract_fee_reconciliation_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_build_return_quality_analysis_report', 'filters',
     '_service_build_return_quality_analysis_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_sql_paged_in_detail_report', 'filters',
     '_service_sql_paged_in_detail_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_sql_paged_purchase_in_detail_report', 'filters',
     '_service_sql_paged_purchase_in_detail_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_sql_paged_out_detail_report', "filters, report_type='out_detail'",
     '_service_sql_paged_out_detail_report', ('filters',), {
         'report_type': 'report_type',
         'row_limit': 'REPORT_ROW_LIMIT',
     }),
    ('_sql_paged_check_report', 'filters',
     '_service_sql_paged_check_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_sql_paged_purchase_execution_report', 'filters',
     '_service_sql_paged_purchase_execution_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_sql_paged_requisition_detail_report', 'filters',
     '_service_sql_paged_requisition_detail_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
    ('_sql_paged_other_out_detail_report', 'filters',
     '_service_sql_paged_other_out_detail_report', ('filters',), {'row_limit': 'REPORT_ROW_LIMIT'}),
)


def _parameters(signature):
    return ast.dump(ast.parse(f'def entry({signature}): pass').body[0].args)


def test_compatibility_manifest():
    assert len(CONTRACTS) == len({item[0] for item in CONTRACTS}) == 49


@pytest.mark.parametrize('mode', ['required', 'explicit', 'exception'])
@pytest.mark.parametrize('name, declaration, target, positions, keywords', CONTRACTS,
                         ids=[case[0] for case in CONTRACTS])
def test_compatibility_protocol(monkeypatch, name, declaration, target, positions, keywords, mode):
    wrapper = getattr(wms, name)
    signature = inspect.signature(wrapper)
    assert _parameters(str(signature).split(' -> ')[0][1:-1]) == _parameters(declaration)
    supplied = {
        key: object() for key, parameter in signature.parameters.items()
        if mode != 'required' or parameter.default is inspect.Parameter.empty
    }
    args = list(supplied.values()) if mode == 'required' else []
    kwargs = {} if mode == 'required' else supplied
    binding = signature.bind(*args, **kwargs)
    binding.apply_defaults()
    for symbol in (set(positions) | set(keywords.values())) - binding.arguments.keys() - {'app.logger'}:
        monkeypatch.setattr(wms, symbol, object())

    def argument(symbol):
        if symbol in binding.arguments:
            return binding.arguments[symbol]
        if symbol == 'app.logger':
            return wms.app.logger
        return getattr(wms, symbol)

    expected_args = [argument(symbol) for symbol in positions]
    expected_kwargs = {key: argument(symbol) for key, symbol in keywords.items()}
    # 旧收发查询在调用时局部导入，替换点仍是原查询模块。
    owner = read_queries if name == '_ai_rule_based_response' else wms
    real = getattr(owner, target)
    inspect.signature(real).bind(*expected_args, **expected_kwargs)
    result = object()
    failure = RuntimeError('synthetic delegation error')
    delegate = create_autospec(real, return_value=result,
                               side_effect=failure if mode == 'exception' else None)
    monkeypatch.setattr(owner, target, delegate)
    if mode == 'exception':
        with pytest.raises(RuntimeError) as error:
            wrapper(*args, **kwargs)
        assert error.value is failure
    else:
        assert wrapper(*args, **kwargs) is result
    delegate.assert_called_once()
    actual_args, actual_kwargs = delegate.call_args
    assert len(actual_args) == len(expected_args)
    assert all(actual is expected for actual, expected in zip(actual_args, expected_args))
    assert actual_kwargs.keys() == expected_kwargs.keys()
    assert all(actual_kwargs[key] is value for key, value in expected_kwargs.items())
