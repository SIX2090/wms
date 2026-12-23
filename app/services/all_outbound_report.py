"""全口径出库明细表（四套出库单据统一聚合）只读查询与构建服务。"""

from sqlalchemy.orm import joinedload

from models import (
    AfterSaleOutOrder,
    AfterSaleOutOrderItem,
    Department,
    Material,
    OutOrder,
    OutOrderItem,
    ProductionRequisition,
    ProductionRequisitionItem,
    SubcontractIssue,
    SubcontractIssueItem,
)
from services.ledger_references import _report_detail_url
from services.out_detail_report import OUT_NON_REQUISITION_BUSINESS_TYPES
from services.report_filters import (
    _hide_report_prices,
    _scope_statement_query,
    _statement_scope_ready,
)
from services.report_paging import _report_check_row_limit

REPORT_ROW_LIMIT = 50000


def _append_all_outbound_row(
    rows, keyword, category, header, item, order_no, order_url, party, material, unit, price, amount, remark
):
    if material is None:
        return
    if keyword and keyword not in (party or '').lower():
        return
    rows.append({
        'date': header.date.isoformat() if header.date else '',
        'category': category,
        'order_no': order_no or '',
        'order_url': order_url,
        'party': party or '',
        'warehouse': header.warehouse or '',
        'material_code': material.code or '',
        'material_name': material.name or '',
        'spec': material.spec or '',
        'unit': unit or (material.unit.name if material.unit else ''),
        'quantity': float(item.quantity or 0),
        'price': price,
        'amount': amount,
        'remark': remark or '',
    })


def _all_outbound_rows(filters, *, row_limit=None):
    """四套出库单据（普通出库/工单领料/售后出库/委外发料）已完成明细的统一行。"""
    from services.reconciliation_reports import classify_outbound_category

    if not _statement_scope_ready(filters):
        return []
    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    wanted = filters.get('out_category') or ''
    keyword = (filters.get('customer') or '').strip().lower()
    rows = []

    if wanted not in ('工单领料', '售后出库', '委外发料'):
        query = _scope_statement_query(
            OutOrderItem.query
            .join(OutOrder, OutOrderItem.out_order_id == OutOrder.id)
            .join(Material, OutOrderItem.material_id == Material.id)
            .outerjoin(Department, OutOrder.department_id == Department.id)
            .filter(OutOrder.status == 'completed'),
            OutOrder,
            OutOrderItem,
            filters,
        ).options(
            joinedload(OutOrderItem.out_order).joinedload(OutOrder.department),
            joinedload(OutOrderItem.material).joinedload(Material.unit),
        ).order_by(OutOrder.date.desc(), OutOrder.order_no.desc(), OutOrderItem.id.desc())
        for item in _report_check_row_limit(query, limit, '全口径出库-出库单').all():
            order = item.out_order
            category = classify_outbound_category('out_order', order.business_type)
            if wanted and category != wanted:
                continue
            if order.business_type in OUT_NON_REQUISITION_BUSINESS_TYPES:
                party = order.customer or ''
            else:
                party = order.department.name if order.department else (order.customer or order.purpose or '')
            _append_all_outbound_row(
                rows,
                keyword,
                category,
                order,
                item,
                order.order_no,
                _report_detail_url('out_order_detail', order.id),
                party,
                item.material,
                None,
                round(float(item.price or 0), 4),
                round(float(item.amount or 0), 2),
                item.remark or order.remark,
            )
    if wanted in ('', '工单领料'):
        query = _scope_statement_query(
            ProductionRequisitionItem.query
            .join(ProductionRequisition, ProductionRequisitionItem.requisition_id == ProductionRequisition.id)
            .join(Material, ProductionRequisitionItem.material_id == Material.id)
            .filter(ProductionRequisition.status == 'completed'),
            ProductionRequisition,
            ProductionRequisitionItem,
            filters,
        ).options(
            joinedload(ProductionRequisitionItem.requisition),
            joinedload(ProductionRequisitionItem.unit),
            joinedload(ProductionRequisitionItem.material).joinedload(Material.unit),
        ).order_by(ProductionRequisition.date.desc(), ProductionRequisition.req_no.desc(), ProductionRequisitionItem.id.desc())
        for item in _report_check_row_limit(query, limit, '全口径出库-工单领料').all():
            req = item.requisition
            _append_all_outbound_row(
                rows,
                keyword,
                classify_outbound_category('production_requisition'),
                req,
                item,
                req.req_no,
                _report_detail_url('requisition_detail', req.id),
                req.picker or req.production_order or '',
                item.material,
                item.unit.name if item.unit else None,
                None,
                None,
                item.remark or req.remark,
            )
    if wanted in ('', '售后出库'):
        query = _scope_statement_query(
            AfterSaleOutOrderItem.query
            .join(AfterSaleOutOrder, AfterSaleOutOrderItem.after_sale_out_order_id == AfterSaleOutOrder.id)
            .join(Material, AfterSaleOutOrderItem.material_id == Material.id)
            .filter(AfterSaleOutOrder.status == 'completed'),
            AfterSaleOutOrder,
            AfterSaleOutOrderItem,
            filters,
        ).options(
            joinedload(AfterSaleOutOrderItem.after_sale_out_order),
            joinedload(AfterSaleOutOrderItem.material).joinedload(Material.unit),
        ).order_by(AfterSaleOutOrder.date.desc(), AfterSaleOutOrder.order_no.desc(), AfterSaleOutOrderItem.id.desc())
        for item in _report_check_row_limit(query, limit, '全口径出库-售后出库').all():
            order = item.after_sale_out_order
            _append_all_outbound_row(
                rows,
                keyword,
                classify_outbound_category('after_sale_out'),
                order,
                item,
                order.order_no,
                _report_detail_url('after_sale_out_detail', order.id),
                order.customer or '',
                item.material,
                None,
                round(float(item.price or 0), 4),
                round(float(item.amount or 0), 2),
                item.remark or order.remark,
            )
    if wanted in ('', '委外发料'):
        query = _scope_statement_query(
            SubcontractIssueItem.query
            .join(SubcontractIssue, SubcontractIssueItem.issue_id == SubcontractIssue.id)
            .join(Material, SubcontractIssueItem.material_id == Material.id)
            .filter(SubcontractIssue.status == 'completed'),
            SubcontractIssue,
            SubcontractIssueItem,
            filters,
        ).options(
            joinedload(SubcontractIssueItem.issue).joinedload(SubcontractIssue.supplier),
            joinedload(SubcontractIssueItem.unit),
            joinedload(SubcontractIssueItem.material).joinedload(Material.unit),
        ).order_by(SubcontractIssue.date.desc(), SubcontractIssue.issue_no.desc(), SubcontractIssueItem.id.desc())
        for item in _report_check_row_limit(query, limit, '全口径出库-委外发料').all():
            issue = item.issue
            _append_all_outbound_row(
                rows,
                keyword,
                classify_outbound_category('subcontract_issue'),
                issue,
                item,
                issue.issue_no,
                _report_detail_url('subcontract_issue_detail_fragment', issue.id),
                issue.supplier.name if issue.supplier else '',
                item.material,
                item.unit.name if item.unit else None,
                None,
                None,
                item.remark or issue.remark,
            )
    rows.sort(key=lambda row: (row['date'], row['order_no']), reverse=True)
    return rows


def _build_all_outbound_detail_report(filters, *, row_limit=None):
    from services.reconciliation_reports import all_outbound_detail_columns, summarize_outbound_rows

    include_prices = bool(filters.get('include_prices', True))
    rows = _all_outbound_rows(filters, row_limit=row_limit)
    summary = summarize_outbound_rows(rows, include_prices)
    columns, rows = _hide_report_prices(all_outbound_detail_columns(), rows, include_prices)
    return columns, rows, summary
