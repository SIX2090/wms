"""退货质量分析表只读查询与构建服务（纯聚合口径复用 aging_return_reports）。"""

from sqlalchemy import func
from sqlalchemy.orm import joinedload

from db import db
from models import (
    Customer,
    InOrder,
    InOrderItem,
    Material,
    OutOrder,
    OutOrderItem,
    SalesOrder,
    SalesOrderItem,
    Supplier,
)
from services.ledger_references import _report_detail_url
from services.report_filters import (
    _document_warehouse_scope,
    _hide_report_prices,
    _material_filter_clause,
    _safe_float,
    _scope_statement_query,
    _statement_scope_ready,
    _supplier_filter_clause,
)
from services.report_paging import _report_check_row_limit, _warn_report_row_limit

REPORT_ROW_LIMIT = 50000


def _build_return_quality_analysis_report(filters, *, row_limit=None):
    """《退货质量分析表》：统计采购退货（供应商）与销售退货（客户）的次数、退货率及退货原因分布。"""
    from services.aging_return_reports import (
        aggregate_return_quality_rows,
        return_quality_columns,
        summarize_return_quality_rows,
    )

    include_prices = bool(filters.get('include_prices', True))
    cols = return_quality_columns()
    if not _statement_scope_ready(filters):
        cols_out, _ = _hide_report_prices(cols, [], include_prices)
        return cols_out, [], {'count': 0, 'quantity': 0}

    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    ret_dir = (filters.get('return_direction') or 'all').strip().lower()
    mat_clause = _material_filter_clause(filters.get('material_code'))
    has_sup_filter = bool(filters.get('supplier_id') or (filters.get('supplier') or '').strip())
    has_cust_filter = bool(filters.get('customer_id') or (filters.get('customer') or '').strip())

    return_lines = []
    review_rows = []
    base_qty_map = {}

    # 1. 采购退货出库 + 同期采购入库总量（仅指定客户过滤时不查采购）
    if ret_dir in ('all', 'purchase') and not has_cust_filter:
        pret_q = (
            OutOrderItem.query
            .join(OutOrder, OutOrderItem.out_order_id == OutOrder.id)
            .join(Material, OutOrderItem.material_id == Material.id)
            .outerjoin(Supplier, OutOrder.supplier_id == Supplier.id)
            .filter(OutOrder.status == 'completed', OutOrder.business_type == '采购退货出库')
        )
        if not filters.get('all_warehouses'):
            wh_c = _document_warehouse_scope(OutOrder, filters)
            if wh_c is not None:
                pret_q = pret_q.filter(wh_c)
        if filters.get('start_date'):
            pret_q = pret_q.filter(OutOrder.date >= filters['start_date'])
        if filters.get('end_date'):
            pret_q = pret_q.filter(OutOrder.date <= filters['end_date'])
        if filters.get('supplier_id'):
            pret_q = pret_q.filter(OutOrder.supplier_id == filters['supplier_id'])
        sup_c = _supplier_filter_clause(filters.get('supplier'))
        if sup_c is not None:
            pret_q = pret_q.filter(sup_c)
        if filters.get('material_id'):
            pret_q = pret_q.filter(OutOrderItem.material_id == filters['material_id'])
        if mat_clause is not None:
            pret_q = pret_q.filter(mat_clause)
        pret_items = _report_check_row_limit(
            pret_q.options(
                joinedload(OutOrderItem.out_order).joinedload(OutOrder.supplier),
                joinedload(OutOrderItem.material).joinedload(Material.unit),
            ).order_by(OutOrder.date.desc(), OutOrderItem.id.desc()),
            limit,
            '退货质量分析(采购)',
        ).all()
        for item in pret_items:
            order = item.out_order
            mat = item.material
            if order is None or mat is None:
                continue
            party_name = order.supplier.name if order.supplier else (order.customer or '未设置供应商')
            return_lines.append({
                'direction': 'purchase',
                'order_no': order.order_no or '',
                'party': party_name,
                'material_id': mat.id,
                'material_code': mat.code or '',
                'material_name': mat.name or '',
                'spec': mat.spec or '',
                'unit': mat.unit.name if mat.unit else '',
                'quantity': _safe_float(item.quantity),
                'amount': _safe_float(item.amount),
                'reason': (item.remark or order.purpose or order.remark or '').strip(),
            })

        pin_q = (
            InOrderItem.query
            .join(InOrder, InOrderItem.in_order_id == InOrder.id)
            .join(Material, InOrderItem.material_id == Material.id)
            .outerjoin(Supplier, InOrder.supplier_id == Supplier.id)
            .filter(
                InOrder.status == 'completed',
                db.or_(InOrder.business_type.is_(None), InOrder.business_type.in_(('', '采购入库'))),
            )
        )
        if not filters.get('all_warehouses'):
            wh_c = _document_warehouse_scope(InOrder, filters)
            if wh_c is not None:
                pin_q = pin_q.filter(wh_c)
        if filters.get('start_date'):
            pin_q = pin_q.filter(InOrder.date >= filters['start_date'])
        if filters.get('end_date'):
            pin_q = pin_q.filter(InOrder.date <= filters['end_date'])
        if filters.get('supplier_id'):
            pin_q = pin_q.filter(InOrder.supplier_id == filters['supplier_id'])
        if sup_c is not None:
            pin_q = pin_q.filter(sup_c)
        if filters.get('material_id'):
            pin_q = pin_q.filter(InOrderItem.material_id == filters['material_id'])
        if mat_clause is not None:
            pin_q = pin_q.filter(mat_clause)
        for mat_id, sup_name, qty_sum in pin_q.with_entities(
            InOrderItem.material_id,
            Supplier.name,
            func.coalesce(func.sum(InOrderItem.quantity), 0),
        ).group_by(InOrderItem.material_id, Supplier.name).all():
            party = sup_name or '未设置供应商'
            q = _safe_float(qty_sum)
            base_qty_map[('purchase', mat_id, party)] = base_qty_map.get(('purchase', mat_id, party), 0.0) + q
            base_qty_map[('purchase', mat_id)] = base_qty_map.get(('purchase', mat_id), 0.0) + q

    # 2. 销售退货入库 + 同期销售出库总量（仅指定供应商过滤时不查销售）
    if ret_dir in ('all', 'sales') and not has_sup_filter:
        from collections import defaultdict

        customer_ids_by_text = defaultdict(set)
        for party_id, party_name, party_code in db.session.query(Customer.id, Customer.name, Customer.code):
            for value in (party_name, party_code):
                if value:
                    customer_ids_by_text[value.strip()].add(party_id)
        from services.sales_returns import (
            iter_statement_return_sources,
            scope_statement_return_customer,
            statement_return_source,
        )

        cust_kw = (filters.get('customer') or '').strip().casefold()
        customer_id = filters.get('customer_id')
        unique_names = [text for text, identities in customer_ids_by_text.items() if identities == {customer_id}]
        sret_q = _scope_statement_query(
            InOrderItem.query.join(InOrder).join(Material).filter(
                InOrder.status == 'completed', InOrder.business_type == '销售退货入库',
            ), InOrder, InOrderItem, filters,
        )
        sret_q = scope_statement_return_customer(sret_q, customer_id, unique_names).options(
            joinedload(InOrderItem.in_order).joinedload(InOrder.customer),
            joinedload(InOrderItem.in_order).joinedload(InOrder.source_sales_order).joinedload(SalesOrder.customer),
            joinedload(InOrderItem.source_sales_order_item).joinedload(SalesOrderItem.sales_order).joinedload(SalesOrder.customer),
            joinedload(InOrderItem.material).joinedload(Material.unit),
        ).order_by(InOrder.date.desc(), InOrderItem.id.desc())
        matched_returns = 0
        for item, links in iter_statement_return_sources(sret_q):
            order = item.in_order
            mat = item.material
            if mat is None:
                continue
            _, _, source_customer, reason = statement_return_source(item, links)
            reason = reason or ('' if links else '缺少可核对的原出库明细')
            customers = [customer for customer in (source_customer, order.customer if reason else None) if customer]
            if customer_id and not any(customer.id == customer_id for customer in customers):
                continue
            if cust_kw and not any(
                cust_kw in (customer.name or '').casefold()
                or cust_kw in (customer.code or '').casefold()
                for customer in customers
            ):
                continue
            matched_returns += 1
            if matched_returns > limit:
                continue
            if reason:
                review_rows.append(dict(
                    direction_label='销售退货待核',
                    party='待核',
                    material_code=mat.code,
                    material_name=mat.name,
                    spec=mat.spec,
                    unit=mat.unit.name if mat.unit else '',
                    return_count=1,
                    return_quantity=_safe_float(item.quantity),
                    base_quantity=None,
                    return_rate_pct=None,
                    order_no=order.order_no,
                    order_url=_report_detail_url('in_order_detail', order.id),
                    date=order.date.isoformat() if order.date else '',
                    warehouse=order.warehouse,
                    source_shipment_no=links[0][0].source_document_no if len(links) == 1 else '',
                    source_shipment_url=(
                        _report_detail_url('out_order_detail', links[0][0].source_document_id)
                        if len(links) == 1
                        else ''
                    ),
                    reason_summary=reason,
                ))
                continue
            party_name = source_customer.name
            return_lines.append({
                'direction': 'sales',
                'order_no': order.order_no or '',
                'party': party_name,
                'party_id': source_customer.id,
                'material_id': mat.id,
                'material_code': mat.code or '',
                'material_name': mat.name or '',
                'spec': mat.spec or '',
                'unit': mat.unit.name if mat.unit else '',
                'quantity': _safe_float(item.quantity),
                'amount': _safe_float(item.amount),
                'reason': (item.remark or order.purpose or order.remark or '').strip(),
            })

        _warn_report_row_limit(matched_returns, limit, '退货质量分析(销售)')

        sout_q = (
            OutOrderItem.query
            .join(OutOrder, OutOrderItem.out_order_id == OutOrder.id)
            .join(Material, OutOrderItem.material_id == Material.id)
            .outerjoin(SalesOrderItem, OutOrderItem.source_sales_order_item_id == SalesOrderItem.id)
            .outerjoin(
                SalesOrder,
                SalesOrder.id == func.coalesce(SalesOrderItem.sales_order_id, OutOrder.source_sales_order_id),
            )
            .filter(OutOrder.status == 'completed', OutOrder.business_type == '销售出库')
        )
        if not filters.get('all_warehouses'):
            wh_c = _document_warehouse_scope(OutOrder, filters)
            if wh_c is not None:
                sout_q = sout_q.filter(wh_c)
        if filters.get('start_date'):
            sout_q = sout_q.filter(OutOrder.date >= filters['start_date'])
        if filters.get('end_date'):
            sout_q = sout_q.filter(OutOrder.date <= filters['end_date'])
        if filters.get('material_id'):
            sout_q = sout_q.filter(OutOrderItem.material_id == filters['material_id'])
        if mat_clause is not None:
            sout_q = sout_q.filter(mat_clause)
        for mat_id, source_id, cust_name, source_header, source_line, qty_sum in sout_q.with_entities(
            OutOrderItem.material_id,
            SalesOrder.customer_id,
            OutOrder.customer,
            OutOrder.source_sales_order_id,
            OutOrderItem.source_sales_order_item_id,
            func.coalesce(func.sum(OutOrderItem.quantity), 0),
        ).group_by(
            OutOrderItem.material_id,
            SalesOrder.customer_id,
            OutOrder.customer,
            OutOrder.source_sales_order_id,
            OutOrderItem.source_sales_order_item_id,
        ):
            if source_id is None and not (source_header or source_line):
                candidates = customer_ids_by_text[(cust_name or '').strip()]
                source_id = next(iter(candidates)) if len(candidates) == 1 else None
            if source_id is not None:
                key = ('sales', mat_id, source_id)
                base_qty_map[key] = base_qty_map.get(key, 0.0) + _safe_float(qty_sum)

    rows = aggregate_return_quality_rows(return_lines, base_qty_map, include_prices=include_prices)
    summary = summarize_return_quality_rows(rows, include_prices=include_prices, return_direction=ret_dir)
    if review_rows:
        cols.extend([
            {'field': 'order_no', 'title': '待核退货单', 'link_field': 'order_url'},
            {'field': 'source_shipment_no', 'title': '原出库单', 'link_field': 'source_shipment_url'},
            {'field': 'date', 'title': '待核业务日期'},
            {'field': 'warehouse', 'title': '待核实退仓'},
        ])
        summary['breakdown_text'] += f' ｜ 销售待核 {len(review_rows)} 行，待核数量单列'
        rows.extend(review_rows)
    cols_out, rows_out = _hide_report_prices(cols, rows, include_prices)
    return cols_out, rows_out, summary
