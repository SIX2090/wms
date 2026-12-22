"""工单领料报表。分页与整表导出共用领料、工单退料分摊和价格权限口径。"""
from sqlalchemy import func

from db import db
from models import (
    BOM, InOrder, InOrderItem, Material, ProductionRequisition,
    ProductionRequisitionItem, User, WorkOrder,
)
from services.ledger_references import _report_detail_url
from services.report_catalog import STATUS_LABELS
from services.report_columns import _requisition_columns
from services.report_filters import (
    _document_warehouse_scope, _hide_report_prices, _material_filter_clause,
    _paginate_rows, _safe_float, _sort_rows,
)
from services.report_paging import _quantity_report_page_ids
from services.requisition_variance_report import _requisition_return_map


def _build_requisition_report(filters):
    columns, rows, summary, _ = _sql_paged_requisition_report(dict(filters, export='excel'))
    return columns, rows, summary


def _work_order_return_totals_by_wo_id(work_order_ids, filters, kw_clause=None):
    """按关联生产工单 ID 聚合已完成「工单直推生产退料」总数量（排除已归属具体领料单的退料）。"""
    clean_ids = {int(wid) for wid in (work_order_ids or ()) if wid}
    if not clean_ids:
        return {}
    query = (
        db.session.query(
            InOrder.source_work_order_id,
            func.coalesce(func.sum(InOrderItem.quantity), 0),
        )
        .join(InOrder, InOrderItem.in_order_id == InOrder.id)
        .join(Material, InOrderItem.material_id == Material.id)
        .filter(
            InOrder.status == 'completed',
            InOrder.source_work_order_id.in_(clean_ids),
            InOrder.work_order_in_kind == 'production_return',
            db.or_(InOrder.purpose.is_(None), ~InOrder.purpose.like('生产退料：原领料单 %')),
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
    if filters.get('material_id'):
        query = query.filter(InOrderItem.material_id == filters['material_id'])
    if kw_clause is not None:
        query = query.filter(kw_clause)
    return {
        int(wo_id): round(_safe_float(ret_qty), 4)
        for wo_id, ret_qty in query.group_by(InOrder.source_work_order_id).all()
        if wo_id
    }


def _sql_paged_requisition_report(filters):
    """工单领料报表 SQL 分页 builder（BUG-2026-09-07-017 + 阶段 B 生产退料冲减增强）。

    返回 (columns, rows, summary, total)。
    """
    columns = _requisition_columns()
    include_prices = bool(filters.get('include_prices', True))
    # AGENTS.md 报表仓库必填，无仓库不返回数据
    if not filters.get('warehouse_id') and not filters.get('warehouse'):
        columns, empty_rows = _hide_report_prices(columns, [], include_prices)
        empty_summary = {'count': 0, 'quantity': 0}
        if include_prices:
            empty_summary['amount'] = 0
        return columns, empty_rows, empty_summary, 0

    kw = (filters.get('material_code') or '').strip()
    kw_clause = _material_filter_clause(kw)

    # 命中明细行聚合（关键词时仅物料命中行；无关键词时全部明细，含物料缺失行按 0 计金额）
    item_agg = db.session.query(
        ProductionRequisitionItem.requisition_id.label('requisition_id'),
        func.coalesce(func.sum(ProductionRequisitionItem.quantity), 0).label('row_quantity'),
        func.coalesce(
            func.sum(ProductionRequisitionItem.quantity * func.coalesce(Material.price, 0)),
            0,
        ).label('row_amount'),
    ).outerjoin(Material, ProductionRequisitionItem.material_id == Material.id)
    if kw_clause is not None:
        item_agg = item_agg.filter(kw_clause)
    unit_source = item_agg
    item_agg = item_agg.group_by(ProductionRequisitionItem.requisition_id).subquery('req_agg')

    main = db.session.query(
        ProductionRequisition.id,
        ProductionRequisition.req_no,
        ProductionRequisition.date,
        ProductionRequisition.production_order,
        ProductionRequisition.picker,
        ProductionRequisition.status,
        ProductionRequisition.remark,
        func.coalesce(item_agg.c.row_quantity, 0).label('row_quantity'),
        func.coalesce(item_agg.c.row_amount, 0).label('row_amount'),
        BOM.bom_no,
        User.username,
        ProductionRequisition.work_order_id,
        WorkOrder.work_order_no,
    ).outerjoin(item_agg, item_agg.c.requisition_id == ProductionRequisition.id) \
     .outerjoin(BOM, BOM.id == ProductionRequisition.bom_id) \
     .outerjoin(User, User.id == ProductionRequisition.operator_id) \
     .outerjoin(WorkOrder, WorkOrder.id == ProductionRequisition.work_order_id)
    warehouse_clause = _document_warehouse_scope(ProductionRequisition, filters)
    if warehouse_clause is not None:
        main = main.filter(warehouse_clause)
    if filters.get('start_date'):
        main = main.filter(ProductionRequisition.date >= filters['start_date'])
    if filters.get('end_date'):
        main = main.filter(ProductionRequisition.date <= filters['end_date'])
    if filters.get('status'):
        main = main.filter(ProductionRequisition.status == filters['status'])
    po_kw = (filters.get('production_order') or '').strip()
    if po_kw:
        main = main.filter(
            db.or_(
                ProductionRequisition.production_order.icontains(po_kw, autoescape=True),
                WorkOrder.work_order_no.icontains(po_kw, autoescape=True),
            )
        )
    if kw_clause is not None:
        # 只保留至少有一条命中明细的领料单（与内存路径 continue 语义一致）
        main = main.filter(item_agg.c.requisition_id.isnot(None))

    total = main.count()
    if total == 0:
        columns, empty_rows = _hide_report_prices(columns, [], include_prices)
        empty_summary = {'count': 0, 'quantity': 0}
        if include_prices:
            empty_summary['amount'] = 0
        return columns, empty_rows, empty_summary, 0

    qty_total, amt_total = main.with_entities(
        func.coalesce(func.sum(item_agg.c.row_quantity), 0),
        func.coalesce(func.sum(item_agg.c.row_amount), 0),
    ).first()
    req_meta_rows = main.with_entities(
        ProductionRequisition.id,
        ProductionRequisition.req_no,
        ProductionRequisition.work_order_id,
        ProductionRequisition.status,
        ProductionRequisition.date,
        func.coalesce(item_agg.c.row_quantity, 0),
    ).all()
    selected_req_nos = [r[1] for r in req_meta_rows if r[1]]
    direct_by_req_no, _ = _requisition_return_map(selected_req_nos, filters, kw_clause=kw_clause)
    wo_ids = {int(r[2]) for r in req_meta_rows if r[2]}
    wo_ret_by_wo_id = _work_order_return_totals_by_wo_id(wo_ids, filters, kw_clause=kw_clause) if wo_ids else {}
    from services.operations_reports import allocate_work_order_returns_to_requisitions
    req_entries = [
        {
            'id': r[0],
            'req_no': r[1],
            'work_order_id': r[2],
            'status': r[3],
            'date': r[4],
            'quantity': _safe_float(r[5]),
        }
        for r in req_meta_rows
        if r[1]
    ]
    by_req_no = allocate_work_order_returns_to_requisitions(
        req_entries, direct_by_req_no, wo_ret_by_wo_id,
    )
    return_total = round(sum(by_req_no.get(no, 0.0) for no in selected_req_nos), 4)
    summary = {
        'count': total,
        'quantity': _safe_float(qty_total),
        'return_quantity': return_total,
        'net_quantity': round(_safe_float(qty_total) - return_total, 4),
    }
    if include_prices:
        summary['amount'] = round(_safe_float(amt_total), 2)

    from services.report_quantity_units import order_quantity_units
    selected_ids = main.with_entities(ProductionRequisition.id)
    page_ids = _quantity_report_page_ids(selected_ids, filters, ProductionRequisition)
    quantities = order_quantity_units(unit_source, ProductionRequisitionItem.requisition_id,
        ProductionRequisitionItem, selected_ids, page_ids, columns, 'quantity', summary, 'quantity')

    def _to_row(item):
        req_id, req_no, req_date, prod_order, picker, status_raw, remark, quantity, amount, bom_no, operator, wo_id, wo_no = item
        ret_qty = round(by_req_no.get(req_no or '', 0.0), 4)
        net_qty = round(_safe_float(quantity) - ret_qty, 4)
        eff_wo_no = (prod_order or '').strip() or (wo_no or '')
        return {
            'req_no': req_no or '',
            'order_url': _report_detail_url('requisition_detail', req_id),
            'date': req_date.strftime('%Y-%m-%d') if req_date else '',
            'production_order': eff_wo_no,
            'work_order_url': _report_detail_url('work_order_detail', wo_id) if wo_id else '',
            'bom_no': bom_no or '',
            'picker': picker or '',
            'status': STATUS_LABELS.get(status_raw, status_raw),
            'quantity': quantities.get(req_id, '0') if quantities is not None else quantity,
            'return_quantity': ret_qty,
            'net_quantity': net_qty,
            'amount': round(amount, 2),
            'operator': operator or '',
            'remark': remark or '',
        }

    sort_field = (filters.get('sort_field') or '').strip()
    if sort_field:
        # 表头排序：全量取回 + Python 排序 + 切片（与内存路径一致，行数=领料单数）
        all_rows = [_to_row(row) for row in main.all()]
        all_rows = _sort_rows(all_rows, sort_field, filters.get('sort_order'))
        total = len(all_rows)
        summary['count'] = total
        if filters.get('export') == 'excel':
            vis_cols, vis_rows = _hide_report_prices(columns, all_rows, include_prices)
            return vis_cols, vis_rows, summary, total
        page = max(int(filters.get('page') or 1), 1)
        page_size = max(int(filters.get('page_size') or 20), 1)
        vis_cols, vis_rows = _hide_report_prices(columns, _paginate_rows(all_rows, page, page_size), include_prices)
        return vis_cols, vis_rows, summary, total

    # 默认路径：SQL 排序 + 只取当页（确定性排序 日期倒序 + ID 倒序）
    main = main.order_by(ProductionRequisition.date.desc(), ProductionRequisition.id.desc())
    if filters.get('export') == 'excel':
        rows = [_to_row(row) for row in main.all()]
        vis_cols, vis_rows = _hide_report_prices(columns, rows, include_prices)
        return vis_cols, vis_rows, summary, total
    page = max(int(filters.get('page') or 1), 1)
    page_size = max(int(filters.get('page_size') or 20), 1)
    page_rows = main.offset((page - 1) * page_size).limit(page_size).all()
    vis_cols, vis_rows = _hide_report_prices(columns, [_to_row(row) for row in page_rows], include_prices)
    return vis_cols, vis_rows, summary, total
