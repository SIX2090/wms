"""采购订单执行报表（SQL 分页与内存采集）及采购汇总/价格分析内存报表构建服务。"""

from datetime import date

from sqlalchemy import case, func, select
from sqlalchemy.orm import joinedload

from db import db
from models import (
    InOrder,
    InOrderItem,
    Material,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseRequest,
    Supplier,
    Unit,
    Warehouse,
)
from services.ledger_references import _report_detail_url
from services.purchase_execution import (
    _purchase_completed_receipts_subquery,
    _purchase_order_item_query,
    _purchase_pending_draft_receipts_subquery,
)
from services.purchase_monitor import _purchase_in_transit_line_expr
from services.report_columns import (
    _material_purchase_summary_columns,
    _purchase_order_execution_columns,
    _purchase_price_analysis_columns,
    _supplier_purchase_summary_columns,
)
from services.report_filters import _safe_float
from services.report_paging import _report_check_row_limit, _sql_order_by
from services.report_quantity_units import _apply_mixed_unit_summary
from utils import (
    STOCK_COMPARE_EPSILON,
    parse_date_value,
    round_money_product,
    round_to_2_decimals,
)

REPORT_ROW_LIMIT = 50000

_PURCHASE_EXECUTION_SORT_MAP = {
    'date': PurchaseOrder.date,
    'order_no': PurchaseOrder.order_no,
    'supplier': Supplier.name,
    'material_code': Material.code,
    'material_name': Material.name,
    'spec': Material.spec,
    'unit': Unit.name,
    'order_quantity': PurchaseOrderItem.quantity,
    'price': PurchaseOrderItem.price,
    'amount': PurchaseOrderItem.amount,
    'expected_date': PurchaseOrder.expected_date,
    # 逾期天数与预计到货日同序（逾期越久日期越小，desc 时逾期最久在前）
    'overdue_days': PurchaseOrder.expected_date,
    'status': PurchaseOrder.status,
    'source_request_no': PurchaseRequest.request_no,
    'remark': PurchaseOrderItem.remark,
}


def _purchase_commitment_posted():
    # 确认时的基数只含目的仓逐行实收。退货改变未交量，不重新释放已兑现的承诺。
    return select(
        InOrderItem.source_purchase_order_item_id.label('item_id'),
        func.sum(InOrderItem.quantity).label('posted'),
    ).select_from(InOrderItem).join(InOrder, InOrder.id == InOrderItem.in_order_id).join(
        PurchaseOrderItem, PurchaseOrderItem.id == InOrderItem.source_purchase_order_item_id,
    ).join(Warehouse, Warehouse.id == PurchaseOrderItem.confirmed_warehouse_id).where(
        InOrder.status == 'completed',
        db.or_(InOrder.warehouse == Warehouse.name, InOrder.warehouse == Warehouse.code),
    ).group_by(InOrderItem.source_purchase_order_item_id).subquery()


def _purchase_execution_row(
    item,
    today_value,
    completed_quantity,
    returned_quantity=0.0,
    terminated_quantity=0.0,
    commitment_posted=None,
    report_warehouse=None,
    draft_quantity=0.0,
):
    """采购执行明细行映射（_collect 与 SQL 分页 builder 共用，防两份映射漂移）。

    remaining/overdue 依赖当前日期计算，由调用方传入 today_value。
    """
    order = item.purchase_order
    material = item.material
    if not order or not material:
        return None
    order_qty = _safe_float(item.quantity)
    received_qty = _safe_float(completed_quantity)
    returned_qty = _safe_float(returned_quantity)
    remaining_qty = 0 if order.status == 'closed' else max(
        round_to_2_decimals(order_qty - received_qty - _safe_float(terminated_quantity)), 0
    )
    from services.purchase_fulfillment import remaining_confirmed_receipt

    confirmed_due = getattr(item, 'confirmed_receipt_date', None)
    if report_warehouse and item.confirmed_warehouse_id != report_warehouse:
        confirmed_due = None
    posted = received_qty if commitment_posted is None else commitment_posted
    confirmed = remaining_confirmed_receipt(item, posted, remaining_qty) if confirmed_due else 0
    unconfirmed = round_to_2_decimals(remaining_qty - confirmed)
    dates = [(confirmed_due, confirmed), (order.expected_date, unconfirmed)]
    pending = [(due, qty) for due, qty in dates if due and qty > STOCK_COMPARE_EPSILON]
    expected_date = min((d for d, _ in pending), default=confirmed_due or order.expected_date)
    price = _safe_float(item.price)
    active = order.status not in ('completed', 'closed', 'cancelled')
    overdue = [(d, q) for d, q in pending if active and d < today_value]
    overdue_days = max(((today_value - d).days for d, _ in overdue), default=0)
    return {
        'original_due': order.expected_date.isoformat() if order.expected_date else '',
        'confirmed_due': confirmed_due.isoformat() if confirmed_due else '',
        'confirmed_remaining': confirmed,
        'unconfirmed_remaining': unconfirmed,
        'overdue_quantity': round_to_2_decimals(sum(q for _, q in overdue)),
        'date': order.date.isoformat() if order.date else '',
        'order_no': order.order_no or '',
        'order_url': _report_detail_url('purchase_order_detail', order.id),
        'supplier': order.supplier.name if order.supplier else '',
        'material_code': material.code or '',
        'material_name': material.name or '',
        'spec': material.spec or '',
        'unit': material.unit.name if material.unit else '',
        'order_quantity': order_qty,
        'received_quantity': received_qty,
        'returned_quantity': returned_qty,
        'remaining_quantity': remaining_qty,
        'pending_receive_quantity': round(_safe_float(draft_quantity), 4),
        # 可下推沿用原单跨仓占用，不能用本仓未收减本仓草稿，否则可能在别仓重复下推。
        'remaining_to_push': 0 if order.status == 'closed' else round(
            max(order_qty - _safe_float(item.received_quantity), 0), 4
        ),
        'price': price,
        'amount': _safe_float(item.amount) or round_money_product(order_qty, price),
        'received_amount': round_money_product(received_qty, price),
        'remaining_amount': round_money_product(remaining_qty, price),
        'expected_date': expected_date.isoformat() if expected_date else '',
        'overdue_days': overdue_days,
        'status': order.status or '',
        'source_request_no': order.purchase_request.request_no if order.purchase_request else '',
        'remark': item.remark or order.remark or '',
    }


def _collect_purchase_order_execution_rows(filters, *, row_limit=None):
    # BUG-2026-08-02-014：AGENTS.md 报表仓库必填，无仓库不返回数据（采购 4 表显式 all_warehouses=True 除外）
    if not filters.get('all_warehouses') and not filters.get('warehouse_id') and not filters.get('warehouse'):
        return []
    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    # BUG-2026-08-30-003：采购执行/汇总/价格分析共用本采集器，超限不再静默截断
    # BUG-2026-09-07-003：截断信息透传前端（统一走 _report_check_row_limit）
    receipts = _purchase_completed_receipts_subquery(filters, deduct_returns=True)
    promises = _purchase_commitment_posted()
    drafts = _purchase_pending_draft_receipts_subquery(filters=filters)
    report_wh = None if filters.get('all_warehouses') else filters.get('warehouse_id')
    item_query = _purchase_order_item_query(filters).outerjoin(
        receipts, receipts.c.item_id == PurchaseOrderItem.id,
    ).outerjoin(promises, promises.c.item_id == PurchaseOrderItem.id).outerjoin(
        drafts, drafts.c.item_id == PurchaseOrderItem.id,
    ).add_columns(
        func.coalesce(promises.c.posted, 0),
        func.coalesce(receipts.c.received_quantity, 0),
        func.coalesce(receipts.c.returned_quantity, 0),
        func.coalesce(receipts.c.terminated_quantity, 0),
        func.coalesce(drafts.c.draft_quantity, 0),
    ).options(
        joinedload(PurchaseOrderItem.purchase_order).joinedload(PurchaseOrder.supplier),
        joinedload(PurchaseOrderItem.purchase_order).joinedload(PurchaseOrder.purchase_request),
        joinedload(PurchaseOrderItem.material).joinedload(Material.unit),
    ).order_by(
        PurchaseOrder.date.desc(),
        PurchaseOrder.order_no.desc(),
        PurchaseOrderItem.id.desc(),
    )
    items = _report_check_row_limit(item_query, limit, '采购执行明细').all()
    today_value = date.today()
    rows = []
    for item, posted, received_quantity, returned_quantity, terminated_quantity, draft in items:
        row = _purchase_execution_row(
            item, today_value, received_quantity, returned_quantity, terminated_quantity, posted, report_wh, draft
        )
        if row is not None:
            rows.append(row)
    return rows


def _build_purchase_summary_row(bucket):
    amount = bucket['amount']
    quantity = bucket['order_quantity']
    units = bucket.get('units')
    mixed_units = isinstance(units, set) and len(units) > 1
    row = {
        key: value
        for key, value in bucket.items()
        if key not in ('order_ids', 'material_ids', 'supplier_ids', 'units')
    }
    return {
        **row,
        'order_count': len(bucket['order_ids']),
        'material_count': len(bucket.get('material_ids', set())),
        'supplier_count': len(bucket.get('supplier_ids', set())),
        'avg_price': None if mixed_units else (round_to_2_decimals(amount / quantity) if quantity else 0),
        'last_purchase_date': bucket['last_purchase_date'].isoformat() if bucket.get('last_purchase_date') else '',
    }


def _build_supplier_purchase_summary_report(filters, exec_rows=None, *, row_limit=None):
    rows_by_supplier = {}
    source_rows = (
        _collect_purchase_order_execution_rows(filters, row_limit=row_limit)
        if exec_rows is None
        else exec_rows
    )
    for row in source_rows:
        supplier_name = row['supplier'] or '未指定供应商'
        key = supplier_name
        bucket = rows_by_supplier.setdefault(key, {
            'supplier_code': '',
            'supplier': supplier_name,
            'order_ids': set(),
            'material_ids': set(),
            'units': set(),
            'order_quantity': 0.0,
            'received_quantity': 0.0,
            'returned_quantity': 0.0,
            'remaining_quantity': 0.0,
            'amount': 0.0,
            'received_amount': 0.0,
            'remaining_amount': 0.0,
            'overdue_count': 0,
            'last_purchase_date': None,
        })
        if row['order_url']:
            bucket['order_ids'].add(row['order_url'])
        if row['material_code']:
            bucket['material_ids'].add(row['material_code'])
        bucket['units'].add(row.get('unit') or '未设单位')
        bucket['order_quantity'] += _safe_float(row['order_quantity'])
        bucket['received_quantity'] += _safe_float(row['received_quantity'])
        bucket['returned_quantity'] += _safe_float(row.get('returned_quantity'))
        bucket['remaining_quantity'] += _safe_float(row['remaining_quantity'])
        bucket['amount'] += _safe_float(row['amount'])
        bucket['received_amount'] += _safe_float(row['received_amount'])
        bucket['remaining_amount'] += _safe_float(row['remaining_amount'])
        if _safe_float(row['overdue_days']) > 0:
            bucket['overdue_count'] += 1
        row_date = parse_date_value(row['date'])
        if row_date and (bucket['last_purchase_date'] is None or row_date > bucket['last_purchase_date']):
            bucket['last_purchase_date'] = row_date

    matched_names = [name for name in rows_by_supplier if name and name != '未指定供应商']
    supplier_by_name = (
        {supplier.name: supplier for supplier in Supplier.query.filter(Supplier.name.in_(matched_names)).all()}
        if matched_names else {}
    )
    rows = []
    for bucket in rows_by_supplier.values():
        supplier = supplier_by_name.get(bucket['supplier'])
        if supplier:
            bucket['supplier_code'] = supplier.code or ''
        rows.append(_build_purchase_summary_row(bucket))
    return rows


def _build_material_purchase_summary_report(filters, *, row_limit=None):
    rows_by_material = {}
    for row in _collect_purchase_order_execution_rows(filters, row_limit=row_limit):
        key = (row['material_code'], row['material_name'], row['spec'])
        bucket = rows_by_material.setdefault(key, {
            'material_code': row['material_code'],
            'material_name': row['material_name'],
            'spec': row['spec'],
            'unit': row['unit'],
            'order_ids': set(),
            'supplier_ids': set(),
            'order_quantity': 0.0,
            'received_quantity': 0.0,
            'returned_quantity': 0.0,
            'remaining_quantity': 0.0,
            'amount': 0.0,
            'received_amount': 0.0,
            'remaining_amount': 0.0,
            'last_supplier': '',
            'last_purchase_date': None,
        })
        if row['order_url']:
            bucket['order_ids'].add(row['order_url'])
        if row['supplier']:
            bucket['supplier_ids'].add(row['supplier'])
        bucket['order_quantity'] += _safe_float(row['order_quantity'])
        bucket['received_quantity'] += _safe_float(row['received_quantity'])
        bucket['returned_quantity'] += _safe_float(row.get('returned_quantity'))
        bucket['remaining_quantity'] += _safe_float(row['remaining_quantity'])
        bucket['amount'] += _safe_float(row['amount'])
        bucket['received_amount'] += _safe_float(row['received_amount'])
        bucket['remaining_amount'] += _safe_float(row['remaining_amount'])
        row_date = parse_date_value(row['date'])
        if row_date and (bucket['last_purchase_date'] is None or row_date > bucket['last_purchase_date']):
            bucket['last_purchase_date'] = row_date
            bucket['last_supplier'] = row['supplier']

    return [_build_purchase_summary_row(bucket) for bucket in rows_by_material.values()]


def _build_purchase_price_analysis_report(filters, *, row_limit=None):
    rows_by_key = {}
    for row in _collect_purchase_order_execution_rows(filters, row_limit=row_limit):
        key = (row['material_code'], row['material_name'], row['spec'], row['supplier'])
        bucket = rows_by_key.setdefault(key, {
            'material_code': row['material_code'],
            'material_name': row['material_name'],
            'spec': row['spec'],
            'unit': row.get('unit') or '',
            'supplier': row['supplier'] or '未指定供应商',
            'order_keys': set(),
            'quantity': 0.0,
            'amount': 0.0,
            'priced_quantity': 0.0,
            'priced_amount': 0.0,
            'min_price': None,
            'max_price': None,
            'last_price': 0.0,
            'last_purchase_date': None,
            'last_order_no': '',
            'last_order_url': '',
        })
        if not bucket['unit'] and row.get('unit'):
            bucket['unit'] = row['unit']
        price = _safe_float(row['price'])
        quantity = _safe_float(row['order_quantity'])
        row_amount = _safe_float(row['amount'])
        order_key = row.get('order_url') or row.get('order_no')
        if order_key:
            bucket['order_keys'].add(order_key)
        bucket['quantity'] += quantity
        bucket['amount'] += row_amount
        if price > 0:
            bucket['priced_quantity'] += quantity
            bucket['priced_amount'] += row_amount
            bucket['min_price'] = price if bucket['min_price'] is None else min(bucket['min_price'], price)
            bucket['max_price'] = price if bucket['max_price'] is None else max(bucket['max_price'], price)
        row_date = parse_date_value(row['date'])
        if row_date and (bucket['last_purchase_date'] is None or row_date > bucket['last_purchase_date']):
            bucket['last_purchase_date'] = row_date
            bucket['last_price'] = price
            bucket['last_order_no'] = row['order_no']
            bucket['last_order_url'] = row.get('order_url', '')

    rows = []
    for bucket in rows_by_key.values():
        min_price = _safe_float(bucket['min_price'])
        max_price = _safe_float(bucket['max_price'])
        priced_qty = bucket['priced_quantity']
        rows.append({
            'material_code': bucket['material_code'],
            'material_name': bucket['material_name'],
            'spec': bucket['spec'],
            'unit': bucket['unit'],
            'supplier': bucket['supplier'],
            'purchase_times': len(bucket['order_keys']),
            'quantity': bucket['quantity'],
            'amount': bucket['amount'],
            'avg_price': round_to_2_decimals(bucket['priced_amount'] / priced_qty) if priced_qty else 0,
            'min_price': min_price,
            'max_price': max_price,
            'price_range': round_to_2_decimals(max_price - min_price),
            'last_price': bucket['last_price'],
            'last_purchase_date': bucket['last_purchase_date'].isoformat() if bucket.get('last_purchase_date') else '',
            'last_order_no': bucket['last_order_no'],
            'last_order_url': bucket['last_order_url'],
        })
    return rows


def _build_purchase_order_execution_report(filters, *, row_limit=None):
    rows = _collect_purchase_order_execution_rows(filters, row_limit=row_limit)
    unit_totals = {}
    for row in rows:
        unit_label = row.get('unit') or '未设单位'
        unit_totals[unit_label] = unit_totals.get(unit_label, 0.0) + _safe_float(row['order_quantity'])
    summary = _apply_mixed_unit_summary({
        'count': len(rows),
        'quantity': sum(row['order_quantity'] for row in rows),
        'amount': sum(row['amount'] for row in rows),
    }, unit_totals)
    return _purchase_order_execution_columns(), rows, summary


def _build_supplier_purchase_report(filters, *, row_limit=None):
    exec_rows = _collect_purchase_order_execution_rows(filters, row_limit=row_limit)
    rows = _build_supplier_purchase_summary_report(filters, exec_rows=exec_rows, row_limit=row_limit)
    unit_totals = {}
    for row in exec_rows:
        unit_label = row.get('unit') or '未设单位'
        unit_totals[unit_label] = unit_totals.get(unit_label, 0.0) + _safe_float(row['order_quantity'])
    summary = _apply_mixed_unit_summary({
        'count': len(rows),
        'quantity': sum(row['order_quantity'] for row in rows),
        'amount': sum(row['amount'] for row in rows),
    }, unit_totals)
    return _supplier_purchase_summary_columns(), rows, summary


def _build_material_purchase_report(filters, *, row_limit=None):
    rows = _build_material_purchase_summary_report(filters, row_limit=row_limit)
    unit_totals = {}
    for row in rows:
        unit_label = row.get('unit') or '未设单位'
        unit_totals[unit_label] = unit_totals.get(unit_label, 0.0) + _safe_float(row['order_quantity'])
    summary = _apply_mixed_unit_summary({
        'count': len(rows),
        'quantity': sum(row['order_quantity'] for row in rows),
        'amount': sum(row['amount'] for row in rows),
    }, unit_totals)
    return _material_purchase_summary_columns(), rows, summary


def _build_purchase_price_report(filters, *, row_limit=None):
    rows = _build_purchase_price_analysis_report(filters, row_limit=row_limit)
    unit_totals = {}
    for row in rows:
        unit_label = row.get('unit') or '未设单位'
        unit_totals[unit_label] = unit_totals.get(unit_label, 0.0) + _safe_float(row['quantity'])
    summary = _apply_mixed_unit_summary({
        'count': len(rows),
        'quantity': sum(row['quantity'] for row in rows),
        'amount': sum(row['amount'] for row in rows),
    }, unit_totals)
    return _purchase_price_analysis_columns(), rows, summary


def _sql_paged_purchase_execution_report(filters, *, row_limit=None):
    """采购订单执行 SQL 分页 builder（BUG-2026-09-07-011）：返回 (columns, rows, summary, total)。"""
    columns = _purchase_order_execution_columns()
    # AGENTS.md 报表仓库必填，无仓库不返回数据（采购 4 表显式 all_warehouses=True 除外）
    if not filters.get('all_warehouses') and not filters.get('warehouse_id') and not filters.get('warehouse'):
        return columns, [], {'count': 0, 'quantity': 0, 'amount': 0}, 0
    limit = REPORT_ROW_LIMIT if row_limit is None else row_limit
    receipts = _purchase_completed_receipts_subquery(filters, deduct_returns=True)
    received_quantity = func.coalesce(receipts.c.received_quantity, 0)
    returned_quantity = func.coalesce(receipts.c.returned_quantity, 0)
    terminated_quantity = func.coalesce(receipts.c.terminated_quantity, 0)
    remaining = PurchaseOrderItem.quantity - received_quantity - terminated_quantity
    remaining_quantity = case(
        (db.and_(PurchaseOrder.status != 'closed', remaining > 0), remaining),
        else_=0,
    )
    base = _purchase_order_item_query(filters).outerjoin(receipts, receipts.c.item_id == PurchaseOrderItem.id)
    if filters.get('_skip_summary') and filters.get('_known_total') is not None:
        total = int(filters['_known_total'])
        summary = {'count': total, 'quantity': 0, 'amount': 0}
    else:
        total = base.count()
        # 汇总必须基于 distinct 后的明细行：warehouse 分支 outerjoin 入库单会
        # 把同一采购行展开多行，直接 sum 会按入库行数放大（金额/数量失真）。
        sub = base.with_entities(
            PurchaseOrderItem.id,
            PurchaseOrderItem.quantity,
            PurchaseOrderItem.price,
            PurchaseOrderItem.amount,
            func.coalesce(func.nullif(Unit.name, ''), '未设单位').label('unit_name'),
        ).distinct().subquery()
        unit_rows = db.session.query(
            sub.c.unit_name,
            func.count(sub.c.id),
            func.coalesce(func.sum(sub.c.quantity), 0),
            func.coalesce(func.sum(
                func.coalesce(func.nullif(sub.c.amount, 0), sub.c.quantity * sub.c.price)), 0),
        ).group_by(sub.c.unit_name).all()
        unit_totals = {u or '未设单位': _safe_float(q) for u, _, q, _ in unit_rows}
        summary = _apply_mixed_unit_summary({
            'count': sum(int(c or 0) for _, c, _, _ in unit_rows),
            'quantity': sum(_safe_float(q) for _, _, q, _ in unit_rows),
            'amount': sum(_safe_float(a) for _, _, _, a in unit_rows),
        }, unit_totals)
    today_value = date.today()
    promise = PurchaseOrderItem.confirmed_receipt_date
    original = PurchaseOrder.expected_date
    promises = _purchase_commitment_posted()
    drafts = _purchase_pending_draft_receipts_subquery(filters=filters)
    report_wh = None if filters.get('all_warehouses') else filters.get('warehouse_id')
    base = base.outerjoin(promises, promises.c.item_id == PurchaseOrderItem.id)
    base = base.outerjoin(drafts, drafts.c.item_id == PurchaseOrderItem.id)
    draft_quantity = func.coalesce(drafts.c.draft_quantity, 0)
    posted = func.coalesce(promises.c.posted, 0)
    if report_wh:
        promise = case((PurchaseOrderItem.confirmed_warehouse_id == report_wh, promise), else_=None)
    used = func.max(0, posted - func.coalesce(PurchaseOrderItem.confirmed_receipt_base_qty, 0))
    confirmed = func.max(0, func.coalesce(PurchaseOrderItem.confirmed_receipt_quantity, 0) - used)
    expected_date = case(
        (db.or_(promise.is_(None), confirmed <= STOCK_COMPARE_EPSILON), original),
        (db.and_(confirmed < remaining_quantity - STOCK_COMPARE_EPSILON, original < promise), original),
        else_=promise,
    )
    overdue_days_expr = case(
        (db.and_(
            expected_date.isnot(None),
            remaining_quantity > STOCK_COMPARE_EPSILON,
            PurchaseOrder.status.notin_(('completed', 'closed')),
            expected_date < today_value,
        ), func.julianday(today_value.isoformat()) - func.julianday(expected_date)),
        else_=0,
    )
    sort_map = dict(
        _PURCHASE_EXECUTION_SORT_MAP,
        received_quantity=received_quantity,
        returned_quantity=returned_quantity,
        remaining_quantity=remaining_quantity,
        pending_receive_quantity=draft_quantity,
        remaining_to_push=case((PurchaseOrder.status == 'closed', 0), else_=_purchase_in_transit_line_expr()),
        received_amount=received_quantity * PurchaseOrderItem.price,
        remaining_amount=remaining_quantity * PurchaseOrderItem.price,
        overdue_days=overdue_days_expr,
        expected_date=expected_date,
    )
    query = _sql_order_by(
        base, sort_map,
        filters.get('sort_field'), filters.get('sort_order'),
        (PurchaseOrder.date.desc(), PurchaseOrder.order_no.desc(), PurchaseOrderItem.id.desc()),
        PurchaseOrderItem.id,
    ).add_columns(received_quantity, returned_quantity, terminated_quantity, posted, draft_quantity).options(
        joinedload(PurchaseOrderItem.purchase_order).joinedload(PurchaseOrder.supplier),
        joinedload(PurchaseOrderItem.purchase_order).joinedload(PurchaseOrder.purchase_request),
        joinedload(PurchaseOrderItem.material).joinedload(Material.unit),
    )
    if filters.get('export') == 'excel':
        items = _report_check_row_limit(query, limit, '采购执行明细导出').all()
    else:
        page = max(int(filters.get('page') or 1), 1)
        page_size = max(int(filters.get('page_size') or 20), 1)
        offset = (page - 1) * page_size
        items = query.offset(offset).limit(page_size).all() if offset < total else []
    rows = []
    for item, rec_qty, ret_qty, term_qty, committed, draft in items:
        row = _purchase_execution_row(item, today_value, rec_qty, ret_qty, term_qty, committed, report_wh, draft)
        if row is not None:
            rows.append(row)
    return columns, rows, summary, total
