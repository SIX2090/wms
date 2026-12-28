"""AI-C12 库存健康度与出库单异常。只读，沿用调用方的价格策略和消耗口径。"""
from datetime import datetime, timedelta

from sqlalchemy import case
from sqlalchemy.orm import joinedload

from db import db
from models import Material, OutOrder, OutOrderItem, StockTransaction
from services.stock_primitives import (
    get_all_warehouses_stock_quantities, get_warehouse_stock_quantities,
    get_warehouse_stock_quantities_for_materials,
)
from utils import (
    STOCK_COMPARE_EPSILON, inventory_alert_status_label, round_money_product, round_to_2_decimals,
)


def _ai_inventory_health_report(days=30, limit=200, risk_filter='all', warehouse=None, *,
                                price_dimension_enabled, _ai_net_consumption_by_material,
                                _ai_recent_inbound_material_ids):
    """库存健康度评分报告（网页 / API 同源底座）。
    计算每个启用物料的健康分数、风险类型和优化建议：
    - 使用真实净消耗（排除调拨、盘亏、采购退货与入库冲回）；
    - 近 60/90 天内有新入库记录的新货不误判为呆滞；
    - 支持可选仓库分仓隔离与价格维度脱敏。
    """
    from services.ai_report_analytics import compute_material_health_metrics

    days = max(int(days or 30), 1)
    limit = None if limit is None else max(min(int(limit or 200), 500), 1)
    include_prices = price_dimension_enabled()

    # 仅统计启用物料（排除停用料干扰均分与风险计数）
    materials = Material.query.filter(
        db.or_(Material.status.is_(None), Material.status != 'inactive'),
    ).options(
        joinedload(Material.unit),
        joinedload(Material.supplier),
        joinedload(Material.category),
    ).order_by(Material.code.asc()).all()

    if not materials:
        return {
            'rows': [],
            'summary': {
                'total': 0,
                'healthy': 0,
                'warning': 0,
                'critical': 0,
                'avg_health_score': 0,
                'total_stock_value': 0,
                'overstock_value': 0,
                'stagnant_value': 0,
                'days': days,
                'warehouse_name': warehouse.name if warehouse else '全部仓库',
                'price_enabled': include_prices,
                'generated_at': datetime.now(),
            }
        }

    wh_stock_map = get_warehouse_stock_quantities(warehouse) if warehouse is not None else None
    as_of = datetime.now()
    out_qty_map = _ai_net_consumption_by_material(days=days, warehouse=warehouse, as_of=as_of)
    out_qty_90_map = _ai_net_consumption_by_material(days=90, warehouse=warehouse, as_of=as_of)
    out_qty_60_map = _ai_net_consumption_by_material(days=60, warehouse=warehouse, as_of=as_of)
    recent_in_90_ids = _ai_recent_inbound_material_ids(days=90, warehouse=warehouse, as_of=as_of)
    recent_in_60_ids = _ai_recent_inbound_material_ids(days=60, warehouse=warehouse, as_of=as_of)

    rows = []
    total_stock_value = 0.0
    overstock_value = 0.0
    stagnant_value = 0.0
    healthy_count = 0
    warning_count = 0
    critical_count = 0
    total_health_score = 0

    for material in materials:
        if wh_stock_map is not None:
            current_stock = round_to_2_decimals(wh_stock_map.get(material.id, 0) or 0)
        else:
            # stock-truth:reason=全仓健康度汇总（未选单仓时沿用物料总账，选单仓时走仓库级库存）
            current_stock = round_to_2_decimals(material.stock or 0)
        min_stock = round_to_2_decimals(material.min_stock or 0)
        max_stock = round_to_2_decimals(material.max_stock or 0)
        reorder_point = round_to_2_decimals(material.reorder_point or 0)
        price = float(material.price or 0) if include_prices else 0.0

        outbound_qty = out_qty_map.get(material.id, 0.0)
        outbound_90 = out_qty_90_map.get(material.id, 0.0)
        outbound_60 = out_qty_60_map.get(material.id, 0.0)

        metrics = compute_material_health_metrics(
            current_stock=current_stock,
            min_stock=min_stock,
            max_stock=max_stock,
            reorder_point=reorder_point,
            outbound_qty=outbound_qty,
            outbound_60=outbound_60,
            outbound_90=outbound_90,
            days=days,
            recent_in_90=material.id in recent_in_90_ids,
            recent_in_60=material.id in recent_in_60_ids,
            epsilon=STOCK_COMPARE_EPSILON,
        )
        avg_daily = metrics['avg_daily']
        days_of_supply = metrics['days_of_supply']
        health_score = metrics['health_score']
        risk_type = metrics['risk_type']
        ai_suggestion = metrics['ai_suggestion']

        stock_value = round_money_product(current_stock, price) if include_prices else 0.0
        total_stock_value += stock_value

        if risk_type == 'overstock':
            overstock_value += stock_value
        if risk_type == 'stagnant':
            stagnant_value += stock_value

        if health_score >= 80:
            healthy_count += 1
        elif health_score >= 60:
            warning_count += 1
        else:
            critical_count += 1

        total_health_score += health_score

        if risk_filter == 'critical' and health_score >= 60:
            continue
        if risk_filter == 'warning' and not (60 <= health_score < 80):
            continue
        if risk_filter == 'healthy' and health_score < 80:
            continue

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
            'max_stock': max_stock,
            'reorder_point': reorder_point,
            'price': price if include_prices else None,
            'outbound_qty': outbound_qty,
            'outbound_90': outbound_90,
            'avg_daily': avg_daily,
            'days_of_supply': days_of_supply,
            'health_score': health_score,
            'risk_type': risk_type,
            'health_status': metrics['health_status'],
            'risk_level': metrics['risk_level'],
            'ai_suggestion': ai_suggestion,
            'stock_value': stock_value if include_prices else None,
        })

    rows.sort(key=lambda row: (row['health_score'], row['code'] or ''))
    rows = rows[:limit]

    total_materials = len(materials)
    avg_health_score = round_to_2_decimals(total_health_score / total_materials) if total_materials > 0 else 0

    summary = {
        'total': total_materials,
        'healthy': healthy_count,
        'warning': warning_count,
        'critical': critical_count,
        'avg_health_score': avg_health_score,
        'total_stock_value': round_to_2_decimals(total_stock_value) if include_prices else 0,
        'overstock_value': round_to_2_decimals(overstock_value) if include_prices else 0,
        'stagnant_value': round_to_2_decimals(stagnant_value) if include_prices else 0,
        'days': days,
        'warehouse_name': warehouse.name if warehouse else '全部仓库',
        'price_enabled': include_prices,
        'generated_at': as_of,
    }

    return {'rows': rows, 'summary': summary}

def _ai_analyze_out_order_anomalies(order_id, *, price_dimension_enabled):
    """出库单异常AI分析：检查出库单中每个物料的异常情况。
    返回 dict: {order: {...}, anomalies: [...], summary: "..."}
    """
    from sqlalchemy import func
    order = OutOrder.query.options(
        joinedload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit),
        joinedload(OutOrder.department),
        joinedload(OutOrder.operator),
    ).get(order_id)
    if not order:
        return {'order': None, 'anomalies': [], 'summary': '未找到该出库单。'}

    # PC-P1-15：按单据所属仓库读取实时仓库库存（A11/R2），不再用全局 Material.stock
    from services.warehouse_identity import resolve_warehouse_text
    wh_obj = resolve_warehouse_text(order.warehouse) if (order.warehouse or '').strip() else None
    item_material_ids = list({item.material_id for item in order.items if item.material_id})
    wh_stock_map = (
        get_warehouse_stock_quantities_for_materials(wh_obj, material_ids=item_material_ids)
        if wh_obj is not None else get_all_warehouses_stock_quantities()
    )

    # 计算近30天本单物料在该仓库的日均净出库量（扣减反提交冲回，避免全库扫描与跨仓失真）
    cutoff = datetime.now() - timedelta(days=30)
    avg_daily = {}
    if item_material_ids:
        net_out_expr = case(
            (StockTransaction.transaction_type == 'out', func.abs(StockTransaction.quantity)),
            (StockTransaction.transaction_type == 'revert_out', -func.abs(StockTransaction.quantity)),
            else_=0,
        )
        avg_query = db.session.query(
            StockTransaction.material_id,
            func.coalesce(func.sum(net_out_expr), 0),
        ).filter(
            StockTransaction.transaction_type.in_(('out', 'revert_out')),
            StockTransaction.material_id.in_(item_material_ids),
            StockTransaction.created_at >= cutoff,
        )
        if wh_obj is not None:
            avg_query = avg_query.filter(StockTransaction.warehouse_id == wh_obj.id)
        avg_rows = avg_query.group_by(StockTransaction.material_id).all()
        avg_daily = {mid: max(0.0, float(qty or 0)) / 30.0 for mid, qty in avg_rows}

    is_completed = order.status == 'completed'
    anomalies = []
    for item in order.items:
        m = item.material
        if not m:
            continue
        current_stock = float(wh_stock_map.get(m.id, 0) or 0)
        min_stock = float(m.min_stock or 0)
        item_qty = float(item.quantity or 0)
        item_price = float(item.price or 0)
        std_price = float(m.price or 0)
        avg_out = avg_daily.get(m.id, 0.0)

        # 1. 出库数量超过当前库存（仅未完成草稿检查；同时覆盖当前库存为负的场景）
        if not is_completed and item_qty > current_stock:
            anomalies.append({
                'material_code': m.code,
                'material_name': m.name,
                'anomaly_type': '超库存出库',
                'description': f'出库数量 {item_qty:.2f} 超过当前库存 {current_stock:.2f}，缺口 {item_qty - current_stock:.2f}',
                'severity': 'danger',
            })

        # 2. 出库数量异常偏大（超过30天日均的3倍且日均>0，PC-P1-15 修复原 avg_out * 3 * 30 误乘 30）
        if avg_out > 0 and item_qty > avg_out * 3:
            anomalies.append({
                'material_code': m.code,
                'material_name': m.name,
                'anomaly_type': '数量异常偏大',
                'description': f'出库数量 {item_qty:.2f} 远超近30天日均 {avg_out:.2f}（超过日均3倍）',
                'severity': 'warning',
            })

        # 3. 物料已处于低库存状态
        if min_stock > 0 and current_stock <= min_stock:
            low_stock_suffix = '，请关注补货' if is_completed else '，继续出库将加剧短缺'
            label = inventory_alert_status_label('low', current_stock, min_stock, None)
            anomalies.append({
                'material_code': m.code,
                'material_name': m.name,
                'anomaly_type': '低库存物料',
                'description': f'当前库存 {current_stock:.2f} {label} {min_stock:.2f}{low_stock_suffix}',
                'severity': 'warning',
            })

        # 4. 单价与标准价偏差超过20%（仅开启价格维度时检查）
        if price_dimension_enabled() and std_price > 0 and abs(item_price - std_price) / std_price > 0.2:
            deviation = (item_price - std_price) / std_price * 100
            anomalies.append({
                'material_code': m.code,
                'material_name': m.name,
                'anomaly_type': '单价偏差过大',
                'description': f'出库单价 ¥{item_price:.2f} 与标准价 ¥{std_price:.2f} 偏差 {deviation:+.1f}%',
                'severity': 'info' if abs(deviation) < 50 else 'warning',
            })

    # 生成AI摘要
    if not anomalies:
        summary = f'出库单 {order.order_no} 共 {len(order.items)} 项物料，AI分析未发现明显异常。'
    else:
        danger_count = sum(1 for a in anomalies if a['severity'] == 'danger')
        warning_count = sum(1 for a in anomalies if a['severity'] == 'warning')
        info_count = sum(1 for a in anomalies if a['severity'] == 'info')
        parts = []
        if danger_count:
            parts.append(f'{danger_count} 项严重异常（超库存出库）')
        if warning_count:
            parts.append(f'{warning_count} 项警告（数量偏大或低库存）')
        if info_count:
            parts.append(f'{info_count} 项提示（单价偏差）')
        action_hint = '建议复核该已完成单据。' if is_completed else '建议核实后再提交。'
        summary = f'出库单 {order.order_no} 共 {len(order.items)} 项物料，AI发现 {"，".join(parts)}。{action_hint}'

    return {
        'order': {
            'id': order.id,
            'order_no': order.order_no,
            'date': str(order.date) if order.date else '',
            'status': order.status,
            'department': order.department.name if order.department else (order.customer or ''),
            'operator': order.operator.username if order.operator else '',
            'item_count': len(order.items),
        },
        'anomalies': anomalies,
        'summary': summary,
    }
