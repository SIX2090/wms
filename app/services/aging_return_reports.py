# -*- coding: utf-8 -*-
"""库存库龄分布与退货质量分析纯函数服务（子批 4 / BUG-2026-12-09-011）。

设计铁律（零 Flask / 零 DB 依赖，可离线 A9 独立单测）：
1. 网页、Excel 导出、打印预览/模板打印与移动端共用同一套核算与脱敏口径；
2. 严禁跨计量单位或跨币别直接物理相加；汇总按单位分项输出并显式标注；
3. 库存严格只读，按业务日期倒序 FIFO 推算现存库龄，不写任何业务单据或库存；
4. `include_prices=False` 时彻底剥离/隐藏单价、库存金额、库龄资金与退货金额字段。
"""
from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime
from decimal import Decimal, DecimalException, ROUND_HALF_UP

_EPS = 1e-9


def _num(value, default=0.0):
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return num if num == num and abs(num) != float('inf') else default


def _round(value, places):
    try:
        quant = Decimal(1).scaleb(-places)
        return float(Decimal(str(_num(value))).quantize(quant, rounding=ROUND_HALF_UP))
    except (DecimalException, ValueError):
        return 0.0


def _unit_label(unit):
    return (unit or '').strip() or '未设单位'


def _parse_date(raw):
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw or '').strip()
    if not text:
        return None
    for fmt in ('%Y-%m-%d', '%Y/%m/%d'):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def _format_unit_totals(unit_map):
    items = [
        {'unit': name, 'quantity': _round(qty, 4)}
        for name, qty in sorted(unit_map.items())
        if abs(_num(qty)) > _EPS
    ]
    text = ' / '.join(f"{it['quantity']:g} {it['unit']}" for it in items) or '0'
    single = items[0]['quantity'] if len(items) == 1 else (0.0 if not items else None)
    return single, items, text, len(items) > 1


# ----------------------------------------------------------------------------
# 1. 库存库龄分布表（inventory_aging）
# ----------------------------------------------------------------------------

def inventory_aging_columns():
    """《库存库龄分布表》列定义（4 档库龄数量/资金与呆滞联动预警）。"""
    return [
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'category', 'title': '物料分类'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'stock', 'title': '当前结存'},
        {'field': 'age_0_30_qty', 'title': '0-30天数量'},
        {'field': 'age_31_90_qty', 'title': '31-90天数量'},
        {'field': 'age_91_180_qty', 'title': '91-180天数量'},
        {'field': 'age_180_plus_qty', 'title': '180天以上数量'},
        {'field': 'oldest_age_days', 'title': '最长库龄(天)'},
        {'field': 'aging_status', 'title': '库龄状态'},
        {'field': 'price', 'title': '参考单价', 'type': 'money'},
        {'field': 'stock_value', 'title': '库存总金额', 'type': 'money'},
        {'field': 'age_0_30_amount', 'title': '0-30天金额', 'type': 'money'},
        {'field': 'age_31_90_amount', 'title': '31-90天金额', 'type': 'money'},
        {'field': 'age_91_180_amount', 'title': '91-180天金额', 'type': 'money'},
        {'field': 'age_180_plus_amount', 'title': '180天以上金额', 'type': 'money'},
        {'field': 'over_90_value_ratio_pct', 'title': '超90天占比(%)'},
        {'field': 'remark', 'title': '说明'},
    ]


def compute_fifo_aging_buckets(current_stock, inbound_lots, as_of_date, *, idle_days=90, fallback_date=None):
    """按业务日期降序 FIFO 倒推现存库存各库龄段分布，并联动呆滞天数阈值。"""
    stock = _round(_num(current_stock), 4)
    ref_date = _parse_date(as_of_date) or date.today()
    fb_date = _parse_date(fallback_date)
    idle_limit = max(1, int(_num(idle_days, 90) or 90))

    if stock <= _EPS:
        status = '负库存异常' if stock < -_EPS else '零库存'
        return {
            'stock': stock,
            'age_0_30_qty': 0.0,
            'age_31_90_qty': 0.0,
            'age_91_180_qty': 0.0,
            'age_180_plus_qty': 0.0,
            'over_idle_qty': 0.0,
            'is_idle': False,
            'oldest_age_days': None,
            'aging_status': status,
            'unmatched_residual_qty': 0.0,
            'remark': '账面为负，待核对补录/冲回流水' if stock < -_EPS else '',
        }

    normalized_lots = []
    for idx, lot in enumerate(inbound_lots or ()):
        if not isinstance(lot, dict):
            continue
        l_qty = _num(lot.get('quantity'))
        l_date = _parse_date(lot.get('date'))
        if l_qty <= _EPS or l_date is None or l_date > ref_date:
            continue
        normalized_lots.append((l_date, idx, l_qty))
    normalized_lots.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)

    b_0_30 = 0.0
    b_31_90 = 0.0
    b_91_180 = 0.0
    b_180_plus = 0.0
    over_idle = 0.0
    oldest_days = None
    residual = stock
    remarks = []

    def _assign(days, take_qty):
        nonlocal b_0_30, b_31_90, b_91_180, b_180_plus, over_idle, oldest_days
        age_days = max(0, int(days))
        if oldest_days is None or age_days > oldest_days:
            oldest_days = age_days
        if age_days >= idle_limit:
            over_idle += take_qty
        if age_days <= 30:
            b_0_30 += take_qty
        elif age_days <= 90:
            b_31_90 += take_qty
        elif age_days <= 180:
            b_91_180 += take_qty
        else:
            b_180_plus += take_qty

    for l_date, _, l_qty in normalized_lots:
        if residual <= _EPS:
            break
        take = min(residual, l_qty)
        _assign((ref_date - l_date).days, take)
        residual -= take

    unmatched_residual = 0.0
    if residual > _EPS:
        unmatched_residual = _round(residual, 4)
        if fb_date is not None and fb_date <= ref_date:
            _assign((ref_date - fb_date).days, residual)
            remarks.append('部分期初/早期存量按建档日起算')
        else:
            _assign(181, residual)
            remarks.append('缺少早期入库批次，余量按180天以上计')

    b_0_30 = _round(b_0_30, 4)
    b_31_90 = _round(b_31_90, 4)
    b_91_180 = _round(b_91_180, 4)
    b_180_plus = _round(b_180_plus, 4)
    over_idle = _round(over_idle, 4)
    is_idle = over_idle > _EPS

    if is_idle and over_idle >= stock - 1e-4:
        status = f'呆滞预警(≥{idle_limit}天)'
    elif is_idle:
        status = f'部分超期(≥{idle_limit}天)'
    elif oldest_days is not None and oldest_days > 30:
        status = '正常(31-90天)'
    else:
        status = '正常(0-30天)'

    return {
        'stock': stock,
        'age_0_30_qty': b_0_30,
        'age_31_90_qty': b_31_90,
        'age_91_180_qty': b_91_180,
        'age_180_plus_qty': b_180_plus,
        'over_idle_qty': over_idle,
        'is_idle': is_idle,
        'oldest_age_days': oldest_days,
        'aging_status': status,
        'unmatched_residual_qty': unmatched_residual,
        'remark': '；'.join(remarks),
    }


def summarize_inventory_aging_rows(rows, *, include_prices=True):
    """汇总库龄分布（严禁跨单位物理相加；按正向库存计算 4 档资金占比）。"""
    unit_stock = {}
    unit_0_30 = {}
    unit_31_90 = {}
    unit_91_180 = {}
    unit_180_plus = {}
    total_val = 0.0
    val_0_30 = 0.0
    val_31_90 = 0.0
    val_91_180 = 0.0
    val_180_plus = 0.0
    idle_rows = 0
    neg_rows = 0

    for row in (rows or ()):
        stock = _num(row.get('stock'))
        u_label = _unit_label(row.get('unit'))
        if stock < -_EPS:
            neg_rows += 1
            continue
        if stock <= _EPS:
            continue
        if row.get('is_idle') or '呆滞' in str(row.get('aging_status') or '') or '超期' in str(row.get('aging_status') or ''):
            idle_rows += 1
        unit_stock[u_label] = unit_stock.get(u_label, 0.0) + stock
        unit_0_30[u_label] = unit_0_30.get(u_label, 0.0) + _num(row.get('age_0_30_qty'))
        unit_31_90[u_label] = unit_31_90.get(u_label, 0.0) + _num(row.get('age_31_90_qty'))
        unit_91_180[u_label] = unit_91_180.get(u_label, 0.0) + _num(row.get('age_91_180_qty'))
        unit_180_plus[u_label] = unit_180_plus.get(u_label, 0.0) + _num(row.get('age_180_plus_qty'))

        if include_prices:
            total_val += max(0.0, _num(row.get('stock_value')))
            val_0_30 += max(0.0, _num(row.get('age_0_30_amount')))
            val_31_90 += max(0.0, _num(row.get('age_31_90_amount')))
            val_91_180 += max(0.0, _num(row.get('age_91_180_amount')))
            val_180_plus += max(0.0, _num(row.get('age_180_plus_amount')))

    qty_single, qty_items, qty_text, mixed_units = _format_unit_totals(unit_stock)
    _, _, txt_0_30, _ = _format_unit_totals(unit_0_30)
    _, _, txt_31_90, _ = _format_unit_totals(unit_31_90)
    _, _, txt_91_180, _ = _format_unit_totals(unit_91_180)
    _, _, txt_180_plus, _ = _format_unit_totals(unit_180_plus)

    parts = [
        f'0-30天：{txt_0_30} ｜ 31-90天：{txt_31_90} ｜ 91-180天：{txt_91_180} ｜ 180天+：{txt_180_plus}',
        f'超期/呆滞物料 {idle_rows} 种',
    ]
    if neg_rows:
        parts.append(f'负库存异常 {neg_rows} 种(不计入正库龄)')

    summary = {
        'count': len(rows or ()),
        'quantity': qty_single,
        'quantity_text': qty_text,
        'unit_totals': qty_items,
        'mixed_units': mixed_units,
        'idle_count': idle_rows,
        'negative_count': neg_rows,
    }
    if include_prices:
        total_val = _round(total_val, 2)
        val_0_30 = _round(val_0_30, 2)
        val_31_90 = _round(val_31_90, 2)
        val_91_180 = _round(val_91_180, 2)
        val_180_plus = _round(val_180_plus, 2)
        if total_val > _EPS:
            r0 = _round(val_0_30 / total_val * 100.0, 2)
            r31 = _round(val_31_90 / total_val * 100.0, 2)
            r91 = _round(val_91_180 / total_val * 100.0, 2)
            r180 = _round(val_180_plus / total_val * 100.0, 2)
            r_over90 = _round((val_91_180 + val_180_plus) / total_val * 100.0, 2)
        else:
            r0 = r31 = r91 = r180 = r_over90 = 0.0
        summary.update({
            'amount': total_val,
            'age_0_30_amount': val_0_30,
            'age_31_90_amount': val_31_90,
            'age_91_180_amount': val_91_180,
            'age_180_plus_amount': val_180_plus,
            'ratio_0_30_pct': r0,
            'ratio_31_90_pct': r31,
            'ratio_91_180_pct': r91,
            'ratio_180_plus_pct': r180,
            'over_90_ratio_pct': r_over90,
        })
        parts.append(
            f'资金占比 0-30天 {r0}% / 31-90天 {r31}% / 91-180天 {r91}% / 180天+ {r180}%（超90天 {r_over90}%）'
        )
    else:
        parts.append('价格维度未启用，已隐藏库存及库龄金额')

    summary['breakdown_text'] = ' ｜ '.join(parts)
    return summary


# ----------------------------------------------------------------------------
# 2. 退货质量分析表（return_quality_analysis）
# ----------------------------------------------------------------------------

def return_quality_columns():
    """《退货质量分析表》列定义（采购退货按供应商/物料、销售退货按客户/物料）。"""
    return [
        {'field': 'direction_label', 'title': '退货方向'},
        {'field': 'party', 'title': '往来单位'},
        {'field': 'material_code', 'title': '物料编码'},
        {'field': 'material_name', 'title': '物料名称'},
        {'field': 'spec', 'title': '规格型号'},
        {'field': 'unit', 'title': '单位'},
        {'field': 'return_count', 'title': '退货次数'},
        {'field': 'return_quantity', 'title': '退货数量'},
        {'field': 'base_quantity', 'title': '同期收/发总量'},
        {'field': 'return_rate_pct', 'title': '退货率(%)'},
        {'field': 'return_amount', 'title': '退货金额', 'type': 'money'},
        {'field': 'reason_summary', 'title': '退货原因分布'},
    ]


def aggregate_return_quality_rows(return_lines, base_qty_map, *, include_prices=True):
    """按退货方向/往来单位/物料汇总退货次数、退货量、退货率及退货原因分布。"""
    grouped = OrderedDict()
    for line in (return_lines or ()):
        if not isinstance(line, dict):
            continue
        direction = (line.get('direction') or '').strip().lower()
        if direction not in ('purchase', 'sales'):
            continue
        qty = abs(_num(line.get('quantity')))
        if qty <= _EPS:
            continue
        amt = abs(_num(line.get('amount')))
        party = (line.get('party') or '').strip() or ('未设置供应商' if direction == 'purchase' else '未设置客户')
        m_code = (line.get('material_code') or '').strip() or '-'
        m_name = (line.get('material_name') or '').strip() or '-'
        spec = (line.get('spec') or '').strip()
        unit = (line.get('unit') or '').strip()
        m_key = line.get('material_id') if line.get('material_id') is not None else m_code
        order_no = (line.get('order_no') or '').strip() or f'__row_{len(grouped)}'
        reason = (line.get('reason') or '').strip() or '未注明原因'

        party_key = line.get('party_id') or party
        g_key = (direction, party_key, m_key, spec, unit)
        bucket = grouped.get(g_key)
        if bucket is None:
            bucket = {
                'direction': direction,
                'direction_label': '采购退货' if direction == 'purchase' else '销售退货',
                'party': party,
                'party_key': party_key,
                'material_id': line.get('material_id'),
                'material_key': m_key,
                'material_code': m_code,
                'material_name': m_name,
                'spec': spec,
                'unit': unit,
                '_orders': set(),
                'return_quantity': 0.0,
                'return_amount': 0.0,
                '_reasons': {},
            }
            grouped[g_key] = bucket

        bucket['_orders'].add(order_no)
        bucket['return_quantity'] += qty
        bucket['return_amount'] += amt
        bucket['_reasons'][reason] = bucket['_reasons'].get(reason, 0) + 1

    base_map = base_qty_map or {}
    rows = []
    for bucket in grouped.values():
        direction = bucket['direction']
        m_key = bucket['material_key']
        party = bucket['party']
        base_qty = _num(base_map.get((direction, m_key, bucket['party_key']), 0.0))
        base_qty = _round(max(0.0, base_qty), 4)
        ret_qty = _round(bucket['return_quantity'], 4)
        rate_pct = _round(ret_qty / base_qty * 100.0, 2) if base_qty > _EPS else None
        reason_items = sorted(bucket['_reasons'].items(), key=lambda kv: (-kv[1], kv[0]))
        reason_summary = '；'.join(f'{r}×{cnt}' for r, cnt in reason_items)
        rows.append({
            'direction': direction,
            'direction_label': bucket['direction_label'],
            'party': party,
            'material_code': bucket['material_code'],
            'material_name': bucket['material_name'],
            'spec': bucket['spec'],
            'unit': bucket['unit'],
            'return_count': len(bucket['_orders']),
            'return_quantity': ret_qty,
            'base_quantity': base_qty,
            'return_rate_pct': rate_pct,
            'return_amount': _round(bucket['return_amount'], 2) if include_prices else None,
            'reason_summary': reason_summary,
        })

    rows.sort(
        key=lambda row: (
            row['direction_label'],
            -(row['return_amount'] if row['return_amount'] is not None else row['return_quantity']),
            row['material_code'],
            row['party'],
        )
    )
    return rows


def summarize_return_quality_rows(rows, *, include_prices=True, return_direction='all'):
    """汇总退货质量分析表（分单位退货量、采/销退货笔数及高频退货原因）。"""
    ret_dir = (return_direction or 'all').strip().lower()
    if ret_dir not in ('all', 'purchase', 'sales'):
        ret_dir = 'all'

    unit_totals = {}
    pur_count = 0
    sal_count = 0
    pur_amt = 0.0
    sal_amt = 0.0
    reason_totals = {}

    for row in (rows or ()):
        u_label = _unit_label(row.get('unit'))
        unit_totals[u_label] = unit_totals.get(u_label, 0.0) + _num(row.get('return_quantity'))
        cnt = int(_num(row.get('return_count'), 0))
        amt = _num(row.get('return_amount'))
        if row.get('direction') == 'purchase' or row.get('direction_label') == '采购退货':
            pur_count += cnt
            pur_amt += amt
        else:
            sal_count += cnt
            sal_amt += amt
        for part in str(row.get('reason_summary') or '').split('；'):
            part = part.strip()
            if not part:
                continue
            if '×' in part:
                r_name, _, r_cnt_str = part.rpartition('×')
                r_cnt = int(_num(r_cnt_str, 1)) or 1
                reason_totals[r_name.strip()] = reason_totals.get(r_name.strip(), 0) + r_cnt
            else:
                reason_totals[part] = reason_totals.get(part, 0) + 1

    qty_single, qty_items, qty_text, mixed_units = _format_unit_totals(unit_totals)
    top_reasons = sorted(reason_totals.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    reason_text = ' / '.join(f'{name}({cnt})' for name, cnt in top_reasons) if top_reasons else '无退货记录'

    summary = {
        'count': len(rows or ()),
        'quantity': qty_single,
        'quantity_text': qty_text,
        'unit_totals': qty_items,
        'mixed_units': mixed_units,
        'purchase_return_count': pur_count,
        'sales_return_count': sal_count,
    }
    if ret_dir == 'purchase':
        count_part = f'采购退货 {pur_count} 次'
    elif ret_dir == 'sales':
        count_part = f'销售退货 {sal_count} 次'
    else:
        count_part = f'采购退货 {pur_count} 次 · 销售退货 {sal_count} 次'
    parts = [
        count_part,
        f'退货总量：{qty_text}',
        f'主因分布：{reason_text}',
    ]
    if include_prices:
        total_amt = _round(pur_amt + sal_amt, 2)
        summary['amount'] = total_amt
        summary['purchase_return_amount'] = _round(pur_amt, 2)
        summary['sales_return_amount'] = _round(sal_amt, 2)
        if ret_dir == 'purchase':
            amt_part = f'采购退货 ¥{_round(pur_amt, 2):,.2f}'
        elif ret_dir == 'sales':
            amt_part = f'销售退货 ¥{_round(sal_amt, 2):,.2f}'
        else:
            amt_part = f'采购退货 ¥{_round(pur_amt, 2):,.2f} · 销售退货 ¥{_round(sal_amt, 2):,.2f}'
        parts.append(amt_part)
    else:
        parts.append('价格维度未启用，已隐藏退货金额')

    summary['breakdown_text'] = ' ｜ '.join(parts)
    return summary


# ----------------------------------------------------------------------------
# 3. 移动端通用分单位汇总（防跨单位物理相加）
# ----------------------------------------------------------------------------

def format_mobile_unit_totals(unit_qty_map):
    """把 `{单位: 数量}` 转为移动端可读的分单位结构 `(unit_totals, unit_totals_text, mixed_units)`。"""
    cleaned = {}
    for unit, qty in (unit_qty_map or {}).items():
        val = _num(qty)
        if abs(val) <= _EPS:
            continue
        label = _unit_label(unit)
        cleaned[label] = cleaned.get(label, 0.0) + val
    _, items, text, mixed = _format_unit_totals(cleaned)
    return items, text, mixed
