# -*- coding: utf-8 -*-
"""销售实绩、委外加工、工单超领与盘点闭环纯函数服务（子批 3 / BUG-2026-12-09-010）。

设计原则（零 Flask / 零 DB 依赖，可离线 A9 独立单测）：
1. 网页、导出、打印共用同一套核算与脱敏口径；
2. 严禁跨计量单位、跨币别直接物理相加，发现多单位/多币别时分项汇总并标注；
3. 多级 BOM 展开仅做只读数量核算，绝不写回或篡改物料成本；
4. `include_prices=False` 时彻底脱敏单价、金额、参考成本与毛利字段。
"""
from __future__ import annotations

from collections import OrderedDict
from datetime import date
from decimal import Decimal, DecimalException, ROUND_HALF_UP

_EPS = 1e-9
DEFAULT_CURRENCY = 'CNY'
COST_BASIS_NOTE = '参考估值（按物料当前参考价估算，未启用独立成本核算）'


def _num(value, default=0.0):
    if value is None or isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if number == number and abs(number) != float('inf') else default


def _round(value, places):
    try:
        quant = Decimal(1).scaleb(-places)
        return float(Decimal(str(_num(value))).quantize(quant, rounding=ROUND_HALF_UP))
    except (DecimalException, ValueError):
        return 0.0


def _unit_label(unit):
    return (unit or '').strip() or '未设单位'


def _currency_label(currency):
    return (currency or '').strip().upper() or DEFAULT_CURRENCY


def _format_unit_map(unit_map):
    items = [
        {'unit': name, 'quantity': _round(qty, 4)}
        for name, qty in sorted(unit_map.items())
    ]
    text = ' / '.join(f"{item['quantity']:g} {item['unit']}" for item in items) or '0'
    single = items[0]['quantity'] if len(items) == 1 else (0.0 if not items else None)
    return single, items, text


def _month_key(raw_date):
    text = str(raw_date or '').strip()
    return text[:7] if len(text) >= 7 else '未知期间'


# ----------------------------------------------------------------------------
# 1. 销售实发净额视图（已完成销售出库 - 已完成销售退货入库，含无源直接出库）
# ----------------------------------------------------------------------------

def aggregate_sales_actual_shipment(out_rows, return_rows, *, include_prices=True):
    """按客户/物料/月份与总计核算销售实发净额（含参考估值与跨单位/跨币别防护）。"""
    out_orders = set()
    ret_orders = set()
    direct_orders = set()
    all_units = {}
    ret_units = {}
    out_units = {}
    currency_totals = {}
    total_out_amt = 0.0
    total_ret_amt = 0.0
    total_cost = 0.0

    by_customer = OrderedDict()
    by_material = OrderedDict()
    by_month = OrderedDict()

    def _ensure_bucket(store, key, base):
        if key not in store:
            store[key] = dict(
                base,
                out_qty=0.0,
                return_qty=0.0,
                out_amount=0.0,
                return_amount=0.0,
                estimated_cost=0.0,
                _units={},
                _currencies={},
                _out_orders=set(),
                _ret_orders=set(),
            )
        return store[key]

    def _process(row, sign):
        nonlocal total_out_amt, total_ret_amt, total_cost
        qty = abs(_num(row.get('quantity')))
        amt = abs(_num(row.get('amount')))
        cost_price = max(0.0, _num(row.get('ref_cost_price')))
        line_cost = _round(qty * cost_price, 2)
        unit = _unit_label(row.get('unit'))
        currency = _currency_label(row.get('currency'))
        order_no = (row.get('order_no') or '').strip()
        cust_id = row.get('customer_id')
        cust_name = (row.get('customer_name') or '').strip() or '未设置客户'
        mat_code = (row.get('material_code') or '').strip() or '-'
        mat_name = (row.get('material_name') or '').strip() or '-'
        mat_id = row.get('material_id')
        month = _month_key(row.get('date'))

        if sign > 0:
            if order_no:
                out_orders.add(order_no)
                if row.get('is_direct'):
                    direct_orders.add(order_no)
            out_units[unit] = out_units.get(unit, 0.0) + qty
            all_units[unit] = all_units.get(unit, 0.0) + qty
            total_out_amt += amt
            total_cost += line_cost
            curr_rec = currency_totals.setdefault(currency, {'out_amount': 0.0, 'return_amount': 0.0, 'estimated_cost': 0.0})
            curr_rec['out_amount'] += amt
            curr_rec['estimated_cost'] += line_cost
        else:
            if order_no:
                ret_orders.add(order_no)
            ret_units[unit] = ret_units.get(unit, 0.0) + qty
            all_units[unit] = all_units.get(unit, 0.0) - qty
            total_ret_amt += amt
            total_cost -= line_cost
            curr_rec = currency_totals.setdefault(currency, {'out_amount': 0.0, 'return_amount': 0.0, 'estimated_cost': 0.0})
            curr_rec['return_amount'] += amt
            curr_rec['estimated_cost'] -= line_cost

        cust_key = (cust_id if cust_id is not None else '', cust_name)
        c_bucket = _ensure_bucket(by_customer, cust_key, {'customer_id': cust_id, 'name': cust_name})
        mat_key = mat_code
        m_bucket = _ensure_bucket(by_material, mat_key, {
            'material_id': mat_id, 'code': mat_code, 'name': mat_name, 'unit': unit,
        })
        mo_bucket = _ensure_bucket(by_month, month, {'month': month})

        for bucket in (c_bucket, m_bucket, mo_bucket):
            bucket['_units'][unit] = bucket['_units'].get(unit, 0.0) + sign * qty
            cb = bucket['_currencies'].setdefault(currency, {'out': 0.0, 'ret': 0.0, 'cost': 0.0})
            if sign > 0:
                bucket['out_qty'] += qty
                bucket['out_amount'] += amt
                bucket['estimated_cost'] += line_cost
                cb['out'] += amt
                cb['cost'] += line_cost
                if order_no:
                    bucket['_out_orders'].add(order_no)
            else:
                bucket['return_qty'] += qty
                bucket['return_amount'] += amt
                bucket['estimated_cost'] -= line_cost
                cb['ret'] += amt
                cb['cost'] -= line_cost
                if order_no:
                    bucket['_ret_orders'].add(order_no)

    for row in (out_rows or ()):
        _process(row, 1.0)
    for row in (return_rows or ()):
        _process(row, -1.0)

    def _finalize(buckets, sort_key):
        output = []
        for bucket in buckets.values():
            net_qty, unit_items, net_qty_text = _format_unit_map(bucket['_units'])
            mixed_u = len(bucket['_units']) > 1
            currencies_here = sorted(bucket['_currencies'])
            mixed_c = len(currencies_here) > 1
            item = {
                key: val for key, val in bucket.items()
                if not key.startswith('_') and key not in ('out_amount', 'return_amount', 'estimated_cost')
            }
            item['out_qty'] = None if mixed_u else _round(bucket['out_qty'], 4)
            item['return_qty'] = None if mixed_u else _round(bucket['return_qty'], 4)
            item['net_qty'] = net_qty
            item['net_qty_text'] = net_qty_text
            item['qty_by_unit'] = {row['unit']: row['quantity'] for row in unit_items}
            item['mixed_units'] = mixed_u
            item['mixed_currencies'] = mixed_c
            item['currencies'] = currencies_here
            item['out_count'] = len(bucket['_out_orders'])
            item['return_count'] = len(bucket['_ret_orders'])
            if include_prices:
                if mixed_c:
                    item['out_amount'] = None
                    item['return_amount'] = None
                    item['net_amount'] = None
                    item['estimated_cost'] = None
                    item['estimated_gross_profit'] = None
                    item['amount_by_currency'] = {
                        c: {
                            'out_amount': _round(v['out'], 2),
                            'return_amount': _round(v['ret'], 2),
                            'net_amount': _round(v['out'] - v['ret'], 2),
                        }
                        for c, v in sorted(bucket['_currencies'].items())
                    }
                else:
                    out_a = _round(bucket['out_amount'], 2)
                    ret_a = _round(bucket['return_amount'], 2)
                    net_a = _round(out_a - ret_a, 2)
                    est_c = _round(bucket['estimated_cost'], 2)
                    item['out_amount'] = out_a
                    item['return_amount'] = ret_a
                    item['net_amount'] = net_a
                    item['estimated_cost'] = est_c
                    item['estimated_gross_profit'] = _round(net_a - est_c, 2)
                    item['amount_by_currency'] = {}
            else:
                item['out_amount'] = None
                item['return_amount'] = None
                item['net_amount'] = None
                item['estimated_cost'] = None
                item['estimated_gross_profit'] = None
                item['amount_by_currency'] = {}
            output.append(item)
        output.sort(key=sort_key, reverse=True)
        return output

    mixed_units = len(all_units) > 1
    net_qty, net_unit_items, net_qty_text = _format_unit_map(all_units)
    out_qty_single, _, _ = _format_unit_map(out_units)
    ret_qty_single, _, _ = _format_unit_map(ret_units)
    currencies = sorted(currency_totals)
    mixed_currencies = len(currencies) > 1

    totals = {
        'out_qty': None if mixed_units else (out_qty_single if out_qty_single is not None else 0.0),
        'return_qty': None if mixed_units else (ret_qty_single if ret_qty_single is not None else 0.0),
        'net_qty': net_qty,
        'net_qty_text': net_qty_text,
        'qty_by_unit': {row['unit']: row['quantity'] for row in net_unit_items},
        'mixed_units': mixed_units,
        'units': sorted(all_units),
        'mixed_currencies': mixed_currencies,
        'currencies': currencies,
        'out_order_count': len(out_orders),
        'return_order_count': len(ret_orders),
        'direct_out_count': len(direct_orders),
        'cost_basis_note': COST_BASIS_NOTE if include_prices else '',
        'amount_by_currency': {},
    }
    if include_prices:
        if mixed_currencies:
            totals['out_amount'] = None
            totals['return_amount'] = None
            totals['net_amount'] = None
            totals['estimated_cost'] = None
            totals['estimated_gross_profit'] = None
            totals['amount_by_currency'] = {
                c: {
                    'out_amount': _round(v['out_amount'], 2),
                    'return_amount': _round(v['return_amount'], 2),
                    'net_amount': _round(v['out_amount'] - v['return_amount'], 2),
                    'estimated_cost': _round(v['estimated_cost'], 2),
                }
                for c, v in sorted(currency_totals.items())
            }
            totals['net_amount_text'] = ' / '.join(
                f"{c} {vals['net_amount']:,.2f}" for c, vals in totals['amount_by_currency'].items()
            )
        else:
            out_a = _round(total_out_amt, 2)
            ret_a = _round(total_ret_amt, 2)
            net_a = _round(out_a - ret_a, 2)
            est_c = _round(total_cost, 2)
            totals['out_amount'] = out_a
            totals['return_amount'] = ret_a
            totals['net_amount'] = net_a
            totals['estimated_cost'] = est_c
            totals['estimated_gross_profit'] = _round(net_a - est_c, 2)
            totals['net_amount_text'] = f'¥{net_a:,.2f}'
    else:
        totals['out_amount'] = None
        totals['return_amount'] = None
        totals['net_amount'] = None
        totals['estimated_cost'] = None
        totals['estimated_gross_profit'] = None

    return {
        'by_customer': _finalize(
            by_customer,
            lambda r: (r['net_amount'] if r['net_amount'] is not None else 0.0, r['name']),
        ),
        'by_material': _finalize(
            by_material,
            lambda r: (r['net_amount'] if r['net_amount'] is not None else 0.0, r['code']),
        ),
        'by_month': sorted(
            _finalize(by_month, lambda r: r['month']),
            key=lambda r: r['month'],
        ),
        'totals': totals,
    }


# ----------------------------------------------------------------------------
# 2. 委外加工费对账单
# ----------------------------------------------------------------------------

def subcontract_fee_columns():
    """《委外加工费对账单》列定义（单价即单位加工费，仅计已完成委外收货）。"""
    return [
        {'field': 'date', 'title': '收货日期'},
        {'field': 'receive_no', 'title': '委外收货单号', 'link_field': 'order_url'},
        {'field': 'subcontract_no', 'title': '委外订单号', 'link_field': 'subcontract_url'},
        {'field': 'supplier', 'title': '委外厂商'},
        {'field': 'warehouse', 'title': '仓库'},
        {'field': 'material_code', 'title': '产品编码'},
        {'field': 'material_name', 'title': '产品名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'quantity', 'title': '合格收货量'},
        {'field': 'scrap_quantity', 'title': '报废/损耗量'},
        {'field': 'price', 'title': '单位加工费', 'type': 'money'},
        {'field': 'amount', 'title': '加工费金额', 'type': 'money'},
        {'field': 'remark', 'title': '备注'},
    ]


def summarize_subcontract_fee_rows(rows, include_prices=True):
    """汇总委外收货加工费对账单行（分单位汇总合格量/报废量）。"""
    qty_units = {}
    scrap_units = {}
    fee_total = 0.0
    for row in (rows or ()):
        unit = _unit_label(row.get('unit'))
        qty_units[unit] = qty_units.get(unit, 0.0) + _num(row.get('quantity'))
        scrap_units[unit] = scrap_units.get(unit, 0.0) + _num(row.get('scrap_quantity'))
        fee_total += _num(row.get('amount'))

    qty_single, _, qty_text = _format_unit_map(qty_units)
    scrap_single, _, scrap_text = _format_unit_map(scrap_units)
    summary = {
        'count': len(rows or ()),
        'quantity': qty_single,
        'quantity_text': qty_text,
        'scrap_quantity': scrap_single,
        'scrap_quantity_text': scrap_text,
        'mixed_units': len(qty_units) > 1,
        'breakdown_text': (
            f'合格收货 {qty_text} ｜ 报废/损耗 {scrap_text}'
            + (f' ｜ 加工费 ¥{_round(fee_total, 2):,.2f}' if include_prices else ' ｜ 价格维度未启用，已隐藏单价与加工费')
        ),
    }
    if include_prices:
        summary['amount'] = _round(fee_total, 2)
    return summary


# ----------------------------------------------------------------------------
# 3. 多级 BOM 展开与工单领退料超领分析
# ----------------------------------------------------------------------------

def expand_bom_requirements(bom_id, bom_nodes, sets=1.0, *, max_depth=8):
    """只读多级 BOM 展开纯函数（参考台湾鼎捷 ERP，带防环与最大深度保护）。"""
    target_sets = _num(sets)
    if target_sets <= 0 or not bom_id or bom_id not in (bom_nodes or {}):
        return {'items': {}, 'cycle_detected': False, 'max_depth_reached': False}

    # 建编码->启用 BOM ID 索引，支撑未显式设置 child_bom_id 时的编码级子阶展开
    code_to_bom = {}
    for bid, node in (bom_nodes or {}).items():
        code = (node.get('product_code') or '').strip()
        if code and code not in code_to_bom:
            code_to_bom[code] = bid

    items = OrderedDict()
    cycle_detected = False
    max_depth_reached = False

    def _walk(curr_bom_id, multiplier, depth, stack):
        nonlocal cycle_detected, max_depth_reached
        node = bom_nodes.get(curr_bom_id)
        if not node:
            return
        for raw_item in (node.get('items') or ()):
            qty = _num(raw_item.get('quantity'))
            if qty <= 0:
                continue
            need = qty * multiplier
            child_id = raw_item.get('child_bom_id')
            mat_code = (raw_item.get('material_code') or '').strip()
            if child_id is None and mat_code:
                candidate = code_to_bom.get(mat_code)
                if candidate is not None and candidate != curr_bom_id:
                    child_id = candidate

            has_sub = child_id is not None and child_id in bom_nodes
            if has_sub and child_id in stack:
                cycle_detected = True
                has_sub = False
            elif has_sub and depth >= max_depth:
                max_depth_reached = True
                has_sub = False

            if has_sub:
                _walk(child_id, need, depth + 1, stack | {child_id})
                continue

            mid = raw_item.get('material_id')
            key = mid if mid is not None else f'code:{mat_code}'
            entry = items.get(key)
            if entry is None:
                items[key] = {
                    'material_id': mid,
                    'material_code': mat_code,
                    'material_name': (raw_item.get('material_name') or '').strip(),
                    'spec': (raw_item.get('spec') or '').strip(),
                    'unit': (raw_item.get('unit') or '').strip(),
                    'planned_qty': need,
                }
            else:
                entry['planned_qty'] += need

    _walk(bom_id, target_sets, 1, {bom_id})
    for entry in items.values():
        entry['planned_qty'] = _round(entry['planned_qty'], 4)
    return {
        'items': items,
        'cycle_detected': cycle_detected,
        'max_depth_reached': max_depth_reached,
    }


def requisition_variance_columns():
    """《工单领退料与BOM超领分析》列定义（计划用料 vs 实际净领用）。"""
    return [
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'planned_qty', 'title': 'BOM计划用量'},
        {'field': 'issued_qty', 'title': '实际领料量'},
        {'field': 'returned_qty', 'title': '生产退料量'},
        {'field': 'net_issued_qty', 'title': '净领用量'},
        {'field': 'variance_qty', 'title': '超领/节料差额'},
        {'field': 'variance_rate_pct', 'title': '超领率(%)'},
        {'field': 'variance_status', 'title': '消耗判定'},
        {'field': 'remark', 'title': '备注'},
    ]


def compute_requisition_variance(planned_map, issued_map, returned_map):
    """对比多级 BOM 计划用量与实际净领用（实领 - 生产退料），返回 (rows, summary)。"""
    all_keys = OrderedDict()
    for src in (planned_map or {}, issued_map or {}, returned_map or {}):
        for key in src.keys():
            all_keys.setdefault(key, True)

    rows = []
    unit_nets = {}
    returns_only = 0
    over_count = 0
    saving_count = 0
    unplanned_count = 0
    matched_count = 0

    for key in all_keys:
        p = (planned_map or {}).get(key) or {}
        i = (issued_map or {}).get(key) or {}
        r = (returned_map or {}).get(key) or {}
        planned = _round(_num(p.get('planned_qty', p.get('quantity'))), 4)
        issued = _round(_num(i.get('issued_qty', i.get('quantity'))), 4)
        returned = _round(_num(r.get('returned_qty', r.get('quantity'))), 4)
        net_issued = _round(issued - returned, 4)
        variance = _round(net_issued - planned, 4)

        return_only = issued <= _EPS and returned > _EPS
        if return_only:
            returns_only += 1
            status = '本期仅退料'
            rate_pct = variance = None
            remark = '本期未领料，仅列退回量，不计节料'
        elif planned <= _EPS and net_issued > _EPS:
            status = '计划外领料'
            unplanned_count += 1
            rate_pct = None
            remark = 'BOM未包含该物料'
        elif variance > _EPS:
            status = '超领'
            over_count += 1
            rate_pct = _round((variance / planned) * 100.0, 2)
            remark = ''
        elif variance < -_EPS:
            status = '节料' if planned > _EPS else '退料冲减'
            saving_count += planned > _EPS
            rate_pct = _round((variance / planned) * 100.0, 2) if planned > _EPS else None
            remark = ''
        else:
            status = '持平'
            matched_count += 1
            rate_pct = 0.0 if planned > _EPS else None
            remark = ''

        code = (p.get('material_code') or i.get('material_code') or r.get('material_code') or '').strip()
        name = (p.get('material_name') or i.get('material_name') or r.get('material_name') or '').strip()
        spec = (p.get('spec') or i.get('spec') or r.get('spec') or '').strip()
        unit = (p.get('unit') or i.get('unit') or r.get('unit') or '').strip()
        u_label = _unit_label(unit)
        if not return_only:
            unit_nets[u_label] = unit_nets.get(u_label, 0.0) + net_issued

        rows.append({
            'material_code': code,
            'material_name': name,
            'spec': spec,
            'unit': unit,
            'planned_qty': planned,
            'issued_qty': issued,
            'returned_qty': returned,
            'net_issued_qty': None if return_only else net_issued,
            'variance_qty': variance,
            'variance_rate_pct': rate_pct,
            'variance_status': status,
            'remark': remark,
        })

    rows.sort(key=lambda row: (row['material_code'] or '', row['material_name'] or ''))
    net_single, _, net_text = _format_unit_map(unit_nets)
    summary = {
        'count': len(rows),
        'quantity': net_single,
        'quantity_text': net_text,
        'over_count': over_count,
        'saving_count': saving_count,
        'unplanned_count': unplanned_count,
        'matched_count': matched_count,
        'mixed_units': len(unit_nets) > 1,
        'breakdown_text': (
            f'净领用 {net_text} ｜ 超领 {over_count} 项 · 计划外 {unplanned_count} 项 · 节料 {saving_count} 项 · 持平 {matched_count} 项'
        ),
    }
    if returns_only:
        note = f'本期仅退料 {returns_only} 项'
        if unit_nets:
            summary['breakdown_text'] += ' ｜ ' + note
        else:
            summary.update(quantity=None, quantity_text='', breakdown_text=note)
    return rows, summary


# ----------------------------------------------------------------------------
# 4. 盘点闭环汇总（电脑盘点 + 手机独立扫码盘点 + 调整单闭环与参考盈亏金额）
# ----------------------------------------------------------------------------

def summarize_stocktake_rows(rows, include_prices=True):
    """统计 PC 盘点单 + 手机独立扫码盘点单的盈亏数量、过账闭环及参考金额。"""
    pc_count = 0
    scan_count = 0
    surplus_count = 0
    loss_count = 0
    surplus_units = {}
    loss_units = {}
    adjusted_posted_count = 0
    adjusted_pending_count = 0
    unadjusted_diff_count = 0
    surplus_amt = 0.0
    loss_amt = 0.0
    net_amt = 0.0

    for row in (rows or ()):
        if row.get('source_type') == 'check_scan':
            scan_count += 1
        else:
            pc_count += 1
        diff = row.get('difference')
        if diff is None:
            continue
        d_val = _num(diff)
        unit = _unit_label(row.get('unit'))
        d_amt = _num(row.get('diff_amount'))
        if d_val > _EPS:
            surplus_count += 1
            surplus_units[unit] = surplus_units.get(unit, 0.0) + d_val
            surplus_amt += max(0.0, d_amt)
            net_amt += d_amt
        elif d_val < -_EPS:
            loss_count += 1
            loss_units[unit] = loss_units.get(unit, 0.0) + abs(d_val)
            loss_amt += abs(d_amt)
            net_amt += d_amt

        if abs(d_val) > _EPS:
            adj_status = (row.get('adjustment_status') or '').strip()
            if adj_status == '已过账':
                adjusted_posted_count += 1
            elif adj_status == '草稿待过账':
                adjusted_pending_count += 1
            else:
                unadjusted_diff_count += 1

    surplus_single, _, surplus_text = _format_unit_map(surplus_units)
    loss_single, _, loss_text = _format_unit_map(loss_units)
    breakdown_parts = [
        f'电脑盘点行 {pc_count} ｜ 手机独立扫码行 {scan_count}',
        f'盘盈 {surplus_count} 组（{surplus_text if surplus_units else "0"}）· 盘亏 {loss_count} 组（{loss_text if loss_units else "0"}）',
        f'调整已过账 {adjusted_posted_count} · 草稿待过账 {adjusted_pending_count} · 未生成调整 {unadjusted_diff_count}',
    ]
    if include_prices:
        breakdown_parts.append(
            f'参考盘盈金额 ¥{_round(surplus_amt, 2):,.2f} · 参考盘亏金额 ¥{_round(loss_amt, 2):,.2f} · 参考净盈亏 ¥{_round(net_amt, 2):,.2f}'
        )
    result = {
        'pc_count': pc_count,
        'scan_count': scan_count,
        'surplus_count': surplus_count,
        'loss_count': loss_count,
        'surplus_qty': surplus_single if surplus_units else 0.0,
        'surplus_qty_text': surplus_text if surplus_units else '0',
        'loss_qty': loss_single if loss_units else 0.0,
        'loss_qty_text': loss_text if loss_units else '0',
        'adjusted_posted_count': adjusted_posted_count,
        'adjusted_pending_count': adjusted_pending_count,
        'unadjusted_diff_count': unadjusted_diff_count,
        'breakdown_text': ' ｜ '.join(breakdown_parts),
    }
    if include_prices:
        result['surplus_amount'] = _round(surplus_amt, 2)
        result['loss_amount'] = _round(loss_amt, 2)
        result['net_diff_amount'] = _round(net_amt, 2)
    return result


def allocate_work_order_returns_to_requisitions(
    req_entries,
    direct_return_by_req_no=None,
    wo_return_by_wo_id=None,
):
    """将工单直推生产退料分摊扣减到关联已完成领料单，避免多单据口径差且杜绝重复计数。"""
    direct_map = direct_return_by_req_no or {}
    wo_map = wo_return_by_wo_id or {}

    result = {}
    by_wo = {}
    for entry in (req_entries or ()):
        req_no = (entry.get('req_no') or '').strip()
        if not req_no:
            continue
        direct = max(0.0, _num(direct_map.get(req_no)))
        result[req_no] = _round(direct, 4)

        wo_id = entry.get('work_order_id')
        status = (entry.get('status') or '').strip()
        if wo_id and status == 'completed':
            raw_date = entry.get('date')
            if isinstance(raw_date, date):
                date_key = raw_date.isoformat()
            else:
                date_key = str(raw_date or '')[:10]
            by_wo.setdefault(int(wo_id), []).append({
                'req_no': req_no,
                'id': int(entry.get('id') or 0),
                'date': date_key,
                'quantity': max(0.0, _num(entry.get('quantity'))),
                'direct': direct,
            })

    for wo_id, rows in by_wo.items():
        rem_wo_ret = max(0.0, _num(wo_map.get(wo_id)))
        if rem_wo_ret <= _EPS:
            continue
        # 按领料日期倒序、单据 ID 倒序优先冲减最近一笔（含超领补料单）
        rows.sort(key=lambda r: (r['date'], r['id']), reverse=True)
        for r in rows:
            if rem_wo_ret <= _EPS:
                break
            cap = max(0.0, _round(r['quantity'] - r['direct'], 4))
            take = min(rem_wo_ret, cap)
            if take > _EPS:
                result[r['req_no']] = _round(result.get(r['req_no'], 0.0) + take, 4)
                rem_wo_ret = _round(rem_wo_ret - take, 4)
        # 若历史超退使全部已完成领料单仍未消化完，归并至最新一笔领料单以保持汇总守恒
        if rem_wo_ret > _EPS:
            newest_no = rows[0]['req_no']
            result[newest_no] = _round(result.get(newest_no, 0.0) + rem_wo_ret, 4)

    return result
