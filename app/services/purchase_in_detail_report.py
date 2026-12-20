# -*- coding: utf-8 -*-
# 采购入库明细表（purchase_in_detail）列定义、退货冲减行指标与分单位汇总服务。
from __future__ import annotations

from math import isfinite

_EPSILON = 1e-9


def purchase_in_detail_columns():
    """采购入库明细表标准列（不含产品/其他/销售退货无关的业务类型、客户与客供列）。"""
    return [
        {'field': 'date', 'title': '入库日期'},
        {'field': 'order_no', 'title': '入库单号', 'link_field': 'order_url'},
        {'field': 'source_purchase_order_no', 'title': '来源采购单号', 'link_field': 'source_purchase_order_url'},
        {'field': 'supplier', 'title': '供应商'},
        {'field': 'warehouse', 'title': '入库仓库'},
        {'field': 'location', 'title': '库位'},
        {'field': 'contract_no', 'title': '合同编号'},
        {'field': 'project_name', 'title': '工程名称'},
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'batch_no', 'title': '批次号'},
        {'field': 'expiry_date', 'title': '有效期'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'quantity', 'title': '入库数量'},
        {'field': 'returned_quantity', 'title': '已退货数量'},
        {'field': 'net_quantity', 'title': '净入库数量'},
        {'field': 'price', 'title': '单价', 'type': 'money'},
        {'field': 'amount', 'title': '入库金额', 'type': 'money'},
        {'field': 'net_amount', 'title': '净入库金额', 'type': 'money'},
        {'field': 'status', 'title': '状态', 'type': 'status'},
        {'field': 'operator', 'title': '操作人'},
        {'field': 'remark', 'title': '单据备注'},
        {'field': 'item_remark', 'title': '明细备注'},
    ]


def compute_purchase_in_line_metrics(quantity, price, amount, returned_quantity=0):
    """计算单条采购入库明细的入库/退货/净入库数量与金额。

    - 无退货（returned_quantity <= 0）时，net_amount 直接沿用原单行 amount（保留历史尾差）；
    - 有退货时，net_quantity = max(quantity - returned_quantity, 0)，
      net_amount 按原行单价口径计算（若全退为 0 则 net_amount = 0.0）。
    """
    qty = float(quantity or 0.0)
    unit_price = float(price or 0.0)
    raw_amt = float(amount or 0.0)
    ret_qty = max(float(returned_quantity or 0.0), 0.0)
    net_qty = max(round(qty - ret_qty, 4), 0.0)
    if ret_qty <= _EPSILON:
        net_amt = round(raw_amt, 2)
    elif net_qty <= _EPSILON:
        net_amt = 0.0
    else:
        net_amt = round(net_qty * unit_price, 2)
    return {
        'quantity': round(qty, 4),
        'returned_quantity': round(ret_qty, 4),
        'net_quantity': net_qty,
        'price': round(unit_price, 4),
        'amount': round(raw_amt, 2),
        'net_amount': net_amt,
    }


def _pack_unit_totals(unit_map):
    items = [
        {'unit': unit_name, 'quantity': round(qty, 4)}
        for unit_name, qty in sorted(unit_map.items())
    ]
    if len(items) == 1:
        scalar = items[0]['quantity']
    elif not items:
        scalar = 0
    else:
        scalar = None
    return scalar, items


def purchase_in_summary_rows(groups):
    """退货与历史分位尾差行复用明细计算，其余按已落的入库金额汇总。"""
    for unit, count, qty, returned, net_qty, amount, price, line_id in groups:
        if line_id is None:
            yield unit, count, qty, returned, net_qty, amount, amount
            continue
        if count != 1:
            raise ValueError('采购入库明细汇总行不唯一')
        # 无退货或已全退时不依赖单价，异页历史单价异常不影响已结金额。
        needs_price = returned > _EPSILON and round(net_qty, 4) > 0
        try:
            line = compute_purchase_in_line_metrics(qty, price if needs_price else 0, amount, returned)
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError('采购入库明细存在异常数值，请核对原单') from exc
        if not isfinite(line['net_amount']):
            raise ValueError('采购入库明细存在异常数值，请核对原单')
        yield unit, count, qty, returned, net_qty, line['amount'], line['net_amount']


def summarize_purchase_in_unit_rows(unit_rows, include_prices=True):
    """汇总采购入库明细（按单位分组的聚合元组）。

    Args:
        unit_rows: 可迭代元组 (unit_name, row_count, qty, ret_qty, net_qty, amt, net_amt)。
        include_prices: 是否保留金额字段；为 False 时不返回 amount / net_amount。
    """
    total_count = 0
    qty_by_unit = {}
    ret_by_unit = {}
    net_by_unit = {}
    total_amount = 0.0
    total_net_amount = 0.0

    for raw_unit, raw_cnt, raw_qty, raw_ret, raw_net, raw_amt, raw_net_amt in unit_rows or ():
        unit_name = (raw_unit or '').strip() or '未设单位'
        total_count += int(raw_cnt or 0)
        qty_by_unit[unit_name] = qty_by_unit.get(unit_name, 0.0) + float(raw_qty or 0.0)
        ret_by_unit[unit_name] = ret_by_unit.get(unit_name, 0.0) + float(raw_ret or 0.0)
        net_by_unit[unit_name] = net_by_unit.get(unit_name, 0.0) + float(raw_net or 0.0)
        total_amount += float(raw_amt or 0.0)
        total_net_amount += float(raw_net_amt or 0.0)

    qty_scalar, unit_totals = _pack_unit_totals(qty_by_unit)
    ret_scalar, ret_unit_totals = _pack_unit_totals(ret_by_unit)
    net_scalar, net_unit_totals = _pack_unit_totals(net_by_unit)

    summary = {
        'count': total_count,
        'quantity': qty_scalar,
        'unit_totals': unit_totals,
        'returned_quantity': ret_scalar,
        'returned_unit_totals': ret_unit_totals,
        'net_quantity': net_scalar,
        'net_unit_totals': net_unit_totals,
    }
    if include_prices:
        summary['amount'] = round(total_amount, 2)
        summary['net_amount'] = round(total_net_amount, 2)
    return summary
