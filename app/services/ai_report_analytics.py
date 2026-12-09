# -*- coding: utf-8 -*-
"""AI 供应链报表与质量看板统一纯函数底座（子批 1 / BUG-2026-12-09-006）。

设计原则（A9 可离线纯单测，零 Flask/DB 依赖）：
1. 补货净需求（标准 (s, S) 模型：仓级现存 - 销售占用 + 在途 PO + 实际待审请购量，修 max_stock 必补线与布尔掩码）；
2. 库存健康度（统一单料评分与全库比例归一化评分，防老料新入库当天判呆滞与大库扣成 0 分）；
3. 供应商评估（去重物料 CV、样本不足不误判稳定、月频下限 30 天、纳入准时交付率与采购退货率）；
4. 需求预测动作判定（扣销售占用、加采购在途、修正 7 天窗口 8.75 天误报积压）；
5. AI 业务质量看板（修正 duplicate_interception_rate 指标方向并跳过零分母假回归）。
"""
from __future__ import annotations

from decimal import Decimal, DecimalException, ROUND_HALF_UP
import math


_Q2 = Decimal('0.01')
LOWER_BETTER_QUALITY_METRICS = frozenset({
    'human_correction_rate',
    'duplicate_interception_rate',
})


def _to_float(value, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _r2(value) -> float:
    try:
        return float(Decimal(str(_to_float(value))).quantize(_Q2, rounding=ROUND_HALF_UP))
    except (DecimalException, ValueError):
        return 0.0


def compute_replenishment_metrics(
    *,
    current_stock: float,
    min_stock: float,
    reorder_point: float,
    max_stock: float,
    outbound_qty: float,
    days: int = 30,
    coverage_days: int = 30,
    on_order_qty: float = 0.0,
    pending_request_qty: float = 0.0,
    has_pending_request_flag: bool | None = None,
    sales_committed_qty: float = 0.0,
    recent_qty: float = 0.0,
    prior_qty: float = 0.0,
    confidence_threshold: float = 0.6,
    epsilon: float = 1e-6,
) -> dict:
    """统一净需求补货计算（标准 (s, S) 模型，供 4 套补货入口共用）。

    - 净可用库存 = current_stock - sales_committed_qty + on_order_qty；
    - 扣请购后可用库存 = 净可用库存 + pending_request_qty（用真实请购量抵扣，消灭小请购掩盖大缺口）；
    - 仅当低于安全触发线 safety_line = max(min_stock, reorder_point, coverage_stock) 或断货时，
      才建议补货至 target_stock = max(max_stock, safety_line)，不再把 max_stock 错当必补线。
    """
    days = max(int(days or 30), 1)
    coverage_days = max(int(coverage_days or 30), 1)
    cur = _r2(current_stock)
    min_s = max(0.0, _r2(min_stock))
    rop = max(0.0, _r2(reorder_point))
    max_s = max(0.0, _r2(max_stock))
    out_q = max(0.0, _r2(outbound_qty))
    on_ord = max(0.0, _r2(on_order_qty))
    pend_req_qty = max(0.0, _r2(pending_request_qty))
    sales_comm = max(0.0, _r2(sales_committed_qty))

    avg_daily = out_q / days if out_q > epsilon else 0.0
    coverage_stock = _r2(avg_daily * coverage_days)
    safety_line = max(min_s, rop, coverage_stock)
    target_stock = max(max_s, safety_line)

    effective_stock = _r2(cur - sales_comm)
    available_with_orders = _r2(effective_stock + on_ord)
    available_with_requests = _r2(available_with_orders + pend_req_qty)

    # 触发补货判定：仅当净可用库存低于安全线（或已负库存 / 断货有消耗）才建议补货
    below_safety = (
        (safety_line > epsilon and available_with_orders + epsilon < safety_line)
        or (cur <= 0 and avg_daily > epsilon)
        or (cur < 0)
    )
    if below_safety:
        gross_suggested = _r2(max(target_stock - available_with_orders, 0.0))
        net_suggested = _r2(max(target_stock - available_with_requests, 0.0))
    else:
        gross_suggested = 0.0
        net_suggested = 0.0

    # 若未显式传入布尔标志，则按请购量 > 0 判断
    has_pending = bool(has_pending_request_flag) if has_pending_request_flag is not None else (pend_req_qty > epsilon)
    # 存在待审请购但仍不足覆盖净缺口时，按净缺口继续提示补货（不再一刀切掩盖）
    if pend_req_qty > epsilon:
        suggested_qty = net_suggested
        action_required = net_suggested > epsilon
    else:
        suggested_qty = gross_suggested
        action_required = suggested_qty > epsilon and not has_pending

    days_of_supply = None if avg_daily <= epsilon else _r2(effective_stock / avg_daily)
    projected_stock = _r2(effective_stock - coverage_stock + on_ord)

    if cur <= 0 and avg_daily > epsilon:
        risk_level = 'critical'
        risk_label = '立即处理'
    elif (min_s > 0 and effective_stock < min_s) or projected_stock < 0 or (days_of_supply is not None and days_of_supply <= 7):
        risk_level = 'high'
        risk_label = '高风险'
    elif suggested_qty > epsilon:
        risk_level = 'medium'
        risk_label = '建议补货'
    else:
        risk_level = 'normal'
        risk_label = '正常'

    rec_q = max(0.0, _r2(recent_qty))
    pri_q = max(0.0, _r2(prior_qty))
    if rec_q > pri_q * 1.15 and rec_q > epsilon:
        trend = 'increasing'
        trend_symbol = '↑'
    elif rec_q < pri_q * 0.85 and pri_q > epsilon:
        trend = 'decreasing'
        trend_symbol = '↓'
    else:
        trend = 'stable'
        trend_symbol = '→'

    if cur <= 0 and avg_daily > epsilon:
        ai_suggestion = '该物料已断货，建议立即紧急补货'
    elif trend == 'increasing' and suggested_qty > epsilon:
        ai_suggestion = '该物料近期出库波动较大，建议分批次补货'
    elif trend == 'decreasing' and suggested_qty > epsilon:
        ai_suggestion = '该物料消耗呈下降趋势，可适当减少补货量'
    elif days_of_supply is not None and days_of_supply <= 7:
        ai_suggestion = '该物料可用天数紧张，建议尽快补货'
    elif suggested_qty > epsilon:
        ai_suggestion = '该物料消耗稳定，可一次性补货'
    else:
        ai_suggestion = '库存充足，暂无需补货'

    risk_score = {'critical': 100, 'high': 75, 'medium': 50, 'normal': 25}.get(risk_level, 0)
    trend_score = {'increasing': 15, 'stable': 0, 'decreasing': -10}.get(trend, 0)
    supply_score = max(0.0, 30.0 - max(0.0, days_of_supply)) if days_of_supply is not None else 0.0
    priority_score = _r2(risk_score + trend_score + supply_score)

    if cur <= 0 and avg_daily > epsilon:
        if safety_line > epsilon:
            suggestion_confidence = _r2(min(0.95, 0.5 + (safety_line - effective_stock) / safety_line * 0.45))
        else:
            suggestion_confidence = 0.5
    elif trend != 'stable' or (days_of_supply is not None and days_of_supply <= 7):
        # 修正 30 天恒 0.3 全员标黄：30 天标准样本给 0.68，短周期(<20天)才触发待复核
        suggestion_confidence = _r2(min(0.9, 0.45 + min(days, 60) / 60 * 0.45))
    elif suggested_qty > epsilon:
        if safety_line > epsilon:
            gap_ratio = max(0.0, (safety_line - available_with_orders) / safety_line)
            suggestion_confidence = _r2(max(0.5, min(0.95, 0.5 + gap_ratio * 0.45)))
        else:
            suggestion_confidence = 0.5
    else:
        suggestion_confidence = 0.9

    return {
        'avg_daily': _r2(avg_daily),
        'coverage_stock': coverage_stock,
        'safety_line': _r2(safety_line),
        'target_stock': _r2(target_stock),
        'sales_committed_qty': sales_comm,
        'pending_request_qty': pend_req_qty,
        'projected_stock': projected_stock,
        'days_of_supply': days_of_supply,
        'suggested_qty': suggested_qty,
        'risk_level': risk_level,
        'risk_label': risk_label,
        'action_required': action_required,
        'trend': trend,
        'trend_symbol': trend_symbol,
        'ai_suggestion': ai_suggestion,
        'suggestion_confidence': suggestion_confidence,
        'needs_review': suggestion_confidence < confidence_threshold,
        'priority_score': priority_score,
    }


def compute_material_health_metrics(
    *,
    current_stock: float,
    min_stock: float,
    max_stock: float,
    reorder_point: float = 0.0,
    outbound_qty: float = 0.0,
    outbound_60: float = 0.0,
    outbound_90: float = 0.0,
    days: int = 30,
    recent_in_90: bool = False,
    recent_in_60: bool = False,
    epsilon: float = 1e-6,
) -> dict:
    """统一单物料库存健康度评分（供网页版、API 版与 AI 工具同源复用）。

    - 近 90/60 天内有新入库（recent_in_90/60=True）的新货不误判呆滞；
    - 严守红线契约：低于 min_stock 或负库存必判 shortage，分数受限（<=59 / <=79），无出库时提示「无法估算」。
    """
    days = max(int(days or 30), 1)
    cur = _r2(current_stock)
    min_s = max(0.0, _r2(min_stock))
    max_s = max(0.0, _r2(max_stock))
    rop = max(0.0, _r2(reorder_point))
    out_q = max(0.0, _r2(outbound_qty))
    out_60 = max(0.0, _r2(outbound_60))
    out_90 = max(0.0, _r2(outbound_90))

    avg_daily = _r2(out_q / days) if out_q > epsilon else 0.0
    days_of_supply = _r2(cur / avg_daily) if avg_daily > epsilon else None

    health_score = 100
    if days_of_supply is not None:
        if days_of_supply < 7:
            health_score -= 40
        elif days_of_supply < 14:
            health_score -= 20

    if max_s > 0:
        if cur > max_s * 2:
            health_score -= 30
        elif cur > max_s * 1.5:
            health_score -= 15

    # 呆滞扣分：仅当近 90/60 天既无净消耗、也无新入库（非刚买回的新货）才判呆滞
    is_stagnant_90 = (out_90 <= epsilon and cur > epsilon and not recent_in_90)
    is_stagnant_60 = (out_60 <= epsilon and cur > epsilon and not recent_in_60)
    if is_stagnant_90:
        health_score -= 25
    elif is_stagnant_60:
        health_score -= 15

    if cur < min_s and min_s > 0:
        health_score -= 20

    below_minimum = min_s > 0 and cur < min_s
    if below_minimum or cur < 0:
        health_score = min(health_score, 59 if cur <= 0 else 79)

    health_score = max(0, min(100, int(health_score)))

    risk_type = 'normal'
    if below_minimum or cur < 0 or (days_of_supply is not None and days_of_supply <= 7):
        risk_type = 'shortage'
    elif max_s > 0 and cur > max_s * 2:
        risk_type = 'overstock'
    elif is_stagnant_90:
        risk_type = 'stagnant'

    if risk_type == 'shortage':
        ai_suggestion = f'库存紧张，建议立即补货至最低库存{min_s}以上'
    elif risk_type == 'overstock':
        ai_suggestion = f'库存超储，建议控制采购节奏，消耗至最大库存{max_s}以下'
    elif risk_type == 'stagnant':
        ai_suggestion = '近90天无净消耗且无新入库记录，建议评估是否呆滞，考虑促销或调拨'
    elif health_score < 60:
        ai_suggestion = '库存状态不佳，建议关注并及时调整'
    elif health_score < 80:
        ai_suggestion = '库存基本健康，建议持续监控'
    else:
        ai_suggestion = '库存状态良好'

    if days_of_supply is None:
        ai_suggestion += '；近期出库数据不足，无法估算可用天数'

    # 映射 API 语义状态与风险级别
    if health_score < 60 or risk_type == 'shortage' and cur <= 0:
        api_risk_level = 'high'
        api_health_status = 'critical' if risk_type == 'shortage' else ('dead_stock' if risk_type == 'stagnant' else 'warning')
    elif health_score < 80 or risk_type in ('overstock', 'stagnant', 'shortage') or (rop > 0 and cur < rop):
        api_risk_level = 'medium'
        api_health_status = 'overstock' if risk_type == 'overstock' else ('dead_stock' if risk_type == 'stagnant' else 'warning')
    else:
        api_risk_level = 'low'
        api_health_status = 'healthy'

    return {
        'avg_daily': avg_daily,
        'days_of_supply': days_of_supply,
        'health_score': health_score,
        'risk_type': risk_type,
        'health_status': api_health_status,
        'risk_level': api_risk_level,
        'ai_suggestion': ai_suggestion,
    }


def compute_portfolio_health_score(
    total_materials: int,
    negative_count: int,
    low_count: int,
    slow_count: int,
) -> int:
    """按全库启用物料比例归一化计算库存整体健康分（0-100），避免大库按绝对个数直接扣成 0 分。"""
    total = max(int(total_materials or 0), 0)
    if total == 0:
        return 100
    neg_ratio = min(1.0, max(0.0, float(negative_count or 0) / total))
    low_ratio = min(1.0, max(0.0, float(low_count or 0) / total))
    slow_ratio = min(1.0, max(0.0, float(slow_count or 0) / total))
    # 权重：负库存最高（50分上限），低库存次之（35分上限），呆滞料（25分上限）；存在单条负库存至少扣 5 分
    penalty = neg_ratio * 50.0 + low_ratio * 35.0 + slow_ratio * 25.0
    if negative_count > 0:
        penalty = max(penalty, 5.0)
    if low_count > 0:
        penalty = max(penalty, 2.0)
    return max(0, min(100, int(round(100.0 - penalty))))


def compute_supplier_evaluation_metrics(
    *,
    order_count: int,
    days_span: int,
    gross_amount: float,
    return_amount: float = 0.0,
    total_in_qty: float = 0.0,
    return_qty: float = 0.0,
    on_time_count: int = 0,
    evaluated_po_count: int = 0,
    material_price_groups: dict | None = None,
) -> dict:
    """计算单个供应商近 90 天绩效指标。

    - 月均交货频率按 max(days_span, 30) 折算，消除昨天刚交 1 次算出 30 次/月 Bug；
    - 价格变异系数按每个物料去重计算一次（不再重复入表平方加权），无 ≥2 次正价样本标「样本不足」；
    - 纳入采购退货扣减净额、退货率及采购订单准时交付率。
    """
    cnt = max(int(order_count or 0), 0)
    # 至少按 30 天（1 个月）作为分母，避免单日新供货算出 30 次/月
    effective_days = max(int(days_span or 0), 30)
    delivery_freq = round(cnt / (effective_days / 30.0), 1) if cnt > 0 else 0.0

    gross_amt = max(0.0, _to_float(gross_amount))
    ret_amt = max(0.0, _to_float(return_amount))
    net_amt = _r2(gross_amt - ret_amt)

    in_q = max(0.0, _to_float(total_in_qty))
    ret_q = max(0.0, _to_float(return_qty))
    return_rate = _r2(ret_q / in_q * 100.0) if in_q > 1e-6 else 0.0

    eval_po = max(int(evaluated_po_count or 0), 0)
    on_time_po = max(0, min(int(on_time_count or 0), eval_po))
    on_time_rate = _r2(on_time_po / eval_po * 100.0) if eval_po > 0 else None

    cv_list = []
    for prices in (material_price_groups or {}).values():
        pos = [_to_float(p) for p in (prices or ()) if _to_float(p) > 0]
        if len(pos) < 2:
            continue
        mean_p = sum(pos) / len(pos)
        if mean_p <= 0:
            continue
        std_p = (sum((p - mean_p) ** 2 for p in pos) / (len(pos) - 1)) ** 0.5
        cv_list.append(std_p / mean_p)

    if not cv_list:
        avg_price_cv = None
        price_stability = '样本不足'
    else:
        avg_price_cv = round(sum(cv_list) / len(cv_list), 3)
        if avg_price_cv < 0.05:
            price_stability = '稳定'
        elif avg_price_cv < 0.15:
            price_stability = '波动'
        else:
            price_stability = '剧烈波动'

    return {
        'delivery_freq': delivery_freq,
        'gross_amount': _r2(gross_amt),
        'return_amount': _r2(ret_amt),
        'total_amount': net_amt,
        'return_rate': return_rate,
        'on_time_rate': on_time_rate,
        'avg_price_cv': avg_price_cv if avg_price_cv is not None else 0.0,
        'price_cv_sample_count': len(cv_list),
        'price_stability': price_stability,
    }


def classify_demand_forecast_action(
    *,
    forecast_qty: float,
    current_stock: float,
    avg_daily: float,
    sales_committed_qty: float = 0.0,
    in_transit_qty: float = 0.0,
    min_excess_cover_days: int = 30,
) -> dict:
    """需求预测补货/积压判定。

    - 净可用库存 = current_stock - sales_committed_qty + in_transit_qty；
    - 缺口 = forecast_qty - net_available；
    - 积压线取 max(forecast_qty * 1.25, avg_daily * min_excess_cover_days)，
      彻底修复选 7 天预测时备货 8.75 天即误报「库存积压」的失真。
    """
    fq = max(0.0, _to_float(forecast_qty))
    cur = _to_float(current_stock)
    daily = max(0.0, _to_float(avg_daily))
    sales_comm = max(0.0, _to_float(sales_committed_qty))
    in_tr = max(0.0, _to_float(in_transit_qty))

    net_available = cur - sales_comm + in_tr
    gap = fq - net_available
    excess_threshold = max(fq * 1.25, daily * max(int(min_excess_cover_days or 30), 1))

    if gap > 1e-6:
        action = '需补货'
        urgency = '紧急' if (net_available <= 0 or gap > max(net_available, 0.0) * 0.5) else '常规'
    elif net_available > excess_threshold + 1e-6 and daily > 1e-6:
        action = '库存积压'
        urgency = '-'
    else:
        action = '库存充足'
        urgency = '-'

    return {
        'net_available': _r2(net_available),
        'gap': _r2(gap),
        'action': action,
        'urgency': urgency,
        'excess_threshold': _r2(excess_threshold),
    }


def is_lower_better_quality_metric(metric_name: str) -> bool:
    """判断质量指标是否属于“越低越好”（如人工修正率、重复提交拦截率）。"""
    return (metric_name or '').strip() in LOWER_BETTER_QUALITY_METRICS


def evaluate_quality_metric_regression(
    metric_name: str,
    base_rate: float,
    cur_rate: float,
    base_denominator: int,
    cur_denominator: int,
    threshold: float = 0.05,
) -> tuple[float, bool]:
    """计算质量指标版本差值并判断是否发生真实回归。

    - 任一版本分母 <= 0（无样本）时返回 (0.0, False)，不触发无样本假回归；
    - 越低越好的指标（human_correction_rate / duplicate_interception_rate）：上升超阈值才算回归；
    - 越高越好的指标：下降超阈值才算回归。
    """
    if int(base_denominator or 0) <= 0 or int(cur_denominator or 0) <= 0:
        return 0.0, False
    delta = _to_float(cur_rate) - _to_float(base_rate)
    degradation = delta if is_lower_better_quality_metric(metric_name) else -delta
    return delta, degradation > (_to_float(threshold, 0.05) + 1e-9)
