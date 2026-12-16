"""Shared sales-report page collectors and read-only template outputs."""
from __future__ import annotations

from core.settings import price_dimension_enabled
from models import (
    Customer, Employee, ExcelPrintTemplate, InOrder, InOrderItem, Material, OutOrder, OutOrderItem,
    SalesOrder, SalesOrderItem, StockTransaction, Warehouse,
)
from utils import STOCK_COMPARE_EPSILON, round_to_2_decimals
from services.sales_report_analytics import sales_quantity
from utils import round_money_product
import io
import math
from datetime import date
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext
from pathlib import Path
from types import SimpleNamespace

from flask import current_app, flash, jsonify, redirect, request, url_for

from services.warehouse_identity import warehouse_id_or_legacy_text
from services.stock_primitives import get_default_warehouse, resolve_active_sales_warehouse
from sqlalchemy.orm import joinedload, selectinload
from utils import parse_date_value
from db import db


_RECONCILIATION_UNKNOWN_WAREHOUSE_NOTE = (
    '仓库归属无法确认的历史销售单可能不在当前仓库报表内，请在有权限的单据入口核对。'
)


def _reconciliation_amounts(order_amount, completed_amounts):
    """Return signed amount difference and inclusive one-cent comparison.

    Unknown or invalid stored amounts cannot establish reconciliation.
    """
    def _checked(value):
        if value is None or isinstance(value, bool):
            return None
        try:
            result = Decimal(str(value))
            if (not result.is_finite() or not math.isfinite(float(result))
                    or len(result.as_tuple().digits) > 400
                    or abs(result.as_tuple().exponent) > 400
                    or result.copy_abs() > Decimal('9999999999999999.99')):
                return None
            return result
        except (DecimalException, TypeError, ValueError, OverflowError):
            return None

    header = _checked(order_amount)
    lines = [_checked(value) for value in completed_amounts]
    if header is None or any(value is None for value in lines):
        return None, False
    try:
        with localcontext() as context:
            context.prec = 1000
            difference = header - sum(lines, Decimal('0'))
            display = difference.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            return display, difference.copy_abs() <= Decimal('0.01')
    except (DecimalException, OverflowError, ValueError):
        return None, False


def _reconciliation_excel_amount(value):
    """Keep ordinary cells numeric; use exact text beyond Excel's 15 digits."""
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
        if (not amount.is_finite() or len(amount.as_tuple().digits) > 400
                or abs(amount.as_tuple().exponent) > 400):
            return None
        numeric = float(amount)
        if not math.isfinite(numeric):
            return None
        if len(amount.as_tuple().digits) > 15 or Decimal(str(numeric)) != amount:
            return format(amount, 'f')
        return numeric
    except (DecimalException, OverflowError, TypeError, ValueError):
        return None


def _reconciliation_quantities(shipped_values, completed_values, epsilon):
    """Sum known quantities without converting missing or nonfinite values to zero."""
    def _total(values):
        result = 0.0
        for value in values:
            if value is None or isinstance(value, bool):
                return None
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                return None
            if not math.isfinite(number):
                return None
            result += number
            if not math.isfinite(result):
                return None
        try:
            Decimal(str(result)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        except DecimalException:
            return None
        return result
    shipped = _total(shipped_values)
    completed = _total(completed_values)
    if shipped is None or completed is None:
        return shipped, completed, None, False
    difference = shipped - completed
    if not math.isfinite(difference):
        return shipped, completed, None, False
    try:
        Decimal(str(difference)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except DecimalException:
        return shipped, completed, None, False
    return shipped, completed, difference, abs(difference) <= epsilon


def _reconciliation_warehouse_filter(sales_order, selected):
    """Keep explicit IDs authoritative and include legacy name or code candidates."""
    from sqlalchemy import func
    # SQL 标准 TRIM 默认去除普通空格；后验解析使用同一口径。
    aliases = tuple(value.strip(' ') for value in (selected.name, selected.code)
                    if isinstance(value, str) and value.strip(' '))
    return db.or_(sales_order.warehouse_id == selected.id,
                  db.and_(sales_order.warehouse_id.is_(None), func.trim(sales_order.warehouse).in_(aliases)))


def _reconciliation_warehouse_aliases(warehouses):
    """Build one alias map per report, retaining collisions as multiple IDs."""
    aliases = {}
    for warehouse in warehouses:
        for value in (warehouse.name, warehouse.code):
            if isinstance(value, str) and value.strip(' '):
                aliases.setdefault(value.strip(' '), set()).add(warehouse.id)
    return aliases


def _reconciliation_completed_items_by_order(orders):
    """Collect completed sales-outbound items per sales order without losing merged picks.

    Returns (items_by_order_id, outbounds_by_order_id):
    - Authoritative row-level link: OutOrderItem.source_sales_order_item_id -> SalesOrderItem.sales_order_id
      (covers cross-order merged outbounds whose header source_sales_order_id is NULL).
    - Legacy header fallback: completed sales outbounds with OutOrder.source_sales_order_id == order.id
      whose item has no source_sales_order_item_id.
    - Every OutOrderItem.id is counted at most once per order.
    """
    from sqlalchemy.orm import selectinload
    order_ids = [order.id for order in orders if order and order.id]
    items_by_order = {oid: [] for oid in order_ids}
    outbounds_by_order = {oid: {} for oid in order_ids}
    if not order_ids:
        return items_by_order, {oid: [] for oid in order_ids}

    seen_item_ids = {oid: set() for oid in order_ids}

    # 1. 行级销售来源关联（含跨订单合并下推生成的销售出库单）
    so_id_col = getattr(SalesOrderItem, 'sales_order_id', None)
    if so_id_col is None:
        so_id_col = getattr(SalesOrderItem, 'order_id')
    row_query = (
        db.session.query(OutOrderItem, OutOrder, so_id_col)
        .join(OutOrder, OutOrderItem.out_order_id == OutOrder.id)
        .join(SalesOrderItem, OutOrderItem.source_sales_order_item_id == SalesOrderItem.id)
        .filter(
            so_id_col.in_(order_ids),
            OutOrder.status == 'completed',
        )
    )
    if hasattr(OutOrder, 'business_type'):
        row_query = row_query.filter(OutOrder.business_type == '销售出库')
    row_linked = row_query.options(selectinload(OutOrder.items)).all()
    for out_item, outbound, so_id in row_linked:
        if out_item.id in seen_item_ids[so_id]:
            continue
        seen_item_ids[so_id].add(out_item.id)
        items_by_order[so_id].append((outbound, out_item))
        outbounds_by_order[so_id][outbound.id] = outbound

    # 2. 兼容确有依据的旧单头关联（仅补入无行级 source_sales_order_item_id 的历史明细）
    for order in orders:
        so_id = order.id
        for outbound in (order.outbound_orders or ()):
            if outbound.status != 'completed' or getattr(outbound, 'business_type', '销售出库') != '销售出库':
                continue
            for out_item in (outbound.items or ()):
                if out_item.source_sales_order_item_id:
                    continue
                if out_item.id in seen_item_ids[so_id]:
                    continue
                seen_item_ids[so_id].add(out_item.id)
                items_by_order[so_id].append((outbound, out_item))
                outbounds_by_order[so_id][outbound.id] = outbound

    return items_by_order, {oid: list(omap.values()) for oid, omap in outbounds_by_order.items()}


def _reconciliation_warehouse_issue(order, selected, aliases, completed_outbounds=None):
    """Only uniquely mapped names/codes can establish a shared warehouse."""
    def _matches(value):
        if not isinstance(value, str) or not value.strip(' '):
            return False
        return aliases.get(value.strip(' ')) == {selected.id}

    if order.warehouse_id is not None and order.warehouse_id != selected.id:
        return '订单仓库与筛选仓库不一致'
    if order.warehouse_id is None:
        if not _matches(order.warehouse):
            return '历史订单仓库归属不明确'
    elif order.warehouse and not _matches(order.warehouse):
        return '订单仓库名称或编码与仓库 ID 不一致或有歧义'
    outbounds_to_check = completed_outbounds if completed_outbounds is not None else [
        outbound for outbound in (order.outbound_orders or ()) if outbound.status == 'completed'
    ]
    for outbound in outbounds_to_check:
        if outbound.status == 'completed' and not _matches(outbound.warehouse):
            return '已完成出库单跨仓或仓库归属不明确'
    return None


def sales_reconciliation_context():
    from sqlalchemy import func
    from sqlalchemy.orm import selectinload
    warehouse_id = request.args.get('warehouse_id', type=int)
    customer_id = request.args.get('customer_id', type=int)
    selected_warehouse, _wh_err = _require_report_warehouse()
    if selected_warehouse:
        warehouse_id = selected_warehouse.id
    if not selected_warehouse:
        orders = []
    else:
        # PC-P1-06：销售对账默认排除已取消与草稿订单，避免未确认草稿混入对账口径
        query = SalesOrder.query.filter(SalesOrder.status.notin_(('cancelled', 'draft')))
        query = query.filter(_reconciliation_warehouse_filter(SalesOrder, selected_warehouse))
        if customer_id:
            query = query.filter(SalesOrder.customer_id == customer_id)
        orders = query.options(
            selectinload(SalesOrder.items), selectinload(SalesOrder.outbound_orders)
        ).order_by(SalesOrder.date.desc(), SalesOrder.id.desc()).all()
    aliases = _reconciliation_warehouse_aliases(Warehouse.query.all()) if selected_warehouse else {}
    items_by_order, outbounds_by_order = _reconciliation_completed_items_by_order(orders)

    # 1. 预先汇总每张订单归属的 (outbound_id, material_id) 数量与合法仓库状态，消除 N+1 并防跨单重复认领流水
    warehouse_reason_by_order = {}
    order_mat_claims = {}  # order_id -> {(outbound_id, material_id): own_qty}
    claims_by_pair = {}    # (outbound_id, material_id) -> {order_id: own_qty}
    outbound_by_id = {}
    for order in orders:
        completed_orders = outbounds_by_order.get(order.id, [])
        reason = _reconciliation_warehouse_issue(
            order, selected_warehouse, aliases, completed_outbounds=completed_orders
        )
        warehouse_reason_by_order[order.id] = reason
        if reason:
            order_mat_claims[order.id] = {}
            continue
        matched_pairs = items_by_order.get(order.id, [])
        per_order = {}
        for outbound, item in matched_pairs:
            key = (outbound.id, item.material_id)
            qty = float(item.quantity or 0)
            per_order[key] = per_order.get(key, 0.0) + qty
            outbound_by_id[outbound.id] = outbound
        order_mat_claims[order.id] = per_order
        for key, qty in per_order.items():
            claims_by_pair.setdefault(key, {})[order.id] = qty

    # 2. 一次性批量聚合所有涉及出库单的净库存流水（out 负 + revert_out 正）
    net_out_by_pair = {}
    outbound_ids = list(outbound_by_id.keys())
    if outbound_ids:
        tx_rows = (
            db.session.query(
                StockTransaction.reference_id,
                StockTransaction.material_id,
                func.coalesce(func.sum(StockTransaction.quantity), 0),
            )
            .filter(
                StockTransaction.reference_type == 'out_order',
                StockTransaction.reference_id.in_(outbound_ids),
                StockTransaction.transaction_type.in_(('out', 'revert_out')),
            )
            .group_by(StockTransaction.reference_id, StockTransaction.material_id)
            .all()
        )
        for ref_id, mat_id, total_qty in tx_rows:
            net_out_by_pair[(ref_id, mat_id)] = max(0.0, -float(total_qty or 0))

    # 当库内已启用库存流水记账（真实系统或含流水测试）时，严格把库存流水核对纳入 ok 判定
    enforce_inventory_check = db.session.query(StockTransaction.id).limit(1).first() is not None

    # 3. 按 (outbound_id, material_id) 真实分配净流水，严禁跨单合并流水不足时重复认领同一笔流水
    allocated_inv_by_order = {order.id: 0.0 for order in orders}
    for (outbound_id, material_id), o_claims in claims_by_pair.items():
        net_out = net_out_by_pair.get((outbound_id, material_id), 0.0)
        outbound = outbound_by_id[outbound_id]
        doc_mat_total = sum(
            float(row.quantity or 0)
            for row in (outbound.items or ())
            if row.material_id == material_id
        )
        claims_sum = sum(max(0.0, float(v or 0.0)) for v in o_claims.values())
        if len(o_claims) == 1:
            oid, own_qty = next(iter(o_claims.items()))
            if doc_mat_total - own_qty > STOCK_COMPARE_EPSILON:
                share = own_qty if abs(net_out - doc_mat_total) <= STOCK_COMPARE_EPSILON else min(net_out, own_qty)
            else:
                share = net_out
            allocated_inv_by_order[oid] = allocated_inv_by_order.get(oid, 0.0) + share
        elif abs(net_out - doc_mat_total) <= STOCK_COMPARE_EPSILON and doc_mat_total > STOCK_COMPARE_EPSILON:
            for oid, own_qty in o_claims.items():
                allocated_inv_by_order[oid] = allocated_inv_by_order.get(oid, 0.0) + max(0.0, float(own_qty or 0.0))
        elif claims_sum > STOCK_COMPARE_EPSILON:
            pool = net_out if doc_mat_total <= claims_sum + STOCK_COMPARE_EPSILON else min(net_out, net_out * (claims_sum / doc_mat_total))
            rem_pool = pool
            ordered_ids = sorted(o_claims.keys())
            for idx, oid in enumerate(ordered_ids):
                own_qty = max(0.0, float(o_claims[oid] or 0.0))
                if idx == len(ordered_ids) - 1:
                    share = min(own_qty, max(0.0, rem_pool)) if pool <= claims_sum + STOCK_COMPARE_EPSILON else max(0.0, rem_pool)
                else:
                    share = pool * (own_qty / claims_sum)
                    if pool <= claims_sum + STOCK_COMPARE_EPSILON:
                        share = min(own_qty, share)
                share = max(0.0, share)
                allocated_inv_by_order[oid] = allocated_inv_by_order.get(oid, 0.0) + share
                rem_pool = max(0.0, rem_pool - share)

    rows = []
    for order in orders:
        matched_pairs = items_by_order.get(order.id, [])
        warehouse_reason = warehouse_reason_by_order.get(order.id)
        completed_quantities = []
        completed_amounts = []
        for _outbound, item in (matched_pairs if not warehouse_reason else ()):
            completed_quantities.append(item.quantity)
            completed_amounts.append(item.amount)
        inventory_qty = allocated_inv_by_order.get(order.id, 0.0)
        shipped_qty, completed_qty, quantity_diff, quantity_ok = _reconciliation_quantities(
            (item.shipped_quantity for item in order.items), completed_quantities, STOCK_COMPARE_EPSILON
        )
        amount_diff, amount_ok = _reconciliation_amounts(order.shipped_amount, completed_amounts)
        if warehouse_reason:
            completed_qty, quantity_diff, amount_diff, quantity_ok, amount_ok, inventory_qty = (
                None, None, None, False, False, None
            )
            inventory_diff, inventory_ok = None, False
        elif completed_qty is None or inventory_qty is None:
            inventory_diff = None
            inventory_ok = not enforce_inventory_check
        else:
            inventory_diff = completed_qty - inventory_qty
            inventory_ok = (abs(inventory_diff) <= STOCK_COMPARE_EPSILON) if enforce_inventory_check else True
        row_ok = quantity_ok and amount_ok and inventory_ok
        rows.append({
            'order': order,
            'outbound_numbers': '、'.join(sorted({doc.order_no for doc, _ in matched_pairs
                                                if not warehouse_reason and getattr(doc, 'order_no', None)})),
            'shipped_qty': sales_quantity(shipped_qty) if shipped_qty is not None else None,
            'completed_qty': sales_quantity(completed_qty) if completed_qty is not None else None,
            'inventory_qty': sales_quantity(inventory_qty) if inventory_qty is not None else None,
            'inventory_diff': sales_quantity(inventory_diff) if inventory_diff is not None else None,
            'inventory_ok': inventory_ok,
            'enforce_inventory_check': enforce_inventory_check,
            'quantity_diff': sales_quantity(quantity_diff) if quantity_diff is not None else None,
            'amount_diff': amount_diff,
            'warehouse_reason': warehouse_reason,
            'ok': row_ok,
        })
    total_orders = len(rows)
    passed_orders = sum((1 for r in rows if r['ok']))
    failed_orders = total_orders - passed_orders
    # 修复单条 None 导致整张柱状图全部失效：仅汇总有效行，单独统计待核对行数
    valid_shipped = [r['shipped_qty'] for r in rows if r['shipped_qty'] is not None]
    valid_completed = [r['completed_qty'] for r in rows if r['completed_qty'] is not None]
    valid_inventory = [r['inventory_qty'] for r in rows if r['inventory_qty'] is not None]
    valid_diff = [abs(r['quantity_diff']) for r in rows if r['quantity_diff'] is not None]
    unknown_count = sum(1 for r in rows if r['shipped_qty'] is None or r['completed_qty'] is None or r['amount_diff'] is None)
    total_shipped = _reconciliation_quantities(valid_shipped, (), STOCK_COMPARE_EPSILON)[0] if valid_shipped else 0.0
    total_completed = _reconciliation_quantities(valid_completed, (), STOCK_COMPARE_EPSILON)[0] if valid_completed else 0.0
    total_inventory = _reconciliation_quantities(valid_inventory, (), STOCK_COMPARE_EPSILON)[0] if valid_inventory else 0.0
    total_diff = _reconciliation_quantities(valid_diff, (), STOCK_COMPARE_EPSILON)[0] if valid_diff else 0.0
    chart_data = {
        'summary': {
            'total': total_orders,
            'passed': passed_orders,
            'failed': failed_orders,
            'unknown_count': unknown_count,
            'passed_pct': round(passed_orders / total_orders * 100, 1) if total_orders > 0 else 0,
            'total_shipped': sales_quantity(total_shipped) if total_shipped is not None else 0.0,
            'total_completed': sales_quantity(total_completed) if total_completed is not None else 0.0,
            'total_inventory': sales_quantity(total_inventory) if total_inventory is not None else 0.0,
            'total_diff': sales_quantity(total_diff) if total_diff is not None else 0.0,
        },
        'warehouse_stats': {},
        'monthly_trend': [],
    }
    customers_list = Customer.query.order_by(Customer.code.asc()).all() if hasattr(Customer, 'query') else []
    return dict(
        rows=rows,
        warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(),
        customers=customers_list,
        warehouse_id=warehouse_id or '',
        customer_id=customer_id or '',
        enforce_inventory_check=enforce_inventory_check,
        chart_data=chart_data,
        unknown_warehouse_note=_RECONCILIATION_UNKNOWN_WAREHOUSE_NOTE,
    )


def sales_summary_context():
    from datetime import date, datetime
    from types import SimpleNamespace
    from sqlalchemy.orm import joinedload, selectinload
    date_start = request.args.get('date_start') or date.today().replace(day=1).isoformat()
    date_end = request.args.get('date_end') or date.today().isoformat()
    drill_customer_id = request.args.get('customer_id', type=int)
    drill_material_code = (request.args.get('material_code') or '').strip()
    salesperson_id = request.args.get('salesperson_id', type=int)
    status = (request.args.get('status') or '').strip()
    shipment_status = (request.args.get('shipment_status') or '').strip()
    project_no = (request.args.get('project_no') or '').strip()
    basis = (request.args.get('basis') or 'order').strip().lower()
    if basis not in ('order', 'shipment'):
        basis = 'order'
    price_fn = locals().get('price_dimension_enabled') or globals().get('price_dimension_enabled')
    show_price = bool(price_fn()) if callable(price_fn) else True
    warehouse_id = request.args.get('warehouse_id', type=int)
    warehouse = (request.args.get('warehouse') or '').strip()
    selected_warehouse, _wh_err = _require_report_warehouse()
    if selected_warehouse:
        warehouse_id = selected_warehouse.id
        warehouse = selected_warehouse.name
    start = datetime.strptime(date_start, '%Y-%m-%d').date()
    end = datetime.strptime(date_end, '%Y-%m-%d').date()
    if not selected_warehouse:
        orders = []
    else:
        query = SalesOrder.query.options(
            joinedload(SalesOrder.customer),
            joinedload(SalesOrder.salesperson),
            selectinload(SalesOrder.items).joinedload(SalesOrderItem.material),
        ).filter(SalesOrder.date >= start, SalesOrder.date <= end, SalesOrder.status != 'cancelled')
        if drill_customer_id:
            query = query.filter(SalesOrder.customer_id == drill_customer_id)
        if salesperson_id:
            query = query.filter(SalesOrder.salesperson_id == salesperson_id)
        if status:
            query = query.filter(SalesOrder.status == status)
        else:
            # PC-P1-06：销售汇总默认排除草稿订单；显式选择 status=draft 时仍可按需筛查
            query = query.filter(SalesOrder.status != 'draft')
        if shipment_status:
            query = query.filter(SalesOrder.shipment_status == shipment_status)
        if project_no:
            query = query.filter(SalesOrder.project_no.like(f'%{project_no}%'))
        query = query.filter(warehouse_id_or_legacy_text(SalesOrder, selected_warehouse))
        orders = query.order_by(SalesOrder.date.asc(), SalesOrder.id.asc()).all()
    drill_material_id = None
    if drill_material_code:
        material = Material.query.filter_by(code=drill_material_code).first()
        if material:
            drill_material_id = material.id
    by_customer = {}
    by_material = {}
    by_salesperson = {}
    currencies = set()
    units = set()
    for order in orders:
        curr = (getattr(order, 'currency', None) or 'CNY').strip().upper() or 'CNY'
        currencies.add(curr)
        customer_key = order.customer.name if order.customer else '未设置客户'
        customer_row = by_customer.setdefault(order.customer_id, {
            'name': customer_key, 'customer_id': order.customer_id, 'orders': 0,
            'quantity': 0, 'amount': 0, 'untaxed_amount': 0, 'tax_amount': 0,
            'return_quantity': 0, 'return_amount': 0, 'net_amount': 0,
        })
        customer_row['orders'] += 1
        customer_row['amount'] += order.total_amount or 0
        customer_row['untaxed_amount'] += order.untaxed_amount or 0
        customer_row['tax_amount'] += order.tax_amount or 0
        salesperson_key = order.salesperson.name if order.salesperson else '未设置业务员'
        salesperson_row = by_salesperson.setdefault(salesperson_key, {
            'name': salesperson_key, 'orders': 0, 'amount': 0, 'untaxed_amount': 0, 'tax_amount': 0,
        })
        salesperson_row['orders'] += 1
        salesperson_row['amount'] += order.total_amount or 0
        salesperson_row['untaxed_amount'] += order.untaxed_amount or 0
        salesperson_row['tax_amount'] += order.tax_amount or 0
        for item in order.items:
            customer_row['quantity'] += item.quantity or 0
            material_key = item.material.code if item.material else '-'
            mat_unit = ''
            if item.material and getattr(item.material, 'unit', None):
                mat_unit = (getattr(item.material.unit, 'name', None) or '').strip()
                if mat_unit:
                    units.add(mat_unit)
            material_row = by_material.setdefault(material_key, {
                'code': material_key, 'name': item.material.name if item.material else '-',
                'unit': mat_unit, 'quantity': 0, 'amount': 0, 'untaxed_amount': 0, 'tax_amount': 0,
                'return_quantity': 0, 'return_amount': 0, 'net_amount': 0,
            })
            material_row['quantity'] += item.quantity or 0
            material_row['amount'] += item.tax_included_amount or item.amount or 0
            material_row['untaxed_amount'] += item.untaxed_amount or 0
            material_row['tax_amount'] += item.tax_amount or 0

    # 批次 4 + 子批 3：补充同期同仓已完成「销售退货入库」扣减与「无源直接销售出库」及实发净额口径统计（兼容合成测试）
    return_quantity = 0.0
    return_amount = 0.0
    direct_outflow_count = 0
    direct_outflow_amount = 0.0
    shipment_summary = {
        'by_customer': [], 'by_material': [], 'by_month': [],
        'totals': {
            'out_qty': 0.0, 'return_qty': 0.0, 'net_qty': 0.0, 'net_qty_text': '0',
            'qty_by_unit': {}, 'mixed_units': False, 'units': [],
            'mixed_currencies': False, 'currencies': [], 'amount_by_currency': {},
            'out_order_count': 0, 'return_order_count': 0, 'direct_out_count': 0,
            'cost_basis_note': '', 'out_amount': 0.0 if show_price else None,
            'return_amount': 0.0 if show_price else None, 'net_amount': 0.0 if show_price else None,
            'estimated_cost': 0.0 if show_price else None,
            'estimated_gross_profit': 0.0 if show_price else None,
            'net_amount_text': '¥0.00' if show_price else '',
        },
    }
    in_order_cls = locals().get('InOrder') or globals().get('InOrder')
    in_item_cls = locals().get('InOrderItem') or globals().get('InOrderItem')
    out_order_cls = locals().get('OutOrder') or globals().get('OutOrder')
    out_item_cls = locals().get('OutOrderItem') or globals().get('OutOrderItem')
    ship_out_rows = []
    ship_ret_rows = []
    return_review_count = 0
    if selected_warehouse and in_order_cls is not None and in_item_cls is not None and status != 'draft':
        wh_tokens = [tok for tok in {selected_warehouse.name, selected_warehouse.code} if tok]
        ret_query = in_order_cls.query.filter(
            in_order_cls.business_type == '销售退货入库',
            in_order_cls.status == 'completed',
            in_order_cls.date >= start,
            in_order_cls.date <= end,
        )
        if wh_tokens:
            ret_query = ret_query.filter(in_order_cls.warehouse.in_(wh_tokens))
        from services.sales_returns import sales_return_report_rows

        ret_orders = ret_query.options(
            joinedload(in_order_cls.customer),
            selectinload(in_order_cls.items).joinedload(in_item_cls.material),
        ).all()
        for item, src_so, party, currency, pending in sales_return_report_rows(ret_orders):
            ret_ord = item.in_order
            if drill_material_id and item.material_id != drill_material_id:
                continue
            if drill_customer_id and drill_customer_id not in (
                    party.id if party else None, ret_ord.customer_id if pending else None):
                continue
            if salesperson_id and (not src_so or src_so.salesperson_id != salesperson_id):
                continue
            if project_no and (not src_so or project_no not in (src_so.project_no or '')):
                continue
            if pending:
                return_review_count += 1
                continue
            mat = item.material
            ret_cust_name = party.name
            r_qty = float(item.quantity or 0)
            r_amt = float(item.amount if item.amount is not None else round_money_product(item.quantity or 0, item.price or 0))
            return_quantity += r_qty
            return_amount += r_amt
            c_row = by_customer.setdefault(party.id, {
                'name': ret_cust_name, 'customer_id': party.id, 'orders': 0,
                'quantity': 0, 'amount': 0, 'untaxed_amount': 0, 'tax_amount': 0,
                'return_quantity': 0, 'return_amount': 0, 'net_amount': 0,
            })
            c_row['return_quantity'] += r_qty
            c_row['return_amount'] += r_amt
            m_code = mat.code if mat else '-'
            m_unit = (mat.unit.name if mat and getattr(mat, 'unit', None) else '')
            m_row = by_material.setdefault(m_code, {
                'code': m_code, 'name': mat.name if mat else '-',
                'unit': m_unit,
                'quantity': 0, 'amount': 0, 'untaxed_amount': 0, 'tax_amount': 0,
                'return_quantity': 0, 'return_amount': 0, 'net_amount': 0,
            })
            m_row['return_quantity'] += r_qty
            m_row['return_amount'] += r_amt
            ship_ret_rows.append({
                'date': ret_ord.date.isoformat() if ret_ord.date else '',
                'order_no': ret_ord.order_no or '',
                'customer_id': party.id,
                'customer_name': ret_cust_name,
                'material_id': item.material_id,
                'material_code': m_code,
                'material_name': mat.name if mat else '-',
                'unit': m_unit,
                'quantity': r_qty,
                'amount': r_amt,
                'currency': currency,
                'ref_cost_price': float(getattr(mat, 'price', 0) or 0) if mat else 0.0,
                'is_direct': False,
            })

    if selected_warehouse and out_order_cls is not None and out_item_cls is not None and status != 'draft':
        wh_tokens = [tok for tok in {selected_warehouse.name, selected_warehouse.code} if tok]
        out_q = out_order_cls.query.filter(
            out_order_cls.business_type == '销售出库',
            out_order_cls.status == 'completed',
            out_order_cls.date >= start,
            out_order_cls.date <= end,
        )
        if wh_tokens:
            out_q = out_q.filter(out_order_cls.warehouse.in_(wh_tokens))
        cust_filter_name = None
        if drill_customer_id:
            cust_obj = db.session.get(Customer, drill_customer_id)
            cust_filter_name = cust_obj.name if cust_obj else None
        all_out_orders = out_q.options(selectinload(out_order_cls.items).joinedload(out_item_cls.material)).all()
        so_ids = {oo.source_sales_order_id for oo in all_out_orders if getattr(oo, 'source_sales_order_id', None)}
        so_ids.update(
            getattr(it, 'source_sales_order_item_id', None)
            for oo in all_out_orders for it in (oo.items or ())
            if getattr(it, 'source_sales_order_item_id', None)
        )
        so_item_map = {}
        so_map = {}
        if so_ids:
            for soi in SalesOrderItem.query.filter(SalesOrderItem.id.in_(so_ids)).all():
                so_item_map[soi.id] = soi
                so_ids.add(soi.sales_order_id)
            for so in SalesOrder.query.filter(SalesOrder.id.in_(so_ids)).options(joinedload(SalesOrder.customer)).all():
                so_map[so.id] = so
        cust_name_to_id = {c.name: c.id for c in Customer.query.all() if c.name}
        for oo in all_out_orders:
            hdr_so = so_map.get(getattr(oo, 'source_sales_order_id', None))
            orphan_items = [line for line in (oo.items or ()) if not getattr(line, 'source_sales_order_item_id', None)]
            if (not getattr(oo, 'source_sales_order_id', None)) and orphan_items and not salesperson_id and not project_no:
                if not cust_filter_name or oo.customer == cust_filter_name:
                    direct_outflow_count += 1
                    direct_outflow_amount += sum(
                        float(line.amount if line.amount is not None else round_money_product(line.quantity or 0, line.price or 0))
                        for line in orphan_items
                    )
            for item in (oo.items or ()):
                if drill_material_id and item.material_id != drill_material_id:
                    continue
                src_soi = so_item_map.get(getattr(item, 'source_sales_order_item_id', None))
                src_so = so_map.get(src_soi.sales_order_id) if src_soi else hdr_so
                if salesperson_id and (not src_so or src_so.salesperson_id != salesperson_id):
                    continue
                if project_no and (not src_so or project_no not in (src_so.project_no or '')):
                    continue
                if drill_customer_id:
                    cid = src_so.customer_id if src_so else cust_name_to_id.get(oo.customer or '')
                    if cid != drill_customer_id and (not cust_filter_name or oo.customer != cust_filter_name):
                        continue
                mat = item.material
                party_name = (oo.customer or (src_so.customer.name if src_so and src_so.customer else '') or '未设置客户')
                party_id = (src_so.customer_id if src_so else cust_name_to_id.get(party_name))
                qty = float(item.quantity or 0)
                amt = float(item.amount if item.amount is not None else round_money_product(item.quantity or 0, item.price or 0))
                ship_out_rows.append({
                    'date': oo.date.isoformat() if oo.date else '',
                    'order_no': oo.order_no or '',
                    'customer_id': party_id,
                    'customer_name': party_name,
                    'material_id': item.material_id,
                    'material_code': mat.code if mat else '-',
                    'material_name': mat.name if mat else '-',
                    'unit': (mat.unit.name if mat and getattr(mat, 'unit', None) else ''),
                    'quantity': qty,
                    'amount': amt,
                    'currency': (getattr(src_so, 'currency', None) if src_so else None) or 'CNY',
                    'ref_cost_price': float(getattr(mat, 'price', 0) or 0) if mat else 0.0,
                    'is_direct': src_so is None and src_soi is None,
                })
        try:
            from services.operations_reports import aggregate_sales_actual_shipment
            shipment_summary = aggregate_sales_actual_shipment(ship_out_rows, ship_ret_rows, include_prices=show_price)
        except ImportError:
            pass

    for row in by_customer.values():
        row['return_quantity'] = sales_quantity(row['return_quantity'])
        row['return_amount'] = round_to_2_decimals(row['return_amount'])
        row['net_amount'] = round_to_2_decimals(float(row['amount'] or 0) - float(row['return_amount'] or 0))
    for row in by_material.values():
        row['return_quantity'] = sales_quantity(row['return_quantity'])
        row['return_amount'] = round_to_2_decimals(row['return_amount'])
        row['net_amount'] = round_to_2_decimals(float(row['amount'] or 0) - float(row['return_amount'] or 0))

    shipped_quantity = sales_quantity(sum((item.shipped_quantity or 0 for order in orders for item in order.items)))
    # 与销售单重算口径一致：每行先舍入，再按单据和报表汇总。
    shipped_amount = round_to_2_decimals(sum(
        round_to_2_decimals(sum(
            round_money_product(item.shipped_quantity or 0, item.price or 0)
            for item in order.items
        )) for order in orders
    ))
    total_amount = round_to_2_decimals(sum((order.total_amount or 0 for order in orders)))
    total_untaxed = round_to_2_decimals(sum((order.untaxed_amount or 0 for order in orders)))
    total_tax = round_to_2_decimals(sum((order.tax_amount or 0 for order in orders)))
    return_quantity = sales_quantity(return_quantity)
    return_amount = round_to_2_decimals(return_amount)
    net_amount = round_to_2_decimals(total_amount - return_amount)
    net_shipped_amount = round_to_2_decimals(shipped_amount - return_amount)
    direct_outflow_amount = round_to_2_decimals(direct_outflow_amount)
    drill_items_all = []
    if drill_material_id:
        for order in orders:
            for item in order.items:
                if item.material_id == drill_material_id:
                    drill_items_all.append({
                        'order_no': order.order_no, 'order_id': order.id, 'date': order.date,
                        'customer': order.customer.name if order.customer else '-',
                        'salesperson': order.salesperson.name if order.salesperson else '-',
                        'quantity': item.quantity or 0, 'price': item.price or 0,
                        'tax_rate': item.tax_rate or 0, 'untaxed_amount': item.untaxed_amount or 0,
                        'tax_amount': item.tax_amount or 0,
                        'tax_included_amount': item.tax_included_amount or item.amount or 0,
                        'shipped_quantity': item.shipped_quantity or 0,
                    })
    drill_page = request.args.get('page', 1, type=int) or 1
    drill_per_page = max(1, min(request.args.get('per_page', 50, type=int) or 50, 200))
    drill_total = len(drill_items_all)
    drill_pages = max(1, (drill_total + drill_per_page - 1) // drill_per_page)
    drill_page = min(max(1, drill_page), drill_pages)
    _dstart = (drill_page - 1) * drill_per_page
    drill_items = drill_items_all[_dstart:_dstart + drill_per_page]
    drill_pagination = SimpleNamespace(
        total=drill_total, page=drill_page, per_page=drill_per_page, pages=drill_pages,
        has_prev=drill_page > 1, prev_num=drill_page - 1,
        has_next=drill_page < drill_pages, next_num=drill_page + 1,
    )
    return dict(
        date_start=date_start, date_end=date_end,
        drill_customer_id=drill_customer_id, drill_material_code=drill_material_code,
        salesperson_id=salesperson_id, status=status, shipment_status=shipment_status,
        project_no=project_no, warehouse=warehouse, warehouse_id=warehouse_id or '',
        drill_material_name=db.session.get(Material, drill_material_id).name if drill_material_id else '',
        drill_items=drill_items, drill_pagination=drill_pagination,
        customers=Customer.query.order_by(Customer.code.asc()).all(),
        employees=Employee.query.order_by(Employee.id.asc()).all(),
        warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(),
        orders=orders,
        by_customer=sorted(by_customer.values(), key=lambda row: row['amount'], reverse=True),
        by_material=sorted(by_material.values(), key=lambda row: row['amount'], reverse=True),
        by_salesperson=sorted(by_salesperson.values(), key=lambda row: row['amount'], reverse=True),
        total_amount=total_amount, total_untaxed=total_untaxed, total_tax=total_tax,
        shipped_amount=shipped_amount, pending_amount=round_to_2_decimals(total_amount - shipped_amount),
        shipped_quantity=shipped_quantity, total_orders=len(orders),
        return_quantity=return_quantity, return_amount=return_amount, return_review_count=return_review_count,
        net_amount=net_amount, net_shipped_amount=net_shipped_amount,
        direct_outflow_count=direct_outflow_count, direct_outflow_amount=direct_outflow_amount,
        mixed_units=len(units) > 1, mixed_currencies=len(currencies) > 1,
        currencies=sorted(currencies), units=sorted(units),
        basis=basis, shipment_summary=shipment_summary,
        status_label=sales_status_label, _drill_items_all=drill_items_all,
    )


def sales_outflow_context():
    """销售出库明细表：基于 OutOrder(business_type='销售出库') 的实际出库记录（AUD-007/AUD-029/批次4）。"""
    from datetime import date, datetime
    from decimal import Decimal, ROUND_HALF_UP
    import re
    from sqlalchemy.orm import joinedload, selectinload
    from services.sales_report_analytics import sales_outflow_tax_amounts
    date_start = request.args.get('date_start') or date.today().replace(day=1).isoformat()
    date_end = request.args.get('date_end') or date.today().isoformat()
    search = (request.args.get('search') or '').strip()
    status_filter = (request.args.get('status') or '').strip().lower()
    warehouse_id = request.args.get('warehouse_id', type=int)
    warehouse = (request.args.get('warehouse') or '').strip()
    selected_warehouse, _wh_err = _require_report_warehouse()
    if selected_warehouse:
        warehouse_id = selected_warehouse.id
        warehouse = selected_warehouse.name
    customer_name = (request.args.get('customer') or '').strip()
    try:
        start = datetime.strptime(date_start, '%Y-%m-%d').date()
        end = datetime.strptime(date_end, '%Y-%m-%d').date()
    except ValueError:
        return (jsonify({'status': 'error', 'msg': '日期格式不正确'}), 400)
    if not selected_warehouse:
        out_orders = []
    else:
        query = OutOrder.query.filter(OutOrder.business_type == '销售出库', OutOrder.date >= start, OutOrder.date <= end)
        # AUD-007：默认仅统计已完成出库单（排除草稿），显式 status=all 或 status=pending 时放行草稿
        if status_filter == 'pending':
            query = query.filter(OutOrder.status == 'pending')
        elif status_filter != 'all':
            query = query.filter(OutOrder.status == 'completed')
        if search:
            like = f'%{search}%'
            query = query.filter(db.or_(
                OutOrder.order_no.like(like), OutOrder.customer.like(like),
                OutOrder.purpose.like(like), OutOrder.remark.like(like),
            ))
        # AUD-007：仓库筛选同时匹配仓库名称与历史仓库编码
        wh_tokens = [tok for tok in {selected_warehouse.name, selected_warehouse.code} if tok]
        if len(wh_tokens) > 1:
            query = query.filter(OutOrder.warehouse.in_(wh_tokens))
        else:
            query = query.filter(OutOrder.warehouse == warehouse)
        if customer_name:
            query = query.filter(OutOrder.customer.like(f'%{customer_name}%'))
        out_orders = query.options(
            joinedload(OutOrder.source_sales_order).selectinload(SalesOrder.items),
            selectinload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit),
        ).order_by(OutOrder.date.desc(), OutOrder.id.desc()).all()

    # 批量预载行级 source_sales_order_item_id 对应的 SalesOrderItem 与来源 SalesOrder
    src_item_ids = {
        item.source_sales_order_item_id
        for oo in out_orders
        for item in (oo.items or [])
        if getattr(item, 'source_sales_order_item_id', None)
    }
    source_sales_item_by_id = {}
    if src_item_ids:
        for si in SalesOrderItem.query.options(joinedload(SalesOrderItem.sales_order)).filter(SalesOrderItem.id.in_(src_item_ids)).all():
            source_sales_item_by_id[si.id] = si

    # 同期同仓已完成销售退货入库汇总（按期间展示退货扣减与净出库额）
    return_quantity = Decimal('0')
    return_amount = Decimal('0')
    return_rows_count = 0
    return_review_count = 0
    _Q2 = Decimal('0.01')
    if selected_warehouse and status_filter != 'pending':
        wh_tokens = [tok for tok in {selected_warehouse.name, selected_warehouse.code} if tok]
        ret_q = InOrder.query.filter(
            InOrder.business_type == '销售退货入库',
            InOrder.status == 'completed',
            InOrder.date >= start,
            InOrder.date <= end,
        )
        if wh_tokens:
            ret_q = ret_q.filter(InOrder.warehouse.in_(wh_tokens))
        ret_orders = ret_q.options(
            joinedload(InOrder.customer),
            selectinload(InOrder.items),
        ).all()
        from services.sales_returns import sales_return_report_rows

        for item, _, party, _, pending in sales_return_report_rows(ret_orders):
            r_ord = item.in_order
            parties = [customer.name for customer in (party, r_ord.customer if pending else None) if customer]
            if customer_name and not any(customer_name in name for name in parties):
                continue
            if search and not any(search in (value or '') for value in (r_ord.order_no, r_ord.remark, *parties)):
                continue
            if pending:
                return_review_count += 1
                continue
            return_rows_count += 1
            return_quantity += Decimal(str(item.quantity or 0))
            return_amount += Decimal(str(item.amount)).quantize(_Q2, rounding=ROUND_HALF_UP)

    rows = []
    units = set()
    total_quantity = Decimal('0')
    total_amount = Decimal('0')
    total_untaxed = Decimal('0')
    total_tax = Decimal('0')
    purpose_so_cache = {}
    for oo in out_orders:
        sales_order = oo.source_sales_order
        if not sales_order:
            source_match = re.search('来源销售订单\\s+([^\\s]+)', oo.purpose or '')
            if source_match:
                so_no = source_match.group(1)
                if so_no not in purpose_so_cache:
                    purpose_so_cache[so_no] = SalesOrder.query.options(selectinload(SalesOrder.items)).filter_by(order_no=so_no).first()
                sales_order = purpose_so_cache[so_no]
        for item in oo.items or []:
            material = item.material
            unit_name = material.unit.name if material and material.unit else ''
            if unit_name:
                units.add(unit_name)
            qty_d = Decimal(str(item.quantity or 0))
            line_amount = item.amount if item.amount is not None else round_money_product(item.quantity or 0, item.price or 0)
            line_amount_d = Decimal(str(line_amount)).quantize(_Q2, rounding=ROUND_HALF_UP)
            # 优先查行级 source_sales_order_item_id（跨单合并唯一权威），再回退整单按 material_id 查
            sales_item = source_sales_item_by_id.get(getattr(item, 'source_sales_order_item_id', None))
            line_sales_order = getattr(sales_item, 'sales_order', None) if sales_item is not None else None
            if sales_item is None and sales_order and not item.source_sales_order_item_id:
                candidates = [source for source in sales_order.items if source.material_id == item.material_id]
                if len(candidates) == 1:
                    sales_item = candidates[0]
            effective_so = line_sales_order or sales_order
            tax = sales_outflow_tax_amounts(line_amount_d, sales_item.tax_rate if sales_item is not None else None)
            rows.append({
                'out_date': oo.date,
                'out_order_no': oo.order_no,
                'out_order_id': oo.id,
                'out_status': oo.status,
                'customer': oo.customer or '',
                'contract_no': item.contract_no or (sales_item.contract_no if sales_item else '') or oo.contract_no or (effective_so.contract_no if effective_so else '') or '',
                'project_name': item.project_name or (sales_item.project_name if sales_item else '') or oo.project_name or (effective_so.project_name if effective_so else '') or '',
                'source_order_no': (effective_so.order_no or '') if effective_so else '',
                'warehouse': oo.warehouse or '',
                'material_code': material.code if material else '',
                'material_name': material.name if material else '',
                'spec': material.spec if material else '',
                'unit': unit_name,
                'quantity': item.quantity or 0,
                'price': item.price or 0,
                **tax,
                'amount': line_amount,
                'purpose': oo.purpose or '',
                'remark': item.remark or oo.remark or '',
            })
            if oo.status == 'completed':
                total_quantity += qty_d
                total_amount += line_amount_d
                total_untaxed += Decimal(str(tax['untaxed_amount']))
                total_tax += Decimal(str(tax['tax_amount']))
    total_qty_f = sales_quantity(total_quantity)
    total_amt_f = float(total_amount.quantize(_Q2, rounding=ROUND_HALF_UP))
    ret_qty_f = sales_quantity(return_quantity)
    ret_amt_f = float(return_amount.quantize(_Q2, rounding=ROUND_HALF_UP))
    net_qty_f = sales_quantity((total_quantity - return_quantity))
    net_amt_f = float((total_amount - return_amount).quantize(_Q2, rounding=ROUND_HALF_UP))
    return dict(
        date_start=date_start, date_end=date_end, search=search,
        status=status_filter or 'completed', warehouse=warehouse,
        warehouse_id=warehouse_id or '', customer=customer_name,
        warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(),
        rows=rows,
        total_quantity=total_qty_f,
        total_amount=total_amt_f,
        total_untaxed=float(total_untaxed.quantize(_Q2, rounding=ROUND_HALF_UP)),
        total_tax=float(total_tax.quantize(_Q2, rounding=ROUND_HALF_UP)),
        return_quantity=ret_qty_f,
        return_amount=ret_amt_f,
        return_rows_count=return_rows_count, return_review_count=return_review_count,
        net_quantity=net_qty_f,
        net_amount=net_amt_f,
        mixed_units=len(units) > 1,
        total_rows=len(rows),
        status_label=sales_status_label,
    )


def sales_trend_context():
    """销售趋势分析表：按月聚合销售订单金额、退货净额、数量和发货进度（AUD-007/AUD-029/批次4）。"""
    from datetime import date
    from decimal import Decimal, ROUND_HALF_UP
    from sqlalchemy.orm import selectinload
    from services.sales_report_analytics import add_sales_trend_return, compute_sales_trend_growth, sales_trend_month
    months_back = request.args.get('months', 12, type=int)
    months_back = max(1, min(months_back, 60))
    status_filter = (request.args.get('status') or '').strip().lower()
    warehouse_id = request.args.get('warehouse_id', type=int)
    selected_warehouse, _wh_err = _require_report_warehouse()
    today = date.today()
    # AUD-029：精确自然月回溯（消除 months_back * 31 跨月漂移）并封顶 <= today
    total_months = today.year * 12 + (today.month - 1) - (months_back - 1)
    start_month = date(total_months // 12, total_months % 12 + 1, 1)
    if not selected_warehouse:
        orders = []
    else:
        q = SalesOrder.query.options(selectinload(SalesOrder.items)).filter(
            SalesOrder.date >= start_month,
            SalesOrder.date <= today,
            SalesOrder.status != 'cancelled',
            warehouse_id_or_legacy_text(SalesOrder, selected_warehouse),
        )
        if status_filter == 'draft':
            q = q.filter(SalesOrder.status == 'draft')
        elif status_filter != 'all':
            q = q.filter(SalesOrder.status != 'draft')
        orders = q.order_by(SalesOrder.date.asc()).all()
    _Q2 = Decimal('0.01')
    by_month = {}
    currencies = set()
    for order in orders:
        if not order.date:
            continue
        currencies.add((getattr(order, 'currency', None) or 'CNY').strip().upper() or 'CNY')
        key = order.date.strftime('%Y-%m')
        row = sales_trend_month(by_month, key)
        row['orders'] += 1
        row['untaxed_amount'] += Decimal(str(order.untaxed_amount or 0))
        row['tax_amount'] += Decimal(str(order.tax_amount or 0))
        row['amount'] += Decimal(str(order.total_amount or 0))
        row['shipped_amount'] += Decimal(str(order.shipped_amount or 0))
        if order.customer_id:
            row['customers'].add(order.customer_id)
        for item in order.items:
            row['quantity'] += Decimal(str(item.quantity or 0))

    # 同期同仓已完成「销售退货入库」按月归集扣减净额
    return_review_count = 0
    if selected_warehouse and status_filter != 'draft':
        wh_tokens = [tok for tok in {selected_warehouse.name, selected_warehouse.code} if tok]
        ret_q = InOrder.query.options(selectinload(InOrder.items)).filter(
            InOrder.business_type == '销售退货入库',
            InOrder.status == 'completed',
            InOrder.date >= start_month,
            InOrder.date <= today,
        )
        if wh_tokens:
            ret_q = ret_q.filter(InOrder.warehouse.in_(wh_tokens))
        from services.sales_returns import sales_return_report_rows

        for item, _, _, _, pending in sales_return_report_rows(ret_q.all()):
            ret_ord = item.in_order
            if not ret_ord.date:
                continue
            key = ret_ord.date.strftime('%Y-%m')
            if pending:
                return_review_count += 1
                sales_trend_month(by_month, key)
                continue
            amount = Decimal(str(item.amount)).quantize(_Q2, rounding=ROUND_HALF_UP)
            add_sales_trend_return(by_month, key, amount)

    months = sorted(by_month.keys())
    raw_rows = []
    for m in months:
        row = by_month[m]
        amt_d = row['amount'].quantize(_Q2, rounding=ROUND_HALF_UP)
        ret_d = row['return_amount'].quantize(_Q2, rounding=ROUND_HALF_UP)
        raw_rows.append({
            'month': m,
            'orders': row['orders'],
            'customers': len(row['customers']),
            'untaxed_amount': float(row['untaxed_amount'].quantize(_Q2, rounding=ROUND_HALF_UP)),
            'tax_amount': float(row['tax_amount'].quantize(_Q2, rounding=ROUND_HALF_UP)),
            'amount': float(amt_d),
            'return_amount': float(ret_d),
            'net_amount': float((amt_d - ret_d).quantize(_Q2, rounding=ROUND_HALF_UP)),
            'quantity': sales_quantity(row['quantity']),
            'shipped_amount': float(row['shipped_amount'].quantize(_Q2, rounding=ROUND_HALF_UP)),
        })
    # 按自然月连续性计算环比（空月中断置 None，不跳月误算）
    rows = compute_sales_trend_growth(raw_rows)
    total_amount = float(sum((Decimal(str(r['amount'])) for r in rows), Decimal('0')).quantize(_Q2, rounding=ROUND_HALF_UP))
    total_return = float(sum((Decimal(str(r['return_amount'])) for r in rows), Decimal('0')).quantize(_Q2, rounding=ROUND_HALF_UP))
    total_net = float((Decimal(str(total_amount)) - Decimal(str(total_return))).quantize(_Q2, rounding=ROUND_HALF_UP))
    return dict(
        months_back=months_back,
        period_start=start_month.isoformat(),
        warehouse_id=selected_warehouse.id if selected_warehouse else '',
        warehouse=selected_warehouse.name if selected_warehouse else '',
        warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(),
        rows=rows,
        total_orders=sum((r['orders'] for r in rows)),
        total_amount=total_amount,
        total_return=total_return, return_review_count=return_review_count,
        total_net_amount=total_net,
        total_untaxed=float(sum((Decimal(str(r['untaxed_amount'])) for r in rows), Decimal('0')).quantize(_Q2, rounding=ROUND_HALF_UP)),
        total_tax=float(sum((Decimal(str(r['tax_amount'])) for r in rows), Decimal('0')).quantize(_Q2, rounding=ROUND_HALF_UP)),
        total_shipped=float(sum((Decimal(str(r['shipped_amount'])) for r in rows), Decimal('0')).quantize(_Q2, rounding=ROUND_HALF_UP)),
        mixed_currencies=len(currencies) > 1,
    )


def sales_execution_context():
    from services.document_contracts import document_terms
    from sqlalchemy.orm import selectinload
    from services.sales_report_analytics import (
        compute_sales_execution_metrics, filter_sales_items_by_material_keyword,
    )
    from services.reconciliation_reports import sales_statement_currency
    from services.sales_fulfillment import contract_fulfillment_rows
    filters = _sales_report_filters_context()
    material_keyword = (filters.get('material_code') or '').strip()
    orders = _sales_report_orders()
    contract = (request.args.get('contract_no') or '').strip()
    line_view = bool(contract) or request.args.get('detail') == '1'
    filters.update(contract_no=contract, detail='1' if line_view else '')
    if line_view:
        warehouse = db.session.get(Warehouse, filters['warehouse_id']) if filters.get('warehouse_id') else None
        rows = []
        if warehouse and orders:
            by_id = {order.id: order for order in orders}
            scoped = SalesOrder.query.filter(SalesOrder.id.in_(by_id))
            for line in contract_fulfillment_rows(scoped, warehouse, contract=contract, material=material_keyword):
                if contract and line['contract'].strip().casefold() != contract.casefold():
                    continue
                order = by_id[line['order_id']]
                status = 'closed' if order.shipment_status == 'closed' else order.status
                metrics = compute_sales_execution_metrics(
                    status, line['ordered'], line['shipped'], line['ordered_amount'], line['shipped_amount'],
                    line['returned'], line['returned_amount'],
                )
                references = line['references']
                rows.append(dict(metrics, order=order, currency=line['currency'],
                                 contract_no=line['contract'], project_name=line['project'],
                                 line_id=line['line_id'], material_name=line['material'], unit=line['unit'],
                                 delivery_date=line['delivery_date'], held=line['held'], review=line['review'],
                                 quantity=line['ordered'], net_shipped_quantity=line['net'],
                                 shipments=sorted(references.get('shipped', ())),
                                 returns=sorted(references.get('returned', ())),
                                 shipment_numbers='、'.join(number for _, number, _ in sorted(references.get('shipped', ()))),
                                 return_numbers='、'.join(number for _, number, _ in sorted(references.get('returned', ())))))
        return _sales_execution_payload(filters, rows, line_view=True)
    order_ids = [o.id for o in orders if o.id]

    # 批量聚合关联已完成销售退货（按行级来源归属销售订单，无行级来源则回退单头 source_sales_order_id）
    ret_qty_by_so = {}
    ret_amt_by_so = {}
    return_review = set()
    if order_ids:
        so_item_to_so = {}
        matched_so_item_ids = set()
        for o in orders:
            scoped_items = filter_sales_items_by_material_keyword(o.items, material_keyword)
            for it in scoped_items:
                so_item_to_so[it.id] = o.id
                matched_so_item_ids.add(it.id)
        ret_orders = InOrder.query.options(
            selectinload(InOrder.items).joinedload(InOrderItem.material)
        ).filter(
            InOrder.business_type == '销售退货入库',
            InOrder.status == 'completed',
            db.or_(
                InOrder.source_sales_order_id.in_(order_ids),
                InOrder.id.in_(
                    db.session.query(InOrderItem.in_order_id).filter(
                        InOrderItem.source_sales_order_item_id.in_(matched_so_item_ids)
                    )
                ) if matched_so_item_ids else False,
            ),
        ).all()
        from services.sales_returns import statement_return_links, statement_return_source

        items = [item for order in ret_orders for item in order.items if item.source_sales_order_item_id in so_item_to_so]
        links = statement_return_links(items)
        for item in items:
            _, _, _, reason = statement_return_source(item, links.get((item.in_order_id, item.id), ()))
            so_id = so_item_to_so[item.source_sales_order_item_id]
            if reason:
                return_review.add(so_id)
                continue
            ret_qty_by_so[so_id] = ret_qty_by_so.get(so_id, 0.0) + float(item.quantity or 0)
            r_amt = float(item.amount if item.amount is not None else round_money_product(item.quantity or 0, item.price or 0))
            ret_amt_by_so[so_id] = ret_amt_by_so.get(so_id, 0.0) + r_amt

    rows = []
    for order in orders:
        scoped_items = filter_sales_items_by_material_keyword(order.items, material_keyword)
        if material_keyword and not scoped_items:
            continue
        total_qty = sum((item.quantity or 0 for item in scoped_items))
        shipped_qty = sum((item.shipped_quantity or 0 for item in scoped_items))
        if material_keyword:
            amount = sum(float(item.tax_included_amount if item.tax_included_amount is not None
                               else (item.amount or 0)) for item in scoped_items)
            shipped_amount = sum(round_money_product(item.shipped_quantity or 0, item.price or 0) for item in scoped_items)
        else:
            amount = float(order.total_amount or 0)
            shipped_amount = float(order.shipped_amount or 0)
        metrics = compute_sales_execution_metrics(
            order.status,
            total_qty,
            shipped_qty,
            amount,
            shipped_amount,
            returned_qty=ret_qty_by_so.get(order.id, 0.0),
            returned_amount=ret_amt_by_so.get(order.id, 0.0),
        )
        currency = sales_statement_currency(order.currency)
        review = [] if currency else ['币别待核']
        if order.id in return_review:
            review.append('退货来源待核')
        number, project = document_terms(order)
        rows.append(dict(metrics, order=order, currency=currency, contract_no=number,
                         project_name=project, review='；'.join(review)))
    return _sales_execution_payload(filters, rows, line_view=False)


def _sales_execution_payload(filters, rows, *, line_view):
    """Reuse filtered execution rows across the screen, Excel and print."""

    totals = _execution_amounts_by_currency(rows)
    single = totals[0] if len(totals) == 1 and all(row['currency'] for row in rows) else {}
    return dict(
        total_amount=single.get('amount'), shipped_amount=single.get('shipped_amount'),
        remaining_amount=single.get('remaining_amount'), total_returned_amount=single.get('returned_amount'),
        net_shipped_amount=single.get('net_shipped_amount'),
        rows=rows, filters=filters, line_view=line_view, currency_totals=totals,
        customers=Customer.query.order_by(Customer.code.asc(), Customer.id.asc()).all(),
        warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(),
        status_label=sales_status_label, total_orders=len({row['order'].id for row in rows}),
        mixed_currencies=len(totals) > 1,
    )


def _execution_amounts_by_currency(rows):
    fields = ('amount', 'shipped_amount', 'remaining_amount', 'returned_amount', 'net_shipped_amount')
    groups = {}
    for row in rows:
        if row['currency']:
            total = groups.setdefault(row['currency'], dict.fromkeys(fields, Decimal('0')))
            for field in fields:
                total[field] += Decimal(str(row[field]))
    return [dict(currency=currency, **{field: float(amount) for field, amount in totals.items()})
            for currency, totals in sorted(groups.items())]


def sales_price_context():
    from services.sales_report_analytics import (
        compute_sales_price_analysis_rows, filter_sales_items_by_material_keyword,
    )
    if not price_dimension_enabled():
        flash('价格维度未启用，销售价格分析已下线；如需启用请把系统设置 price_dimension_enabled 设为 1。', 'warning')
        return redirect(url_for('sales_report'))
    filters = _sales_report_filters_context()
    material_keyword = (filters.get('material_code') or '').strip()
    line_records = []
    for order in _sales_report_orders():
        customer_id = order.customer_id
        currency = (getattr(order, 'currency', None) or 'CNY').strip().upper() or 'CNY'
        scoped_items = filter_sales_items_by_material_keyword(order.items, material_keyword)
        for item in scoped_items:
            material = item.material
            if not material:
                continue
            unit_name = material.unit.name if getattr(material, 'unit', None) else ''
            line_records.append({
                'material_id': material.id,
                'code': material.code,
                'name': material.name,
                'spec': material.spec or '',
                'unit': unit_name,
                'currency': currency,
                'tax_rate': item.tax_rate,
                'quantity': float(item.quantity or 0),
                'price': float(item.price or 0),
                'amount': float(item.tax_included_amount or item.amount or 0),
                'customer_id': customer_id,
            })
    result = compute_sales_price_analysis_rows(line_records)
    return dict(
        rows=result['rows'],
        filters=filters,
        customers=Customer.query.order_by(Customer.code.asc(), Customer.id.asc()).all(),
        warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(),
        total_quantity=result['total_quantity'],
        total_amount=result['total_amount'],
        mixed_units=result['mixed_units'],
        mixed_currencies=result['mixed_currencies'],
        units=result['units'],
        currencies=result['currencies'],
    )


SALES_CONTEXT_BUILDERS = {
    'summary': sales_summary_context, 'reconciliation': sales_reconciliation_context,
    'outflow': sales_outflow_context, 'trend': sales_trend_context,
    'execution': sales_execution_context, 'price_analysis': sales_price_context,
}


def collect_sales_report_print(report_kind):
    """Select a page grain explicitly, collecting every row independently of pagination."""
    from doc_print_excel import SALES_REPORT_PRINT_SPECS
    if report_kind not in SALES_CONTEXT_BUILDERS:
        raise ValueError('不支持的销售报表')
    scope = (request.args.get('scope') or '').strip()
    if report_kind == 'summary' and scope not in ('customer', 'material', 'salesperson', 'detail'):
        raise ValueError('请选择销售报表打印范围：按客户、按物料、按业务员或明细')
    if report_kind == 'price_analysis' and not price_dimension_enabled():
        raise ValueError('价格维度未启用，销售价格分析已下线')
    warehouse, error = _require_report_warehouse()
    if warehouse is None:
        raise ValueError(error or '请选择仓库')
    key = 'summary_' + scope if report_kind == 'summary' else report_kind
    title, specs = SALES_REPORT_PRINT_SPECS[key]
    context = SALES_CONTEXT_BUILDERS[report_kind]()
    from services.document_contracts import document_terms, line_terms
    if not isinstance(context, dict):
        raise ValueError('报表筛选条件无效，请检查日期和仓库')
    if report_kind == 'summary':
        if scope == 'detail':
            material_code = (request.args.get('material_code') or '').strip()
            rows = []
            for order in context['orders']:
                for item in order.items:
                    material = item.material
                    if material_code and (not material or material.code != material_code):
                        continue
                    _, number, project = line_terms(item, order)
                    rows.append(dict(order_no=order.order_no, date=order.date,
                        customer=order.customer.name if order.customer else '-',
                        salesperson=order.salesperson.name if order.salesperson else '-',
                        material_code=material.code if material else '-',
                        material_name=material.name if material else '-',
                        spec=material.spec if material else '',
                        unit=material.unit.name if material and material.unit else '',
                        quantity=item.quantity or 0, shipped_quantity=item.shipped_quantity or 0,
                        price=item.price or 0, tax_rate=item.tax_rate or 0,
                        untaxed_amount=item.untaxed_amount or 0, tax_amount=item.tax_amount or 0,
                        amount=item.tax_included_amount or item.amount or 0,
                        contract_no=number, project_name=project,
                        status=sales_status_label(order.status),
                        shipment_status=sales_shipment_status_label(order.shipment_status)))
        else:
            if context.get('basis') == 'shipment' and scope in ('customer', 'material'):
                ship_rows = context['shipment_summary'].get('by_' + scope, [])
                rows = []
                for row in ship_rows:
                    rows.append({
                        'name': row.get('name', '-'),
                        'code': row.get('code', '-'),
                        'orders': row.get('out_count', 0),
                        'quantity': row.get('net_qty') if row.get('net_qty') is not None else row.get('net_qty_text', '0'),
                        'untaxed_amount': row.get('estimated_cost') or 0,
                        'tax_amount': row.get('estimated_gross_profit') or 0,
                        'amount': row.get('net_amount') or 0,
                    })
            else:
                rows = context['by_' + scope]
    elif report_kind in ('execution', 'reconciliation'):
        rows = []
        for original in context['rows']:
            order = original['order']
            row = {key: value for key, value in original.items() if key != 'order'}
            row.update(order_no=order.order_no, date=order.date, warehouse=order.warehouse or '',
                customer=order.customer.name if order.customer else '-', status=sales_status_label(order.status))
            if 'contract_no' not in row:
                row['contract_no'], row['project_name'] = document_terms(order)
            if report_kind == 'execution' and not price_dimension_enabled():
                row['execution_rate'] = row['quantity_execution_rate']
            if report_kind == 'reconciliation':
                if row['amount_diff'] is None or row['quantity_diff'] is None:
                    row['result'] = '待人工核对'
                elif row['ok']:
                    row['result'] = '通过'
                elif row.get('enforce_inventory_check') and not row.get('inventory_ok', True):
                    row['result'] = '不一致（库存流水差异）'
                else:
                    row['result'] = '不一致'
                if row['warehouse_reason']:
                    row['result'] += '：' + row['warehouse_reason']
                row['amount_diff'] = _reconciliation_excel_amount(row['amount_diff'])
            rows.append(row)
    else:
        rows = [dict(row) for row in context['rows']]
        if report_kind == 'outflow':
            outflow_status_labels = {'pending': '待完成', 'completed': '已完成'}
            for row in rows:
                row['out_status'] = outflow_status_labels.get(row['out_status'], sales_status_label(row['out_status']))
        elif report_kind == 'trend':
            for row in rows:
                row['shipment_rate'] = round(row['shipped_amount'] / row['amount'] * 100, 1) if row['amount'] > 0 else '-'
                if row['growth'] is None:
                    row['growth'] = '-'
    filters = context.get('filters', context)
    scope_parts = [f'仓库：{warehouse.name}（{warehouse.code}）']
    if report_kind == 'reconciliation':
        scope_parts.append(_RECONCILIATION_UNKNOWN_WAREHOUSE_NOTE)
    if report_kind == 'trend':
        scope_parts.append(f"日期：{context['period_start']}起（近{context['months_back']}个月筛选）")
    else:
        scope_parts.append(f"日期：{filters.get('date_start') or '不限'} 至 {filters.get('date_end') or '不限'}")
    if report_kind == 'execution':
        if filters.get('contract_no'):
            scope_parts.append(f"合同：{filters['contract_no']}")
        if price_dimension_enabled():
            scope_parts.extend(
                f"{total['currency']} 订单 {total['amount']:.2f} / 实发 {total['shipped_amount']:.2f} / "
                f"待发 {total['remaining_amount']:.2f} / 实退 {total['returned_amount']:.2f} / 净发 {total['net_shipped_amount']:.2f}"
                for total in context['currency_totals']
            )
    if context.get('return_review_count'):
        scope_parts.append(f"销售退货待核 {context['return_review_count']} 行")
    if report_kind == 'outflow':
        scope_parts.append(f"同期退货量 {context['return_quantity']:g}，净出库量 {context['net_quantity']:g}")
        if price_dimension_enabled():
            scope_parts.append(f"同期退货额 ¥{context['return_amount']:.2f}，净出库额 ¥{context['net_amount']:.2f}")
    return dict(title=title, target_code='report_sales_' + key, print_scope=' · '.join(scope_parts),
                columns=[dict(title=label, field=field) for label, field, width in specs], rows=rows)


def resolve_sales_report_print_template(target_code):
    """Resolve only this report's selected template, keeping stale defaults harmless."""
    from print_fill import template_file_abspath
    query = ExcelPrintTemplate.query.filter_by(target_type='report',
        target_code=target_code, template_type='excel')
    selected = (request.args.get('template_id') or '').strip()
    if selected:
        if not selected.isdecimal() or len(selected) > 18 or int(selected) <= 0:
            raise ValueError('所选打印模板无效，请重新选择')
        template = query.filter_by(id=int(selected)).first()
        if template is None:
            raise ValueError('所选模板不存在或不属于当前报表范围，请重新选择')
    else:
        template = query.filter_by(is_default=True).first()
    if template is not None:
        candidate = template_file_abspath(template.excel_template_path, current_app.static_folder)
        path = Path(candidate) if candidate else None
        if path and path.is_file():
            return path, template.name
        if selected:
            raise ValueError('所选打印模板文件不存在或不可用，请修复或重新选择模板')
    return None, '系统内置模板'


def render_sales_report_excel(title, columns, rows, template_path=None, print_scope='', include_prices=True,
                              *, report_type=None):
    """Fill the chosen workbook in memory; never register or save templates during GET."""
    from openpyxl import load_workbook
    from doc_print_excel import generate_report_builtin_template
    from print_fill import _Filler, validate_template_file
    from services.report_print_preview import (MAX_PREVIEW_ROWS, MAX_PREVIEW_CELLS, _fill_sheet,
                                               strip_price_placeholders_from_sheet, visible_report_data)
    if len(rows) > MAX_PREVIEW_ROWS:
        raise ValueError('当前结果超过模板打印上限（5000 行），请缩小筛选范围')
    full_columns = list(columns or [])
    visible_columns, visible_rows = visible_report_data(full_columns, rows, include_prices)
    if template_path:
        path = Path(template_path)
        if not path.is_file():
            raise ValueError('所选打印模板文件不存在')
        if path.stat().st_size > 10 * 1024 * 1024:
            raise ValueError('打印模板文件过大，请精简模板')
        raw = path.read_bytes()
    else:
        builtin = generate_report_builtin_template(title, visible_columns)
        if builtin is None:
            raise ValueError('当前报表没有可打印的字段')
        raw = builtin.getvalue()
    from print_display import _field_paths
    item_fields = _field_paths('item', columns=[column['field'] for column in full_columns])
    error = validate_template_file(raw, item_fields=item_fields)
    if error:
        raise ValueError(error)
    workbook = load_workbook(io.BytesIO(raw), keep_links=False)
    try:
        if len(workbook.worksheets) > 10:
            raise ValueError('模板工作表过多，请精简模板')
        from services.reconciliation_reports import report_print_amount

        total_amount = ''
        if include_prices:
            if report_type == 'sales_execution':
                total_amount = report_print_amount(visible_rows, 'amount', by_currency=True)
            else:
                amount = sum((Decimal(str(row.get('amount') or 0)) for row in visible_rows), Decimal('0'))
                total_amount = float(amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
        order = SimpleNamespace(title=title, operator=SimpleNamespace(username=''), total_amount=total_amount)
        items = [SimpleNamespace(**{'quantity': row.get('quantity', 0), **row}) for row in visible_rows]
        for sheet in workbook.worksheets:
            if (sheet.max_row + max(0, len(items) - 1)) * sheet.max_column > MAX_PREVIEW_CELLS:
                raise ValueError('展开后的打印内容过大，请缩小筛选范围')
            if not include_prices:
                strip_price_placeholders_from_sheet(sheet)
            _fill_sheet(sheet, _Filler(order, items, date.today().isoformat(), item_fields=item_fields))
            if print_scope:
                for header in (sheet.oddHeader, sheet.evenHeader, sheet.firstHeader):
                    existing = header.center.text or ''
                    header.center.text = (existing + '\n' if existing else '') + print_scope.replace('&', '&&')
                    if not existing:
                        header.center.size = 8
        output = io.BytesIO()
        workbook.save(output)
        output.seek(0)
        return output
    finally:
        workbook.close()


def sales_status_label(status):
    return {
        'draft': '草稿',
        'confirmed': '已确认',
        'closed': '已完成',
        'cancelled': '已取消',
    }.get(status, status or '-')


def sales_shipment_status_label(status):
    return {'pending': '待发货', 'partial': '部分发货', 'shipped': '已发货', 'closed': '已结案'}.get(status, status or '-')


def _require_report_warehouse():
    """SALES-AUDIT-007：报表仓库必填门禁。

    依据 AGENTS.md「库存查询、出入库报表、库存台账的查询入口必须将仓库
    作为必填条件，后端未收到仓库参数时返回空结果或 400」。

    解析顺序：warehouse_id > warehouse 名称 > 默认仓库。
    返回 (warehouse, error_msg)：
    - 成功：(Warehouse 实例, None)
    - 失败：(None, '请选择仓库')
    """
    warehouse_id = request.args.get('warehouse_id', type=int)
    if warehouse_id:
        wh = db.session.get(Warehouse, warehouse_id)
        if wh:
            return wh, None
    warehouse_name = (request.args.get('warehouse') or '').strip()
    if warehouse_name:
        wh = resolve_active_sales_warehouse(warehouse_name)
        if wh:
            return wh, None
    default_wh = get_default_warehouse()
    if default_wh:
        return default_wh, None
    return None, '请选择仓库'


def _sales_report_orders():
    """Return the common filtered order set used by sales execution reports."""
    # SALES-AUDIT-007：仓库必填，未提供且无默认仓库时返回空列表
    required_wh, _ = _require_report_warehouse()
    if not required_wh:
        return []
    query = SalesOrder.query.filter(SalesOrder.status.is_distinct_from('cancelled'))
    # AUD-007：销售执行与价格分析默认排除草稿订单（显式 status=all 或 status=draft 才包含草稿；兼容历史 NULL 状态）
    status_filter = (request.args.get('status') or '').strip().lower()
    if status_filter == 'draft':
        query = query.filter(SalesOrder.status == 'draft')
    elif status_filter and status_filter != 'all':
        query = query.filter(SalesOrder.status == status_filter)
    elif status_filter != 'all':
        query = query.filter(SalesOrder.status.is_distinct_from('draft'))
    date_start = request.args.get('date_start') or ''
    date_end = request.args.get('date_end') or ''
    customer_id = request.args.get('customer_id', type=int)
    material_code = (request.args.get('material_code') or '').strip()
    if date_start:
        parsed = parse_date_value(date_start)
        if parsed:
            query = query.filter(SalesOrder.date >= parsed)
    if date_end:
        parsed = parse_date_value(date_end)
        if parsed:
            query = query.filter(SalesOrder.date <= parsed)
    if customer_id:
        query = query.filter(SalesOrder.customer_id == customer_id)
    query = query.filter(warehouse_id_or_legacy_text(SalesOrder, required_wh))
    if material_code:
        query = query.join(SalesOrderItem).join(Material).filter(
            db.or_(Material.code.ilike(f'%{material_code}%'), Material.name.ilike(f'%{material_code}%'))
        ).distinct()
    return query.options(
        joinedload(SalesOrder.customer),
        selectinload(SalesOrder.items).joinedload(SalesOrderItem.material),
    ).order_by(SalesOrder.date.desc(), SalesOrder.id.desc()).all()


def _sales_report_filters_context():
    required_wh, _ = _require_report_warehouse()
    return {
        'date_start': request.args.get('date_start') or '',
        'date_end': request.args.get('date_end') or '',
        'customer_id': request.args.get('customer_id', type=int) or '',
        'material_code': request.args.get('material_code') or '',
        'warehouse_id': required_wh.id if required_wh else '',
        'warehouse': required_wh.name if required_wh else '',
    }
