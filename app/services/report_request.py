"""报表请求参数及一致性读快照。底层查询条件仍由 report_filters 提供。"""
from datetime import datetime

from flask import request

from db import db
from models import Warehouse
from services.inventory_turnover_report import turnover_filters
from services.report_filters import _parse_positive_int
from services.report_material_category import CATEGORY_FILTER_REPORTS, parse_report_category
from services.stock_primitives import ReportFilterError


def _parse_date_arg(name):
    value = (request.args.get(name) or '').strip()
    if not value:
        return None
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except ValueError as exc:
        raise ValueError(f'{name} format is invalid') from exc

# BUG-2026-09-22-013：报表业务类型白名单与出库「领料口径」常量。
# 白名单 = 入库类型（BUG-2026-08-18-004 引入）+ 出库类型（本次补全）；
# 不在白名单内的值一律重置为空（= 不限类型），防止前端传任意值造成空结果。
REPORT_BUSINESS_TYPE_WHITELIST = (
    '采购入库', '产品入库', '其他入库', '销售退货入库',
    '领料单', '其他出库', '销售出库', '采购退货出库',
)
# 历史脏数据：手机原生端 /api/outbound 曾固定写 'Android扫码出库'。
# BUG-2026-09-10-002 已改写入 '领料单'，但存量单据仍是旧值；移动端每日报表
# （native_api.daily_report 的 TYPE_DEFS['requisition']）已将其计入领料口径。
# 该值属于**领料口径**，故不在下方排除名单内（黑名单式过滤下自动保留）。
OUT_LEGACY_SCAN_BUSINESS_TYPE = 'Android扫码出库'


def _begin_report_read():
    # sqlite3 的 SELECT 默认不启动事务，汇总、逐批明细与来源单须读取同一快照。
    connection = db.session.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN')


_PURCHASE_ORDER_REPORT_TYPES = frozenset({
    'purchase_order_execution',
    'supplier_purchase_summary',
    'material_purchase_summary',
    'purchase_price_analysis',
})


_OUT_DETAIL_REPORT_TYPES = frozenset({
    'out_detail',
    'requisition_detail',
    'other_out_detail',
})

# 子批 2/3：往来对账、出库汇总与委外/工单分析新报表。
_STATEMENT_SUPPLIER_REPORT_TYPES = frozenset({
    'supplier_reconciliation',
    'actual_purchase_in_by_supplier',
    'actual_purchase_in_by_material',
    'subcontract_fee_reconciliation',
    'return_quality_analysis',
})
_NEW_REPORT_TYPES = _STATEMENT_SUPPLIER_REPORT_TYPES | frozenset({
    'customer_reconciliation',
    'all_outbound_detail',
    'requisition_variance',
})


def _build_report_filters(require_existing_warehouse=True, report_type=None, *,
                          price_dimension_enabled, get_default_warehouse):
    if report_type in ('in_detail', 'purchase_in_detail', 'ledger', 'inventory_turnover', 'warehouse_monthly', 'material_movement', 'inventory_aging') or report_type in _OUT_DETAIL_REPORT_TYPES or report_type in _PURCHASE_ORDER_REPORT_TYPES or report_type in _NEW_REPORT_TYPES:
        _begin_report_read()
    raw_warehouse = (request.args.get('warehouse_id') or '').strip()
    if (report_type in ('in_detail', 'ledger', 'inventory', 'warehouse_monthly') or report_type in _OUT_DETAIL_REPORT_TYPES) and not raw_warehouse:
        raise ReportFilterError('请选择仓库')
    all_warehouses = bool((report_type in _PURCHASE_ORDER_REPORT_TYPES or report_type in _OUT_DETAIL_REPORT_TYPES or report_type == 'purchase_in_detail' or report_type in _NEW_REPORT_TYPES) and raw_warehouse == '0')
    warehouse_id = 0 if all_warehouses else _parse_positive_int(raw_warehouse, 0)
    if raw_warehouse and not all_warehouses and (not raw_warehouse.isdecimal() or not 0 < warehouse_id <= 2**63 - 1):
        raise ReportFilterError('仓库参数无效，请重新选择仓库')
    start_date = _parse_date_arg('start_date')
    end_date = _parse_date_arg('end_date')
    if start_date and end_date and start_date > end_date:
        raise ReportFilterError('结束日期不能早于开始日期')
    status = (request.args.get('status') or '').strip()
    if report_type in ('in_detail', 'purchase_in_detail', 'summary') or report_type in _OUT_DETAIL_REPORT_TYPES:
        if status not in ('', 'all', 'pending', 'completed'):
            raise ReportFilterError('单据状态无效，请重新选择状态')
        status = '' if status == 'all' else (status or 'completed')
    elif report_type == 'requisition' and status == 'all':
        status = ''
    elif report_type in _NEW_REPORT_TYPES:
        # 对账与汇总只统计已完成单据，草稿不参与往来结算。
        status = 'completed'
    warehouse_name = ''
    warehouse_code = ''
    if all_warehouses:
        warehouse_id = 0
        warehouse_name = ''
        warehouse_code = ''
    elif not warehouse_id:
        default_wh = get_default_warehouse()
        if default_wh:
            warehouse_id = default_wh.id
            warehouse_name = default_wh.name
            warehouse_code = default_wh.code or ''
    else:
        wh = Warehouse.query.get(warehouse_id)
        if require_existing_warehouse and wh is None:
            raise ReportFilterError('仓库不存在或已删除')
        warehouse_name = wh.name if wh else None
        warehouse_code = (wh.code or '') if wh else None
    def selection_id(name, label):
        raw = (request.args.get(name) or '').strip()
        value = _parse_positive_int(raw, 0)
        if raw and (not raw.isdecimal() or not 0 < value <= 2**63 - 1):
            raise ReportFilterError(f'{label}参数无效，请重新选择{label}')
        return value

    material_id = (selection_id('material_id', '物料') if (report_type in ('in_detail', 'ledger') or report_type in _OUT_DETAIL_REPORT_TYPES or report_type == 'purchase_in_detail' or report_type in _NEW_REPORT_TYPES)
                   else _parse_positive_int(request.args.get('material_id'), 0))
    department_id = selection_id('department_id', '领料部门') if report_type in _OUT_DETAIL_REPORT_TYPES else 0
    inbound_detail = report_type in ('in_detail', 'purchase_in_detail')
    include_prices = (
        report_type not in (
            'in_detail', 'out_detail', 'requisition_detail', 'other_out_detail', 'purchase_in_detail', 'inventory_turnover', 'warehouse_monthly',
            'summary', 'ledger', 'inventory', 'inventory_analysis', 'inventory_aging', 'purchase_order_execution', 'supplier_purchase_summary',
            'material_purchase_summary', 'requisition', 'subcontract', 'check',
            *_NEW_REPORT_TYPES,
        ) or price_dimension_enabled()
    )
    print_snapshot = (report_type == 'in_detail' or report_type in _OUT_DETAIL_REPORT_TYPES or report_type in _PURCHASE_ORDER_REPORT_TYPES or report_type == 'purchase_in_detail' or report_type == 'inventory_aging' or report_type in _NEW_REPORT_TYPES) and request.args.get('web_print') == '1'
    sort_field = (request.args.get('sort_field') or '').strip()
    if not include_prices and sort_field in ('amount', 'in_amount', 'out_amount', 'net_amount', 'price', 'received_amount', 'remaining_amount', 'avg_price',
                                             'returned_amount', 'min_price', 'untaxed_amount', 'tax_amount',
                                             'fee_amount', 'diff_amount', 'stock_value', 'return_amount',
                                             'age_0_30_amount', 'age_31_90_amount', 'age_91_180_amount', 'age_180_plus_amount'):
        sort_field = ''
    raw_business_type = (request.args.get('business_type') or '').strip()
    # BUG-2026-08-18-004：入库明细报表此前硬编码只查"采购入库"，
    # 手机端"产品入库"、网页端"其他入库"永远查不出来。改为可选筛选，
    # 空值表示全部入库类型。
    # BUG-2026-09-22-013：白名单同时放行出库类型——此前只列入库类型，
    # `business_type=采购退货出库` 这类出库值会被静默重置为空（用户连想
    # 单独看出库某类型都做不到）。入库报表只会用入库值、出库报表只会用
    # 出库值，合并白名单不会让两者串味（各自 WHERE 仍按类型等值过滤）。
    # 只有全部出库明细可以跨业务类型，领料专用报表仍沿用历史口径。
    all_out_types = report_type == 'out_detail' and raw_business_type in ('all', 'requisition')
    if not all_out_types and raw_business_type not in REPORT_BUSINESS_TYPE_WHITELIST:
        raw_business_type = ''
    if report_type == 'in_detail' and request.args.get('scope') == 'other_in':
        raw_business_type = '其他入库'
    elif report_type == 'requisition_detail':
        raw_business_type = ''
    elif report_type == 'other_out_detail':
        raw_business_type = '其他出库'
    elif report_type == 'purchase_in_detail':
        raw_business_type = '采购入库'
    raw_source_mode = (request.args.get('source_mode') or '').strip().lower()
    if raw_source_mode not in ('', 'linked', 'manual'):
        raw_source_mode = ''
    from services.reconciliation_reports import OUTBOUND_CATEGORIES
    raw_out_category = (request.args.get('out_category') or '').strip() if report_type == 'all_outbound_detail' else ''
    if raw_out_category not in OUTBOUND_CATEGORIES:
        raw_out_category = ''
    raw_return_direction = (request.args.get('return_direction') or 'all').strip().lower() if report_type == 'return_quality_analysis' else 'all'
    if raw_return_direction not in ('all', 'purchase', 'sales'):
        raw_return_direction = 'all'
    return {
        'purchase_scope': request.args.get('purchase_scope', '') if report_type == 'purchase_order_execution' else '',
        **(turnover_filters(request.args) if report_type == 'inventory_turnover' else {}),
        **({'category_id': parse_report_category(request.args)} if report_type in CATEGORY_FILTER_REPORTS else {}),
        **({
            'storage_location': (request.args.get('storage_location') or '').strip(),
            'storage_location_empty': request.args.get('storage_location_empty') == '1',
        } if report_type in ('inventory', 'warehouse_monthly', 'material_movement', 'summary') else {}),
        'start_month': (request.args.get('start_month') or '').strip(),
        'end_month': (request.args.get('end_month') or '').strip(),
        'start_date': start_date,
        'end_date': end_date,
        'warehouse_id': warehouse_id,
        'warehouse': warehouse_name,
        'warehouse_code': warehouse_code,
        'all_warehouses': all_warehouses,
        'business_type': raw_business_type,
        'contract_no': (request.args.get('contract_no') or '').strip(),
        'project_name': (request.args.get('project_name') or '').strip(),
        'material_code': (request.args.get('material_code') or '').strip(),
        **({'batch_no': (request.args.get('batch_no') or '').strip()} if inbound_detail else {}),
        **({
            'order_no': (request.args.get('order_no') or '').strip(),
            'source_order_no': (request.args.get('source_order_no') or '').strip(),
            'source_mode': raw_source_mode,
            'has_return': request.args.get('has_return', '').lower() in ('1', 'true', 'on'),
        } if report_type == 'purchase_in_detail' else {}),
        'material_id': material_id,
        'out_category': raw_out_category,
        'return_direction': raw_return_direction,
        'department_id': department_id,
        'picker': (request.args.get('picker') or '').strip(),
        'production_order': (request.args.get('production_order') or '').strip(),
        'supplier_id': (selection_id('supplier_id', '供应商') if (inbound_detail or report_type in _STATEMENT_SUPPLIER_REPORT_TYPES) else
                        _parse_positive_int(request.args.get('supplier_id'), 0)),
        'customer_id': selection_id('customer_id', '客户') if report_type in ('in_detail', 'customer_reconciliation', 'return_quality_analysis') else 0,
        'statement_review': report_type == 'customer_reconciliation' and request.args.get('statement_review') == '1',
        'contract_movements': report_type == 'customer_reconciliation' and request.args.get('statement_review') == 'period',
        'include_prices': include_prices,
        'include_stocktake_closure': report_type == 'check',
        'supplier': (request.args.get('supplier') or '').strip(),
        'customer': (request.args.get('customer') or '').strip(),
        'status': status,
        'sort_field': sort_field,
        'sort_order': 'desc' if (request.args.get('sort_order') or '').lower() == 'desc' else 'asc',
        'page': 1 if print_snapshot else _parse_positive_int(request.args.get('page'), 1),
        'page_size': 10000 if print_snapshot else min(_parse_positive_int(request.args.get('page_size'), 20), 500),
        'hide_zero': request.args.get('hide_zero', '').lower() in ('1', 'true', 'on'),
        'export': (request.args.get('export') or '').strip().lower(),
    }
