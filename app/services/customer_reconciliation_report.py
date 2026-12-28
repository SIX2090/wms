"""客户往来对账单只读查询与报表构建服务（纯计算口径复用 reconciliation_reports）。"""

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
)
from services.ledger_references import _report_detail_url
from services.report_filters import (
    _customer_like_clause,
    _hide_report_prices,
    _keyword_tokens,
    _scope_statement_query,
    _statement_scope_ready,
)
from services.report_paging import _warn_report_row_limit
from utils import round_money_product

REPORT_ROW_LIMIT = 50000


def _append_customer_statement_row(
    rows, kind, order, item, party, sales_item, sales_order, order_url, source_shipment=None
):
    from services.reconciliation_reports import (
        STATEMENT_LINE_IN,
        sales_statement_currency,
        signed_statement_line,
        split_tax_inclusive,
    )

    material = item.material
    if material is None:
        return
    quantity, amount = signed_statement_line(kind, item.quantity, item.amount)
    rate = sales_item.tax_rate if sales_item is not None else None
    tax = split_tax_inclusive(amount, rate)
    rows.append({
        'line_kind': kind,
        'type_label': '销售出库' if kind == STATEMENT_LINE_IN else '销售退货',
        'date': order.date.isoformat() if order.date else '',
        'order_no': order.order_no or '',
        'order_url': order_url,
        'source_order_no': sales_order.order_no if sales_order is not None else '',
        'source_order_url': _report_detail_url('sales_order_detail', sales_order.id) if sales_order is not None else '',
        'source_shipment_no': source_shipment.source_document_no if source_shipment else '',
        'source_shipment_url': _report_detail_url('out_order_detail', source_shipment.source_document_id) if source_shipment else '',
        'contract_no': item.contract_no or getattr(sales_item, 'contract_no', None) or order.contract_no
                       or getattr(sales_order, 'contract_no', None) or '',
        'project_name': item.project_name or getattr(sales_item, 'project_name', None) or order.project_name
                        or getattr(sales_order, 'project_name', None) or '',
        'party': party,
        'warehouse': order.warehouse or '',
        'material_code': material.code or '',
        'material_name': material.name or '',
        'spec': material.spec or '',
        'unit': material.unit.name if material.unit else '',
        'quantity': quantity,
        'price': round(float(item.price or 0), 4),
        'tax_rate': tax['rate_percent'],
        'untaxed_amount': tax['untaxed'],
        'tax_amount': tax['tax'],
        'amount': tax['included'],
        'currency': sales_statement_currency(sales_order.currency if sales_order else None) or '待核',
        'remark': item.remark or ('' if sales_item is not None else '无来源销售订单，税额未拆分'),
    })


def _customer_statement_rows(filters, *, row_limit=None):
    """已完成销售出库（含无源直接出库，正数）与已完成销售退货入库（红字）的对账行。"""
    from services.reconciliation_reports import STATEMENT_LINE_IN, STATEMENT_LINE_RETURN, sales_statement_currency
    from services.sales_returns import (
        iter_statement_return_sources,
        sales_return_customer,
        sales_return_terms,
        scope_statement_return_customer,
        statement_return_source,
    )

    if not _statement_scope_ready(filters):
        return []
    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    customer_id = filters.get('customer_id') or 0
    customer_obj = db.session.get(Customer, customer_id) if customer_id else None
    customer_names = [
        value.strip()
        for value in ((customer_obj.name, customer_obj.code) if customer_obj else ())
        if value
        and not Customer.query.filter(
            Customer.id != customer_id,
            db.or_(
                func.trim(Customer.name) == value.strip(),
                func.trim(Customer.code) == value.strip(),
            ),
        ).first()
    ]
    tokens = _keyword_tokens(filters.get('customer'))
    contract_movements = filters.get('contract_movements')

    out_query = _scope_statement_query(
        OutOrderItem.query
        .join(OutOrder, OutOrderItem.out_order_id == OutOrder.id)
        .join(Material, OutOrderItem.material_id == Material.id)
        .outerjoin(SalesOrderItem, OutOrderItem.source_sales_order_item_id == SalesOrderItem.id)
        .outerjoin(
            SalesOrder,
            SalesOrder.id == func.coalesce(SalesOrderItem.sales_order_id, OutOrder.source_sales_order_id),
        )
        .filter(OutOrder.business_type == '销售出库', OutOrder.status == 'completed'),
        OutOrder,
        OutOrderItem,
        filters,
    )
    ret_query = _scope_statement_query(
        InOrderItem.query
        .join(InOrder, InOrderItem.in_order_id == InOrder.id)
        .join(Material, InOrderItem.material_id == Material.id)
        .filter(InOrder.business_type == '销售退货入库', InOrder.status == 'completed'),
        InOrder,
        InOrderItem,
        filters,
    )
    if not contract_movements:
        for field in ('contract_no', 'project_name'):
            sales_line_value = func.nullif(getattr(SalesOrderItem, field), '')
            sales_order_value = func.nullif(getattr(SalesOrder, field), '')
            out_value = func.coalesce(
                func.nullif(getattr(OutOrderItem, field), ''),
                sales_line_value,
                func.nullif(getattr(OutOrder, field), ''),
                sales_order_value,
                '',
            )
            for token in _keyword_tokens(filters.get(field)):
                out_query = out_query.filter(out_value.icontains(token, autoescape=True))
    if customer_id:
        out_query = out_query.filter(
            db.or_(
                SalesOrder.customer_id == customer_id,
                db.and_(
                    SalesOrder.id.is_(None),
                    OutOrder.source_sales_order_id.is_(None),
                    OutOrderItem.source_sales_order_item_id.is_(None),
                    func.trim(OutOrder.customer).in_(customer_names),
                ),
            )
        )
    for token in tokens:
        out_query = out_query.filter(
            db.or_(
                OutOrder.customer.icontains(token, autoescape=True),
                _customer_like_clause(SalesOrder.customer, token),
            )
        )
    out_query = out_query.options(
        joinedload(OutOrderItem.out_order).joinedload(OutOrder.source_sales_order).joinedload(SalesOrder.customer),
        joinedload(OutOrderItem.source_sales_order_item).joinedload(SalesOrderItem.sales_order).joinedload(SalesOrder.customer),
        joinedload(OutOrderItem.material).joinedload(Material.unit),
    ).order_by(OutOrder.date.asc(), OutOrder.order_no.asc(), OutOrderItem.id.asc())
    ret_query = scope_statement_return_customer(ret_query, customer_id, customer_names).options(
        joinedload(InOrderItem.in_order).joinedload(InOrder.customer),
        joinedload(InOrderItem.in_order).joinedload(InOrder.source_sales_order).joinedload(SalesOrder.customer),
        joinedload(InOrderItem.source_sales_order_item).joinedload(SalesOrderItem.sales_order).joinedload(SalesOrder.customer),
        joinedload(InOrderItem.material).joinedload(Material.unit),
    ).order_by(InOrder.date.asc(), InOrder.order_no.asc(), InOrderItem.id.asc())

    rows = []
    review_only = bool(filters.get('statement_review'))
    contract_terms = _keyword_tokens(filters.get('contract_no'))
    project_terms = _keyword_tokens(filters.get('project_name'))

    matched_outbound = 0
    for item in out_query.yield_per(500):
        order = item.out_order
        sales_item = item.source_sales_order_item
        sales_order = sales_item.sales_order if sales_item else order.source_sales_order
        currency = sales_statement_currency(sales_order.currency if sales_order else None)
        if review_only == bool(currency):
            continue
        party = order.customer or (sales_order.customer.name if sales_order and sales_order.customer else '')
        if contract_movements:
            try:
                verified_line, _, contract_no, project, _ = sales_return_terms(item)
                verified_customer = db.session.get(Customer, sales_return_customer(item, verified_line))
                if not verified_customer:
                    continue
                party = verified_customer.name
            except ValueError:
                continue
            if (
                (contract_terms and (filters.get('contract_no') or '').strip().casefold() != contract_no.casefold())
                or not all(token.casefold() in (project or '').casefold() for token in project_terms)
            ):
                continue
        matched_outbound += 1
        if matched_outbound > limit:
            continue
        _append_customer_statement_row(
            rows,
            STATEMENT_LINE_IN,
            order,
            item,
            party,
            sales_item,
            sales_order,
            _report_detail_url('out_order_detail', order.id),
        )
        if contract_movements:
            rows[-1].update(contract_no=contract_no, project_name=project)
        if review_only:
            rows[-1]['review_reason'] = '币别待核'

    _warn_report_row_limit(matched_outbound, limit, '客户对账销售出库')
    matched_returns = 0
    for item, links in iter_statement_return_sources(ret_query):
        order = item.in_order
        sales_item, sales_order, source_customer, reason = statement_return_source(item, links)
        recorded_customer = order.customer
        customers = tuple(customer for customer in (recorded_customer, source_customer) if customer)
        if customer_id and not any(customer.id == customer_id for customer in customers):
            continue
        if any(
            not any(
                token.casefold() in (customer.name or '').casefold()
                or token.casefold() in (customer.code or '').casefold()
                for customer in customers
            )
            for token in tokens
        ):
            continue
        source = links[0][1] if len(links) == 1 else None
        source_terms = None
        if source is not None:
            try:
                source_terms = sales_return_terms(source)
            except ValueError:
                pass
        reason = reason or ('' if source_terms else '缺少可核对的原出库明细，合同及成交价税待核')
        if not sales_statement_currency(sales_order.currency if sales_order else None):
            reason = reason or '币别待核'
        if bool(reason) != review_only or item.material is None:
            continue

        recorded_contract = item.contract_no or order.contract_no or ''
        recorded_project = item.project_name or order.project_name or ''
        contract = source_terms[2] if source_terms else recorded_contract
        project = (source_terms[3] or '') if source_terms else recorded_project
        contract_values = (contract, recorded_contract) if review_only else (contract,)
        project_values = (project, recorded_project) if review_only else (project,)
        if contract_movements:
            if contract_terms and (filters.get('contract_no') or '').strip().casefold() != contract.casefold():
                continue
        elif any(not any(token.casefold() in value.casefold() for value in contract_values) for token in contract_terms):
            continue
        if any(not any(token.casefold() in value.casefold() for value in project_values) for token in project_terms):
            continue

        matched_returns += 1
        if matched_returns > limit:
            continue
        party = source_customer or recorded_customer
        _append_customer_statement_row(
            rows,
            STATEMENT_LINE_RETURN,
            order,
            item,
            party.name if party else '',
            sales_item,
            sales_order,
            _report_detail_url('in_order_detail', order.id),
            links[0][0] if len(links) == 1 else None,
        )
        rows[-1].update(contract_no=contract, project_name=project)
        if reason:
            rows[-1].update(
                recorded_customer=f'{recorded_customer.name}（{recorded_customer.code}）' if recorded_customer else '',
                source_customer=f'{source_customer.name}（{source_customer.code}）' if source_customer else '',
                recorded_contract_no=recorded_contract,
                source_contract_no=source_terms[2] if source_terms else '',
                recorded_project_name=recorded_project,
                source_project_name=(source_terms[3] or '') if source_terms else '',
                review_reason=reason,
            )
            if source_terms and reason != '退货单客户与来源客户不一致':
                price = source_terms[4]
                rows[-1].update(
                    recorded_price=item.price,
                    source_price=price,
                    recorded_amount=item.amount,
                    source_amount=round_money_product(item.quantity, price),
                )
    _warn_report_row_limit(matched_returns, limit, '客户对账销售退货')
    rows.sort(key=lambda row: (row['party'], row['date'], row['order_no']))
    return rows


def _build_customer_reconciliation_report(filters, *, row_limit=None):
    from services.reconciliation_reports import (
        customer_statement_columns,
        summarize_contract_movements,
        summarize_statement_rows,
    )

    include_prices = bool(filters.get('include_prices', True))
    rows = _customer_statement_rows(filters, row_limit=row_limit)
    columns = customer_statement_columns()
    if filters.get('statement_review'):
        columns.extend([
            {'field': 'recorded_customer', 'title': '退货单客户'},
            {'field': 'source_customer', 'title': '来源客户'},
            {'field': 'recorded_contract_no', 'title': '退货合同'},
            {'field': 'source_contract_no', 'title': '来源合同'},
            {'field': 'recorded_project_name', 'title': '退货工程'},
            {'field': 'source_project_name', 'title': '来源工程'},
            {'field': 'review_reason', 'title': '待核原因'},
        ])
        if include_prices and any('source_price' in row for row in rows):
            columns.extend([
                {'field': 'recorded_price', 'title': '退货单价', 'type': 'money'},
                {'field': 'source_price', 'title': '原出库单价', 'type': 'money'},
                {'field': 'recorded_amount', 'title': '退货单金额', 'type': 'money'},
                {'field': 'source_amount', 'title': '按原价复算金额', 'type': 'money'},
            ])
        summary = {'count': len(rows)}
    elif filters.get('contract_movements'):
        summary = summarize_contract_movements(rows, include_prices)
    else:
        summary = summarize_statement_rows(rows, include_prices)
    # 税率是数字列，通用金额过滤不会隐藏。先按完整行汇总，再统一裁剪对账输出。
    if filters.get('statement_review') or not include_prices:
        generic = {'price', 'tax_rate', 'tax_amount', 'untaxed_amount', 'amount'}
        columns = [column for column in columns if column['field'] not in generic]
        rows = [{key: value for key, value in row.items() if key not in generic} for row in rows]
    columns, rows = _hide_report_prices(columns, rows, include_prices)
    return columns, rows, summary
