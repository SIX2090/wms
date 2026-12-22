"""委外进度报表。整表与分页按相同的发料、收货和退料范围汇总。"""
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from db import db
from models import (
    InOrder, InOrderItem, Material, SubcontractIssue, SubcontractIssueItem,
    SubcontractItem, SubcontractOrder, SubcontractReceive, SubcontractReceiveItem, Supplier,
)
from services.document_print_context import _subcontract_status_label
from services.ledger_references import _report_detail_url
from services.report_columns import _subcontract_columns
from services.report_filters import (
    _document_warehouse_scope, _hide_report_prices, _material_filter_clause,
    _paginate_rows, _safe_float, _sort_rows, _supplier_filter_clause,
)
from services.report_paging import _quantity_report_page_ids


def _build_subcontract_report(filters):
    columns, rows, summary, _ = _sql_paged_subcontract_report(dict(filters, export='excel'))
    return columns, rows, summary


def _subcontract_extra_return_map(order_nos, filters, kw_clause=None):
    """按精确委外单号前缀匹配汇总已完成「委外余料退回」其他入库数量。"""
    clean_nos = {no.strip() for no in (order_nos or ()) if no and no.strip()}
    if not clean_nos:
        return {}
    query = (
        InOrderItem.query
        .join(InOrder, InOrderItem.in_order_id == InOrder.id)
        .join(Material, InOrderItem.material_id == Material.id)
        .filter(
            InOrder.business_type == '其他入库',
            InOrder.status == 'completed',
            InOrder.purpose.like('委外余料退回：原委外单 %'),
        )
    )
    if not filters.get('all_warehouses'):
        wh_clause = _document_warehouse_scope(InOrder, filters)
        if wh_clause is not None:
            query = query.filter(wh_clause)
    if filters.get('start_date'):
        query = query.filter(InOrder.date >= filters['start_date'])
    if filters.get('end_date'):
        query = query.filter(InOrder.date <= filters['end_date'])
    if kw_clause is not None:
        query = query.filter(kw_clause)
    by_order = {}
    prefix = '委外余料退回：原委外单 '
    for item in query.options(joinedload(InOrderItem.in_order)).all():
        purpose = (item.in_order.purpose or '').strip()
        if not purpose.startswith(prefix):
            continue
        rest = purpose[len(prefix):].strip()
        matched_no = rest.split()[0].split('/')[0].strip() if rest else ''
        if matched_no in clean_nos:
            by_order[matched_no] = round(by_order.get(matched_no, 0.0) + _safe_float(item.quantity), 4)
    return by_order


def _sql_paged_subcontract_report(filters):
    """委外加工报表 SQL 分页 builder（BUG-2026-09-07-018 + 阶段 B 计划/损耗/退料/加工费补齐）。

    返回 (columns, rows, summary, total)。
    """
    columns = _subcontract_columns()
    include_prices = bool(filters.get('include_prices', True))
    # AGENTS.md 报表仓库必填，无仓库不返回数据
    if not filters.get('warehouse_id') and not filters.get('warehouse'):
        cols_empty, _ = _hide_report_prices(columns, [], include_prices)
        return cols_empty, [], {'count': 0, 'quantity': 0, 'amount': 0}, 0

    kw = (filters.get('material_code') or '').strip()
    kw_clause = _material_filter_clause(kw)

    # 计划委外需求：SubcontractItem
    plan_source = db.session.query(
        SubcontractItem.subcontract_order_id.label('order_id'),
        func.coalesce(func.sum(SubcontractItem.quantity), 0).label('plan_qty'),
        func.coalesce(func.sum(SubcontractItem.returned_quantity), 0).label('order_returned_qty'),
        func.coalesce(func.sum(SubcontractItem.loss), 0).label('loss_qty'),
    ).outerjoin(Material, SubcontractItem.material_id == Material.id)
    if kw_clause is not None:
        plan_source = plan_source.filter(kw_clause)
    plan_agg = plan_source.group_by(SubcontractItem.subcontract_order_id).subquery('sc_plan')

    # 发料：SubcontractIssueItem.issue_id -> SubcontractIssue.subcontract_order_id
    issue_agg = db.session.query(
        SubcontractIssue.subcontract_order_id.label('order_id'),
        func.coalesce(func.sum(SubcontractIssueItem.quantity), 0).label('issue_qty'),
    ).select_from(SubcontractIssueItem)\
     .join(SubcontractIssue, SubcontractIssueItem.issue_id == SubcontractIssue.id)\
     .outerjoin(Material, SubcontractIssueItem.material_id == Material.id)
    if kw_clause is not None:
        issue_agg = issue_agg.filter(kw_clause)
    issue_source = issue_agg.filter(SubcontractIssue.status == 'completed')
    if filters.get('start_date'):
        issue_source = issue_source.filter(SubcontractIssue.date >= filters['start_date'])
    if filters.get('end_date'):
        issue_source = issue_source.filter(SubcontractIssue.date <= filters['end_date'])
    issue_agg = issue_source.group_by(SubcontractIssue.subcontract_order_id).subquery('sc_issue')

    # 收货：SubcontractReceiveItem.receive_id -> SubcontractReceive.subcontract_order_id
    receive_agg = db.session.query(
        SubcontractReceive.subcontract_order_id.label('order_id'),
        func.coalesce(func.sum(SubcontractReceiveItem.quantity), 0).label('receive_qty'),
        func.coalesce(func.sum(SubcontractReceiveItem.scrap_quantity), 0).label('scrap_qty'),
        func.coalesce(func.sum(SubcontractReceiveItem.amount), 0).label('fee_amount'),
    ).select_from(SubcontractReceiveItem)\
     .join(SubcontractReceive, SubcontractReceiveItem.receive_id == SubcontractReceive.id)\
     .outerjoin(Material, SubcontractReceiveItem.material_id == Material.id)
    if kw_clause is not None:
        receive_agg = receive_agg.filter(kw_clause)
    receive_source = receive_agg.filter(SubcontractReceive.status == 'completed')
    if filters.get('start_date'):
        receive_source = receive_source.filter(SubcontractReceive.date >= filters['start_date'])
    if filters.get('end_date'):
        receive_source = receive_source.filter(SubcontractReceive.date <= filters['end_date'])
    receive_agg = receive_source.group_by(SubcontractReceive.subcontract_order_id).subquery('sc_receive')

    main = db.session.query(
        SubcontractOrder.id,
        SubcontractOrder.order_no,
        SubcontractOrder.date,
        SubcontractOrder.status,
        SubcontractOrder.remark,
        Supplier.name,
        func.coalesce(plan_agg.c.plan_qty, 0).label('plan_qty'),
        func.coalesce(issue_agg.c.issue_qty, 0).label('issue_qty'),
        func.coalesce(receive_agg.c.receive_qty, 0).label('receive_qty'),
        func.coalesce(receive_agg.c.scrap_qty, 0).label('scrap_qty'),
        func.coalesce(plan_agg.c.loss_qty, 0).label('loss_qty'),
        func.coalesce(plan_agg.c.order_returned_qty, 0).label('order_returned_qty'),
        func.coalesce(receive_agg.c.fee_amount, 0).label('fee_amount'),
    ).outerjoin(plan_agg, plan_agg.c.order_id == SubcontractOrder.id)\
     .outerjoin(issue_agg, issue_agg.c.order_id == SubcontractOrder.id)\
     .outerjoin(receive_agg, receive_agg.c.order_id == SubcontractOrder.id)\
     .outerjoin(Supplier, Supplier.id == SubcontractOrder.supplier_id)
    warehouse_clause = _document_warehouse_scope(SubcontractOrder, filters)
    if warehouse_clause is not None:
        main = main.filter(warehouse_clause)
    if filters.get('start_date'):
        main = main.filter(SubcontractOrder.date >= filters['start_date'])
    if filters.get('end_date'):
        main = main.filter(SubcontractOrder.date <= filters['end_date'])
    if filters.get('supplier_id'):
        main = main.filter(SubcontractOrder.supplier_id == filters['supplier_id'])
    supplier_clause = _supplier_filter_clause(filters.get('supplier'))
    if supplier_clause is not None:
        main = main.filter(supplier_clause)
    if filters.get('status'):
        main = main.filter(SubcontractOrder.status == filters['status'])
    else:
        main = main.filter(SubcontractOrder.status != 'cancelled')
    if kw_clause is not None:
        main = main.filter(db.or_(
            issue_agg.c.order_id.isnot(None),
            receive_agg.c.order_id.isnot(None),
            SubcontractOrder.items.any(
                SubcontractItem.material.has(kw_clause)),
        ))

    total = main.count()
    if total == 0:
        cols_empty, _ = _hide_report_prices(columns, [], include_prices)
        return cols_empty, [], {'count': 0, 'quantity': 0, 'amount': 0}, 0

    plan_total, issue_total, receive_total, scrap_rec_total, loss_total, order_ret_total, fee_total = main.with_entities(
        func.coalesce(func.sum(plan_agg.c.plan_qty), 0),
        func.coalesce(func.sum(issue_agg.c.issue_qty), 0),
        func.coalesce(func.sum(receive_agg.c.receive_qty), 0),
        func.coalesce(func.sum(receive_agg.c.scrap_qty), 0),
        func.coalesce(func.sum(plan_agg.c.loss_qty), 0),
        func.coalesce(func.sum(plan_agg.c.order_returned_qty), 0),
        func.coalesce(func.sum(receive_agg.c.fee_amount), 0),
    ).first()
    selected_order_nos = [r[0] for r in main.with_entities(SubcontractOrder.order_no).all() if r[0]]
    extra_return_map = _subcontract_extra_return_map(selected_order_nos, filters, kw_clause=kw_clause)
    extra_ret_sum = sum(extra_return_map.get(no, 0.0) for no in selected_order_nos)
    summary = {
        'count': total,
        'plan_qty': round(_safe_float(plan_total), 4),
        'quantity': _safe_float(issue_total),
        'amount': _safe_float(receive_total),
        'scrap_qty': round(_safe_float(scrap_rec_total) + _safe_float(loss_total), 4),
        'returned_qty': round(_safe_float(order_ret_total) + extra_ret_sum, 4),
    }
    if include_prices:
        summary['fee_amount'] = round(_safe_float(fee_total), 2)

    from services.report_quantity_units import order_quantity_units
    selected_ids = main.with_entities(SubcontractOrder.id)
    page_ids = _quantity_report_page_ids(selected_ids, filters, SubcontractOrder)
    issued = order_quantity_units(issue_source, SubcontractIssue.subcontract_order_id,
        SubcontractIssueItem, selected_ids, page_ids, columns, 'issue_qty', summary, 'quantity')
    received = order_quantity_units(receive_source, SubcontractReceive.subcontract_order_id,
        SubcontractReceiveItem, selected_ids, page_ids, columns, 'receive_qty', summary, 'amount')

    def _to_row(item):
        (
            order_id, order_no, order_date, status_raw, remark, supplier_name,
            plan_qty, issue_qty, receive_qty, scrap_qty, loss_qty, order_returned_qty, fee_amount,
        ) = item
        row = {
            'order_no': order_no or '',
            'order_url': _report_detail_url('subcontract_detail', order_id),
            'date': order_date.strftime('%Y-%m-%d') if order_date else '',
            'supplier': supplier_name or '',
            'status': _subcontract_status_label(status_raw),
            'plan_qty': round(_safe_float(plan_qty), 4),
            'issue_qty': issued.get(order_id, '0') if issued is not None else issue_qty,
            'receive_qty': received.get(order_id, '0') if received is not None else receive_qty,
            'scrap_qty': round(_safe_float(scrap_qty) + _safe_float(loss_qty), 4),
            'returned_qty': round(max(_safe_float(order_returned_qty), 0.0) + extra_return_map.get(order_no or '', 0.0), 4),
            'fee_amount': round(_safe_float(fee_amount), 2),
            'remark': remark or '',
        }
        return row

    sort_field = (filters.get('sort_field') or '').strip()
    if sort_field:
        all_rows = [_to_row(row) for row in main.all()]
        all_rows = _sort_rows(all_rows, sort_field, filters.get('sort_order'))
        total = len(all_rows)
        summary['count'] = total
        if filters.get('export') == 'excel':
            cols_out, out_rows = _hide_report_prices(columns, all_rows, include_prices)
            return cols_out, out_rows, summary, total
        page = max(int(filters.get('page') or 1), 1)
        page_size = max(int(filters.get('page_size') or 20), 1)
        cols_out, out_rows = _hide_report_prices(columns, _paginate_rows(all_rows, page, page_size), include_prices)
        return cols_out, out_rows, summary, total

    main = main.order_by(SubcontractOrder.date.desc(), SubcontractOrder.id.desc())
    if filters.get('export') == 'excel':
        rows = [_to_row(row) for row in main.all()]
        cols_out, out_rows = _hide_report_prices(columns, rows, include_prices)
        return cols_out, out_rows, summary, total
    page = max(int(filters.get('page') or 1), 1)
    page_size = max(int(filters.get('page_size') or 20), 1)
    page_rows = main.offset((page - 1) * page_size).limit(page_size).all()
    cols_out, out_rows = _hide_report_prices(columns, [_to_row(row) for row in page_rows], include_prices)
    return cols_out, out_rows, summary, total
