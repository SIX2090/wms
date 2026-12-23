"""委外加工费对账单只读查询与构建服务（纯汇总口径复用 operations_reports）。"""

from sqlalchemy import func
from sqlalchemy.orm import joinedload

from db import db
from models import (
    Material,
    SubcontractOrder,
    SubcontractReceive,
    SubcontractReceiveItem,
    Supplier,
)
from services.ledger_references import _report_detail_url
from services.report_filters import (
    _document_warehouse_scope,
    _hide_report_prices,
    _material_filter_clause,
    _statement_scope_ready,
    _supplier_filter_clause,
)
from services.report_paging import _report_check_row_limit
from utils import round_to_2_decimals

REPORT_ROW_LIMIT = 50000


def _subcontract_fee_rows(filters, *, row_limit=None):
    """委外加工费对账单只读行（仅已完成委外收货，支持反提交冲减与单价/金额开关）。"""
    if not _statement_scope_ready(filters):
        return []
    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    query = (
        SubcontractReceiveItem.query
        .join(SubcontractReceive, SubcontractReceiveItem.receive_id == SubcontractReceive.id)
        .outerjoin(SubcontractOrder, SubcontractReceive.subcontract_order_id == SubcontractOrder.id)
        .join(Material, SubcontractReceiveItem.material_id == Material.id)
        .outerjoin(Supplier, Supplier.id == func.coalesce(SubcontractReceive.supplier_id, SubcontractOrder.supplier_id))
        .filter(
            SubcontractReceive.status == 'completed',
            db.or_(SubcontractOrder.id.is_(None), SubcontractOrder.status != 'cancelled'),
        )
    )
    if not filters.get('all_warehouses'):
        wh_clause = _document_warehouse_scope(SubcontractReceive, filters)
        if wh_clause is not None:
            query = query.filter(wh_clause)
    if filters.get('start_date'):
        query = query.filter(SubcontractReceive.date >= filters['start_date'])
    if filters.get('end_date'):
        query = query.filter(SubcontractReceive.date <= filters['end_date'])
    if filters.get('supplier_id'):
        query = query.filter(
            func.coalesce(SubcontractReceive.supplier_id, SubcontractOrder.supplier_id) == filters['supplier_id']
        )
    sup_clause = _supplier_filter_clause(filters.get('supplier'))
    if sup_clause is not None:
        query = query.filter(sup_clause)
    if filters.get('material_id'):
        query = query.filter(SubcontractReceiveItem.material_id == filters['material_id'])
    mat_clause = _material_filter_clause(filters.get('material_code'))
    if mat_clause is not None:
        query = query.filter(mat_clause)
    items = (
        query.options(
            joinedload(SubcontractReceiveItem.receive).joinedload(SubcontractReceive.supplier),
            joinedload(SubcontractReceiveItem.receive).joinedload(SubcontractReceive.subcontract_order).joinedload(SubcontractOrder.supplier),
            joinedload(SubcontractReceiveItem.material).joinedload(Material.unit),
            joinedload(SubcontractReceiveItem.unit),
        )
        .order_by(SubcontractReceive.date.desc(), SubcontractReceive.receive_no.desc(), SubcontractReceiveItem.id.desc())
    )
    rows = []
    for item in _report_check_row_limit(items, limit, '委外加工费对账').all():
        rec = item.receive
        order = rec.subcontract_order if rec else None
        mat = item.material
        if rec is None or mat is None:
            continue
        supplier = rec.supplier or (order.supplier if order is not None else None)
        unit_name = (item.unit.name if item.unit else '') or (mat.unit.name if mat.unit else '')
        rows.append({
            'date': rec.date.isoformat() if rec.date else '',
            'receive_no': rec.receive_no or '',
            'order_url': _report_detail_url('subcontract_receive_detail_fragment', rec.id),
            'subcontract_no': order.order_no if order is not None else '',
            'subcontract_url': _report_detail_url('subcontract_detail', order.id) if order is not None else '',
            'supplier': supplier.name if supplier is not None else '',
            'warehouse': rec.warehouse or '',
            'material_code': mat.code or '',
            'material_name': mat.name or '',
            'spec': mat.spec or '',
            'unit': unit_name,
            'quantity': round_to_2_decimals(item.quantity or 0),
            'scrap_quantity': round_to_2_decimals(item.scrap_quantity or 0),
            'price': round(float(item.price or 0), 4),
            'amount': round(float(item.amount or 0), 2),
            'remark': item.remark or rec.remark or '',
        })
    return rows


def _build_subcontract_fee_reconciliation_report(filters, *, row_limit=None):
    from services.operations_reports import subcontract_fee_columns, summarize_subcontract_fee_rows

    include_prices = bool(filters.get('include_prices', True))
    rows = _subcontract_fee_rows(filters, row_limit=row_limit)
    summary = summarize_subcontract_fee_rows(rows, include_prices)
    columns, rows = _hide_report_prices(subcontract_fee_columns(), rows, include_prices)
    return columns, rows, summary
