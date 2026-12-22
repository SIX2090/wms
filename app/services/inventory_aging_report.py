"""按仓库和业务日期构造库存库龄报表。"""
from datetime import date

from sqlalchemy.orm import selectinload

from core.settings import get_system_setting
from models import Material, StockTransaction, Warehouse
from services.ledger_references import _ledger_document_date_map
from services.report_filters import (
    _hide_report_prices, _material_filter_clause, _parse_positive_int, _safe_float,
    _warehouse_scoped_txn_condition,
)
from services.report_material_category import report_category_clause
from services.stock_primitives import _filter_txn_list_by_warehouse_scope, get_warehouse_stock_quantities
from utils import STOCK_COMPARE_EPSILON


def _build_inventory_aging_report(filters):
    """《库存库龄分布表》：按本仓库存与入库流水业务日期 FIFO 倒推 4 档库龄与资金占比。"""
    from services.aging_return_reports import (
        compute_fifo_aging_buckets, inventory_aging_columns, summarize_inventory_aging_rows,
    )
    from services.stock_report_flow import is_opening_transaction, stock_report_flow

    include_prices = bool(filters.get('include_prices', True))
    cols = inventory_aging_columns()
    warehouse = None
    if filters.get('warehouse_id'):
        warehouse = Warehouse.query.get(filters['warehouse_id'])
    elif filters.get('warehouse'):
        warehouse = Warehouse.query.filter_by(name=filters['warehouse']).first()
    if warehouse is None:
        cols_out, _ = _hide_report_prices(cols, [], include_prices)
        return cols_out, [], {'count': 0, 'quantity': 0}

    stock_map = get_warehouse_stock_quantities(warehouse)
    query = Material.query.options(
        selectinload(Material.category),
        selectinload(Material.unit),
    ).order_by(Material.code.asc(), Material.id.asc())
    category_clause = report_category_clause(filters.get('category_id'))
    if category_clause is not None:
        query = query.filter(category_clause)
    mat_clause = _material_filter_clause(filters.get('material_code'))
    if mat_clause is not None:
        query = query.filter(mat_clause)
    if filters.get('material_id'):
        query = query.filter(Material.id == filters['material_id'])
    materials = query.all()

    hide_zero = bool(filters.get('hide_zero'))
    as_of = filters.get('end_date') or date.today()
    idle_days = max(1, _parse_positive_int(get_system_setting('stock_idle_days', 90), 90))

    lots_by_mat = {}
    future_delta_by_mat = {}
    mat_ids = [m.id for m in materials]
    if mat_ids:
        wh_filters = {
            'warehouse': warehouse.name or '',
            'warehouse_id': warehouse.id,
            'warehouse_code': warehouse.code or '',
        }
        loc_names, wh_cond, wid = _warehouse_scoped_txn_condition(wh_filters)
        verify_scope = set(loc_names) | {warehouse.name or '', warehouse.code or ''}
        txn_q = StockTransaction.query
        if wh_cond is not None:
            txn_q = txn_q.filter(wh_cond)
        mat_set = set(mat_ids)
        if len(mat_ids) <= 300:
            txn_q = txn_q.filter(StockTransaction.material_id.in_(mat_ids))

        doc_nets = {}
        standalone_lots = {}
        last_id = 0
        while True:
            batch = txn_q.filter(StockTransaction.id > last_id).order_by(StockTransaction.id).limit(1000).all()
            if not batch:
                break
            last_id = batch[-1].id
            batch = _filter_txn_list_by_warehouse_scope(
                batch, loc_names, wid, verify_transfer_scope=verify_scope,
            )
            if len(mat_ids) > 300:
                batch = [t for t in batch if t.material_id in mat_set]
            if not batch:
                continue
            dates = _ledger_document_date_map(batch)
            for txn in batch:
                txn_date = dates.get(txn.id) or (txn.created_at.date() if txn.created_at else None)
                if txn_date is None:
                    continue
                qty = _safe_float(txn.quantity)
                if abs(qty) < STOCK_COMPARE_EPSILON:
                    continue
                if txn_date > as_of:
                    future_delta_by_mat[txn.material_id] = future_delta_by_mat.get(txn.material_id, 0.0) + qty
                    continue
                t_type = (txn.transaction_type or '').strip().lower()
                incoming, _outgoing = stock_report_flow(txn, original_document_known=txn.id in dates)
                is_in_like = (
                    is_opening_transaction(txn)
                    or incoming != 0
                    or t_type in (
                        'in', 'transfer_in', 'adjustment_in', 'check_in', 'subcontract_receive',
                        'revert_in', 'revert_transfer_in', 'revert_adjustment_in', 'revert_subcontract_receive',
                        'adjust_in_item', 'delete_in_item', 'add_in_item',
                    )
                )
                if not is_in_like:
                    continue
                ref_type = (txn.reference_type or '').strip()
                ref_id = txn.reference_id
                if ref_type and ref_id:
                    key = (txn.material_id, ref_type, ref_id)
                    rec = doc_nets.get(key)
                    if rec is None:
                        doc_nets[key] = {'date': txn_date, 'quantity': qty}
                    else:
                        rec['quantity'] += qty
                        if txn_date > rec['date']:
                            rec['date'] = txn_date
                elif qty > 0:
                    standalone_lots.setdefault(txn.material_id, []).append({'date': txn_date, 'quantity': qty})

        for (mid, _, _), rec in doc_nets.items():
            if rec['quantity'] > STOCK_COMPARE_EPSILON:
                lots_by_mat.setdefault(mid, []).append({'date': rec['date'], 'quantity': rec['quantity']})
        for mid, extra in standalone_lots.items():
            lots_by_mat.setdefault(mid, []).extend(extra)

    scoped_ids = None
    if not hide_zero:
        from services.warehouse_material_scope import get_warehouse_scoped_material_ids
        scoped_ids = get_warehouse_scoped_material_ids(warehouse)

    candidates = []
    for m in materials:
        qty = _safe_float(stock_map.get(m.id, 0.0)) - future_delta_by_mat.get(m.id, 0.0)
        if abs(qty) < STOCK_COMPARE_EPSILON:
            qty = 0.0
            if hide_zero:
                continue
            if scoped_ids is not None and m.id not in scoped_ids and not (filters.get('material_code') or filters.get('material_id')):
                continue
        candidates.append((m, qty))

    rows = []
    for m, qty in candidates:
        fb_date = m.created_at.date() if getattr(m, 'created_at', None) else None
        aging = compute_fifo_aging_buckets(
            qty, lots_by_mat.get(m.id, ()), as_of, idle_days=idle_days, fallback_date=fb_date,
        )
        price = round(_safe_float(m.price), 4)
        stock_val = round(max(0.0, aging['stock']) * price, 2) if aging['stock'] > 0 else 0.0
        a_0_30 = round(aging['age_0_30_qty'] * price, 2)
        a_31_90 = round(aging['age_31_90_qty'] * price, 2)
        a_91_180 = round(aging['age_91_180_qty'] * price, 2)
        a_180_plus = round(aging['age_180_plus_qty'] * price, 2)
        over_90_ratio = round((a_91_180 + a_180_plus) / stock_val * 100.0, 2) if stock_val > STOCK_COMPARE_EPSILON else 0.0
        rows.append({
            'material_code': m.code or '',
            'material_name': m.name or '',
            'spec': m.spec or '',
            'category': m.category.name if m.category else '未分类',
            'unit': m.unit.name if m.unit else '',
            'stock': aging['stock'],
            'age_0_30_qty': aging['age_0_30_qty'],
            'age_31_90_qty': aging['age_31_90_qty'],
            'age_91_180_qty': aging['age_91_180_qty'],
            'age_180_plus_qty': aging['age_180_plus_qty'],
            'oldest_age_days': aging['oldest_age_days'],
            'aging_status': aging['aging_status'],
            'is_idle': aging['is_idle'],
            'price': price if include_prices else None,
            'stock_value': stock_val if include_prices else None,
            'age_0_30_amount': a_0_30 if include_prices else None,
            'age_31_90_amount': a_31_90 if include_prices else None,
            'age_91_180_amount': a_91_180 if include_prices else None,
            'age_180_plus_amount': a_180_plus if include_prices else None,
            'over_90_value_ratio_pct': over_90_ratio,
            'remark': aging['remark'],
        })

    rows.sort(
        key=lambda r: (
            -(r['oldest_age_days'] if r['oldest_age_days'] is not None else -1),
            -(r['stock_value'] if r['stock_value'] is not None else r['stock']),
            r['material_code'],
        )
    )
    summary = summarize_inventory_aging_rows(rows, include_prices=include_prices)
    cols_out, rows_out = _hide_report_prices(cols, rows, include_prices)
    return cols_out, rows_out, summary
