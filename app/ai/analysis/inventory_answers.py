"""AI-C12 库存、消耗和供应商问答，分仓过滤和价格策略在请求中解析。"""
from ai.analysis.consumption import _ai_net_consumption_by_material, _ai_warehouse_txn_filter
from ai.legacy import report_prices_visible as _ai_report_prices_visible
from ai.material_lookup import _ai_material_query
from ai.reply_cards import _ai_data_source_footer
from core.settings import inventory_alert_enabled, price_dimension_enabled
from datetime import date, datetime, timedelta
from db import db
from models import InOrder, Material, MaterialCategory, OutOrder, StockTransaction, Supplier
from services.stock_predicates import _outbound_txn_condition
from services.stock_primitives import get_all_warehouses_stock_quantities, get_warehouse_stock_quantities
from sqlalchemy.orm import joinedload


def _analysis_warehouse(text):
    if not text:
        return None
    from ai.read_queries import _warehouse
    wh, error = _warehouse(str(text))
    if error or not wh:
        raise ValueError(error or '没有找到仓库，请提供仓库全名或编码。')
    return wh


def _ai_analysis_inventory_turnover(top_n=10, days=90, warehouse=None, category=None):
    """动销排名仅表示出库量，分仓只读对应仓的余额和流水。"""
    from sqlalchemy import func
    from ai.read_queries import _number
    try:
        wh = _analysis_warehouse(warehouse)
    except ValueError as exc:
        return str(exc)
    stocks = get_warehouse_stock_quantities(wh) if wh else get_all_warehouses_stock_quantities()
    days = min(3660, max(1, int(days or 90)))
    cutoff = date.today() - timedelta(days=days-1)
    active = db.session.query(StockTransaction.material_id, func.sum(StockTransaction.quantity).label('net')).filter(
        _outbound_txn_condition(), StockTransaction.created_at >= cutoff)
    active = _ai_warehouse_txn_filter(active, wh).group_by(StockTransaction.material_id).subquery()
    material_filters = []
    if category:
        material_filters.append(MaterialCategory.name.contains(category, autoescape=True))

    base_query = (
        db.session.query(
            Material, active.c.net,
        )
        .join(active, active.c.material_id == Material.id)
    )
    if category:
        base_query = base_query.outerjoin(MaterialCategory, MaterialCategory.id == Material.category_id)
        base_query = base_query.filter(*material_filters)
    out_rows = base_query.options(joinedload(Material.unit)).order_by(Material.code).all()
    scope = []
    if warehouse:
        scope.append(f'仓库={warehouse}')
    if category:
        scope.append(f'分类={category}')
    scope_text = f'（{"，".join(scope)}）' if scope else ''
    if not out_rows:
        return f'近{days}天{scope_text}没有出库流水，无法计算周转。'
    by_unit = {}
    for mat, qty in out_rows:
        unit = mat.unit.name if mat.unit else f'{mat.code}单位未填'
        by_unit.setdefault(unit, []).append((mat, abs(qty)))
    lines = [f'近{days}天{scope_text}出库量排名（按单位，每组前{top_n}项，非周转率）']
    for unit, group in by_unit.items():
        for mat, qty in sorted(group, key=lambda pair: -pair[1])[:top_n]:
            lines.append(f'- {mat.code} {mat.name} {mat.spec or ""}，库存 {_number(stocks.get(mat.id,0))}{unit}，出库 {_number(qty)}{unit}')
    ids = [mid for mid,qty in stocks.items() if qty > 0]
    slow_query = Material.query.filter(Material.id.in_(ids), ~Material.id.in_(db.select(active.c.material_id)))
    if category:
        slow_query = slow_query.join(MaterialCategory).filter(MaterialCategory.name.contains(category,autoescape=True))
    slow_rows = slow_query.order_by(Material.code).all()
    if slow_rows:
        lines.append(f'滞销品候选（近{days}天未出库，含新建档，共 {len(slow_rows)} 种，仅列前5种）')
        for mat in slow_rows[:5]:
            lines.append(f'- {mat.code} {mat.name} {mat.spec or ""}，库存 {_number(stocks[mat.id])}{mat.unit.name if mat.unit else ""}')
    reply = '\n'.join(lines)
    reply += _ai_data_source_footer(
        '实时数据库查询',
        f'最近{days}天' + (f'；仓库  {warehouse}' if warehouse else '') + (f'；分类包含 {category}' if category else ''),
        ['material', 'stock_transaction', 'material_category'],
    )
    return reply


def _ai_analysis_stock_value(category=None):
    """库存金额分布分析。
    可选参数：
      category: 物料分类名，过滤 MaterialCategory.name
    """
    if not _ai_report_prices_visible():
        return '价格显示已关闭，可按仓库查询库存数量。'
    from sqlalchemy import func
    query = Material.query
    if category:
        query = query.join(MaterialCategory, MaterialCategory.id == Material.category_id).filter(MaterialCategory.name.like(f'%{category}%'))
    total_value = db.session.query(func.coalesce(func.sum(Material.stock * Material.price), 0))
    if category:
        total_value = total_value.join(MaterialCategory, MaterialCategory.id == Material.category_id).filter(MaterialCategory.name.like(f'%{category}%'))
    total_value = total_value.scalar() or 0
    rows = (
        query
        .filter(Material.stock > 0)
        .order_by((Material.stock * Material.price).desc())
        .limit(10)
        .all()
    )
    scope_text = f'（分类={category}）' if category else ''
    lines = [f'**库存金额分析{scope_text}**：当前库存总价值约 **¥{total_value:,.2f}**\n']
    if rows:
        lines.append('**金额占用 TOP10**：')
        lines.append('| 排名 | 物料编码 | 名称 | 库存 | 单价 | 金额 |')
        lines.append('|------|---------|------|------|------|------|')
        for idx, m in enumerate(rows, 1):
            value = m.stock * m.price
            lines.append(f'| {idx} | {m.code} | {(m.name or "")[:12]} | {m.stock:.0f} | ¥{m.price:.2f} | ¥{value:,.2f} |')
    return '\n'.join(lines)


def _ai_analysis_supplier(days=90, warehouse=None):
    """供应商分析：近N天已完成采购入库净额（扣减已完成采购退货）与单据数。
    可选参数：
      days: 统计窗口天数（默认 90）
      warehouse: 仓库名关键字，过滤 InOrder.warehouse / OutOrder.warehouse
    """
    from sqlalchemy import func
    days = max(1, int(days or 90))
    cutoff = datetime.now() - timedelta(days=days)
    include_prices = price_dimension_enabled()
    query = (
        db.session.query(
            Supplier.id, Supplier.name,
            func.count(InOrder.id).label('order_count'),
            func.coalesce(func.sum(InOrder.total_amount), 0).label('total_amount'),
        )
        .join(InOrder, InOrder.supplier_id == Supplier.id)
        .filter(
            InOrder.status == 'completed',
            db.or_(
                InOrder.business_type.is_(None),
                InOrder.business_type.notin_(('产品入库', '其他入库', '销售退货入库')),
            ),
            InOrder.date >= cutoff.date(),
        )
    )
    if warehouse:
        query = query.filter(InOrder.warehouse.like(f'%{warehouse}%'))
    rows = (
        query
        .group_by(Supplier.id)
        .order_by(func.coalesce(func.sum(InOrder.total_amount), 0).desc())
        .limit(10)
        .all()
    )
    scope_text = f'（仓库={warehouse}）' if warehouse else ''
    if not rows:
        return f'近{days}天{scope_text}没有已完成采购入库记录，无法做供应商分析。'
    # 扣减同期已完成采购退货出库金额
    ret_query = (
        db.session.query(
            OutOrder.customer,
            func.coalesce(func.sum(OutOrder.total_amount), 0),
        )
        .filter(
            OutOrder.status == 'completed',
            OutOrder.business_type == '采购退货出库',
            OutOrder.date >= cutoff.date(),
        )
    )
    if warehouse:
        ret_query = ret_query.filter(OutOrder.warehouse.like(f'%{warehouse}%'))
    ret_by_name = {
        (name or '').strip(): float(amt or 0)
        for name, amt in ret_query.group_by(OutOrder.customer).all()
        if (name or '').strip()
    }
    lines = [f'**近{days}天{scope_text}供应商采购分析（已完成净口径）**：\n']
    if include_prices:
        lines.append('| 排名 | 供应商 | 入库单数 | 净采购金额 |')
        lines.append('|------|--------|---------|-----------|')
        for idx, row in enumerate(rows, 1):
            net_amt = max(0.0, float(row.total_amount or 0) - ret_by_name.get((row.name or '').strip(), 0.0))
            lines.append(f'| {idx} | {(row.name or "")[:16]} | {row.order_count} | ¥{net_amt:,.2f} |')
    else:
        lines.append('| 排名 | 供应商 | 入库单数 |')
        lines.append('|------|--------|---------|')
        for idx, row in enumerate(rows, 1):
            lines.append(f'| {idx} | {(row.name or "")[:16]} | {row.order_count} |')
    return '\n'.join(lines)


# AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
def _ai_analysis_consumption_trend(keyword, days=30, warehouse=None, *, period=None):
    """仓库净消耗和当前余额采用同一仓库，比较连续两个七天窗口。"""
    from ai.read_queries import _movement_materials, _number
    try:
        wh = _analysis_warehouse(warehouse)
    except ValueError as exc:
        return str(exc)
    materials = _movement_materials(keyword, wh)
    if materials is None:
        materials = _ai_material_query(keyword, limit=2)
    if not materials:
        return '没有找到物料，请核对编码和规格。'
    if len(materials) != 1:
        return '匹配多个物料，请指定一个物料编码再分析消耗趋势。'
    mat = materials[0]
    days = min(3660, max(1, int(days or 30)))
    unit = mat.unit.name if mat.unit else '（单位未设置）'
    stocks = get_warehouse_stock_quantities(wh) if wh else get_all_warehouses_stock_quantities()
    stock = stocks.get(mat.id, 0)
    as_of = datetime.now()
    if period:
        start, end, label = period
        total = _ai_net_consumption_by_material(warehouse=wh, period=(start, end)).get(mat.id, 0)
        return (f'{wh.name if wh else "全仓"} {mat.code} {mat.name} {mat.spec or ""} {label}净消耗 {_number(total)}{unit}，'
                f'当前库存 {_number(stock)}{unit}。')
    total = _ai_net_consumption_by_material(days=days, warehouse=wh, as_of=as_of).get(mat.id, 0)
    avg = total / days
    lines = [f'{wh.name if wh else "全仓"} {mat.code} {mat.name} {mat.spec or ""} 近{days}天净消耗 {_number(total)}{unit}，当前库存 {_number(stock)}{unit}。']
    if avg > 0:
        lines.append(f'日均 {avg:.4f}{unit}，按此速度约可用 {max(0,stock)/avg:.1f} 天。')
    if days >= 14:
        recent = _ai_net_consumption_by_material(days=7, warehouse=wh, as_of=as_of).get(mat.id, 0)
        previous = _ai_net_consumption_by_material(days=7, offset_days=7, warehouse=wh, as_of=as_of).get(mat.id, 0)
        lines.append(f'近7天净消耗 {_number(recent)}{unit}，前7天 {_number(previous)}{unit}。')
    return '\n'.join(lines)


# AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
def _ai_analysis_category_summary(category=None):
    """按全仓结存分单位汇总。价格不可见时按物料数排序，不能拿米和套比大小。"""
    from decimal import Decimal, ROUND_HALF_UP
    from ai.read_scope import _number
    from models import Unit

    include_prices = _ai_report_prices_visible()
    categories = MaterialCategory.query
    if category:
        categories = categories.filter(MaterialCategory.name.contains(category, autoescape=True))
    totals = {c.id: dict(name=c.name, count=0, units={}, amount=Decimal(0))
              for c in categories.order_by(MaterialCategory.id)}
    if not totals:
        return '没有找到物料分类数据。请先在物料档案里维护分类。'
    quantities = get_all_warehouses_stock_quantities()
    items = (db.session.query(Material.id, Material.category_id, Material.code, Unit.name, Material.price)
             .outerjoin(Unit, Unit.id == Material.unit_id)
             .filter(Material.category_id.in_(list(totals))).order_by(Material.id))
    for mid, cid, code, unit, price in items:
        qty = Decimal(str(quantities.get(mid, 0) or 0))
        row = totals[cid]
        row['count'] += 1
        label = unit or f'（{code}单位未填）'
        row['units'][label] = row['units'].get(label, Decimal(0)) + qty
        if include_prices:
            row['amount'] += qty * Decimal(str(price or 0))
    rows = sorted(totals.values(), key=lambda r: r['amount' if include_prices else 'count'], reverse=True)
    scope_text = f'（分类包含"{category}"）' if category else ''
    lines = [f'**按物料分类汇总{scope_text}**：全仓共 {len(rows)} 类，显示前 {min(len(rows), 15)} 类。不同单位分列。\n']
    lines.append('| 排名 | 分类 | 物料数 | 库存数量 |' + (' 库存金额 |' if include_prices else ''))
    lines.append('|------|------|--------|---------|' + ('---------|' if include_prices else ''))
    for idx, row in enumerate(rows[:15], 1):
        subtotal = '、'.join(f'{_number(qty)}{label}' for label, qty in row['units'].items()) or '无物料'
        amount = row['amount'].quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        lines.append(f'| {idx} | {row["name"]} | {row["count"]} | {subtotal} |' +
                     (f' ¥{amount:,.2f} |' if include_prices else ''))
    return '\n'.join(lines)


def _ai_analysis_low_stock_report():
    """低库存补货建议报告（AI 对话关键词 / intent 入口）。

    BUG-2026-10-06-003：与 v2 AI 工具 low_stock_report()（app/ai/tools/inventory.py）
    统一口径，消除三条历史偏差：
    1. 库存读数改全仓汇总（Σ②库位账，get_all_warehouses_stock_quantities），
       不再读 Material.stock 总账列（A11：低库存判定属校验语境，禁回退总账）；
    2. 告警判定改两级口径（low ≤ min_stock / danger ≤ safety_stock），
       与 _alert_status_for 同源——旧实现排序/补货建议全部只按 min_stock 计算；
    3. 建议补货量统一按 safety_stock 口径（与 v2 shortage 同算法），
       旧实现按 max_stock 计算导致两入口数字不一致。
    实现直接转调 v2 工具结果渲染 markdown，同数据同结果（R6 防口径分叉）。
    """
    if not inventory_alert_enabled():
        return '库存预警未启用，无法生成低库存报告。请到系统设置开启库存预警。'
    from ai.tools.inventory import low_stock_report
    rows = low_stock_report()
    if not rows:
        return '当前没有低库存物料，库存状态良好。'
    lines = [f'**低库存预警报告（共 {len(rows)} 项）**：\n']
    lines.append('| 物料编码 | 名称 | 当前库存 | 最低库存 | 预警级别 | 建议补货 |')
    lines.append('|---------|------|---------|---------|---------|---------|')
    for r in rows[:20]:
        reorder = max(0, r.get('shortage') or 0)
        lines.append(
            f'| {r.get("code")} | {(r.get("name") or "")[:12]} | '
            f'{(r.get("quantity") or 0):.0f} | {(r.get("min_stock") or 0):.0f} | '
            f'{r.get("alert_status") or "-"} | {reorder:.0f} |')
    return '\n'.join(lines)
