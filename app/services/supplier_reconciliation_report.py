"""供应商往来对账单与实际采购入库汇总只读查询服务（纯计算口径复用 reconciliation_reports）。"""

from sqlalchemy.orm import joinedload

from models import (
    InOrder,
    InOrderItem,
    Material,
    OutOrder,
    OutOrderItem,
    PurchaseOrder,
    Supplier,
)
from services.ledger_references import _report_detail_url
from services.purchase_in_detail_query import _filtered_purchase_in_detail_query
from services.report_filters import (
    _document_warehouse_scope,
    _hide_report_prices,
    _keyword_tokens,
    _material_filter_clause,
    _statement_scope_ready,
    _supplier_matches,
)
from services.report_paging import _report_check_row_limit

REPORT_ROW_LIMIT = 50000


def _purchase_statement_lines(filters, *, row_limit=None):
    """已完成采购入库（正向）与已完成采购退货出库（红字）的统一明细行（数量/金额为正数）。"""
    from services.reconciliation_reports import STATEMENT_LINE_IN, STATEMENT_LINE_RETURN

    if not _statement_scope_ready(filters):
        return []
    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    in_query = (
        _filtered_purchase_in_detail_query(dict(filters, status='completed'))
        .add_columns(PurchaseOrder.id, PurchaseOrder.order_no)
        .options(
            joinedload(InOrderItem.in_order).joinedload(InOrder.supplier),
            joinedload(InOrderItem.material).joinedload(Material.unit),
        )
        .order_by(InOrder.date.asc(), InOrder.order_no.asc(), InOrderItem.id.asc())
    )
    lines = []
    for item, po_id, po_no in _report_check_row_limit(in_query, limit, '采购对账入库').all():
        order, material = item.in_order, item.material
        if material is None:
            continue
        lines.append({
            'line_kind': STATEMENT_LINE_IN,
            'type_label': '采购入库',
            'date': order.date.isoformat() if order.date else '',
            'order_no': order.order_no or '',
            'order_url': _report_detail_url('in_order_detail', order.id),
            'source_order_no': po_no or '',
            'source_order_url': _report_detail_url('purchase_order_detail', po_id) if po_id else '',
            'supplier': order.supplier.name if order.supplier else '',
            'warehouse': order.warehouse or '',
            'material_code': material.code or '',
            'material_name': material.name or '',
            'spec': material.spec or '',
            'unit': material.unit.name if material.unit else '',
            'quantity': float(item.quantity or 0),
            'price': float(item.price or 0),
            'amount': float(item.amount or 0),
            'remark': item.remark or order.remark or '',
        })

    ret_query = (
        OutOrderItem.query
        .join(OutOrder, OutOrderItem.out_order_id == OutOrder.id)
        .join(Material, OutOrderItem.material_id == Material.id)
        .filter(OutOrder.business_type == '采购退货出库', OutOrder.status == 'completed')
    )
    if not filters.get('all_warehouses'):
        warehouse_clause = _document_warehouse_scope(OutOrder, filters)
        if warehouse_clause is not None:
            ret_query = ret_query.filter(warehouse_clause)
    if filters.get('start_date'):
        ret_query = ret_query.filter(OutOrder.date >= filters['start_date'])
    if filters.get('end_date'):
        ret_query = ret_query.filter(OutOrder.date <= filters['end_date'])
    if filters.get('material_id'):
        ret_query = ret_query.filter(OutOrderItem.material_id == filters['material_id'])
    material_clause = _material_filter_clause(filters.get('material_code'))
    if material_clause is not None:
        ret_query = ret_query.filter(material_clause)
    ret_query = ret_query.options(
        joinedload(OutOrderItem.out_order).joinedload(OutOrder.supplier),
        joinedload(OutOrderItem.out_order).joinedload(OutOrder.source_in_order).joinedload(InOrder.source_purchase_order),
        joinedload(OutOrderItem.material).joinedload(Material.unit),
    ).order_by(OutOrder.date.asc(), OutOrder.order_no.asc(), OutOrderItem.id.asc())
    suppliers_by_name = None
    for item in _report_check_row_limit(ret_query, limit, '采购对账退货').all():
        order, material = item.out_order, item.material
        if material is None:
            continue
        source_in = order.source_in_order
        supplier = order.supplier or (source_in.supplier if source_in is not None else None)
        if supplier is None:
            if suppliers_by_name is None:
                suppliers_by_name = {(s.name or '').strip(): s for s in Supplier.query.all()}
            supplier = suppliers_by_name.get((order.customer or '').strip())
        if filters.get('supplier_id') and (supplier is None or supplier.id != filters['supplier_id']):
            continue
        if filters.get('supplier'):
            if supplier is not None:
                if not _supplier_matches(supplier, filters['supplier']):
                    continue
            else:
                haystack = (order.customer or '').lower()
                if not all(tok.lower() in haystack for tok in _keyword_tokens(filters['supplier'])):
                    continue
        po = source_in.source_purchase_order if source_in is not None else None
        lines.append({
            'line_kind': STATEMENT_LINE_RETURN,
            'type_label': '采购退货',
            'date': order.date.isoformat() if order.date else '',
            'order_no': order.order_no or '',
            'order_url': _report_detail_url('out_order_detail', order.id),
            'source_order_no': po.order_no if po is not None else '',
            'source_order_url': _report_detail_url('purchase_order_detail', po.id) if po is not None else '',
            'supplier': supplier.name if supplier is not None else (order.customer or ''),
            'warehouse': order.warehouse or '',
            'material_code': material.code or '',
            'material_name': material.name or '',
            'spec': material.spec or '',
            'unit': material.unit.name if material.unit else '',
            'quantity': float(item.quantity or 0),
            'price': float(item.price or 0),
            'amount': float(item.amount or 0),
            'remark': item.remark or order.remark or '',
        })
    lines.sort(key=lambda line: (line['supplier'], line['date'], line['order_no']))
    return lines


def _build_supplier_reconciliation_report(filters, *, row_limit=None):
    from services.reconciliation_reports import (
        signed_statement_line,
        summarize_statement_rows,
        supplier_statement_columns,
    )

    include_prices = bool(filters.get('include_prices', True))
    rows = []
    for line in _purchase_statement_lines(filters, row_limit=row_limit):
        quantity, amount = signed_statement_line(line['line_kind'], line['quantity'], line['amount'])
        rows.append(dict(line, party=line['supplier'], quantity=quantity, amount=amount))
    summary = summarize_statement_rows(rows, include_prices)
    columns, rows = _hide_report_prices(supplier_statement_columns(), rows, include_prices)
    return columns, rows, summary


def _build_actual_purchase_in_report(filters, group_by, *, row_limit=None):
    from services.reconciliation_reports import (
        actual_purchase_in_columns,
        aggregate_actual_purchase_in,
        summarize_actual_purchase_rows,
    )

    include_prices = bool(filters.get('include_prices', True))
    rows = aggregate_actual_purchase_in(_purchase_statement_lines(filters, row_limit=row_limit), group_by)
    summary = summarize_actual_purchase_rows(rows, include_prices)
    columns, rows = _hide_report_prices(actual_purchase_in_columns(group_by), rows, include_prices)
    return columns, rows, summary


def _build_actual_purchase_in_by_supplier_report(filters, *, row_limit=None):
    return _build_actual_purchase_in_report(filters, 'supplier', row_limit=row_limit)


def _build_actual_purchase_in_by_material_report(filters, *, row_limit=None):
    return _build_actual_purchase_in_report(filters, 'material', row_limit=row_limit)
