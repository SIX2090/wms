"""只读仓库月报：按所选完整自然月期间、每种物料汇总库存事实。"""
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import urlencode

from sqlalchemy import func
from sqlalchemy.orm import joinedload

from db import db
from models import AfterSaleOutOrderItem, InOrderItem, Material, OutOrderItem, StockTransaction, Warehouse
from services.ledger_references import _ledger_document_date_map
from services.print_report_values import visible_report_data
from services.report_filters import _material_filter_clause, _supplier_filter_clause, _safe_float, _warehouse_scoped_txn_condition
from services.report_material_category import report_material_scope
from services.stock_primitives import _filter_txn_list_by_warehouse_scope, resolve_inventory_warehouse_id
from services.stock_report_flow import is_opening_transaction, stock_report_flow
FIELDS = ('beginning_quantity', 'in_quantity', 'out_quantity', 'ending_quantity')


def _month_period(filters):
    def _parse_month(key, legacy):
        value = filters.get(key)
        if value:
            if len(value) != 7:
                raise ValueError('月份格式应为 YYYY-MM')
            return date.fromisoformat(value + '-01')
        return (filters.get(legacy) or date.today()).replace(day=1)
    start, end = _parse_month('start_month', 'start_date'), _parse_month('end_month', 'end_date')
    if start > end:
        raise ValueError('结束月份不能早于开始月份')
    return start, end


def build_warehouse_monthly_report(filters):
    """分页与输出共用期间物料行集；期初取期间前余额、期末取期间末余额。"""
    # 说明放在表头；原字段仍保留在行数据中，兼容已有自定义模板。
    columns = [column for column in _warehouse_monthly_columns()
               if column['field'] not in ('remark', 'transaction_count')]
    start, end = _month_period(filters)
    summary = {'count': 0, 'material_count': 0, 'quantity': 0, 'amount': 0,
               'start_month': start.strftime('%Y-%m'), 'end_month': end.strftime('%Y-%m'),
               'unit_totals': []}
    wid = filters.get('warehouse_id') or resolve_inventory_warehouse_id(
        filters.get('warehouse') or filters.get('warehouse_code'))
    warehouse = db.session.get(Warehouse, wid) if wid else None
    if warehouse is None:
        return columns, [], summary
    scope = dict(filters, warehouse_id=warehouse.id, warehouse=warehouse.name,
                 warehouse_code=warehouse.code)
    names, condition, wid = _warehouse_scoped_txn_condition(scope)
    query = Material.query.options(joinedload(Material.unit))
    material_scope = report_material_scope(filters)
    if material_scope is not None:
        query = query.filter(material_scope)
    if filters.get('supplier_id'):
        query = query.filter(Material.supplier_id == filters['supplier_id'])
    supplier = _supplier_filter_clause(filters.get('supplier'))
    if supplier is not None:
        query = query.join(Material.supplier).filter(supplier)
    clause = _material_filter_clause(filters.get('material_code'))
    if clause is not None:
        query = query.filter(clause)
    materials = {item.id: item for item in query.all()}
    if not materials:
        return columns, [], summary
    transactions = StockTransaction.query
    if condition is not None:
        transactions = transactions.filter(condition)
    if (
        material_scope is not None
        or filters.get('supplier_id')
        or supplier is not None
        or clause is not None
    ):
        transactions = transactions.filter(StockTransaction.material_id.in_(query.with_entities(Material.id)))
    opening = defaultdict(Decimal)
    def _new_bucket():
        return dict(in_quantity=Decimal(0), out_quantity=Decimal(0), in_amount=Decimal(0),
                    out_amount=Decimal(0), subcontract_in_estimate_amount=Decimal(0),
                    subcontract_out_estimate_amount=Decimal(0), transaction_count=0, document_keys=set(),
                    in_without_price=defaultdict(Decimal), out_without_price=defaultdict(Decimal))
    buckets = defaultdict(_new_bucket)
    last_id = 0
    cutoff = _month_end(end)
    while True:
        batch = transactions.filter(StockTransaction.id > last_id).order_by(StockTransaction.id).limit(500).all()
        if not batch:
            break
        last_id = batch[-1].id
        batch = _filter_txn_list_by_warehouse_scope(
            [txn for txn in batch if txn.material_id in materials], names, wid,
            verify_transfer_scope=set(names) | {warehouse.name, warehouse.code},
            end_date=cutoff,
        )
        if not batch:
            continue
        dates = _ledger_document_date_map(batch)
        period_batch = []
        for txn in batch:
            day = dates.get(txn.id) or (txn.created_at or datetime.min).date()
            if day > cutoff:
                continue
            qty = Decimal(str(txn.quantity or 0))
            if day < start or is_opening_transaction(txn):
                opening[txn.material_id] += qty
                continue
            period_batch.append(txn)
        if not period_batch:
            continue
        prices = _monthly_txn_price_map(period_batch)
        for txn in period_batch:
            bucket = buckets[txn.material_id]
            incoming, outgoing = stock_report_flow(txn, original_document_known=txn.id in dates)
            bucket['in_quantity'] += incoming
            bucket['out_quantity'] += outgoing
            document_key = ((txn.reference_type, txn.reference_id) if txn.reference_type and txn.reference_id
                            else ('stock_transaction', txn.id))
            bucket['transaction_count'] += 1
            bucket['document_keys'].add(document_key)
            if txn.reference_type in WAREHOUSE_MONTHLY_PRICED_REFERENCE_TYPES and txn.id not in prices:
                bucket['in_without_price'][document_key] += incoming
                bucket['out_without_price'][document_key] += outgoing
                continue
            price = prices.get(txn.id, materials[txn.material_id].price or 0)
            unit_price = Decimal(str(price))
            bucket['in_amount'] += incoming * unit_price
            bucket['out_amount'] += outgoing * unit_price
            if txn.reference_type == 'subcontract_receive':
                bucket['subcontract_in_estimate_amount'] += incoming * unit_price
                bucket['subcontract_out_estimate_amount'] += outgoing * unit_price
    totals = defaultdict(lambda: {field: Decimal(0) for field in FIELDS})
    rows = []
    for mid, material in sorted(materials.items(), key=lambda pair: (pair[1].code or '', pair[0])):
        bucket = buckets.get(mid, _new_bucket())
        beginning = opening[mid]
        balance = beginning + bucket['in_quantity'] - bucket['out_quantity']
        unit = material.unit.name if material.unit else '未设单位'
        # 显式按完整物料编码核对时允许显示零行；常规浏览不铺开其他仓物料。
        exact_requested = filters.get('material_code') == material.code
        if not (beginning or bucket['transaction_count'] or exact_requested):
            continue
        if filters.get('hide_zero') and balance == 0:
            continue
        params = dict(warehouse_id=warehouse.id, material_id=mid, material_code=material.code,
                      start_date=start.isoformat(), end_date=cutoff.isoformat())
        row = dict(material_code=material.code or '',
                   material_name=material.name or '', spec=material.spec or '', unit=unit,
                   beginning_quantity=float(beginning), ending_quantity=float(balance),
                   storage_location=(material.storage_location or '').strip(),
                   price=float(material.price or 0),
                   inventory_amount=float((balance * Decimal(str(material.price or 0))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                   document_count=len(bucket['document_keys']), transaction_count=bucket['transaction_count'],
                   remark='出入库金额按来源单据实际单价，原价缺失时标为待核并另列参考估值。委外收货及其冲回按物料当前参考价估值，加工费单列在收货单。按参考价计价的业务及期末库存沿用参考估值。期间内期初建账/差额统一归入期初；可追溯的出入库错单更正计入原业务期间及原方向（含领料反提交）。',
                   ledger_url='/report/view/ledger?' + urlencode(params))
        row.update({key: float(bucket[key].quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)) if 'amount' in key else float(bucket[key])
                    for key in ('in_quantity', 'out_quantity', 'in_amount', 'out_amount',
                                'subcontract_in_estimate_amount', 'subcontract_out_estimate_amount')})
        # 保留已核实单据金额，避免存在部分缺价单据置空 in_amount/out_amount 时丢失已核金额。
        row['in_verified_amount'] = row['in_amount']
        row['out_verified_amount'] = row['out_amount']
        pending_labels = []
        for direction, label in (('in', '入库'), ('out', '出库')):
            pending = bucket[f'{direction}_without_price'].values()
            row[f'{direction}_without_price_quantity'] = float(sum(pending))
            estimate = None
            if any(pending):
                row[f'{direction}_amount'] = None
                estimate = float((sum(pending) * Decimal(str(material.price or 0))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
                pending_labels.append(f'{label}原价待核')
            row[f'{direction}_reference_amount'] = estimate
        row['price_status'] = '、'.join(pending_labels)
        rows.append(row)
        totals[unit]['beginning_quantity'] += beginning
        totals[unit]['ending_quantity'] += balance
        totals[unit]['in_quantity'] += bucket['in_quantity']
        totals[unit]['out_quantity'] += bucket['out_quantity']
    summary.update(count=len(rows), material_count=len(rows),
                   unit_totals=[dict(unit=unit, **{k:float(v) for k,v in values.items()}) for unit,values in sorted(totals.items())],
                   quantity=float(sum(v['ending_quantity'] for v in totals.values())) if len(totals) <= 1 else None,
                   amount=float(sum((Decimal(str(r['inventory_amount'])) for r in rows), Decimal(0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)))
    for direction in ('in', 'out'):
        key = direction + '_verified_amount'
        summary[key] = float(sum(Decimal(str(row[key])) for row in rows))
    return columns, rows, summary


WAREHOUSE_MONTHLY_PRICED_REFERENCE_TYPES = ('in_order', 'out_order', 'after_sale_out_order')


def _warehouse_monthly_columns():
    return [
        {'field': 'material_code', 'title': '物料编码', 'link_field': 'ledger_url'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'beginning_quantity', 'title': '期初数量'},
        {'field': 'in_quantity', 'title': '入库数量'},
        {'field': 'out_quantity', 'title': '出库数量'},
        {'field': 'ending_quantity', 'title': '期末结存'},
        {'field': 'storage_location', 'title': '库位'},
        {'field': 'price', 'title': '单价', 'type': 'money'},
        {'field': 'in_amount', 'title': '入库金额', 'type': 'money'},
        {'field': 'out_amount', 'title': '出库金额', 'type': 'money'},
        {'field': 'price_status', 'title': '原价状态'},
        {'field': 'in_verified_amount', 'title': '入库已核金额', 'type': 'money'},
        {'field': 'out_verified_amount', 'title': '出库已核金额', 'type': 'money'},
        {'field': 'in_without_price_quantity', 'title': '入库待核数量', 'type': 'number'},
        {'field': 'out_without_price_quantity', 'title': '出库待核数量', 'type': 'number'},
        {'field': 'in_reference_amount', 'title': '入库缺价参考估值', 'type': 'money'},
        {'field': 'out_reference_amount', 'title': '出库缺价参考估值', 'type': 'money'},
        {'field': 'subcontract_in_estimate_amount', 'title': '其中：委外收货参考估值', 'type': 'money'},
        {'field': 'subcontract_out_estimate_amount', 'title': '其中：委外收货冲回参考估值', 'type': 'money'},
        {'field': 'inventory_amount', 'title': '库存金额', 'type': 'money'},
        {'field': 'document_count', 'title': '单据数量'},
        {'field': 'transaction_count', 'title': '流水数量'},
        {'field': 'remark', 'title': '备注'},
    ]


def _month_start(value):
    return value.replace(day=1)


def _shift_month_start(month_start, offset):
    month_index = month_start.month - 1 + offset
    year = month_start.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, 1)


def _iter_month_starts(start_month, end_month):
    current = start_month
    while current <= end_month:
        yield current
        current = _shift_month_start(current, 1)


def _month_end(value):
    return _shift_month_start(_month_start(value), 1) - timedelta(days=1)


def _monthly_txn_price_map(transactions):
    """批量解析月报流水的实际单价 {txn_id: unit_price}（BUG-2026-09-07-005）。

    月报此前一律「数量 × 物料当前单价」估算金额，历史月份单价变动后失真。
    有实际单价的来源单据按单据明细加权价（sum(amount)/sum(quantity)，
    同单同物料多行合并）：in_order / out_order / after_sale_out_order；
    无单价语义的类型（transfer/adjustment/check/opening/requisition 等）
    与解析不到的行不出现在返回表。调用方区分预期有原价和无单据价语义的流水。
    同一张单只发起一次分组聚合查询，避免逐行 N+1。
    """
    ref_groups = {}
    for t in transactions:
        if t.reference_type in WAREHOUSE_MONTHLY_PRICED_REFERENCE_TYPES and t.reference_id:
            ref_groups.setdefault(t.reference_type, set()).add(t.reference_id)
    price_maps = {}
    if ref_groups.get('in_order'):
        rows = db.session.query(
            InOrderItem.in_order_id, InOrderItem.material_id,
            func.coalesce(func.sum(InOrderItem.amount), 0),
            func.coalesce(func.sum(InOrderItem.quantity), 0),
        ).filter(InOrderItem.in_order_id.in_(ref_groups['in_order']))\
         .group_by(InOrderItem.in_order_id, InOrderItem.material_id)\
         .having(func.count(InOrderItem.amount) == func.count()).all()
        price_maps['in_order'] = {
            (oid, mid): (_safe_float(amt) / _safe_float(qty) if _safe_float(qty) else None)
            for oid, mid, amt, qty in rows
        }
    if ref_groups.get('out_order'):
        rows = db.session.query(
            OutOrderItem.out_order_id, OutOrderItem.material_id,
            func.coalesce(func.sum(OutOrderItem.amount), 0),
            func.coalesce(func.sum(OutOrderItem.quantity), 0),
        ).filter(OutOrderItem.out_order_id.in_(ref_groups['out_order']))\
         .group_by(OutOrderItem.out_order_id, OutOrderItem.material_id)\
         .having(func.count(OutOrderItem.amount) == func.count()).all()
        price_maps['out_order'] = {
            (oid, mid): (_safe_float(amt) / _safe_float(qty) if _safe_float(qty) else None)
            for oid, mid, amt, qty in rows
        }
    if ref_groups.get('after_sale_out_order'):
        rows = db.session.query(
            AfterSaleOutOrderItem.after_sale_out_order_id, AfterSaleOutOrderItem.material_id,
            func.coalesce(func.sum(AfterSaleOutOrderItem.amount), 0),
            func.coalesce(func.sum(AfterSaleOutOrderItem.quantity), 0),
        ).filter(AfterSaleOutOrderItem.after_sale_out_order_id.in_(ref_groups['after_sale_out_order']))\
         .group_by(AfterSaleOutOrderItem.after_sale_out_order_id, AfterSaleOutOrderItem.material_id)\
         .having(func.count(AfterSaleOutOrderItem.amount) == func.count()).all()
        price_maps['after_sale_out_order'] = {
            (oid, mid): (_safe_float(amt) / _safe_float(qty) if _safe_float(qty) else None)
            for oid, mid, amt, qty in rows
        }
    prices = {}
    for t in transactions:
        mapping = price_maps.get(t.reference_type)
        if not mapping:
            continue
        price = mapping.get((t.reference_id, t.material_id))
        if price is not None:
            prices[t.id] = price
    return prices


def _build_warehouse_monthly_report(filters):
    columns, rows, summary = build_warehouse_monthly_report(filters)
    if not filters.get('include_prices', True):
        columns, rows = visible_report_data(columns, rows, include_prices=False)
        summary.pop('amount', None)
        summary.pop('in_verified_amount', None)
        summary.pop('out_verified_amount', None)
    return columns, rows, summary
