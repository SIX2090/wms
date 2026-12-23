"""采购入库明细的来源行、退货扣减查询、显示行与 SQL 分页报表构建。金额口径复用 purchase_in_detail_report。"""
from sqlalchemy import case, func, literal
from sqlalchemy.orm import joinedload

from db import db
from models import InOrder, InOrderItem, Material, OutOrder, OutOrderItem, PurchaseOrder, PurchaseOrderItem, Supplier, Unit, User
from services.document_filters import _apply_header_or_item_contract_filters
from services.ledger_references import _report_detail_url
from services.report_filters import _document_warehouse_scope, _material_filter_clause, _supplier_filter_clause
from services.report_paging import _report_check_row_limit, _sql_order_by
from utils import STOCK_COMPARE_EPSILON

REPORT_ROW_LIMIT = 50000


def _purchase_in_detail_returned_subquery(filters):
    """按入库明细行汇总已完成的采购退货出库数量（可选按 end_date 截断）。"""
    q = db.session.query(
        OutOrderItem.source_in_order_item_id.label('in_item_id'),
        func.coalesce(func.sum(OutOrderItem.quantity), 0).label('returned_quantity'),
    ).join(OutOrder, OutOrderItem.out_order_id == OutOrder.id).filter(
        OutOrder.business_type == '采购退货出库',
        OutOrder.status == 'completed',
        OutOrderItem.source_in_order_item_id.isnot(None),
    )
    if filters and filters.get('end_date'):
        q = q.filter(OutOrder.date <= filters['end_date'])
    return q.group_by(OutOrderItem.source_in_order_item_id).subquery()


def _filtered_purchase_in_detail_query(filters, returned_subq=None):
    """采购入库明细表统一 WHERE/JOIN 口径（严格仅限采购入库单，支持全仓与单仓）。"""
    ret_subq = returned_subq if returned_subq is not None else _purchase_in_detail_returned_subquery(filters)
    query = (
        InOrderItem.query
        .join(InOrder, InOrderItem.in_order_id == InOrder.id)
        .join(Material, InOrderItem.material_id == Material.id)
        .outerjoin(Supplier, InOrder.supplier_id == Supplier.id)
        .outerjoin(User, InOrder.operator_id == User.id)
        .outerjoin(Unit, Material.unit_id == Unit.id)
        .outerjoin(PurchaseOrderItem, InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id)
        .outerjoin(
            PurchaseOrder,
            PurchaseOrder.id == func.coalesce(
                PurchaseOrderItem.purchase_order_id, InOrder.source_purchase_order_id
            ),
        )
        .outerjoin(ret_subq, ret_subq.c.in_item_id == InOrderItem.id)
        .filter(db.or_(InOrder.business_type.is_(None), InOrder.business_type.in_(('', '采购入库'))))
    )
    if not filters.get('all_warehouses'):
        warehouse_clause = _document_warehouse_scope(InOrder, filters)
        if warehouse_clause is not None:
            query = query.filter(warehouse_clause)
    if filters.get('start_date'):
        query = query.filter(InOrder.date >= filters['start_date'])
    if filters.get('end_date'):
        query = query.filter(InOrder.date <= filters['end_date'])
    if filters.get('supplier_id'):
        query = query.filter(InOrder.supplier_id == filters['supplier_id'])
    supplier_clause = _supplier_filter_clause(filters.get('supplier'))
    if supplier_clause is not None:
        query = query.filter(supplier_clause)
    if filters.get('status'):
        query = query.filter(InOrder.status == filters['status'])
    if filters.get('material_id'):
        query = query.filter(InOrderItem.material_id == filters['material_id'])
    if filters.get('batch_no'):
        query = query.filter(InOrderItem.batch_no == filters['batch_no'])
    order_no = (filters.get('order_no') or '').strip()
    if order_no:
        query = query.filter(InOrder.order_no.icontains(order_no, autoescape=True))
    source_order_no = (filters.get('source_order_no') or '').strip()
    if source_order_no:
        query = query.filter(PurchaseOrder.order_no.icontains(source_order_no, autoescape=True))
    source_mode = (filters.get('source_mode') or '').strip().lower()
    if source_mode == 'linked':
        query = query.filter(PurchaseOrder.id.isnot(None))
    elif source_mode == 'manual':
        query = query.filter(PurchaseOrder.id.is_(None))
    if filters.get('has_return'):
        query = query.filter(func.coalesce(ret_subq.c.returned_quantity, 0) > STOCK_COMPARE_EPSILON)
    material_clause = _material_filter_clause(filters.get('material_code'))
    if material_clause is not None:
        query = query.filter(material_clause)
    return _apply_header_or_item_contract_filters(
        query, InOrder, InOrderItem, 'in_order_id',
        contract_no_filter=filters.get('contract_no'),
        project_name_filter=filters.get('project_name'), item_level=True,
    )


def _purchase_in_detail_row(item, returned_qty=0, source_po_id=None, source_po_no='', *, include_prices=True):
    """采购入库明细行映射（含来源采购单链接、已退货量、净入库量与净入库金额）。"""
    from services.purchase_in_detail_report import compute_purchase_in_line_metrics
    order = item.in_order
    material = item.material
    if material is None:
        return None
    metrics = compute_purchase_in_line_metrics(
        item.quantity, item.price if include_prices else 0, item.amount if include_prices else 0, returned_qty,
    )
    return {
        'date': order.date.isoformat() if order.date else '',
        'order_no': order.order_no or '',
        'order_url': _report_detail_url('in_order_detail', order.id),
        'source_purchase_order_no': source_po_no or '',
        'source_purchase_order_url': _report_detail_url('purchase_order_detail', source_po_id) if source_po_id else '',
        'supplier': order.supplier.name if order.supplier else '',
        'warehouse': order.warehouse or '',
        'location': order.location or '',
        'contract_no': item.contract_no if item.contract_no is not None else (order.contract_no or ''),
        'project_name': item.project_name if item.project_name is not None else (order.project_name or ''),
        'material_code': material.code or '',
        'material_name': material.name or '',
        'spec': material.spec or '',
        'batch_no': item.batch_no or '',
        'expiry_date': item.expiry_date.isoformat() if item.expiry_date else '',
        'unit': material.unit.name if material.unit else '',
        'quantity': metrics['quantity'],
        'returned_quantity': metrics['returned_quantity'],
        'net_quantity': metrics['net_quantity'],
        'price': metrics['price'],
        'amount': metrics['amount'],
        'net_amount': metrics['net_amount'],
        'status': order.status or '',
        'operator': order.operator.username if order.operator else '',
        'remark': order.remark or '',
        'item_remark': item.remark or '',
    }


def _purchase_in_detail_columns():
    from services.purchase_in_detail_report import purchase_in_detail_columns

    return purchase_in_detail_columns()


def _sql_paged_purchase_in_detail_report(filters, *, row_limit=None):
    """采购入库明细表 SQL 分页 builder：返回 (columns, rows, summary, total)。"""
    from services.purchase_in_detail_report import purchase_in_summary_rows, summarize_purchase_in_unit_rows

    columns = _purchase_in_detail_columns()
    include_prices = bool(filters.get('include_prices', True))
    if not filters.get('all_warehouses') and not filters.get('warehouse_id') and not filters.get('warehouse'):
        empty_summary = summarize_purchase_in_unit_rows([], include_prices=include_prices)
        if not include_prices:
            from services.report_print_preview import visible_report_data

            columns, _ = visible_report_data(columns, [], include_prices=False)
        return columns, [], empty_summary, 0

    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    ret_subq = _purchase_in_detail_returned_subquery(filters)
    base = _filtered_purchase_in_detail_query(filters, returned_subq=ret_subq)
    ret_qty_expr = func.coalesce(ret_subq.c.returned_quantity, 0)
    raw_net_expr = InOrderItem.quantity - ret_qty_expr
    net_qty_expr = case((raw_net_expr > 0, raw_net_expr), else_=0)
    net_amt_expr = case(
        (ret_qty_expr <= STOCK_COMPARE_EPSILON, InOrderItem.amount),
        (net_qty_expr <= STOCK_COMPARE_EPSILON, 0),
        else_=net_qty_expr * InOrderItem.price,
    )

    if filters.get('_skip_summary') and filters.get('_known_total') is not None:
        total = int(filters['_known_total'])
        summary = {'count': total, 'quantity': 0, 'returned_quantity': 0, 'net_quantity': 0}
        if include_prices:
            summary['amount'] = 0
            summary['net_amount'] = 0
    else:
        unit_query = base.with_entities(
            Unit.name,
            func.count(InOrderItem.id),
            func.coalesce(func.sum(InOrderItem.quantity), 0),
            func.coalesce(func.sum(ret_qty_expr), 0),
            func.coalesce(func.sum(net_qty_expr), 0),
        ).group_by(Unit.id, Unit.name)
        if include_prices:
            # 仅退货行和保留分位尾差的历史金额按明细结算，其余在 SQL 按单位合计。
            separate_line = case(
                (ret_qty_expr > 0, InOrderItem.id),
                (InOrderItem.amount != func.round(InOrderItem.amount, 2), InOrderItem.id),
            )
            grouped = unit_query.add_columns(
                func.coalesce(func.sum(InOrderItem.amount), 0),
                func.max(InOrderItem.price),
                separate_line,
            ).group_by(separate_line).yield_per(1000)
            unit_rows = purchase_in_summary_rows(grouped)
        else:
            unit_rows = unit_query.add_columns(literal(0), literal(0))
        summary = summarize_purchase_in_unit_rows(unit_rows, include_prices=include_prices)
        total = summary['count']

    sort_map = {
        'date': InOrder.date,
        'order_no': InOrder.order_no,
        'source_purchase_order_no': func.coalesce(PurchaseOrder.order_no, ''),
        'supplier': Supplier.name,
        'warehouse': InOrder.warehouse,
        'location': InOrder.location,
        'contract_no': func.coalesce(InOrderItem.contract_no, InOrder.contract_no, ''),
        'project_name': func.coalesce(InOrderItem.project_name, InOrder.project_name, ''),
        'material_code': Material.code,
        'material_name': Material.name,
        'spec': Material.spec,
        'batch_no': InOrderItem.batch_no,
        'expiry_date': InOrderItem.expiry_date,
        'unit': Unit.name,
        'quantity': InOrderItem.quantity,
        'returned_quantity': ret_qty_expr,
        'net_quantity': net_qty_expr,
        'price': InOrderItem.price,
        'amount': InOrderItem.amount,
        'net_amount': net_amt_expr,
        'status': InOrder.status,
        'operator': User.username,
        'remark': InOrder.remark,
        'item_remark': InOrderItem.remark,
    }
    query = _sql_order_by(
        base, sort_map,
        filters.get('sort_field'), filters.get('sort_order'),
        (InOrder.date.desc(), InOrder.order_no.desc(), InOrderItem.id.desc()),
        InOrderItem.id,
    ).add_columns(ret_qty_expr, PurchaseOrder.id, PurchaseOrder.order_no).options(
        joinedload(InOrderItem.in_order).joinedload(InOrder.supplier),
        joinedload(InOrderItem.in_order).joinedload(InOrder.operator),
        joinedload(InOrderItem.material).joinedload(Material.unit),
    )
    if filters.get('export') == 'excel':
        records = _report_check_row_limit(query, limit, '采购入库明细导出').all()
    else:
        page = max(int(filters.get('page') or 1), 1)
        page_size = max(int(filters.get('page_size') or 20), 1)
        offset = (page - 1) * page_size
        records = query.offset(offset).limit(page_size).all() if offset < total else []

    rows = []
    for item, ret_qty, po_id, po_no in records:
        row = _purchase_in_detail_row(item, ret_qty, po_id, po_no or '', include_prices=include_prices)
        if row is not None:
            rows.append(row)
    if not include_prices:
        from services.report_print_preview import visible_report_data

        columns, rows = visible_report_data(columns, rows, include_prices=False)
    return columns, rows, summary, total


def _build_purchase_in_detail_report(filters, *, row_limit=None):
    columns, rows, summary, _ = _sql_paged_purchase_in_detail_report(
        dict(filters, export='excel'), row_limit=row_limit
    )
    return columns, rows, summary
