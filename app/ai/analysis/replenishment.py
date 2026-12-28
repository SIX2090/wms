"""AI-C12 四个补货入口共用的只读净需求报告。"""
from datetime import datetime

from sqlalchemy.orm import joinedload

from db import db
from models import Material
from services.stock_primitives import get_warehouse_stock_quantities
from utils import STOCK_COMPARE_EPSILON, round_money_product, round_to_2_decimals
from core.settings import inventory_alert_enabled
from flask import url_for
from services.purchase_monitor import get_purchase_in_transit_by_material
from services.stock_predicates import _material_low_stock_filter
from utils import normalize_stock_quantity


def _ai_smart_replenishment_report(
    days=30, coverage_days=30, limit=200, only_action=False, warehouse=None, *,
    price_dimension_enabled, _ai_replenishment_out_qty_by_material,
    _ai_net_consumption_by_material, _ai_sales_committed_qty_by_material,
    confidence_threshold,
):
    """统一净需求补货报告（4 套补货入口唯一引擎：标准 (s, S) 模型 + 销售占用 + 实际请购量）。"""
    from services.ai_report_analytics import compute_replenishment_metrics

    days = max(int(days or 30), 1)
    coverage_days = max(int(coverage_days or 30), 1)
    limit = None if limit is None else max(min(int(limit or 200), 300), 1)
    include_prices = price_dimension_enabled()

    materials = Material.query.filter(
        db.or_(Material.status.is_(None), Material.status != 'inactive'),
    ).options(
        joinedload(Material.unit),
        joinedload(Material.supplier),
        joinedload(Material.category),
    ).order_by(Material.code.asc()).all()
    material_ids = [material.id for material in materials]
    wh_stock_map = get_warehouse_stock_quantities(warehouse) if warehouse is not None else None
    # AI-C12-FIX-CUTOFF-20261228-001 一张报表共用同一分界，避免前后两期重叠。
    as_of = datetime.now()
    out_qty = (
        _ai_replenishment_out_qty_by_material(days, as_of=as_of)
        if warehouse is None
        else _ai_net_consumption_by_material(days=days, offset_days=0, warehouse=warehouse, as_of=as_of)
    )
    trend_half = max(min(days // 2, 15), 3)
    recent_out_qty = _ai_net_consumption_by_material(days=trend_half, offset_days=0, warehouse=warehouse, as_of=as_of)
    prior_out_qty = _ai_net_consumption_by_material(days=trend_half, offset_days=trend_half, warehouse=warehouse, as_of=as_of)
    # WMS-AI-THINK-001-FIX-SUPPLY：与库存预警共用逐行未收、未转单余量及仓库归属。
    from services.inventory_replenishment import get_material_in_transit_quantities
    supply = get_material_in_transit_quantities(material_ids, warehouse=warehouse)
    sales_committed_map = _ai_sales_committed_qty_by_material(material_ids, warehouse=warehouse)

    rows = []
    for material in materials:
        outbound_qty = round_to_2_decimals(out_qty.get(material.id, 0))
        if wh_stock_map is not None:
            current_stock = round_to_2_decimals(wh_stock_map.get(material.id, 0) or 0)
        else:
            # stock-truth:reason=全仓补货汇总（未选单仓时沿用物料总账，选单仓时走仓库级库存）
            current_stock = round_to_2_decimals(material.stock or 0)
        min_stock = round_to_2_decimals(material.min_stock or 0)
        reorder_point = round_to_2_decimals(material.reorder_point or 0)
        max_stock = round_to_2_decimals(material.max_stock or 0)
        transit = supply.get(material.id, {})
        on_order_qty = transit.get('po_qty', 0)
        pending_req_qty = transit.get('pr_qty', 0)
        sales_committed_qty = round_to_2_decimals(sales_committed_map.get(material.id, 0) or 0)
        has_pending_request = pending_req_qty > STOCK_COMPARE_EPSILON

        metrics = compute_replenishment_metrics(
            current_stock=current_stock,
            min_stock=min_stock,
            reorder_point=reorder_point,
            max_stock=max_stock,
            outbound_qty=outbound_qty,
            days=days,
            coverage_days=coverage_days,
            on_order_qty=on_order_qty,
            pending_request_qty=pending_req_qty,
            has_pending_request_flag=has_pending_request,
            sales_committed_qty=sales_committed_qty,
            recent_qty=round_to_2_decimals(recent_out_qty.get(material.id, 0)),
            prior_qty=round_to_2_decimals(prior_out_qty.get(material.id, 0)),
            confidence_threshold=confidence_threshold,
            epsilon=STOCK_COMPARE_EPSILON,
        )
        if only_action and not metrics['action_required']:
            continue

        suggested_qty = metrics['suggested_qty']
        suggestion_basis = 'rule'  # 本报告为规则引擎（AI-NAMING-TRUTH-001），无 LLM 参与
        estimated_amount = round_money_product(suggested_qty, material.price or 0) if include_prices else 0.0

        rows.append({
            'material': material,
            'code': material.code,
            'name': material.name,
            'spec': material.spec or '',
            'unit': material.unit.name if material.unit else '',
            'category': material.category.name if material.category else '',
            'supplier': material.supplier.name if material.supplier else '',
            'current_stock': current_stock,
            'min_stock': min_stock,
            'reorder_point': reorder_point,
            'max_stock': max_stock,
            'outbound_qty': outbound_qty,
            'avg_daily': metrics['avg_daily'],
            'coverage_stock': metrics['coverage_stock'],
            'on_order': on_order_qty,
            'sales_committed_qty': sales_committed_qty,
            'pending_request': has_pending_request,
            'pending_request_qty': pending_req_qty,
            'projected_stock': metrics['projected_stock'],
            'days_of_supply': metrics['days_of_supply'],
            'suggested_qty': suggested_qty,
            'estimated_amount': estimated_amount,
            'risk_level': metrics['risk_level'],
            'risk_label': metrics['risk_label'],
            'action_required': metrics['action_required'],
            'trend': metrics['trend'],
            'trend_symbol': metrics['trend_symbol'],
            'ai_suggestion': metrics['ai_suggestion'],
            'suggestion_basis': suggestion_basis,
            'suggestion_confidence': metrics['suggestion_confidence'],
            'needs_review': metrics['needs_review'],
            'priority_score': metrics['priority_score'],
        })

    rows.sort(key=lambda row: (
        -row['priority_score'],
        999999 if row['days_of_supply'] is None else row['days_of_supply'],
        -row['suggested_qty'],
        row['code'] or '',
    ))
    summary = {
        'total': len(rows),
        'critical': sum(1 for row in rows if row['risk_level'] == 'critical'),
        'high': sum(1 for row in rows if row['risk_level'] == 'high'),
        'medium': sum(1 for row in rows if row['risk_level'] == 'medium'),
        'action_required': sum(1 for row in rows if row['action_required']),
        'pending_request': sum(1 for row in rows if row['pending_request']),
        'suggested_amount': round_to_2_decimals(sum(row['estimated_amount'] for row in rows if row['action_required'])) if include_prices else 0.0,
        'days': days,
        'coverage_days': coverage_days,
        'warehouse_name': warehouse.name if warehouse else '全部仓库',
        'price_enabled': include_prices,
        'generated_at': as_of,
    }
    return {'rows': rows[:limit], 'summary': summary}


def _ai_purchase_replenishment_cards(limit=8):
    if not inventory_alert_enabled():
        return []
    materials = (
        Material.query.options(joinedload(Material.unit), joinedload(Material.supplier))
        .filter(_material_low_stock_filter())
        .order_by((Material.min_stock - Material.stock).desc(), Material.code.asc())
        .limit(limit)
        .all()
    )
    cards = []
    for material in materials:
        unit_name = material.unit.name if material.unit else ''
        reorder = max(0, (material.max_stock or material.min_stock or 0) - (material.stock or 0))
        cards.append({
            'title': f'建议补货 {material.code} {material.name}',
            'meta': f'当前 {normalize_stock_quantity(material.stock or 0)}{unit_name}，最低 {normalize_stock_quantity(material.min_stock or 0)}{unit_name}，建议补 {normalize_stock_quantity(reorder)}{unit_name}；默认供应商 {material.supplier.name if material.supplier else "-"}。',
            'url': url_for('material_list', search=material.code or material.name or ''),
        })
    return cards


def _ai_purchase_replenishment_candidates(limit=20):
    if not inventory_alert_enabled():
        return [], []

    materials = (
        Material.query.options(joinedload(Material.unit), joinedload(Material.supplier))
        .filter(_material_low_stock_filter())
        .order_by((Material.min_stock - Material.stock).desc(), Material.code.asc())
        .limit(limit * 3)
        .all()
    )
    material_ids = [material.id for material in materials]
    if not material_ids:
        return [], []

    # P2-9 收口：在途口径改走统一函数（行级 max(0)，防超收负数抵消在途）
    open_po_qty = get_purchase_in_transit_by_material(material_ids)

    pending_request_ids = set(_ai_pending_request_qty_by_material(material_ids))

    candidates = []
    skipped = []
    for material in materials:
        unit_name = material.unit.name if material.unit else ''
        target_stock = material.max_stock or material.min_stock or 0
        shortage = max((target_stock or 0) - (material.stock or 0), 0)
        on_order = open_po_qty.get(material.id, 0)
        suggested_qty = round_to_2_decimals(max(shortage - on_order, 0))
        if material.id in pending_request_ids:
            skipped.append(f'{material.code} 已有待处理请购')
            continue
        if suggested_qty <= STOCK_COMPARE_EPSILON:
            if on_order > 0:
                skipped.append(f'{material.code} 待到货已覆盖缺口')
            continue
        candidates.append({
            'material': material,
            'unit_name': unit_name,
            'current_stock': round_to_2_decimals(material.stock or 0),
            'min_stock': round_to_2_decimals(material.min_stock or 0),
            'target_stock': round_to_2_decimals(target_stock or 0),
            'on_order': on_order,
            'suggested_qty': suggested_qty,
        })
        if len(candidates) >= limit:
            break
    return candidates, skipped


def _ai_pending_request_qty_by_material(material_ids):
    """仅保留仍有未转单余额的申请，已下推部分由采购待收覆盖。"""
    from services.inventory_replenishment import unplaced_request_quantities
    return unplaced_request_quantities(set(material_ids), None) if material_ids else {}


def _ai_replenishment_open_qty(material_ids):
    if not material_ids:
        return {}, set()
    # P2-9 收口：在途口径改走统一函数（行级 max(0)，防超收负数抵消在途）
    on_order = get_purchase_in_transit_by_material(material_ids)
    pending_request_qty = _ai_pending_request_qty_by_material(material_ids)
    return on_order, set(pending_request_qty.keys())
