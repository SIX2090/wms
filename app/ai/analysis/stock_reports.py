"""AI-C12 预计可用天数和盘点差异只读报告，保留原窗口、汇总和显示口径"""
from datetime import date, datetime, timedelta
from db import db
from models import InventoryCheck, InventoryCheckItem, Material, StockTransaction
from sqlalchemy import func
from sqlalchemy.orm import joinedload
from utils import normalize_stock_quantity
from ai.legacy import report_prices_visible as _ai_report_prices_visible
from ai.purchase_workbench_queries import _purchase_item_effective_received_map
from core.settings import inventory_alert_enabled
from flask import request, url_for
from models import InOrder, OutOrder, PurchaseOrder, Supplier, Warehouse
from services.document_line_values import _clean_int
from services.purchase_monitor import get_purchase_in_transit_by_material
from services.stock_predicates import _material_low_stock_filter
from services.warehouse_monthly_report import _shift_month_start
from sqlalchemy.orm import selectinload
from utils import STOCK_COMPARE_EPSILON, round_to_2_decimals


def _ai_stage4_out_qty_by_material(days=30):
    cutoff = datetime.now() - timedelta(days=max(1, int(days or 30)))
    rows = db.session.query(
        StockTransaction.material_id,
        func.coalesce(func.sum(func.abs(StockTransaction.quantity)), 0),
    ).filter(
        StockTransaction.transaction_type.in_(('out', 'transfer_out', 'adjustment_out')),
        StockTransaction.created_at >= cutoff,
    ).group_by(StockTransaction.material_id).all()
    return {material_id: float(qty or 0) for material_id, qty in rows}


def _ai_stage4_days_of_supply_report(days=30, limit=12):
    out_qty = _ai_stage4_out_qty_by_material(days)
    material_ids = list(out_qty)
    if not material_ids:
        return '最近没有出库类库存流水，暂时无法计算预计可用天数。'
    materials = Material.query.options(joinedload(Material.unit)).filter(Material.id.in_(material_ids)).all()
    rows = []
    for material in materials:
        total_out = out_qty.get(material.id, 0)
        if total_out <= 0:
            continue
        avg_daily = total_out / max(1, int(days or 30))
        # stock-truth:reason=AI 预计可用天数报表（只读），总账口径计算，非扣减校验
        available_days = (material.stock or 0) / avg_daily if avg_daily > 0 else 999999
        rows.append((available_days, avg_daily, material))
    rows.sort(key=lambda row: row[0])
    lines = [f'**预计可用天数分析（最近{days}天消耗）**']
    lines.append('| 物料 | 当前库存 | 日均消耗 | 预计可用天数 | 判断 |')
    lines.append('|---|---:|---:|---:|---|')
    for available_days, avg_daily, material in rows[:limit]:
        unit_name = material.unit.name if material.unit else ''
        status = '紧急' if available_days <= 7 else ('关注' if available_days <= 30 else '正常')
        lines.append(
            # stock-truth:reason=AI 预计可用天数报表（只读），总账口径展示当前库存，非扣减校验
            f'| {material.code} {material.name} | {normalize_stock_quantity(material.stock or 0)}{unit_name} | '
            f'{normalize_stock_quantity(avg_daily)}{unit_name}/天 | {available_days:.1f} | {status} |'
        )
    return '\n'.join(lines)


def _ai_stage4_stocktake_variance_report(days=90, limit=12):
    from services.stocktake import stocktake_report_totals

    cutoff = date.today() - timedelta(days=max(1, int(days or 90)))
    base = InventoryCheckItem.query.join(InventoryCheck).filter(InventoryCheck.date >= cutoff)
    totals = stocktake_report_totals(base).subquery()
    rows = db.session.query(InventoryCheckItem, totals.c.book, totals.c.actual, totals.c.net).join(
        totals, InventoryCheckItem.id == totals.c.first_id).filter(totals.c.net != 0).options(
        joinedload(InventoryCheckItem.material),
        joinedload(InventoryCheckItem.inventory_check),
    ).order_by(func.abs(totals.c.net).desc()).limit(limit).all()
    pending = db.session.query(totals).filter(totals.c.net.is_(None)).count()
    pending_note = f'另有 {pending} 组物料尚未盘齐，差异待盘齐后计算。' if pending else ''
    if not rows:
        return f'最近{days}天没有已确认的盘点差异。{pending_note}' if pending else f'最近{days}天没有盘点差异记录。'
    lines = [f'**盘点差异分析（最近{days}天）**']
    lines.append('| 盘点单 | 物料 | 系统数 | 实盘数 | 差异 | 原因 |')
    lines.append('|---|---|---:|---:|---:|---|')
    for item, book, actual, net in rows:
        material = item.material
        check = item.inventory_check
        lines.append(
            f'| {check.check_no if check else "-"} | {material.code if material else item.material_id} {material.name if material else ""} | '
            f'{book} | {actual} | {net} | {item.reason or "-"} |'
        )
    if pending_note:
        lines.append(pending_note)
    return '\n'.join(lines)


def _ai_report_page(report):
    """Paginate complete filtered rows; summaries and CSV retain their full scope."""
    total = len(report['rows'])
    pages = max(1, (total + 199) // 200)
    page = min(max(request.args.get('page', 1, type=int), 1), pages)
    params = {key: request.args[key] for key in ('days', 'coverage_days', 'risk', 'warehouse_id', 'embedded') if key in request.args}
    report['pagination'] = {
        'total': total, 'page': page, 'pages': pages,
        'previous': url_for(request.endpoint, **params, page=page - 1) if page > 1 else None,
        'next': url_for(request.endpoint, **params, page=page + 1) if page < pages else None,
    }
    report['rows'] = report['rows'][(page - 1) * 200:page * 200]
    return report


def _ai_report_mom_insights():
    # AI_FIX_TASK: AI-BROWSER-AUDIT-FIX-20261031-003
    """报表仪表盘环比分析洞察"""
    today = date.today()
    month_start = today.replace(day=1)
    last_month_start = _shift_month_start(month_start, -1)
    next_month_start = _shift_month_start(month_start, 1)

    include_prices = _ai_report_prices_visible()
    # 本月数据
    month_in_amount = db.session.query(func.coalesce(func.sum(InOrder.total_amount), 0)).filter(
        InOrder.status == 'completed',
        InOrder.date >= month_start,
        InOrder.date < next_month_start
    ).scalar() or 0
    month_out_amount = db.session.query(func.coalesce(func.sum(OutOrder.total_amount), 0)).filter(
        OutOrder.status == 'completed', OutOrder.requisition_filter(),
        OutOrder.date >= month_start,
        OutOrder.date < next_month_start
    ).scalar() or 0
    month_in_count = db.session.query(func.count(InOrder.id)).filter(
        InOrder.status == 'completed',
        InOrder.date >= month_start,
        InOrder.date < next_month_start
    ).scalar() or 0
    month_out_count = db.session.query(func.count(OutOrder.id)).filter(
        OutOrder.status == 'completed', OutOrder.requisition_filter(),
        OutOrder.date >= month_start,
        OutOrder.date < next_month_start
    ).scalar() or 0

    # 上月数据
    last_month_in_amount = db.session.query(func.coalesce(func.sum(InOrder.total_amount), 0)).filter(
        InOrder.status == 'completed',
        InOrder.date >= last_month_start,
        InOrder.date < month_start
    ).scalar() or 0
    last_month_out_amount = db.session.query(func.coalesce(func.sum(OutOrder.total_amount), 0)).filter(
        OutOrder.status == 'completed', OutOrder.requisition_filter(),
        OutOrder.date >= last_month_start,
        OutOrder.date < month_start
    ).scalar() or 0
    last_month_in_count = db.session.query(func.count(InOrder.id)).filter(
        InOrder.status == 'completed',
        InOrder.date >= last_month_start,
        InOrder.date < month_start
    ).scalar() or 0
    last_month_out_count = db.session.query(func.count(OutOrder.id)).filter(
        OutOrder.status == 'completed', OutOrder.requisition_filter(),
        OutOrder.date >= last_month_start,
        OutOrder.date < month_start
    ).scalar() or 0

    def _calc_rate(current, last):
        if last and last > 0:
            return ((current - last) / last) * 100
        return None

    def _format_rate(rate):
        if rate is None:
            return '无上月数据'
        return f'{rate:+.1f}%'

    def _highlight_rate(rate):
        if rate is None:
            return ''
        if rate > 20:
            return ' ⚠️ 显著增长'
        if rate < -20:
            return ' ⚠️ 显著下降'
        return ''

    in_amount_rate = _calc_rate(float(month_in_amount), float(last_month_in_amount))
    out_amount_rate = _calc_rate(float(month_out_amount), float(last_month_out_amount))
    in_count_rate = _calc_rate(int(month_in_count), int(last_month_in_count))
    out_count_rate = _calc_rate(int(month_out_count), int(last_month_out_count))

    lines = [
        f'**本月 vs 上月环比分析**\n',
        f'| 指标 | 本月 | 上月 | 环比增长率 |',
        f'|------|------|------|-----------|',
    ]
    if include_prices:
        lines.extend([
            f'| 入库金额 | ¥{float(month_in_amount):,.2f} | ¥{float(last_month_in_amount):,.2f} | {_format_rate(in_amount_rate)}{_highlight_rate(in_amount_rate)} |',
            f'| 领料金额 | ¥{float(month_out_amount):,.2f} | ¥{float(last_month_out_amount):,.2f} | {_format_rate(out_amount_rate)}{_highlight_rate(out_amount_rate)} |',
        ])
    lines.extend([
        f'| 入库单数 | {int(month_in_count)} | {int(last_month_in_count)} | {_format_rate(in_count_rate)}{_highlight_rate(in_count_rate)} |',
        f'| 领料单数 | {int(month_out_count)} | {int(last_month_out_count)} | {_format_rate(out_count_rate)}{_highlight_rate(out_count_rate)} |',
    ])

    # 添加关键洞察
    insights = []
    if include_prices and in_amount_rate is not None and abs(in_amount_rate) > 20:
        direction = '增长' if in_amount_rate > 0 else '下降'
        insights.append(f'入库金额环比{direction} {abs(in_amount_rate):.1f}%，变化显著')
    if include_prices and out_amount_rate is not None and abs(out_amount_rate) > 20:
        direction = '增长' if out_amount_rate > 0 else '下降'
        insights.append(f'领料金额环比{direction} {abs(out_amount_rate):.1f}%，变化显著')

    if insights:
        lines.append('\n**关键洞察：**')
        for insight in insights:
            lines.append(f'- {insight}')
    else:
        lines.append('\n整体出入库指标环比变化平稳，无显著波动。')

    return '\n'.join(lines)


def _ai_stage4_shortage_report(limit=12):
    if not inventory_alert_enabled():
        return '库存预警未启用，缺料分析只能参考负库存；建议先启用库存预警并维护最低/安全/最高库存。'
    materials = Material.query.options(joinedload(Material.unit), joinedload(Material.supplier)).filter(_material_low_stock_filter()).limit(200).all()
    material_ids = [material.id for material in materials]
    # P2-9 收口：在途口径改走统一函数（行级 max(0)）。
    # 旧实现是"聚合后截断"——同一物料一行超收 -5、一行未收 +10 被算成 5，
    # 行级口径应为 10；超收负数不得抵消其他行的在途。
    on_order = get_purchase_in_transit_by_material(material_ids)
    rows = []
    for material in materials:
        target = material.max_stock or material.min_stock or material.reorder_point or 0
        shortage = max((target or 0) - (material.stock or 0) - on_order.get(material.id, 0), 0)
        severity = max((material.min_stock or 0) - (material.stock or 0), 0)
        rows.append((severity, shortage, material))
    rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
    if not rows:
        return '当前没有低库存缺料项。'
    lines = ['**缺料/补货缺口分析**']
    lines.append('| 物料 | 当前库存 | 在途未到 | 建议补货缺口 | 默认供应商 |')
    lines.append('|---|---:|---:|---:|---|')
    for _severity, shortage, material in rows[:limit]:
        unit_name = material.unit.name if material.unit else ''
        lines.append(
            f'| {material.code} {material.name} | {normalize_stock_quantity(material.stock or 0)}{unit_name} | '
            f'{normalize_stock_quantity(on_order.get(material.id, 0))}{unit_name} | {normalize_stock_quantity(shortage)}{unit_name} | '
            f'{material.supplier.name if material.supplier else "-"} |'
        )
    return '\n'.join(lines)


def _ai_stage4_supplier_performance_report(days=90, limit=12):
    today_value = date.today()
    cutoff = today_value - timedelta(days=max(1, int(days or 90)))
    rows = db.session.query(
        Supplier.id,
        Supplier.name,
        func.count(PurchaseOrder.id).label('order_count'),
        func.coalesce(func.sum(PurchaseOrder.total_amount), 0).label('total_amount'),
    ).join(PurchaseOrder, PurchaseOrder.supplier_id == Supplier.id).filter(
        PurchaseOrder.date >= cutoff,
    ).group_by(Supplier.id).order_by(func.count(PurchaseOrder.id).desc()).limit(limit).all()
    if not rows:
        return f'最近{days}天没有采购订单，暂时无法计算供应商履约。'
    lines = [f'**供应商履约分析（最近{days}天采购订单）**']
    include_prices = _ai_report_prices_visible()
    lines.append('| 供应商 | 订单数 | 逾期未完 | 未到货数量 |' + (' 采购金额 |' if include_prices else '') + ' 履约判断 |')
    lines.append('|---|---:|---:|---:|' + ('---:|' if include_prices else '') + '---|')
    for row in rows:
        orders = PurchaseOrder.query.options(selectinload(PurchaseOrder.items)).filter(
            PurchaseOrder.supplier_id == row.id,
            PurchaseOrder.date >= cutoff,
        ).all()
        effective_map = _purchase_item_effective_received_map([o.id for o in orders])
        overdue = 0
        remaining_qty = 0
        for order in orders:
            # D-03 / AUD-009a：未到货数量按有效已完成实收计算（排除未完成草稿占用），行级 max(0)
            remaining = sum(
                max(
                    (item.quantity or 0) - effective_map.get(item.id, round_to_2_decimals(item.received_quantity or 0)),
                    0,
                )
                for item in order.items or []
            )
            remaining_qty += remaining
            if order.expected_date and order.expected_date < today_value and remaining > STOCK_COMPARE_EPSILON and order.status not in ('completed', 'closed'):
                overdue += 1
        status = '风险' if overdue else ('跟进' if remaining_qty > 0 else '正常')
        amount = f'{float(row.total_amount or 0):,.2f} | ' if include_prices else ''
        lines.append(f'| {row.name or "-"} | {row.order_count} | {overdue} | {normalize_stock_quantity(remaining_qty)} | {amount}{status} |')
    return '\n'.join(lines)


def _resolve_optional_ai_warehouse(raw_warehouse_id=None):
    """解析 AI 报表的可选仓库筛选（不传返回 None 表示全仓）。"""
    wh_id = _clean_int(raw_warehouse_id)
    if not wh_id:
        return None
    return Warehouse.query.filter_by(id=wh_id, status='active').first()
