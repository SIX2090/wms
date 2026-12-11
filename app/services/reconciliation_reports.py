# -*- coding: utf-8 -*-
"""往来对账与出库汇总报表纯函数服务（子批 2 / BUG-2026-12-09-007）。

覆盖 5 张新报表的列定义、红字冲减、含税拆分、分单位/分币别汇总与分类小计：
- 供应商月度采购对账单（supplier_reconciliation）
- 客户月度销售对账单（customer_reconciliation）
- 全口径出库明细表（all_outbound_detail）
- 实际采购入库汇总表（actual_purchase_in_by_supplier / actual_purchase_in_by_material）

设计原则（零 Flask / 零 DB 依赖，可离线 A9 单测）：
1. 网页、导出、打印共用同一套行与汇总口径；
2. 不同计量单位、不同币别绝不直接相加，分项汇总；
3. 采购退货 / 销售退货以红字（负数）冲减。
"""
from __future__ import annotations

from decimal import Decimal, DecimalException, ROUND_HALF_UP

_EPS = 1e-9
DEFAULT_CURRENCY = 'CNY'
OUTBOUND_CATEGORIES = ('普通领料', '工单领料', '销售出库', '委外发料', '售后出库', '其他出库', '采购退货')
_OUTBOUND_SOURCES = ('out_order', 'production_requisition', 'after_sale_out', 'subcontract_issue')
STATEMENT_LINE_IN = 'in'
STATEMENT_LINE_RETURN = 'return'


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


def _pack_units(unit_map):
    items = [{'unit': name, 'quantity': _round(qty, 4)} for name, qty in sorted(unit_map.items())]
    if len(items) == 1:
        return items[0]['quantity'], items
    return (0 if not items else None), items


def _unit_text(items):
    return ' / '.join(f"{item['quantity']:g} {item['unit']}" for item in items) or '0'


def _money_text(value):
    return f'¥{value:,.2f}'


# ----------------------------------------------------------------------------
# 列定义
# ----------------------------------------------------------------------------

def supplier_statement_columns():
    """供应商月度采购对账单列（红字退货行数量与金额为负数）。"""
    return [
        {'field': 'date', 'title': '日期'},
        {'field': 'type_label', 'title': '业务类型'},
        {'field': 'order_no', 'title': '入库/退货单号', 'link_field': 'order_url'},
        {'field': 'source_order_no', 'title': '来源采购单号', 'link_field': 'source_order_url'},
        {'field': 'party', 'title': '供应商'},
        {'field': 'warehouse', 'title': '仓库'},
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'quantity', 'title': '数量'},
        {'field': 'price', 'title': '单价', 'type': 'money'},
        {'field': 'amount', 'title': '金额', 'type': 'money'},
        {'field': 'remark', 'title': '备注'},
    ]


def customer_statement_columns():
    """客户月度销售对账单列（含税率与未税/税额/含税金额，红字退货行为负数）。"""
    return [
        {'field': 'date', 'title': '日期'},
        {'field': 'type_label', 'title': '业务类型'},
        {'field': 'order_no', 'title': '出库/退货单号', 'link_field': 'order_url'},
        {'field': 'source_order_no', 'title': '来源销售订单', 'link_field': 'source_order_url'},
        {'field': 'source_shipment_no', 'title': '退货原出库单', 'link_field': 'source_shipment_url'},
        {'field': 'contract_no', 'title': '合同号'},
        {'field': 'project_name', 'title': '工程名称'},
        {'field': 'party', 'title': '客户'},
        {'field': 'warehouse', 'title': '仓库'},
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'quantity', 'title': '数量'},
        {'field': 'price', 'title': '含税单价', 'type': 'money'},
        {'field': 'tax_rate', 'title': '税率(%)', 'type': 'number'},
        {'field': 'untaxed_amount', 'title': '未税金额', 'type': 'money'},
        {'field': 'tax_amount', 'title': '税额', 'type': 'money'},
        {'field': 'amount', 'title': '含税金额', 'type': 'money'},
        {'field': 'currency', 'title': '币别'},
        {'field': 'remark', 'title': '备注'},
    ]


def all_outbound_detail_columns():
    """全口径出库明细表列（四套出库单据统一口径）。"""
    return [
        {'field': 'date', 'title': '日期'},
        {'field': 'category', 'title': '出库类别'},
        {'field': 'order_no', 'title': '单号', 'link_field': 'order_url'},
        {'field': 'party', 'title': '部门/客户/供应商'},
        {'field': 'warehouse', 'title': '仓库'},
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'quantity', 'title': '数量'},
        {'field': 'price', 'title': '单价', 'type': 'money'},
        {'field': 'amount', 'title': '金额', 'type': 'money'},
        {'field': 'remark', 'title': '备注'},
    ]


def actual_purchase_in_columns(group_by):
    """实际采购入库汇总表列；group_by 为 'supplier' 或 'material'。"""
    if group_by == 'supplier':
        head = [{'field': 'supplier', 'title': '供应商'}]
    elif group_by == 'material':
        head = [
            {'field': 'material_code', 'title': '物料编码'},
            {'field': 'material_name', 'title': '物料名称'},
            {'field': 'spec', 'title': '规格型号'},
        ]
    else:
        raise ValueError('group_by 必须是 supplier 或 material')
    tail = [
        {'field': 'unit', 'title': '单位'},
        {'field': 'party_count', 'title': '供应商数' if group_by == 'material' else '物料种类数', 'type': 'number'},
        {'field': 'receipt_count', 'title': '入库单数', 'type': 'number'},
        {'field': 'received_quantity', 'title': '实收数量'},
        {'field': 'returned_quantity', 'title': '已退数量'},
        {'field': 'net_quantity', 'title': '净入库数量'},
        {'field': 'received_amount', 'title': '入库金额', 'type': 'money'},
        {'field': 'returned_amount', 'title': '退货金额', 'type': 'money'},
        {'field': 'net_amount', 'title': '净入库金额', 'type': 'money'},
        {'field': 'avg_price', 'title': '加权均价', 'type': 'money'},
        {'field': 'min_price', 'title': '最低价（不含零价）', 'type': 'money'},
        {'field': 'zero_price_quantity', 'title': '零价/赠品数量'},
    ]
    return head + tail


# ----------------------------------------------------------------------------
# 行级口径
# ----------------------------------------------------------------------------

def signed_statement_line(kind, quantity, amount):
    """按对账口径给明细行定号：正向单据保持原值，红字退货取负数。"""
    if kind == STATEMENT_LINE_RETURN:
        return -abs(_round(quantity, 4)), -abs(_round(amount, 2))
    if kind == STATEMENT_LINE_IN:
        return _round(quantity, 4), _round(amount, 2)
    raise ValueError('kind 必须是 in 或 return')


def split_tax_inclusive(amount, tax_rate):
    """把含税金额拆为未税金额与税额；税率缺失（无来源订单）时不拆税。

    tax_rate 既接受小数（0.13）也接受百分数（13）。
    """
    included = _round(amount, 2)
    rate = None if tax_rate is None else _num(tax_rate, None)
    if rate is None or rate < 0:
        return {'untaxed': included, 'tax': 0.0, 'included': included, 'rate_percent': None}
    if rate > 1:
        rate = rate / 100.0
    untaxed = _round(included / (1 + rate), 2)
    return {
        'untaxed': untaxed,
        'tax': _round(included - untaxed, 2),
        'included': included,
        'rate_percent': _round(rate * 100.0, 4),
    }


def classify_outbound_category(source, business_type=None):
    """四套出库单据归并到统一出库类别。"""
    if source == 'production_requisition':
        return '工单领料'
    if source == 'after_sale_out':
        return '售后出库'
    if source == 'subcontract_issue':
        return '委外发料'
    if source == 'out_order':
        biz = (business_type or '').strip()
        if biz == '销售出库':
            return '销售出库'
        if biz == '其他出库':
            return '其他出库'
        if biz == '采购退货出库':
            return '采购退货'
        return '普通领料'
    raise ValueError(f'未知出库来源：{source}')


# ----------------------------------------------------------------------------
# 汇总
# ----------------------------------------------------------------------------

def sales_statement_currency(currency):
    """Use the configured sales currencies without assuming a missing currency."""
    from config import Config

    code = (currency or '').strip().upper()
    return code if code in Config.SUPPORTED_CURRENCIES else ''


def report_print_amount(rows, amount_field, *, by_currency=False):
    """Fill amount placeholders without summing amounts in different currencies."""
    if not amount_field:
        return ''
    if not by_currency:
        return sum(float(row.get(amount_field) or 0) for row in rows)
    totals = {}
    unknown = 0
    for row in rows:
        currency = sales_statement_currency(row.get('currency'))
        if not currency:
            unknown += 1
            continue
        totals[currency] = totals.get(currency, 0.0) + _num(row.get(amount_field))
    if len(totals) == 1 and not unknown:
        return _round(next(iter(totals.values())), 2)
    parts = [f'{currency} {_round(amount, 2):,.2f}' for currency, amount in sorted(totals.items())]
    if unknown:
        parts.append(f'币别待核 {unknown} 行')
    return ' / '.join(parts)


def summarize_statement_rows(rows, include_prices=True):
    """对账单汇总：数量按单位、金额按币别分项，红字退货自动冲减。"""
    units = {}
    currencies = {}
    in_rows = return_rows = 0
    in_by_currency = {}
    return_by_currency = {}
    for row in rows or ():
        unit = _unit_label(row.get('unit'))
        qty = _num(row.get('quantity'))
        amount = _num(row.get('amount'))
        currency = (row.get('currency') or DEFAULT_CURRENCY).strip() or DEFAULT_CURRENCY
        units[unit] = units.get(unit, 0.0) + qty
        currencies[currency] = currencies.get(currency, 0.0) + amount
        if row.get('line_kind') == STATEMENT_LINE_RETURN or qty < 0 or amount < 0:
            return_rows += 1
            return_by_currency[currency] = return_by_currency.get(currency, 0.0) + abs(amount)
        else:
            in_rows += 1
            in_by_currency[currency] = in_by_currency.get(currency, 0.0) + amount
    scalar, unit_totals = _pack_units(units)
    summary = {'count': in_rows + return_rows, 'quantity': scalar, 'unit_totals': unit_totals}
    if scalar is None:
        summary['quantity_text'] = _unit_text(unit_totals)
    text = f'正向单据 {in_rows} 行、红字退货 {return_rows} 行'
    if include_prices:
        currency_totals = [{'currency': c, 'amount': _round(v, 2)} for c, v in sorted(currencies.items())]
        summary['currency_totals'] = currency_totals
        if len(currency_totals) <= 1:
            net = currency_totals[0]['amount'] if currency_totals else 0.0
            summary['amount'] = net
            code = currency_totals[0]['currency'] if currency_totals else DEFAULT_CURRENCY
            in_amt = _round(sum(in_by_currency.values()), 2)
            ret_amt = _round(sum(return_by_currency.values()), 2)
            summary['in_amount'] = in_amt
            summary['return_amount'] = ret_amt
            text += f'；正向金额 {_money_text(in_amt)}，退货冲减 {_money_text(ret_amt)}，本期净额 {_money_text(net)}（{code}）'
        else:
            summary['amount'] = None
            summary['in_amount'] = None
            summary['return_amount'] = None
            summary['amount_text'] = ' / '.join(f"{c['currency']} {_money_text(c['amount'])}" for c in currency_totals)
            text += '；存在多币别，金额按币别分项，不合并相加'
    summary['breakdown_text'] = text
    return summary


def summarize_contract_movements(rows, include_prices):
    """Roll up period shipments and returns using the same signed ledger rows."""
    shipments = [row for row in rows if row['line_kind'] == STATEMENT_LINE_IN]
    returns = [row for row in rows if row['line_kind'] == STATEMENT_LINE_RETURN]
    parts = []
    for label, group in (('实发', shipments), ('实退（冲减）', returns), ('净发生', rows)):
        quantity = summarize_statement_rows(group, include_prices=False)
        known_currency = [row for row in group if sales_statement_currency(row.get('currency'))]
        money = summarize_statement_rows(known_currency, include_prices)
        text = f"{label} {_unit_text(quantity['unit_totals'])}"
        if include_prices:
            amount_text = ' / '.join(
                f"{entry['currency']} {_money_text(entry['amount'])}" for entry in money['currency_totals'])
            if amount_text:
                text += f' · {amount_text}'
            if len(known_currency) != len(group):
                text += ' · 存在币别待核明细'
        parts.append(text)
        if label == '净发生':
            summary = dict(money, **quantity)
    summary['breakdown_text'] = '；'.join(parts)
    return summary


def summarize_outbound_rows(rows, include_prices=True):
    """全口径出库汇总：总计按单位，另附分出库类别小计。"""
    units = {}
    amount_total = 0.0
    unpriced = 0
    groups = {}
    count = 0
    for row in rows or ():
        count += 1
        unit = _unit_label(row.get('unit'))
        qty = _num(row.get('quantity'))
        category = row.get('category') or '其他出库'
        units[unit] = units.get(unit, 0.0) + qty
        group = groups.setdefault(category, {'count': 0, 'units': {}, 'amount': 0.0})
        group['count'] += 1
        group['units'][unit] = group['units'].get(unit, 0.0) + qty
        if row.get('amount') is None:
            unpriced += 1
        else:
            amount = _num(row.get('amount'))
            amount_total += amount
            group['amount'] += amount
    scalar, unit_totals = _pack_units(units)
    summary = {'count': count, 'quantity': scalar, 'unit_totals': unit_totals}
    if scalar is None:
        summary['quantity_text'] = _unit_text(unit_totals)
    ordered = [c for c in OUTBOUND_CATEGORIES if c in groups] + sorted(c for c in groups if c not in OUTBOUND_CATEGORIES)
    by_category = []
    parts = []
    for category in ordered:
        group = groups[category]
        _, items = _pack_units(group['units'])
        entry = {'category': category, 'count': group['count'], 'unit_totals': items}
        if include_prices:
            entry['amount'] = _round(group['amount'], 2)
        by_category.append(entry)
        parts.append(f"{category} {group['count']} 行（{_unit_text(items)}）")
    summary['by_category'] = by_category
    text = '；'.join(parts)
    if include_prices:
        summary['amount'] = _round(amount_total, 2)
        summary['unpriced_rows'] = unpriced
        if unpriced:
            text += f'；另有 {unpriced} 行（工单领料/委外发料等）无单据价格，金额合计不含这些行'
    summary['breakdown_text'] = text
    return summary


def aggregate_actual_purchase_in(lines, group_by):
    """按供应商或物料汇总实际采购入库（已完成采购入库 − 已完成采购退货）。

    lines 每项含 line_kind('in'|'return')、supplier、material_code、material_name、spec、
    unit、quantity(正数)、price、amount(正数)、order_no。
    分组键含单位，不同单位不会相加；净值不钳制为 0（退回上期货物时可为负）。
    """
    if group_by not in ('supplier', 'material'):
        raise ValueError('group_by 必须是 supplier 或 material')
    groups = {}
    for line in lines or ():
        unit = _unit_label(line.get('unit'))
        if group_by == 'supplier':
            name = (line.get('supplier') or '').strip() or '未指定供应商'
            key = (name, unit)
            meta = {'supplier': name}
            other = (line.get('material_code') or '')
        else:
            code = (line.get('material_code') or '').strip()
            key = (code, unit)
            meta = {'material_code': code, 'material_name': line.get('material_name') or '',
                    'spec': line.get('spec') or ''}
            other = (line.get('supplier') or '')
        group = groups.setdefault(key, dict(
            meta, unit=unit, parties=set(), in_orders=set(), received_quantity=0.0, returned_quantity=0.0,
            received_amount=0.0, returned_amount=0.0, priced_quantity=0.0, priced_amount=0.0,
            min_price=None, zero_price_quantity=0.0))
        qty = abs(_num(line.get('quantity')))
        amount = abs(_num(line.get('amount')))
        if other:
            group['parties'].add(other)
        if line.get('line_kind') == STATEMENT_LINE_RETURN:
            group['returned_quantity'] += qty
            group['returned_amount'] += amount
            continue
        group['received_quantity'] += qty
        group['received_amount'] += amount
        if line.get('order_no'):
            group['in_orders'].add(line['order_no'])
        price = _num(line.get('price'))
        if price > _EPS:
            group['priced_quantity'] += qty
            group['priced_amount'] += amount
            if group['min_price'] is None or price < group['min_price']:
                group['min_price'] = price
        else:
            group['zero_price_quantity'] += qty
    rows = []
    for key in sorted(groups):
        group = groups[key]
        priced_qty = group['priced_quantity']
        avg_price = _round(group['priced_amount'] / priced_qty, 4) if priced_qty > _EPS else None
        row = {k: group[k] for k in ('supplier', 'material_code', 'material_name', 'spec') if k in group}
        row.update({
            'unit': group['unit'],
            'party_count': len(group['parties']),
            'receipt_count': len(group['in_orders']),
            'received_quantity': _round(group['received_quantity'], 4),
            'returned_quantity': _round(group['returned_quantity'], 4),
            'net_quantity': _round(group['received_quantity'] - group['returned_quantity'], 4),
            'received_amount': _round(group['received_amount'], 2),
            'returned_amount': _round(group['returned_amount'], 2),
            'net_amount': _round(group['received_amount'] - group['returned_amount'], 2),
            'avg_price': avg_price,
            'min_price': None if group['min_price'] is None else _round(group['min_price'], 4),
            'zero_price_quantity': _round(group['zero_price_quantity'], 4),
        })
        rows.append(row)
    return rows


def summarize_actual_purchase_rows(rows, include_prices=True):
    """实际采购入库汇总：净数量按单位分项，附实收/退货分单位说明。"""
    net_units = {}
    received_units = {}
    returned_units = {}
    net_amount = 0.0
    for row in rows or ():
        unit = _unit_label(row.get('unit'))
        net_units[unit] = net_units.get(unit, 0.0) + _num(row.get('net_quantity'))
        received_units[unit] = received_units.get(unit, 0.0) + _num(row.get('received_quantity'))
        returned_units[unit] = returned_units.get(unit, 0.0) + _num(row.get('returned_quantity'))
        net_amount += _num(row.get('net_amount'))
    scalar, unit_totals = _pack_units(net_units)
    summary = {'count': len(rows or ()), 'quantity': scalar, 'unit_totals': unit_totals}
    if scalar is None:
        summary['quantity_text'] = _unit_text(unit_totals)
    _, received_items = _pack_units(received_units)
    _, returned_items = _pack_units(returned_units)
    summary['breakdown_text'] = f'实收 {_unit_text(received_items)}；已退 {_unit_text(returned_items)}'
    if include_prices:
        summary['amount'] = _round(net_amount, 2)
    return summary
