# -*- coding: utf-8 -*-
"""销售全系报表、对账与工作台共享纯函数口径服务（批次 4 / BUG-2026-12-09-005）。

设计原则（A9 可离线纯单测，零 Flask/DB 依赖）：
1. 统一销售退货净额、订单执行率（含 closed 结案清零与零价单按数量算执行率）；
2. 统一销售价格分析加权均价、正向成交价极值（排除 0/负价赠品污染）与币别/单位元数据；
3. 统一销售趋势自然月连续环比判定（空月中断不跳月误算环比）；
4. 统一多订单同仓同料叠加缺货检测（按交货日期优先扣减可用库存）；
5. 统一跨单合并销售出库流水按需真实分配（避免两单重复认领同一笔不足流水）与三单勾稽校验。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, DecimalException, ROUND_HALF_UP
import math


_Q2 = Decimal('0.01')


def _to_decimal(value, default=Decimal('0')):
    if value is None or isinstance(value, bool):
        return default
    try:
        d = Decimal(str(value))
        return d if d.is_finite() else default
    except (DecimalException, TypeError, ValueError):
        return default


def sales_quantity(value) -> float:
    """销售来源数量按万分位消除浮点尾差。提交值须另行核对精度，金额仍按分。"""
    return float(_to_decimal(value).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP))


def sales_quantity_step(source, *balances):
    """选单建议和提交按同一来源判断是否保留历史四位精度。"""
    return Decimal('0.0001') if any(sales_quantity(v) != _q2(v) for v in (source, *balances)) else _Q2


def sales_entry_quantity(value, source, *balances):
    """普通数量在占用前按分位舍入。只有原单或已有执行量含尾数才沿用旧精度。"""
    legacy = sales_quantity_step(source, *balances) != _Q2
    if legacy and value != sales_quantity(value):
        raise ValueError('原单数量最多保留四位小数')
    qty = sales_quantity(value) if legacy else _q2(value)
    if qty <= 0:
        raise ValueError('数量四舍五入后必须大于零')
    return qty


def _q2(value) -> float:
    return float(_to_decimal(value).quantize(_Q2, rounding=ROUND_HALF_UP))


def sales_outflow_tax_amounts(amount, rate):
    from services.reconciliation_reports import split_tax_inclusive

    fields = split_tax_inclusive(amount, rate)
    return {
        'tax_rate': rate if fields['rate_percent'] is not None else None,
        'untaxed_amount': fields['untaxed'],
        'tax_amount': fields['tax'],
    }


def sales_trend_month(months, key):
    return months.setdefault(key, {
        'month': key, 'orders': 0, 'untaxed_amount': Decimal('0'),
        'tax_amount': Decimal('0'), 'amount': Decimal('0'), 'quantity': Decimal('0'),
        'shipped_amount': Decimal('0'), 'return_amount': Decimal('0'), 'customers': set(),
    })


def add_sales_trend_return(months, key, amount):
    sales_trend_month(months, key)['return_amount'] += _to_decimal(amount)


def compute_sales_return_metrics(
    order_qty,
    shipped_qty,
    returned_qty,
    order_amount,
    shipped_amount,
    returned_amount,
) -> dict:
    """计算单据/汇总级销售退货与净销售指标。"""
    ord_q = _to_decimal(order_qty)
    shp_q = _to_decimal(shipped_qty)
    ret_q = max(Decimal('0'), _to_decimal(returned_qty))
    ord_a = _to_decimal(order_amount)
    shp_a = _to_decimal(shipped_amount)
    ret_a = max(Decimal('0'), _to_decimal(returned_amount))

    net_shp_q = max(Decimal('0'), shp_q - ret_q)
    net_ord_a = ord_a - ret_a
    net_shp_a = shp_a - ret_a
    return {
        'order_quantity': sales_quantity(ord_q),
        'shipped_quantity': sales_quantity(shp_q),
        'returned_quantity': sales_quantity(ret_q),
        'net_shipped_quantity': sales_quantity(net_shp_q),
        'order_amount': _q2(ord_a),
        'shipped_amount': _q2(shp_a),
        'returned_amount': _q2(ret_a),
        'net_order_amount': _q2(net_ord_a),
        'net_shipped_amount': _q2(net_shp_a),
    }


def compute_sales_execution_metrics(
    status: str | None,
    total_qty,
    shipped_qty,
    total_amount,
    shipped_amount,
    returned_qty=0,
    returned_amount=0,
) -> dict:
    """计算单张销售订单的执行指标。

    - 已结案（closed）订单：待发货数量与待发货金额强制归零，不再挂死未发余量；
    - 金额执行率：订单金额 > 0 时按金额计算；零价单（金额 == 0 且订单数量 > 0）按数量执行率计算；
    - 同步输出已退货与净已发口径。
    """
    st = (status or '').strip().lower()
    tot_q = _to_decimal(total_qty)
    shp_q = _to_decimal(shipped_qty)
    ret_q = max(Decimal('0'), _to_decimal(returned_qty))
    tot_a = _to_decimal(total_amount)
    shp_a = _to_decimal(shipped_amount)
    ret_a = max(Decimal('0'), _to_decimal(returned_amount))

    if st == 'closed':
        rem_q = Decimal('0')
        rem_a = Decimal('0')
    else:
        rem_q = max(tot_q - shp_q, Decimal('0'))
        rem_a = max(tot_a - shp_a, Decimal('0'))

    if tot_a > 0:
        exec_rate = float((shp_a / tot_a * Decimal('100')).quantize(_Q2, rounding=ROUND_HALF_UP))
    elif tot_q > 0:
        exec_rate = float((shp_q / tot_q * Decimal('100')).quantize(_Q2, rounding=ROUND_HALF_UP))
    else:
        exec_rate = 0.0

    qty_exec_rate = (
        float((shp_q / tot_q * Decimal('100')).quantize(_Q2, rounding=ROUND_HALF_UP))
        if tot_q > 0 else 0.0
    )

    return {
        'quantity': sales_quantity(tot_q),
        'shipped_quantity': sales_quantity(shp_q),
        'remaining_quantity': sales_quantity(rem_q),
        'returned_quantity': sales_quantity(ret_q),
        'net_shipped_quantity': sales_quantity(max(shp_q - ret_q, Decimal('0'))),
        'amount': _q2(tot_a),
        'shipped_amount': _q2(shp_a),
        'remaining_amount': _q2(rem_a),
        'returned_amount': _q2(ret_a),
        'net_shipped_amount': _q2(shp_a - ret_a),
        'execution_rate': exec_rate,
        'quantity_execution_rate': qty_exec_rate,
    }


def filter_sales_items_by_material_keyword(items, material_code_keyword: str | None):
    """按物料编码或名称子串过滤订单明细行（与 _sales_report_orders 匹配口径一致）。"""
    kw = (material_code_keyword or '').strip().lower()
    if not kw:
        return list(items or ())
    matched = []
    for item in (items or ()):
        material = getattr(item, 'material', None)
        if not material:
            continue
        code = (getattr(material, 'code', None) or '').lower()
        name = (getattr(material, 'name', None) or '').lower()
        if kw in code or kw in name:
            matched.append(item)
    return matched


def compute_sales_price_analysis_rows(line_records) -> dict:
    """统一销售价格分析聚合（供网页、导出、打印共用）。

    每条 line_record 字典支持键：
      material_id, code, name, spec, unit, currency, tax_rate,
      quantity, price, amount, customer_id
    核心规则：
    - 仅 price > 0 的有效正向成交行参与加权均价 / 最低价 / 最高价，0 价赠品不拉低最低价；
    - 均价统一为按数量加权平均（sum(valid_amount) / sum(valid_quantity)）；
    - 按 (material_id, currency) 聚合避免跨币别硬加；同时记录单位与跨单位/跨币别标记。
    """
    grouped = {}
    all_units = set()
    all_currencies = set()

    for rec in (line_records or ()):
        mat_id = rec.get('material_id')
        code = rec.get('code') or ''
        currency = (rec.get('currency') or 'CNY').strip().upper() or 'CNY'
        unit = (rec.get('unit') or '').strip()
        if unit:
            all_units.add(unit)
        all_currencies.add(currency)
        key = (mat_id if mat_id is not None else code, currency)
        bucket = grouped.setdefault(key, {
            'code': code,
            'name': rec.get('name') or '',
            'spec': rec.get('spec') or '',
            'unit': unit,
            'currency': currency,
            'quantity': Decimal('0'),
            'amount': Decimal('0'),
            'priced_quantity': Decimal('0'),
            'priced_amount': Decimal('0'),
            'positive_prices': [],
            'zero_price_lines': 0,
            'tax_rates': set(),
            'customers': set(),
            'lines': 0,
        })
        qty_d = _to_decimal(rec.get('quantity'))
        price_d = _to_decimal(rec.get('price'))
        amt_d = _to_decimal(rec.get('amount'))
        bucket['quantity'] += qty_d
        bucket['amount'] += amt_d
        if price_d > 0:
            bucket['positive_prices'].append(price_d)
            if qty_d > 0:
                bucket['priced_quantity'] += qty_d
                bucket['priced_amount'] += amt_d
        else:
            bucket['zero_price_lines'] += 1
        tax_rate = rec.get('tax_rate')
        if tax_rate is not None:
            bucket['tax_rates'].add(round(float(_to_decimal(tax_rate)) * 100, 2))
        cust_id = rec.get('customer_id')
        if cust_id:
            bucket['customers'].add(cust_id)
        bucket['lines'] += 1

    rows = []
    for bucket in grouped.values():
        pos_prices = bucket.pop('positive_prices')
        priced_qty = bucket.pop('priced_quantity')
        priced_amt = bucket.pop('priced_amount')
        tax_rates = sorted(bucket.pop('tax_rates'))

        if priced_qty > 0:
            avg_price = float((priced_amt / priced_qty).quantize(_Q2, rounding=ROUND_HALF_UP))
        elif pos_prices:
            avg_price = float((sum(pos_prices, Decimal('0')) / Decimal(len(pos_prices))).quantize(_Q2, rounding=ROUND_HALF_UP))
        else:
            avg_price = 0.0

        min_price = float(min(pos_prices).quantize(_Q2, rounding=ROUND_HALF_UP)) if pos_prices else 0.0
        max_price = float(max(pos_prices).quantize(_Q2, rounding=ROUND_HALF_UP)) if pos_prices else 0.0

        rows.append({
            'code': bucket['code'],
            'name': bucket['name'],
            'spec': bucket['spec'],
            'unit': bucket['unit'],
            'currency': bucket['currency'],
            'quantity': sales_quantity(bucket['quantity']),
            'amount': _q2(bucket['amount']),
            'avg_price': avg_price,
            'min_price': min_price,
            'max_price': max_price,
            'customers': len(bucket['customers']),
            'lines': bucket['lines'],
            'zero_price_lines': bucket['zero_price_lines'],
            'tax_rate_label': '/'.join(f'{r:g}%' for r in tax_rates) if tax_rates else '-',
        })

    rows.sort(key=lambda r: (r['amount'], r['quantity'], r['code']), reverse=True)
    mixed_units = len(all_units) > 1
    mixed_currencies = len(all_currencies) > 1
    total_qty = sales_quantity(sum((_to_decimal(r['quantity']) for r in rows), Decimal('0')))
    total_amt = _q2(sum((_to_decimal(r['amount']) for r in rows), Decimal('0')))
    return {
        'rows': rows,
        'total_quantity': total_qty,
        'total_amount': total_amt,
        'mixed_units': mixed_units,
        'mixed_currencies': mixed_currencies,
        'units': sorted(all_units),
        'currencies': sorted(all_currencies),
    }


def _is_consecutive_next_month(prev_ym: str | None, curr_ym: str | None) -> bool:
    """判断 curr_ym（YYYY-MM）是否严格为 prev_ym 的下一个自然月。"""
    if not prev_ym or not curr_ym:
        return False
    try:
        py, pm = int(prev_ym[:4]), int(prev_ym[5:7])
        cy, cm = int(curr_ym[:4]), int(curr_ym[5:7])
    except (TypeError, ValueError):
        return False
    return (cy * 12 + cm) - (py * 12 + pm) == 1


def compute_sales_trend_growth(month_rows: list[dict]) -> list[dict]:
    """为按月份升序排列的趋势行填充真实环比 growth（仅相邻自然月计算，空月中断置 None）。"""
    prev_ym = None
    prev_amt = None
    result = []
    for row in (month_rows or ()):
        item = dict(row)
        ym = item.get('month')
        amt_d = _to_decimal(item.get('amount')).quantize(_Q2, rounding=ROUND_HALF_UP)
        if prev_amt is not None and prev_amt > 0 and _is_consecutive_next_month(prev_ym, ym):
            item['growth'] = float(((amt_d - prev_amt) / prev_amt * Decimal('100')).quantize(_Q2, rounding=ROUND_HALF_UP))
        else:
            item['growth'] = None
        result.append(item)
        prev_ym = ym
        prev_amt = amt_d
    return result


def compute_cumulative_shortage_items(order_line_entries, epsilon: float = 1e-6) -> list[dict]:
    """按仓库 + 物料维度，依交货日期优先级累计占用库存，检测单行及跨单叠加缺货。

    每个 entry 需包含：
      warehouse_key, material_id, remaining, stock, delivery_date, order_id, payload(任意透传对象)
    返回缺货项列表，每项附加：
      remaining, stock, cumulative_demand, available_before, shortage_qty, is_cumulative_shortage, payload
    """
    sorted_entries = sorted(
        (e for e in (order_line_entries or ()) if float(e.get('remaining') or 0) > epsilon),
        key=lambda e: (
            e.get('delivery_date') or date.max,
            e.get('order_id') or 0,
            e.get('line_id') or 0,
        ),
    )
    consumed_by_key = {}
    shortages = []
    for entry in sorted_entries:
        wh_key = entry.get('warehouse_key')
        mat_id = entry.get('material_id')
        if wh_key is None or mat_id is None:
            continue
        stock = float(entry.get('stock') or 0)
        remaining = float(entry.get('remaining') or 0)
        key = (wh_key, mat_id)
        already = consumed_by_key.get(key, 0.0)
        cumulative_demand = already + remaining
        available_before = max(stock - already, 0.0)
        consumed_by_key[key] = cumulative_demand
        if cumulative_demand > stock + epsilon:
            shortage_qty = max(remaining - available_before, 0.0)
            is_single_shortage = stock + epsilon < remaining
            shortages.append({
                'remaining': sales_quantity(remaining),
                'stock': sales_quantity(stock),
                'cumulative_demand': sales_quantity(cumulative_demand),
                'available_before': sales_quantity(available_before),
                'shortage_qty': sales_quantity(shortage_qty),
                'is_cumulative_shortage': not is_single_shortage,
                'delivery_date': entry.get('delivery_date'),
                'order_id': entry.get('order_id'),
                'payload': entry.get('payload'),
            })
    shortages.sort(key=lambda row: (-row['shortage_qty'], row['delivery_date'] or date.max, row['order_id'] or 0))
    return shortages


def allocate_merged_outbound_inventory(
    order_claims: dict[int, float],
    net_out_qty: float,
    doc_mat_total: float,
    epsilon: float = 1e-6,
) -> dict[int, float]:
    """将同一 (outbound_id, material_id) 的净库存出库流水真实分配给各关联销售订单。

    消除跨单合并出库流水不足时各订单各自 min(net_out, own_qty) 重复认领同一笔流水的漏洞：
    - 若全单流水与全单明细平齐（abs(net_out - doc_mat_total) <= epsilon），每张关联订单按自身明细量认领；
    - 否则：先扣除非当前集合内其他订单对应的明细量（若有），再按订单顺序/占比真实切分剩余流水，
      保证所有关联订单认领量总和严格不超过 net_out_qty！
    """
    if not order_claims:
        return {}
    net_out = max(0.0, float(net_out_qty or 0.0))
    doc_total = max(0.0, float(doc_mat_total or 0.0))
    claims_sum = sum(max(0.0, float(v or 0.0)) for v in order_claims.values())

    if len(order_claims) == 1:
        oid, own_qty = next(iter(order_claims.items()))
        own = max(0.0, float(own_qty or 0.0))
        if doc_total - own > epsilon:
            if abs(net_out - doc_total) <= epsilon:
                return {oid: own}
            return {oid: min(net_out, own)}
        return {oid: net_out}

    if abs(net_out - doc_total) <= epsilon and doc_total > epsilon:
        return {oid: max(0.0, float(qty or 0.0)) for oid, qty in order_claims.items()}

    # 流水与整单明细不平：严禁重复认领，按明细占比分配可用流水（上限为各自明细量且总和 <= net_out）
    allocations = {}
    if claims_sum <= epsilon:
        return {oid: 0.0 for oid in order_claims}
    # 若该出库单内还包含未落入当前筛选订单的其他订单行，则按 claims_sum / doc_total 缩放可分配池
    pool = net_out if doc_total <= claims_sum + epsilon else min(net_out, net_out * (claims_sum / doc_total))
    remaining_pool = pool
    ordered_ids = sorted(order_claims.keys())
    for idx, oid in enumerate(ordered_ids):
        own = max(0.0, float(order_claims[oid] or 0.0))
        if idx == len(ordered_ids) - 1:
            share = min(own, max(0.0, remaining_pool)) if pool <= claims_sum + epsilon else max(0.0, remaining_pool)
        else:
            share = pool * (own / claims_sum)
            if pool <= claims_sum + epsilon:
                share = min(own, share)
        share = max(0.0, share)
        allocations[oid] = share
        remaining_pool = max(0.0, remaining_pool - share)
    return allocations


def evaluate_reconciliation_inventory_check(
    completed_qty,
    inventory_qty,
    enforce_inventory_check: bool,
    epsilon: float = 1e-6,
) -> tuple[float | None, bool]:
    """计算出库完成量与库存流水量的差异及是否通过校验。"""
    if completed_qty is None or inventory_qty is None:
        return None, (not enforce_inventory_check)
    try:
        comp = float(completed_qty)
        inv = float(inventory_qty)
        if not (math.isfinite(comp) and math.isfinite(inv)):
            return None, False
    except (TypeError, ValueError):
        return None, False
    diff = comp - inv
    if not enforce_inventory_check:
        return diff, True
    return diff, abs(diff) <= epsilon
