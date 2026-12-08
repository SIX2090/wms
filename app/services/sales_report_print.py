"""Shared sales-report page collectors and read-only template outputs."""
from __future__ import annotations

from utils import round_money_product
import io
import math
from datetime import date
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext
from pathlib import Path
from types import SimpleNamespace

from flask import current_app, flash, jsonify, redirect, request, url_for

from services.warehouse_identity import warehouse_id_or_legacy_text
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
    from app import OutOrder, OutOrderItem, SalesOrderItem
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
    from app import SalesOrder, SalesOrderItem, StockTransaction, Warehouse, _require_report_warehouse, STOCK_COMPARE_EPSILON, round_to_2_decimals
    warehouse_id = request.args.get('warehouse_id', type=int)
    selected_warehouse, _wh_err = _require_report_warehouse()
    if selected_warehouse:
        warehouse_id = selected_warehouse.id
    if not selected_warehouse:
        orders = []
    else:
        # PC-P1-06：销售对账默认排除已取消与草稿订单，避免未确认草稿混入对账口径
        query = SalesOrder.query.filter(SalesOrder.status.notin_(('cancelled', 'draft')))
        query = query.filter(_reconciliation_warehouse_filter(SalesOrder, selected_warehouse))
        orders = query.options(selectinload(SalesOrder.items), selectinload(SalesOrder.outbound_orders)).order_by(SalesOrder.date.desc(), SalesOrder.id.desc()).all()
    aliases = _reconciliation_warehouse_aliases(Warehouse.query.all()) if selected_warehouse else {}
    items_by_order, outbounds_by_order = _reconciliation_completed_items_by_order(orders)
    rows = []
    for order in orders:
        matched_pairs = items_by_order.get(order.id, [])
        completed_orders = outbounds_by_order.get(order.id, [])
        warehouse_reason = _reconciliation_warehouse_issue(order, selected_warehouse, aliases, completed_outbounds=completed_orders)
        completed_quantities = []
        completed_amounts = []
        inventory_qty = 0
        # 按 (outbound.id, material_id) 统计本单归属数量，避免跨单合并同料重复计入他单流水
        order_mat_qty = {}
        outbound_by_id = {}
        for outbound, item in (matched_pairs if not warehouse_reason else ()):
            completed_quantities.append(item.quantity)
            completed_amounts.append(item.amount)
            key = (outbound.id, item.material_id)
            order_mat_qty[key] = order_mat_qty.get(key, 0.0) + float(item.quantity or 0)
            outbound_by_id[outbound.id] = outbound
        for (outbound_id, material_id), own_qty in order_mat_qty.items():
            # PC-P1-06：净出库流水须同时汇总 out（负）与 revert_out（正），避免反提交再完成导致流水双计
            net_out = -float(db.session.query(func.coalesce(func.sum(StockTransaction.quantity), 0)).filter(
                StockTransaction.reference_type == 'out_order',
                StockTransaction.reference_id == outbound_id,
                StockTransaction.material_id == material_id,
                StockTransaction.transaction_type.in_(('out', 'revert_out')),
            ).scalar() or 0)
            net_out = max(0.0, net_out)
            outbound = outbound_by_id[outbound_id]
            doc_mat_total = sum(float(row.quantity or 0) for row in (outbound.items or ()) if row.material_id == material_id)
            if doc_mat_total - own_qty > STOCK_COMPARE_EPSILON:
                # 跨单合并出库包含其他订单的同物料明细：若整单流水与整单明细平齐则按本单明细计入，否则按比例/上限截取
                inventory_qty += own_qty if abs(net_out - doc_mat_total) <= STOCK_COMPARE_EPSILON else min(net_out, own_qty)
            else:
                inventory_qty += net_out
        shipped_qty, completed_qty, quantity_diff, quantity_ok = _reconciliation_quantities(
            (item.shipped_quantity for item in order.items), completed_quantities, STOCK_COMPARE_EPSILON)
        amount_diff, amount_ok = _reconciliation_amounts(order.shipped_amount, completed_amounts)
        if warehouse_reason:
            completed_qty, quantity_diff, amount_diff, quantity_ok, amount_ok, inventory_qty = None, None, None, False, False, None
        rows.append({'order': order, 'shipped_qty': round_to_2_decimals(shipped_qty) if shipped_qty is not None else None,
                     'completed_qty': round_to_2_decimals(completed_qty) if completed_qty is not None else None,
                     'inventory_qty': round_to_2_decimals(inventory_qty) if inventory_qty is not None else None,
                     'quantity_diff': round_to_2_decimals(quantity_diff) if quantity_diff is not None else None,
                     'amount_diff': amount_diff, 'warehouse_reason': warehouse_reason, 'ok': quantity_ok and amount_ok})
    total_orders = len(rows)
    passed_orders = sum((1 for r in rows if r['ok']))
    failed_orders = total_orders - passed_orders
    total_shipped = _reconciliation_quantities((r['shipped_qty'] for r in rows), (), STOCK_COMPARE_EPSILON)[0]
    total_completed = _reconciliation_quantities((r['completed_qty'] for r in rows), (), STOCK_COMPARE_EPSILON)[0]
    total_diff = _reconciliation_quantities((abs(r['quantity_diff']) if r['quantity_diff'] is not None else None for r in rows), (), STOCK_COMPARE_EPSILON)[0]
    chart_data = {'summary': {'total': total_orders, 'passed': passed_orders, 'failed': failed_orders, 'passed_pct': round(passed_orders / total_orders * 100, 1) if total_orders > 0 else 0, 'total_shipped': round(total_shipped, 2) if total_shipped is not None else None, 'total_completed': round(total_completed, 2) if total_completed is not None else None, 'total_diff': round(total_diff, 2) if total_diff is not None else None}, 'warehouse_stats': {}, 'monthly_trend': []}
    return dict(rows=rows, warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(), warehouse_id=warehouse_id or '', chart_data=chart_data,
                unknown_warehouse_note=_RECONCILIATION_UNKNOWN_WAREHOUSE_NOTE)


def sales_summary_context():
    from datetime import date, datetime
    from types import SimpleNamespace
    from sqlalchemy.orm import joinedload, selectinload
    from app import Customer, Employee, Material, SalesOrder, SalesOrderItem, Warehouse, _require_report_warehouse, round_to_2_decimals, sales_status_label
    date_start = request.args.get('date_start') or date.today().replace(day=1).isoformat()
    date_end = request.args.get('date_end') or date.today().isoformat()
    drill_customer_id = request.args.get('customer_id', type=int)
    drill_material_code = (request.args.get('material_code') or '').strip()
    salesperson_id = request.args.get('salesperson_id', type=int)
    status = (request.args.get('status') or '').strip()
    shipment_status = (request.args.get('shipment_status') or '').strip()
    project_no = (request.args.get('project_no') or '').strip()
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
        query = SalesOrder.query.options(joinedload(SalesOrder.customer), joinedload(SalesOrder.salesperson), selectinload(SalesOrder.items).joinedload(SalesOrderItem.material)).filter(SalesOrder.date >= start, SalesOrder.date <= end, SalesOrder.status != 'cancelled')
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
    total_untaxed = 0
    total_tax = 0
    for order in orders:
        customer_key = order.customer.name if order.customer else '未设置客户'
        customer_row = by_customer.setdefault(customer_key, {'name': customer_key, 'customer_id': order.customer_id, 'orders': 0, 'quantity': 0, 'amount': 0, 'untaxed_amount': 0, 'tax_amount': 0})
        customer_row['orders'] += 1
        customer_row['amount'] += order.total_amount or 0
        customer_row['untaxed_amount'] += order.untaxed_amount or 0
        customer_row['tax_amount'] += order.tax_amount or 0
        salesperson_key = order.salesperson.name if order.salesperson else '未设置业务员'
        salesperson_row = by_salesperson.setdefault(salesperson_key, {'name': salesperson_key, 'orders': 0, 'amount': 0, 'untaxed_amount': 0, 'tax_amount': 0})
        salesperson_row['orders'] += 1
        salesperson_row['amount'] += order.total_amount or 0
        salesperson_row['untaxed_amount'] += order.untaxed_amount or 0
        salesperson_row['tax_amount'] += order.tax_amount or 0
        for item in order.items:
            customer_row['quantity'] += item.quantity or 0
            material_key = item.material.code if item.material else '-'
            material_row = by_material.setdefault(material_key, {'code': material_key, 'name': item.material.name if item.material else '-', 'quantity': 0, 'amount': 0, 'untaxed_amount': 0, 'tax_amount': 0})
            material_row['quantity'] += item.quantity or 0
            material_row['amount'] += item.tax_included_amount or item.amount or 0
            material_row['untaxed_amount'] += item.untaxed_amount or 0
            material_row['tax_amount'] += item.tax_amount or 0
    shipped_quantity = round_to_2_decimals(sum((item.shipped_quantity or 0 for order in orders for item in order.items)))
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
    drill_items_all = []
    if drill_material_id:
        for order in orders:
            for item in order.items:
                if item.material_id == drill_material_id:
                    drill_items_all.append({'order_no': order.order_no, 'order_id': order.id, 'date': order.date, 'customer': order.customer.name if order.customer else '-', 'salesperson': order.salesperson.name if order.salesperson else '-', 'quantity': item.quantity or 0, 'price': item.price or 0, 'tax_rate': item.tax_rate or 0, 'untaxed_amount': item.untaxed_amount or 0, 'tax_amount': item.tax_amount or 0, 'tax_included_amount': item.tax_included_amount or item.amount or 0, 'shipped_quantity': item.shipped_quantity or 0})
    drill_page = request.args.get('page', 1, type=int) or 1
    drill_per_page = max(1, min(request.args.get('per_page', 50, type=int) or 50, 200))
    drill_total = len(drill_items_all)
    drill_pages = max(1, (drill_total + drill_per_page - 1) // drill_per_page)
    drill_page = min(max(1, drill_page), drill_pages)
    _dstart = (drill_page - 1) * drill_per_page
    drill_items = drill_items_all[_dstart:_dstart + drill_per_page]
    drill_pagination = SimpleNamespace(total=drill_total, page=drill_page, per_page=drill_per_page, pages=drill_pages, has_prev=drill_page > 1, prev_num=drill_page - 1, has_next=drill_page < drill_pages, next_num=drill_page + 1)
    return dict(date_start=date_start, date_end=date_end, drill_customer_id=drill_customer_id, drill_material_code=drill_material_code, salesperson_id=salesperson_id, status=status, shipment_status=shipment_status, project_no=project_no, warehouse=warehouse, warehouse_id=warehouse_id or '', drill_material_name=db.session.get(Material, drill_material_id).name if drill_material_id else '', drill_items=drill_items, drill_pagination=drill_pagination, customers=Customer.query.order_by(Customer.code.asc()).all(), employees=Employee.query.order_by(Employee.id.asc()).all(), warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(), orders=orders, by_customer=sorted(by_customer.values(), key=lambda row: row['amount'], reverse=True), by_material=sorted(by_material.values(), key=lambda row: row['amount'], reverse=True), by_salesperson=sorted(by_salesperson.values(), key=lambda row: row['amount'], reverse=True), total_amount=total_amount, total_untaxed=total_untaxed, total_tax=total_tax, shipped_amount=shipped_amount, pending_amount=round_to_2_decimals(total_amount - shipped_amount), shipped_quantity=shipped_quantity, total_orders=len(orders), status_label=sales_status_label, _drill_items_all=drill_items_all)


def sales_outflow_context():
    """销售出库明细表：基于 OutOrder(business_type='销售出库') 的实际出库记录（AUD-007/AUD-029 口径加固）。"""
    from datetime import date, datetime
    from decimal import Decimal, ROUND_HALF_UP
    import re
    from app import (
        OutOrder, SalesOrder, SalesOrderItem, Warehouse,
        _require_report_warehouse, round_to_2_decimals, sales_status_label,
    )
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
            query = query.filter(db.or_(OutOrder.order_no.like(like), OutOrder.customer.like(like), OutOrder.purpose.like(like), OutOrder.remark.like(like)))
        # AUD-007：仓库筛选同时匹配仓库名称与历史仓库编码
        wh_tokens = [tok for tok in {selected_warehouse.name, selected_warehouse.code} if tok]
        if len(wh_tokens) > 1:
            query = query.filter(OutOrder.warehouse.in_(wh_tokens))
        else:
            query = query.filter(OutOrder.warehouse == warehouse)
        if customer_name:
            query = query.filter(OutOrder.customer.like(f'%{customer_name}%'))
        out_orders = query.order_by(OutOrder.date.desc(), OutOrder.id.desc()).all()
    # AUD-007：批量预载行级 source_sales_order_item_id 对应的 SalesOrderItem，修复跨单合并出库税率被忽略问题
    src_item_ids = {
        item.source_sales_order_item_id
        for oo in out_orders
        for item in (oo.items or [])
        if getattr(item, 'source_sales_order_item_id', None)
    }
    source_sales_item_by_id = {}
    if src_item_ids:
        for si in SalesOrderItem.query.filter(SalesOrderItem.id.in_(src_item_ids)).all():
            source_sales_item_by_id[si.id] = si

    rows = []
    total_quantity = Decimal('0')
    total_amount = Decimal('0')
    total_untaxed = Decimal('0')
    total_tax = Decimal('0')
    _Q2 = Decimal('0.01')
    for oo in out_orders:
        sales_order = None
        if oo.source_sales_order_id:
            sales_order = db.session.get(SalesOrder, oo.source_sales_order_id)
        if not sales_order:
            source_match = re.search('来源销售订单\\s+([^\\s]+)', oo.purpose or '')
            if source_match:
                sales_order = SalesOrder.query.filter_by(order_no=source_match.group(1)).first()
        sales_item_map = {}
        if sales_order:
            sales_item_map = {item.material_id: item for item in sales_order.items}
        for item in oo.items or []:
            material = item.material
            qty_d = Decimal(str(item.quantity or 0))
            line_amount = item.amount if item.amount is not None else round_money_product(item.quantity or 0, item.price or 0)
            line_amount_d = Decimal(str(line_amount)).quantize(_Q2, rounding=ROUND_HALF_UP)
            # 优先查行级 source_sales_order_item_id（跨单合并唯一权威），再回退整单按 material_id 查
            sales_item = source_sales_item_by_id.get(getattr(item, 'source_sales_order_item_id', None))
            if sales_item is None and sales_item_map:
                sales_item = sales_item_map.get(item.material_id)
            tax_rate = sales_item.tax_rate if sales_item is not None and sales_item.tax_rate is not None else 0.13
            tax_rate_d = Decimal(str(tax_rate))
            denom = Decimal('1') + tax_rate_d
            untaxed_d = (line_amount_d / denom).quantize(_Q2, rounding=ROUND_HALF_UP) if denom > 0 else line_amount_d
            tax_d = (line_amount_d - untaxed_d).quantize(_Q2, rounding=ROUND_HALF_UP)
            untaxed_amount = float(untaxed_d)
            tax_amount = float(tax_d)
            rows.append({'out_date': oo.date, 'out_order_no': oo.order_no, 'out_order_id': oo.id, 'out_status': oo.status, 'customer': oo.customer or '', 'warehouse': oo.warehouse or '', 'material_code': material.code if material else '', 'material_name': material.name if material else '', 'spec': material.spec if material else '', 'unit': material.unit.name if material and material.unit else '', 'quantity': item.quantity or 0, 'price': item.price or 0, 'tax_rate': tax_rate, 'untaxed_amount': untaxed_amount, 'tax_amount': tax_amount, 'amount': line_amount, 'purpose': oo.purpose or '', 'remark': item.remark or oo.remark or ''})
            if oo.status == 'completed':
                total_quantity += qty_d
                total_amount += line_amount_d
                total_untaxed += untaxed_d
                total_tax += tax_d
    return dict(date_start=date_start, date_end=date_end, search=search, status=status_filter or 'completed', warehouse=warehouse, warehouse_id=warehouse_id or '', customer=customer_name, warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(), rows=rows, total_quantity=float(total_quantity.quantize(_Q2, rounding=ROUND_HALF_UP)), total_amount=float(total_amount.quantize(_Q2, rounding=ROUND_HALF_UP)), total_untaxed=float(total_untaxed.quantize(_Q2, rounding=ROUND_HALF_UP)), total_tax=float(total_tax.quantize(_Q2, rounding=ROUND_HALF_UP)), total_rows=len(rows), status_label=sales_status_label)


def sales_trend_context():
    """销售趋势分析表：按月聚合销售订单金额、数量和发货进度（AUD-007/AUD-029：排除草稿、自然月回溯、ROUND_HALF_UP）。"""
    from datetime import date
    from decimal import Decimal, ROUND_HALF_UP
    from app import SalesOrder, Warehouse, _require_report_warehouse
    months_back = request.args.get('months', 12, type=int)
    months_back = max(1, min(months_back, 60))
    status_filter = (request.args.get('status') or '').strip().lower()
    warehouse_id = request.args.get('warehouse_id', type=int)
    selected_warehouse, _wh_err = _require_report_warehouse()
    today = date.today()
    # AUD-029：精确自然月回溯（消除 months_back * 31 跨月漂移）
    total_months = today.year * 12 + (today.month - 1) - (months_back - 1)
    start_month = date(total_months // 12, total_months % 12 + 1, 1)
    if not selected_warehouse:
        orders = []
    else:
        q = SalesOrder.query.filter(
            SalesOrder.date >= start_month,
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
    for order in orders:
        if not order.date:
            continue
        key = order.date.strftime('%Y-%m')
        row = by_month.setdefault(key, {'month': key, 'orders': 0, 'untaxed_amount': Decimal('0'), 'tax_amount': Decimal('0'), 'amount': Decimal('0'), 'quantity': Decimal('0'), 'shipped_amount': Decimal('0'), 'customers': set()})
        row['orders'] += 1
        row['untaxed_amount'] += Decimal(str(order.untaxed_amount or 0))
        row['tax_amount'] += Decimal(str(order.tax_amount or 0))
        row['amount'] += Decimal(str(order.total_amount or 0))
        row['shipped_amount'] += Decimal(str(order.shipped_amount or 0))
        if order.customer_id:
            row['customers'].add(order.customer_id)
        for item in order.items:
            row['quantity'] += Decimal(str(item.quantity or 0))
    months = sorted(by_month.keys())
    rows = []
    prev_amount = None
    for m in months:
        row = by_month[m]
        row['customers'] = len(row['customers'])
        row['untaxed_amount'] = float(row['untaxed_amount'].quantize(_Q2, rounding=ROUND_HALF_UP))
        row['tax_amount'] = float(row['tax_amount'].quantize(_Q2, rounding=ROUND_HALF_UP))
        amt_d = row['amount'].quantize(_Q2, rounding=ROUND_HALF_UP)
        row['amount'] = float(amt_d)
        row['quantity'] = float(row['quantity'].quantize(_Q2, rounding=ROUND_HALF_UP))
        row['shipped_amount'] = float(row['shipped_amount'].quantize(_Q2, rounding=ROUND_HALF_UP))
        if prev_amount and prev_amount > 0:
            row['growth'] = float(((amt_d - prev_amount) / prev_amount * Decimal('100')).quantize(_Q2, rounding=ROUND_HALF_UP))
        else:
            row['growth'] = None
        rows.append(row)
        prev_amount = amt_d
    return dict(months_back=months_back, period_start=start_month.isoformat(), warehouse_id=selected_warehouse.id if selected_warehouse else '', warehouse=selected_warehouse.name if selected_warehouse else '', warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(), rows=rows, total_orders=sum((r['orders'] for r in rows)), total_amount=float(sum((Decimal(str(r['amount'])) for r in rows), Decimal('0')).quantize(_Q2, rounding=ROUND_HALF_UP)), total_untaxed=float(sum((Decimal(str(r['untaxed_amount'])) for r in rows), Decimal('0')).quantize(_Q2, rounding=ROUND_HALF_UP)), total_tax=float(sum((Decimal(str(r['tax_amount'])) for r in rows), Decimal('0')).quantize(_Q2, rounding=ROUND_HALF_UP)), total_shipped=float(sum((Decimal(str(r['shipped_amount'])) for r in rows), Decimal('0')).quantize(_Q2, rounding=ROUND_HALF_UP)))


def sales_execution_context():
    from app import Customer, SalesOrder, Warehouse, _sales_report_filters_context, _sales_report_orders, round_to_2_decimals, sales_status_label
    orders = _sales_report_orders()
    rows = []
    for order in orders:
        total_qty = sum((item.quantity or 0 for item in order.items))
        shipped_qty = sum((item.shipped_quantity or 0 for item in order.items))
        remaining_qty = max(total_qty - shipped_qty, 0)
        amount = float(order.total_amount or 0)
        shipped_amount = float(order.shipped_amount or 0)
        rows.append({'order': order, 'quantity': round_to_2_decimals(total_qty), 'shipped_quantity': round_to_2_decimals(shipped_qty), 'remaining_quantity': round_to_2_decimals(remaining_qty), 'amount': round_to_2_decimals(amount), 'shipped_amount': round_to_2_decimals(shipped_amount), 'remaining_amount': round_to_2_decimals(max(amount - shipped_amount, 0)), 'execution_rate': round_to_2_decimals(shipped_amount / amount * 100) if amount else 0})
    return dict(rows=rows, filters=_sales_report_filters_context(), customers=Customer.query.order_by(Customer.code.asc(), Customer.id.asc()).all(), warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(), status_label=sales_status_label, total_orders=len(rows), total_amount=round_to_2_decimals(sum((row['amount'] for row in rows))), shipped_amount=round_to_2_decimals(sum((row['shipped_amount'] for row in rows))), remaining_amount=round_to_2_decimals(sum((row['remaining_amount'] for row in rows))))


def sales_price_context():
    from app import Customer, SalesOrder, Warehouse, _sales_report_filters_context, _sales_report_orders, price_dimension_enabled, round_to_2_decimals
    if not price_dimension_enabled():
        flash('价格维度未启用，销售价格分析已下线；如需启用请把系统设置 price_dimension_enabled 设为 1。', 'warning')
        return redirect(url_for('sales_report'))
    aggregates = {}
    for order in _sales_report_orders():
        customer_id = order.customer_id
        for item in order.items:
            material = item.material
            if not material:
                continue
            key = material.id
            row = aggregates.setdefault(key, {'code': material.code, 'name': material.name, 'spec': material.spec or '', 'quantity': 0, 'amount': 0, 'prices': [], 'customers': set(), 'lines': 0})
            quantity = float(item.quantity or 0)
            price = float(item.price or 0)
            row['quantity'] += quantity
            row['amount'] += float(item.tax_included_amount or item.amount or 0)
            row['prices'].append(price)
            row['customers'].add(customer_id)
            row['lines'] += 1
    from decimal import Decimal, ROUND_HALF_UP
    _Q2 = Decimal('0.01')
    rows = []
    for row in aggregates.values():
        prices = row.pop('prices')
        qty_d = Decimal(str(row['quantity'] or 0))
        amt_d = Decimal(str(row['amount'] or 0))
        # AUD-007 & AUD-029：销售均价改为按数量加权均价（与采购价格分析同口径），统一 ROUND_HALF_UP
        if qty_d > 0:
            row['avg_price'] = float((amt_d / qty_d).quantize(_Q2, rounding=ROUND_HALF_UP))
        else:
            row['avg_price'] = float((sum((Decimal(str(p)) for p in prices), Decimal('0')) / Decimal(len(prices))).quantize(_Q2, rounding=ROUND_HALF_UP)) if prices else 0
        row['min_price'] = float(Decimal(str(min(prices))).quantize(_Q2, rounding=ROUND_HALF_UP)) if prices else 0
        row['max_price'] = float(Decimal(str(max(prices))).quantize(_Q2, rounding=ROUND_HALF_UP)) if prices else 0
        row['quantity'] = float(qty_d.quantize(_Q2, rounding=ROUND_HALF_UP))
        row['amount'] = float(amt_d.quantize(_Q2, rounding=ROUND_HALF_UP))
        row['customers'] = len({value for value in row['customers'] if value})
        rows.append(row)
    rows.sort(key=lambda row: row['amount'], reverse=True)
    return dict(rows=rows, filters=_sales_report_filters_context(), customers=Customer.query.order_by(Customer.code.asc(), Customer.id.asc()).all(), warehouses=Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc()).all(), total_quantity=round_to_2_decimals(sum((row['quantity'] for row in rows))), total_amount=round_to_2_decimals(sum((row['amount'] for row in rows))))


SALES_CONTEXT_BUILDERS = {
    'summary': sales_summary_context, 'reconciliation': sales_reconciliation_context,
    'outflow': sales_outflow_context, 'trend': sales_trend_context,
    'execution': sales_execution_context, 'price_analysis': sales_price_context,
}


def collect_sales_report_print(report_kind):
    """Select a page grain explicitly, collecting every row independently of pagination."""
    from app import (_require_report_warehouse, price_dimension_enabled,
                     sales_status_label, sales_shipment_status_label)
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
                        contract_no=order.contract_no or '', project_name=order.project_name or '',
                        status=sales_status_label(order.status),
                        shipment_status=sales_shipment_status_label(order.shipment_status)))
        else:
            rows = context['by_' + scope]
    elif report_kind in ('execution', 'reconciliation'):
        rows = []
        for original in context['rows']:
            order = original['order']
            row = {key: value for key, value in original.items() if key != 'order'}
            row.update(order_no=order.order_no, date=order.date, warehouse=order.warehouse or '',
                customer=order.customer.name if order.customer else '-',
                contract_no=order.contract_no or '', project_name=order.project_name or '',
                status=sales_status_label(order.status))
            if report_kind == 'reconciliation':
                row['result'] = ('待人工核对' if row['amount_diff'] is None or row['quantity_diff'] is None else
                                 '通过' if row['ok'] else '不一致')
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
    return dict(title=title, target_code='report_sales_' + key, print_scope=' · '.join(scope_parts),
                columns=[dict(title=label, field=field) for label, field, width in specs], rows=rows)


def resolve_sales_report_print_template(target_code):
    """Resolve only this report's selected template, keeping stale defaults harmless."""
    from app import ExcelPrintTemplate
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
        path = Path(candidate).resolve() if candidate else None
        if path and path.is_relative_to(Path(current_app.static_folder).resolve()) and path.is_file():
            return path, template.name
        if selected:
            raise ValueError('所选打印模板文件不存在或不可用，请修复或重新选择模板')
    return None, '系统内置模板'


def render_sales_report_excel(title, columns, rows, template_path=None, print_scope='', include_prices=True):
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
        from decimal import Decimal, ROUND_HALF_UP
        order = SimpleNamespace(
            title=title,
            operator=SimpleNamespace(username=''),
            total_amount=(
                float(sum((Decimal(str(row.get('amount') or 0)) for row in visible_rows), Decimal('0')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
                if include_prices else ''
            ),
        )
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
