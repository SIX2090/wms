"""分仓看板的月度指标、分类、按单位排名及趋势。"""
from datetime import date, timedelta

from sqlalchemy import func
from sqlalchemy.orm import joinedload

from db import db
from models import InOrder, InOrderItem, Material, MaterialCategory, OutOrder, OutOrderItem, Unit
from services.report_filters import _document_warehouse_scope, _safe_float
from services.stock_primitives import get_warehouse_stock_quantities
from services.warehouse_monthly_report import _shift_month_start
from utils import STOCK_COMPARE_EPSILON


def build_report_dashboard_context(warehouse):
    # AI_FIX_TASK: AI-BROWSER-AUDIT-FIX-20261031-003
    """构建指定仓库的数据仪表盘统计与图表数据。"""
    filters = {'warehouse_id': warehouse.id}
    _wh_cond = _document_warehouse_scope(InOrder, filters)
    _wh_cond_out = _document_warehouse_scope(OutOrder, filters)
    ordinary_issue = OutOrder.requisition_filter()
    warehouse_stock_map = get_warehouse_stock_quantities(warehouse)
    stocked_material_ids = [
        material_id for material_id, quantity in warehouse_stock_map.items()
        if abs(_safe_float(quantity)) >= STOCK_COMPARE_EPSILON
    ]
    today = date.today()
    month_start = today.replace(day=1)
    next_month_start = _shift_month_start(month_start, 1)
    last_month_start = _shift_month_start(month_start, -1)

    month_in_amount = db.session.query(func.coalesce(func.sum(InOrder.total_amount), 0)).filter(
        InOrder.status == 'completed',
        InOrder.date >= month_start,
        InOrder.date < next_month_start,
        _wh_cond,
    ).scalar() or 0
    month_out_amount = db.session.query(func.coalesce(func.sum(OutOrder.total_amount), 0)).filter(
        OutOrder.status == 'completed', ordinary_issue,
        OutOrder.date >= month_start,
        OutOrder.date < next_month_start,
        _wh_cond_out,
    ).scalar() or 0
    month_in_count = db.session.query(func.count(InOrder.id)).filter(
        InOrder.status == 'completed',
        InOrder.date >= month_start,
        InOrder.date < next_month_start,
        _wh_cond,
    ).scalar() or 0
    month_out_count = db.session.query(func.count(OutOrder.id)).filter(
        OutOrder.status == 'completed', ordinary_issue,
        OutOrder.date >= month_start,
        OutOrder.date < next_month_start,
        _wh_cond_out,
    ).scalar() or 0

    # 上月数据用于环比分析
    last_month_start = _shift_month_start(month_start, -1)
    last_month_in_amount = db.session.query(func.coalesce(func.sum(InOrder.total_amount), 0)).filter(
        InOrder.status == 'completed',
        InOrder.date >= last_month_start,
        InOrder.date < month_start,
        _wh_cond,
    ).scalar() or 0
    last_month_out_amount = db.session.query(func.coalesce(func.sum(OutOrder.total_amount), 0)).filter(
        OutOrder.status == 'completed', ordinary_issue,
        OutOrder.date >= last_month_start,
        OutOrder.date < month_start,
        _wh_cond_out,
    ).scalar() or 0
    last_month_in_count = db.session.query(func.count(InOrder.id)).filter(
        InOrder.status == 'completed',
        InOrder.date >= last_month_start,
        InOrder.date < month_start,
        _wh_cond,
    ).scalar() or 0
    last_month_out_count = db.session.query(func.count(OutOrder.id)).filter(
        OutOrder.status == 'completed', ordinary_issue,
        OutOrder.date >= last_month_start,
        OutOrder.date < month_start,
        _wh_cond_out,
    ).scalar() or 0

    # 计算环比增长率
    def _calc_mom_rate(current, last):
        if last and last > 0:
            return ((current - last) / last) * 100
        return None

    in_amount_mom = _calc_mom_rate(float(month_in_amount), float(last_month_in_amount))
    out_amount_mom = _calc_mom_rate(float(month_out_amount), float(last_month_out_amount))
    in_count_mom = _calc_mom_rate(int(month_in_count), int(last_month_in_count))
    out_count_mom = _calc_mom_rate(int(month_out_count), int(last_month_out_count))

    from services.report_quantity_units import format_quantities
    material_rows = Material.query.options(joinedload(Material.unit)).filter(Material.id.in_(stocked_material_ids)).all() if stocked_material_ids else []
    by_unit = {}
    for material in material_rows:
        unit = material.unit.name if material.unit else '未设单位'
        by_unit[unit] = by_unit.get(unit, 0) + _safe_float(warehouse_stock_map[material.id])
    total_stock = next(iter(by_unit.values()), 0) if len(by_unit) <= 1 else None
    material_count = len(material_rows)
    stock_value = sum(
        _safe_float(warehouse_stock_map.get(material.id)) * _safe_float(material.price)
        for material in material_rows
    )

    stats = {
        'month_in_amount': float(month_in_amount),
        'month_out_amount': float(month_out_amount),
        'month_in_count': int(month_in_count),
        'month_out_count': int(month_out_count),
        'total_stock': total_stock,
        'stock_by_unit': format_quantities(by_unit),
        'material_count': int(material_count),
        'stock_value': float(stock_value),
        'last_month_in_amount': float(last_month_in_amount),
        'last_month_out_amount': float(last_month_out_amount),
        'last_month_in_count': int(last_month_in_count),
        'last_month_out_count': int(last_month_out_count),
        'in_amount_mom': in_amount_mom,
        'out_amount_mom': out_amount_mom,
        'in_count_mom': in_count_mom,
        'out_count_mom': out_count_mom,
    }

    trend_start = today - timedelta(days=9)
    trend_days = [trend_start + timedelta(days=offset) for offset in range(10)]
    trend_labels = [day.strftime('%m-%d') for day in trend_days]
    trend_by_unit = {}
    for order, item, foreign_key, scope, key in (
        (InOrder, InOrderItem, InOrderItem.in_order_id, _wh_cond, 'in_qty'),
        (OutOrder, OutOrderItem, OutOrderItem.out_order_id, db.and_(_wh_cond_out, ordinary_issue), 'out_qty'),
    ):
        rows = db.session.query(order.date, Unit.name, func.sum(item.quantity)).select_from(order).join(
            item, foreign_key == order.id).join(Material, item.material_id == Material.id).outerjoin(
            Unit, Unit.id == Material.unit_id).filter(order.status == 'completed', scope,
            order.date.between(trend_start, today)).group_by(order.date, Unit.name).all()
        for day, unit, quantity in rows:
            series = trend_by_unit.setdefault(unit or '未设单位', {'in_qty': [0] * 10, 'out_qty': [0] * 10})
            series[key][(day - trend_start).days] = float(quantity or 0)
    single_series = next(iter(trend_by_unit.values())) if len(trend_by_unit) == 1 else {}
    category_rows = db.session.query(
        MaterialCategory.name,
        func.count(Material.id)
    ).join(Material, Material.category_id == MaterialCategory.id).filter(
        Material.id.in_(stocked_material_ids)
    ).group_by(
        MaterialCategory.id,
        MaterialCategory.name
    ).all()
    uncategorized_count = sum(1 for material in material_rows if material.category_id is None)
    category_labels = []
    category_values = []
    for name, count in category_rows:
        category_labels.append(name or '未命名分类')
        category_values.append(int(count or 0))
    if uncategorized_count:
        category_labels.append('未分类')
        category_values.append(int(uncategorized_count))

    top_by_unit = {}
    for material in sorted(material_rows, key=lambda m: (warehouse_stock_map[m.id], m.id), reverse=True):
        qty = _safe_float(warehouse_stock_map[material.id])
        if qty <= STOCK_COMPARE_EPSILON:
            continue
        unit = material.unit.name if material.unit else '未设单位'
        series = top_by_unit.setdefault(unit, {'labels': [], 'values': []})
        if len(series['labels']) < 10:
            series['labels'].append(material.code or material.name or str(material.id))
            series['values'].append(qty)
    first_top = top_by_unit[min(top_by_unit)] if top_by_unit else {'labels': [], 'values': []}

    monthly_start = _shift_month_start(month_start, -5)
    in_amount_rows = db.session.query(InOrder.date, InOrder.total_amount).filter(
        InOrder.status == 'completed',
        InOrder.date >= monthly_start,
        InOrder.date < next_month_start,
        _wh_cond,
    ).all()
    out_amount_rows = db.session.query(OutOrder.date, OutOrder.total_amount).filter(
        OutOrder.status == 'completed', ordinary_issue,
        OutOrder.date >= monthly_start,
        OutOrder.date < next_month_start,
        _wh_cond_out,
    ).all()
    in_amount_map = {}
    out_amount_map = {}
    for row_date, amount in in_amount_rows:
        key = row_date.strftime('%Y-%m')
        in_amount_map[key] = in_amount_map.get(key, 0) + float(amount or 0)
    for row_date, amount in out_amount_rows:
        key = row_date.strftime('%Y-%m')
        out_amount_map[key] = out_amount_map.get(key, 0) + float(amount or 0)

    monthly_labels = []
    monthly_in_amount = []
    monthly_out_amount = []
    for offset in range(6):
        current_month = _shift_month_start(monthly_start, offset)
        key = current_month.strftime('%Y-%m')
        monthly_labels.append(key)
        monthly_in_amount.append(in_amount_map.get(key, 0))
        monthly_out_amount.append(out_amount_map.get(key, 0))

    chart_data = {
        'trend': {
            'labels': trend_labels,
            'in_qty': single_series.get('in_qty', []),
            'out_qty': single_series.get('out_qty', []),
            'by_unit': dict(sorted(trend_by_unit.items())),
        },
        'category': {
            'labels': category_labels,
            'values': category_values,
        },
        'top_stock': {
            **first_top, 'by_unit': dict(sorted(top_by_unit.items())),
        },
        'monthly_amount': {
            'labels': monthly_labels,
            'in_amount': monthly_in_amount,
            'out_amount': monthly_out_amount,
        },
    }
    return stats, chart_data
